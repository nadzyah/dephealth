"""Writes model output to the serving database.

The fitting commands measure a model and print what they measured. This one
produces the rows the API serves: the models themselves, their held out
metrics, a forecast and a risk probability per package, and the decomposition
of each risk score into named factors.

Everything is written inside one transaction. A partial pass would leave the
service quoting a forecast from one run beside a risk score from another, and
a report generated in between would preserve the pair for good.

The factor contributions are exact rather than estimated. A Cox model is
linear in its covariates, so the Shapley value of covariate i is
beta_i * (x_i - mean(x_i)), with the mean taken over the packages the model
was fitted on. The contributions therefore sum to the log partial hazard of
the package less the average one, which is what makes the decomposition add
up to the score rather than merely rank alongside it.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import psycopg
import structlog

from . import features as ft
from . import forecast, risk
from .metrics import integrated_brier_score

log = structlog.get_logger(__name__)

# The horizon the forecast is served at. One month, because the registry
# publishes a 92 day trailing window and a longer horizon cannot be measured
# inside it. The schema allowed three at the least until migration 0011
FORECAST_HORIZON_MONTHS = 1

# numeric(14,2): a forecast larger than this is not a forecast, it is a fault
MAX_POINT_DOWNLOADS = 999_999_999_999.99

# Each covariate of the risk model, the catalogue code it is explained under
# and the column holding its value in natural units. A log is what the model
# reads, and a reader is shown the days or the share it was taken of
FACTORS: dict[str, tuple[str, str]] = {
    "log_days_since_last_event": ("days_since_last_event", "days_since_last_event"),
    "log_event_count": ("event_count", "event_count"),
    "log_contributor_days": ("contributor_days", "contributor_days"),
    "log_peak_contributors": ("peak_contributors", "peak_contributors"),
    "commit_share": ("commit_share", "commit_share"),
    "top_contributor_share": ("top_contributor_share", "top_contributor_share"),
    "log_release_gap": ("release_gap", "release_gap"),
    "log_package_age": ("package_age", "package_age"),
    "active_day_share": ("active_day_share", "active_day_share"),
}


@dataclass
class ModelRow:
    """One model as the serving schema holds it."""

    kind: str
    name: str
    version: str
    is_baseline: bool
    is_current: bool
    trained_at: dt.datetime
    train_window_start: dt.date
    train_window_end: dt.date
    hyperparameters: dict[str, object] = field(default_factory=dict)
    # metric code to the value and the number of packages it was measured on
    metrics: dict[str, tuple[float, int]] = field(default_factory=dict)


def _finite(values: np.ndarray) -> np.ndarray:
    return np.nan_to_num(np.asarray(values, dtype=float), nan=0.0, posinf=0.0, neginf=0.0)


def forecast_rows(
    model, panel: pd.DataFrame, as_of: dt.date
) -> pd.DataFrame:
    """A forecast per package, and a record of its absence where history is short.

    The schema insists that a row with insufficient_history carries no figure
    and that every other row carries one, so the split here is the same
    condition the constraint states. The measurement filter is not applied: a
    package below one download a day is not measured, which is not a reason to
    withhold its forecast.
    """

    frame = panel.copy()
    frame["history_days"] = (
        pd.to_numeric(frame["history_days"], errors="coerce").fillna(0).clip(lower=0).astype(int)
    )
    frame["insufficient_history"] = frame["history_days"] < ft.MINIMUM_HISTORY_DAYS

    predictable = frame[~frame["insufficient_history"]]
    point = pd.Series(np.nan, index=frame.index, dtype=float)
    if not predictable.empty:
        point.loc[predictable.index] = np.clip(
            _finite(forecast.predict(model, predictable)), 0.0, MAX_POINT_DOWNLOADS
        )

    return pd.DataFrame(
        {
            "package_name": frame["package_name"],
            "as_of": as_of,
            "horizon_months": FORECAST_HORIZON_MONTHS,
            "point_downloads": point.round(2),
            "history_days": frame["history_days"],
            "insufficient_history": frame["insufficient_history"],
        }
    ).reset_index(drop=True)


def cessation_probability(model, panel: pd.DataFrame, horizon_days: int) -> np.ndarray:
    """Probability of cessation within the horizon, which is 1 - S(horizon).

    The relative hazard the model predicts ranks packages but is not a
    probability, and the serving column is one.
    """

    curves = model.predict_survival_function(panel[risk.COVARIATES], times=[float(horizon_days)])
    survival = _finite(np.asarray(curves.to_numpy(), dtype=float).reshape(-1))
    return np.clip(1.0 - survival, 0.0, 1.0)


def risk_rows(model, panel: pd.DataFrame, as_of: dt.date) -> pd.DataFrame:
    """A cessation probability per package at the horizon the model was followed over."""

    return pd.DataFrame(
        {
            "package_name": panel["package_name"],
            "as_of": as_of,
            "horizon_days": risk.HORIZON_DAYS,
            "probability": np.round(
                cessation_probability(model, panel, risk.HORIZON_DAYS), 4
            ),
        }
    ).reset_index(drop=True)


def factor_rows(model, panel: pd.DataFrame, baseline: pd.DataFrame) -> pd.DataFrame:
    """The exact Shapley decomposition of each score, one row per factor.

    baseline is the frame the model was fitted on, whose covariate means are
    the reference the contributions are measured from. Using the scored frame
    instead would make a package's explanation depend on which other packages
    happened to be scored beside it.
    """

    coefficients = model.params_
    pieces = []
    for covariate, (code, observed_column) in FACTORS.items():
        if covariate not in coefficients.index:
            continue
        centre = float(pd.to_numeric(baseline[covariate], errors="coerce").mean())
        value = _finite(pd.to_numeric(panel[covariate], errors="coerce").to_numpy())
        pieces.append(
            pd.DataFrame(
                {
                    "package_name": panel["package_name"].to_numpy(),
                    "factor": code,
                    "observed_value": np.round(
                        _finite(
                            pd.to_numeric(panel[observed_column], errors="coerce").to_numpy()
                        ),
                        4,
                    ),
                    "contribution": np.round(
                        float(coefficients[covariate]) * (value - centre), 6
                    ),
                }
            )
        )

    if not pieces:
        return pd.DataFrame(
            columns=["package_name", "factor", "observed_value", "contribution"]
        )
    return pd.concat(pieces, ignore_index=True)


# --- writing ----------------------------------------------------------------
#
# Rows reach Postgres through a temporary table and one set based statement per
# target, rather than a statement per package. The panel names packages and the
# serving schema numbers them, so the join that resolves a name to an id is the
# same statement that writes the row, and a package the panel knows but the
# registry snapshot does not is dropped by the join rather than by a lookup
# that has to decide what to do about it.

FORECAST_STAGING = """
    CREATE TEMP TABLE staging_forecast (
        package_name         text,
        as_of                date,
        horizon_months       integer,
        point_downloads      numeric(14,2),
        history_days         integer,
        insufficient_history boolean
    ) ON COMMIT DROP
