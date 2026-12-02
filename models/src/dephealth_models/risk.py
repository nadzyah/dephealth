"""The maintenance risk model and the baseline it is measured against.

The quantity is time to cessation of development, which is right censored: a
package still active when the observation window closes has not been seen to
cease, and treating it as healthy would be wrong. So the target is a pair, a
time and an indicator, and the model is a proportional hazards fit over it.

Cessation inside the window is defined as a gap of GAP_DAYS consecutive days
with no development event. That is deliberately shorter than the abandonment
rule the serving schema applies, because the two answer different questions
and only one of them is observable here: the event history is 180 days and the
abandonment rule is 180 days of silence, so no abandonment can be watched from
beginning to end. The relationship between the two is in docs/ml.md.

A package whose last event falls later than HORIZON_DAYS - GAP_DAYS cannot be
shown to have ceased, because the window closes before the silence is long
enough. It is censored at its last event rather than counted as healthy.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import duckdb
import numpy as np
import pandas as pd
import structlog
from lifelines import CoxPHFitter

from .metrics import concordance_index, integrated_brier_score

log = structlog.get_logger(__name__)

MODEL_NAME = "cox_proportional_hazards"
MODEL_VERSION = "1.0.0"
BASELINE_NAME = "days_since_last_event"
BASELINE_VERSION = "1.0.0"

# The covariate window, the follow up, and the silence that counts as cessation
HISTORY_DAYS = 90
HORIZON_DAYS = 90
GAP_DAYS = 30

# The last day a cessation can be observed on, since the silence after it has
# to fit inside the follow up
LAST_OBSERVABLE_DAY = HORIZON_DAYS - GAP_DAYS

COVARIATES = [
    "log_days_since_last_event",
    "log_event_count",
    "log_contributor_days",
    "log_peak_contributors",
    "commit_share",
    "top_contributor_share",
    "log_release_gap",
    "log_package_age",
    "active_day_share",
]

PENALISER = 0.1


@dataclass
class Split:
    """Packages divided once, so a package is in the same part on every run."""

    train: pd.DataFrame
    validation: pd.DataFrame
    test: pd.DataFrame

    def sizes(self) -> dict[str, int]:
        return {
            "train": len(self.train),
            "validation": len(self.validation),
            "test": len(self.test),
        }


def activity_span(connection: duckdb.DuckDBPyConnection) -> tuple[dt.date, dt.date]:
    first, last = connection.execute(
        "SELECT min(day), max(day) FROM mart.fct_activity_daily"
    ).fetchone()
    if first is None:
        raise ValueError("the analytical database holds no activity series")
    return first, last


def default_as_of(connection: duckdb.DuckDBPyConnection) -> dt.date:
    """The observation date a full panel can be built at.

    The covariate window sits to its left and the follow up to its right, so
    the series has to be at least the sum of the two.
    """

    first, last = activity_span(connection)
    required = HISTORY_DAYS + HORIZON_DAYS
    covered = (last - first).days + 1
    if covered < required:
        raise ValueError(
            f"the activity series covers {covered} days and the panel needs {required}: "
            f"{HISTORY_DAYS} of covariates and {HORIZON_DAYS} of follow up. "
            "The ingestion window has to be widened before a risk model can be fitted"
        )
    return last - dt.timedelta(days=HORIZON_DAYS)


def survival_panel(
    connection: duckdb.DuckDBPyConnection,
    as_of: dt.date,
) -> pd.DataFrame:
    """One row per package: covariates to the left of as_of, the outcome to its right.

    Everything is aggregated in DuckDB. Only one row per package crosses into
    Python, because the activity series is millions of rows.

    The daily fact carries distinct contributors per day rather than the actor
    identities, so the number of distinct contributors across the window cannot
    be recovered from it. The breadth of the window is carried by two columns
    instead, the sum of the daily counts and the largest of them.
    """

    panel = connection.execute(
        """
        WITH observed AS (
            SELECT crates_id, day, event_count, distinct_contributors,
                   commit_event_count, top_contributor_share
              FROM mart.fct_activity_daily
             WHERE day > $as_of - $history
               AND day <= $as_of + $horizon
        ), history AS (
            SELECT crates_id,
                   max(day)                   AS last_event_day,
                   sum(event_count)           AS event_count,
                   sum(distinct_contributors) AS contributor_days,
                   max(distinct_contributors) AS peak_contributors,
                   sum(commit_event_count)    AS commit_events,
                   avg(top_contributor_share) AS top_contributor_share,
                   count(*)                   AS active_days
              FROM observed
             WHERE day <= $as_of
             GROUP BY 1
        ), followed AS (
            SELECT crates_id, max(day) AS last_event_after
              FROM observed
             WHERE day > $as_of
             GROUP BY 1
        ), releases AS (
            SELECT crates_id, max(published_at)::DATE AS last_release
              FROM staging.package_version
             WHERE NOT yanked
               AND published_at::DATE <= $as_of
             GROUP BY 1
        )
        SELECT p.package_name,
               $as_of::DATE                                        AS as_of,
               ($as_of - h.last_event_day)::INTEGER                AS days_since_last_event,
               h.event_count,
               h.contributor_days,
               h.peak_contributors,
               h.commit_events,
               h.top_contributor_share,
               h.active_days,
               CASE WHEN r.last_release IS NOT NULL
                    THEN ($as_of - r.last_release)::INTEGER END    AS release_gap,
               CASE WHEN p.created_on IS NOT NULL
                    THEN ($as_of - p.created_on)::INTEGER END      AS package_age,
               CASE WHEN f.last_event_after IS NULL THEN 0
                    ELSE (f.last_event_after - $as_of)::INTEGER
               END                                                 AS last_event_time
          FROM history h
          JOIN mart.dim_package p ON p.crates_id = h.crates_id AND p.is_current
          LEFT JOIN followed f ON f.crates_id = h.crates_id
          LEFT JOIN releases r ON r.crates_id = h.crates_id
         WHERE p.resolution_status = 'resolved'
        """,
        {"as_of": as_of, "history": HISTORY_DAYS, "horizon": HORIZON_DAYS},
    ).df()

    log.info("survival panel built", as_of=as_of.isoformat(), packages=len(panel))
    return panel


def derive_outcome(panel: pd.DataFrame) -> pd.DataFrame:
    """The censored pair, from the day of the last event in the follow up."""

    frame = panel.copy()
    time = pd.to_numeric(frame["last_event_time"], errors="coerce").fillna(0.0)
    frame["event_time"] = time.astype(int)
    frame["event"] = (time <= LAST_OBSERVABLE_DAY).astype(int)
    return frame


def derive_covariates(panel: pd.DataFrame) -> pd.DataFrame:
    """Logs and shares, so counts spanning several orders of magnitude do not
    let the busiest repositories decide the fit."""

    frame = panel.copy()
    for column in (
        "days_since_last_event", "event_count", "contributor_days",
        "peak_contributors", "commit_events", "top_contributor_share",
        "active_days", "release_gap", "package_age",
    ):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")

    # clipped, because a package registered after the observation date carries a
    # negative age and a log of it is not a number
    def log_of(column: pd.Series, default: float = 0.0) -> pd.Series:
        return np.log1p(column.fillna(default).clip(lower=0.0))

    frame["log_days_since_last_event"] = log_of(frame["days_since_last_event"])
    frame["log_event_count"] = log_of(frame["event_count"])
    frame["log_contributor_days"] = log_of(frame["contributor_days"])
    frame["log_peak_contributors"] = log_of(frame["peak_contributors"])

    events = frame["event_count"].fillna(0.0)
    frame["commit_share"] = np.where(
        events > 0, frame["commit_events"].fillna(0.0) / events.replace(0.0, np.nan), 0.0
    )
    frame["commit_share"] = frame["commit_share"].fillna(0.0)
    frame["top_contributor_share"] = frame["top_contributor_share"].fillna(1.0)

    # a package that has never been released is given a gap longer than the
    # registry has existed
    frame["log_release_gap"] = log_of(frame["release_gap"], 5000.0)
    frame["log_package_age"] = log_of(
        frame["package_age"], 0.0
    )
    frame["active_day_share"] = frame["active_days"].fillna(0.0) / float(HISTORY_DAYS)
    return frame


def split_packages(panel: pd.DataFrame, seed: int = 20261125) -> Split:
    """Sixty, twenty and twenty per cent."""

    assigned = panel.copy()
    rng = np.random.default_rng(seed)
    draw = rng.permutation(len(assigned)) / max(len(assigned), 1)
    assigned["part"] = np.where(draw < 0.6, "train", np.where(draw < 0.8, "validation", "test"))
    return Split(
        train=assigned[assigned["part"] == "train"].drop(columns="part"),
        validation=assigned[assigned["part"] == "validation"].drop(columns="part"),
        test=assigned[assigned["part"] == "test"].drop(columns="part"),
    )


def fit(frame: pd.DataFrame, penaliser: float = PENALISER) -> CoxPHFitter:
    """Cox proportional hazards, penalised, over the covariates above.

    A penalty is on because several covariates measure related things and an
    unpenalised fit on them is unstable rather than wrong.
    """

    model = CoxPHFitter(penalizer=penaliser)
    model.fit(
        frame[COVARIATES + ["event_time", "event"]],
        duration_col="event_time",
        event_col="event",
    )
    return model


def risk_score(model: CoxPHFitter, frame: pd.DataFrame) -> np.ndarray:
    """The relative hazard. Higher means cessation sooner."""

    return np.asarray(model.predict_partial_hazard(frame[COVARIATES]), dtype=float)


def baseline_score(frame: pd.DataFrame) -> np.ndarray:
    """The strongest single factor, used as the comparison.

    A package quiet for longer is the obvious guess at one about to go quiet
    for good, and a model that cannot beat that guess has earned nothing.
    """

    return np.asarray(frame["days_since_last_event"].fillna(0.0), dtype=float)


def evaluate(frame: pd.DataFrame, score: np.ndarray) -> dict[str, float]:
    return {
        "concordance_index": concordance_index(
            frame["event_time"].to_numpy(), score, frame["event"].to_numpy()
        )
    }


def backtest(
    connection: duckdb.DuckDBPyConnection,
    as_of: dt.date | None = None,
    seed: int = 20261125,
) -> dict[str, object]:
    """Fit to the left of as_of, follow to the right of it, against the baseline."""

    first, last = activity_span(connection)
    if as_of is None:
        as_of = default_as_of(connection)

    panel = derive_covariates(derive_outcome(survival_panel(connection, as_of)))
    split = split_packages(panel, seed=seed)

    model = fit(split.train)

    results: dict[str, object] = {
        "as_of": as_of.isoformat(),
        "activity_from": first.isoformat(),
        "activity_to": last.isoformat(),
        "definition": {
            "history_days": HISTORY_DAYS,
            "horizon_days": HORIZON_DAYS,
            "cessation_gap_days": GAP_DAYS,
        },
        "packages": split.sizes(),
        "observed_cessation_rate": round(float(panel["event"].mean()), 4),
        "model": {},
        "baseline": {},
    }

    for part_name in ("validation", "test"):
        part = getattr(split, part_name)
        if part.empty:
            results["model"][part_name] = {"packages": 0}
            results["baseline"][part_name] = {"packages": 0}
            continue
        predicted = risk_score(model, part)
        results["model"][part_name] = evaluate(part, predicted)
        curves = model.predict_survival_function(part[COVARIATES])
        results["model"][part_name]["integrated_brier_score"] = integrated_brier_score(
            curves.index.to_numpy(),
            curves.to_numpy(),
            part["event_time"].to_numpy(),
            part["event"].to_numpy(),
        )
        results["baseline"][part_name] = evaluate(part, baseline_score(part))

    results["coefficients"] = {
        name: round(float(value), 4) for name, value in model.params_.items()
    }

    log.info(
        "risk backtest complete",
        as_of=results["as_of"],
        packages=results["packages"],
        model_concordance=results["model"]["test"].get("concordance_index"),
        baseline_concordance=results["baseline"]["test"].get("concordance_index"),
    )
    return results