"""

FORECAST_UPSERT = """
    INSERT INTO dephealth.adoption_forecast
        (package_id, model_id, run_id, as_of, horizon_months,
         point_downloads, history_days, insufficient_history)
    SELECT p.id, %(model_id)s, %(run_id)s, s.as_of, s.horizon_months,
           s.point_downloads, s.history_days, s.insufficient_history
      FROM staging_forecast s
      JOIN dephealth.package p ON p.name = s.package_name
    ON CONFLICT (package_id, model_id, as_of, horizon_months) DO UPDATE
        SET point_downloads      = excluded.point_downloads,
            history_days         = excluded.history_days,
            insufficient_history = excluded.insufficient_history,
            run_id               = excluded.run_id
"""

RISK_STAGING = """
    CREATE TEMP TABLE staging_risk (
        package_name text,
        as_of        date,
        horizon_days integer,
        probability  numeric(5,4)
    ) ON COMMIT DROP
"""

RISK_UPSERT = """
    INSERT INTO dephealth.maintenance_risk
        (package_id, model_id, run_id, as_of, horizon_days, probability)
    SELECT p.id, %(model_id)s, %(run_id)s, s.as_of, s.horizon_days, s.probability
      FROM staging_risk s
      JOIN dephealth.package p ON p.name = s.package_name
    ON CONFLICT (package_id, model_id, as_of, horizon_days) DO UPDATE
        SET probability = excluded.probability,
            run_id      = excluded.run_id
"""

FACTOR_STAGING = """
    CREATE TEMP TABLE staging_factor (
        package_name   text,
        factor         text,
        observed_value numeric,
        contribution   numeric
    ) ON COMMIT DROP
"""

# A factor belongs to one risk row, which is the one just written for the
# package at this model, date and horizon
FACTOR_UPSERT = """
    INSERT INTO dephealth.risk_factor
        (maintenance_risk_id, factor, observed_value, contribution)
    SELECT r.id, s.factor, s.observed_value, s.contribution
      FROM staging_factor s
      JOIN dephealth.package p ON p.name = s.package_name
      JOIN dephealth.maintenance_risk r
        ON r.package_id = p.id
       AND r.model_id = %(model_id)s
       AND r.as_of = %(as_of)s
       AND r.horizon_days = %(horizon_days)s
    ON CONFLICT (maintenance_risk_id, factor) DO UPDATE
        SET observed_value = excluded.observed_value,
            contribution   = excluded.contribution
"""


def latest_run(cursor, source: str) -> int:
    """The run whose data the scores were computed from.

    A score is not itself an ingestion, so it carries the provenance of the
    data behind it rather than inventing a run of its own.
    """

    cursor.execute(
        """
        SELECT id FROM dephealth.ingestion_run
         WHERE source = %s AND status = 'succeeded'
         ORDER BY coalesce(data_as_of, started_at::date) DESC, id DESC
         LIMIT 1
        """,
        (source,),
    )
    row = cursor.fetchone()
    if row is None:
        raise ValueError(f"no succeeded {source} ingestion run to attribute the scores to")
    return int(row[0])


def upsert_model(cursor, model: ModelRow) -> int:
    """Store one model and return its id, leaving one current and one baseline.

    The schema allows a single current model and a single baseline per kind, so
    the flags are cleared across the kind before this row claims them.
    """

    if model.is_current:
        cursor.execute(
            "UPDATE dephealth.model SET is_current = false WHERE kind = %s AND is_current",
            (model.kind,),
        )
    if model.is_baseline:
        cursor.execute(
            "UPDATE dephealth.model SET is_baseline = false WHERE kind = %s AND is_baseline",
            (model.kind,),
        )

    cursor.execute(
        """
        INSERT INTO dephealth.model
            (kind, name, version, is_baseline, is_current, trained_at,
             train_window_start, train_window_end, hyperparameters)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (kind, name, version) DO UPDATE
            SET is_baseline        = excluded.is_baseline,
                is_current         = excluded.is_current,
                trained_at         = excluded.trained_at,
                train_window_start = excluded.train_window_start,
                train_window_end   = excluded.train_window_end,
                hyperparameters    = excluded.hyperparameters
        RETURNING id
        """,
        (
            model.kind,
            model.name,
            model.version,
            model.is_baseline,
            model.is_current,
            model.trained_at,
            model.train_window_start,
            model.train_window_end,
            json.dumps(model.hyperparameters),
        ),
    )
    model_id = int(cursor.fetchone()[0])

    # Loaded over rather than cleared first: the ingestion role is granted no
    # DELETE anywhere, because a bad run is corrected by writing the right
    # figures over the wrong ones. A metric this run did not produce therefore
    # keeps its previous value and its previous date, which evaluated_at
    # records
    for metric, (value, packages) in model.metrics.items():
        cursor.execute(
            """
            INSERT INTO dephealth.model_metric
                (model_id, metric, value, evaluated_on_packages, evaluated_at)
            VALUES (%s, %s, %s, %s, now())
            ON CONFLICT (model_id, metric) DO UPDATE
                SET value                 = excluded.value,
                    evaluated_on_packages = excluded.evaluated_on_packages,
                    evaluated_at          = excluded.evaluated_at
            """,
            (model_id, metric, float(value), int(packages)),
        )
    return model_id


def copy_frame(cursor, table: str, frame: pd.DataFrame, columns: list[str]) -> int:
    """Load a frame into a staging table, one COPY rather than one statement a row."""

    if frame.empty:
        return 0
    with cursor.copy(f"COPY {table} ({', '.join(columns)}) FROM STDIN") as copy:
        for row in frame[columns].itertuples(index=False, name=None):
            copy.write_row(tuple(None if pd.isna(value) else value for value in row))
    return len(frame)


def fit_forecast(connection, seed: int) -> tuple[object, pd.DataFrame, dict[str, object]]:
    """Fit the forecast where a target exists, and measure it on the held out part.

    The model is fitted a target window back from the last published day, which
    is the latest date that leaves something to measure against, and is then
    applied to the panel as it stands at the last day itself.
    """

    last_day = ft.last_download_day(connection)
    fit_as_of = last_day - dt.timedelta(days=ft.TARGET_WINDOW)

    panel = ft.derive_features(ft.download_panel(connection, fit_as_of, with_target=True))
    measurable = forecast.modelled(panel, require_target=True)
    split = forecast.split_packages(measurable, seed=seed)
    model = forecast.fit(split.train)

    measured: dict[str, object] = {"packages": len(split.test)}
    if not split.test.empty:
        actual = forecast.monthly_total(
            split.test["future_daily_mean"].to_numpy(dtype=float)
        )
        predicted = forecast.predict(model, split.test)
        baseline = forecast.baseline_prediction(split.test)
        measured["model"] = forecast.evaluate(actual, predicted)
        measured["model"]["win_rate"] = forecast.win_rate(actual, predicted, baseline)
        measured["baseline"] = forecast.evaluate(actual, baseline)

    scoring = ft.derive_features(ft.download_panel(connection, last_day, with_target=False))
    measured["as_of"] = last_day
    measured["fit_as_of"] = fit_as_of
    return model, scoring, measured


def fit_risk(connection, seed: int) -> tuple[object, pd.DataFrame, pd.DataFrame, dict[str, object]]:
    """Fit the risk model where a follow up exists, and apply it at the last day.

    Scoring uses covariates alone. The outcome is what needs a window to the
    right of the date, and a score is a statement about a future that has not
    happened yet.
    """

    first, last = risk.activity_span(connection)
    fit_as_of = risk.default_as_of(connection)

    panel = risk.derive_covariates(risk.derive_outcome(risk.survival_panel(connection, fit_as_of)))
    split = risk.split_packages(panel, seed=seed)
    model = risk.fit(split.train)

    measured: dict[str, object] = {"packages": len(split.test)}
    if not split.test.empty:
        predicted = risk.risk_score(model, split.test)
        measured["model"] = risk.evaluate(split.test, predicted)
        curves = model.predict_survival_function(split.test[risk.COVARIATES])
        measured["model"]["integrated_brier_score"] = integrated_brier_score(
            curves.index.to_numpy(),
            curves.to_numpy(),
            split.test["event_time"].to_numpy(),
            split.test["event"].to_numpy(),
        )
        measured["baseline"] = risk.evaluate(split.test, risk.baseline_score(split.test))

    scoring = risk.derive_covariates(risk.survival_panel(connection, last))
    measured["as_of"] = last
    measured["fit_as_of"] = fit_as_of
    measured["activity_from"] = first
    return model, scoring, split.train, measured


def model_rows(
    forecast_measured: dict[str, object], risk_measured: dict[str, object]
) -> list[ModelRow]:
    """The four models the serving schema holds, each with its held out metrics.

    A baseline is a model row rather than a constant, so the comparison the
    indicators report is read from one table on both sides.
    """

    now = dt.datetime.now(dt.timezone.utc)
    forecast_as_of = forecast_measured["fit_as_of"]
    risk_as_of = risk_measured["fit_as_of"]
    forecast_packages = int(forecast_measured["packages"])
    risk_packages = int(risk_measured["packages"])

    def measured(source: dict[str, object], part: str, packages: int) -> dict[str, tuple[float, int]]:
        values = source.get(part) or {}
        return {
            name: (float(value), packages)
            for name, value in values.items()
            if packages > 0
        }

    return [
        ModelRow(
            kind="adoption_forecast",
            name=forecast.MODEL_NAME,
            version=forecast.MODEL_VERSION,
            is_baseline=False,
            is_current=True,
            trained_at=now,
            train_window_start=forecast_as_of - dt.timedelta(days=ft.LONG_WINDOW),
            train_window_end=forecast_as_of,
            hyperparameters={
                "loss": "absolute_error",
                "max_iter": 300,
                "learning_rate": 0.08,
                "max_leaf_nodes": 31,
                "min_samples_leaf": 40,
                "l2_regularization": 1.0,
                "target": "log1p of mean daily downloads",
                "target_window_days": ft.TARGET_WINDOW,
            },
            metrics=measured(forecast_measured, "model", forecast_packages),
        ),
        ModelRow(
            kind="adoption_forecast",
            name=forecast.BASELINE_NAME,
            version=forecast.BASELINE_VERSION,
            is_baseline=True,
            is_current=False,
            trained_at=now,
            train_window_start=forecast_as_of - dt.timedelta(days=ft.LONG_WINDOW),
            train_window_end=forecast_as_of,
            hyperparameters={"rule": "the preceding window repeated"},
            metrics=measured(forecast_measured, "baseline", forecast_packages),
        ),
        ModelRow(
            kind="maintenance_risk",
            name=risk.MODEL_NAME,
            version=risk.MODEL_VERSION,
            is_baseline=False,
            is_current=True,
            trained_at=now,
            train_window_start=risk_as_of - dt.timedelta(days=risk.HISTORY_DAYS),
            train_window_end=risk_as_of,
            hyperparameters={
                "penaliser": risk.PENALISER,
                "covariates": risk.COVARIATES,
                "history_days": risk.HISTORY_DAYS,
                "horizon_days": risk.HORIZON_DAYS,
                "cessation_gap_days": risk.GAP_DAYS,
            },
            metrics=measured(risk_measured, "model", risk_packages),
        ),
        ModelRow(
            kind="maintenance_risk",
            name=risk.BASELINE_NAME,
            version=risk.BASELINE_VERSION,
            is_baseline=True,
            is_current=False,
            trained_at=now,
            train_window_start=risk_as_of - dt.timedelta(days=risk.HISTORY_DAYS),
            train_window_end=risk_as_of,
            hyperparameters={"rule": "days since the last development event, ranked"},
            metrics=measured(risk_measured, "baseline", risk_packages),
        ),
    ]


def publish(connection, database_url: str, seed: int = 20261125) -> dict[str, object]:
    """Fit both models, write everything they produce, in one transaction.

    Nothing is visible to the service until the whole pass has succeeded, so
    the forecast and the risk score a report quotes always come from the same
    run of this command.
    """

    forecast_model, forecast_panel, forecast_measured = fit_forecast(connection, seed)
    risk_model, risk_panel, risk_training, risk_measured = fit_risk(connection, seed)

    forecasts = forecast_rows(forecast_model, forecast_panel, forecast_measured["as_of"])
    risks = risk_rows(risk_model, risk_panel, risk_measured["as_of"])
    factors = factor_rows(risk_model, risk_panel, risk_training)

    written: dict[str, object] = {
        "as_of": {
            "forecast": forecast_measured["as_of"].isoformat(),
            "risk": risk_measured["as_of"].isoformat(),
        },
        "measured_on_packages": {
            "forecast": int(forecast_measured["packages"]),
            "risk": int(risk_measured["packages"]),
        },
    }

    with psycopg.connect(database_url) as database:
        with database.cursor() as cursor:
            identifiers: dict[str, int] = {}
            for model in model_rows(forecast_measured, risk_measured):
                identifiers[f"{model.kind}:{model.name}"] = upsert_model(cursor, model)
            written["models"] = len(identifiers)

            forecast_model_id = identifiers[f"adoption_forecast:{forecast.MODEL_NAME}"]
            risk_model_id = identifiers[f"maintenance_risk:{risk.MODEL_NAME}"]

            cursor.execute(FORECAST_STAGING)
            copy_frame(
                cursor, "staging_forecast", forecasts,
                ["package_name", "as_of", "horizon_months", "point_downloads",
                 "history_days", "insufficient_history"],
            )
            cursor.execute(
                FORECAST_UPSERT,
                {
                    "model_id": forecast_model_id,
                    "run_id": latest_run(cursor, "crates_io_dump"),
                },
            )
            written["forecasts"] = cursor.rowcount

            cursor.execute(RISK_STAGING)
            copy_frame(
                cursor, "staging_risk", risks,
                ["package_name", "as_of", "horizon_days", "probability"],
            )
            cursor.execute(
                RISK_UPSERT,
                {"model_id": risk_model_id, "run_id": latest_run(cursor, "gh_archive")},
            )
            written["risks"] = cursor.rowcount

            cursor.execute(FACTOR_STAGING)
            copy_frame(
                cursor, "staging_factor", factors,
                ["package_name", "factor", "observed_value", "contribution"],
            )
            cursor.execute(
                FACTOR_UPSERT,
                {
                    "model_id": risk_model_id,
                    "as_of": risk_measured["as_of"],
                    "horizon_days": risk.HORIZON_DAYS,
                },
            )
            written["factors"] = cursor.rowcount

            # the serving views read a materialised snapshot, which still holds
            # the previous run until it is rebuilt. Refreshing one requires
            # ownership, so it goes through the definer rights function
            cursor.execute("SELECT dephealth.refresh_serving_view()")

    log.info("scores published", **{key: value for key, value in written.items() if key != "as_of"})
    return written
