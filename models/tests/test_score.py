"""The rows the serving database is given, against fixtures whose shape is known.

Nothing here writes to Postgres. The statements that do are one set based
upsert per table and are exercised by the database tier, which owns the
schema they depend on. What is checked here is the arithmetic: that a figure
is withheld exactly where the schema says it must be, that a probability is a
probability, and that the decomposition adds up to the score it explains.
"""

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from dephealth_models import features as ft
from dephealth_models import forecast, risk, score

from conftest import LAST_DAY

AS_OF = LAST_DAY - dt.timedelta(days=90)


@pytest.fixture
def fitted_risk(activity_database):
    panel = risk.derive_covariates(risk.derive_outcome(risk.survival_panel(activity_database, AS_OF)))
    return risk.fit(panel), panel


def test_a_short_history_withholds_the_figure_rather_than_the_row(analytical_database):
    panel = ft.derive_features(ft.download_panel(analytical_database, LAST_DAY, with_target=False))
    panel.loc[panel.index[0], "history_days"] = ft.MINIMUM_HISTORY_DAYS - 1

    rows = score.forecast_rows(None, panel.iloc[[0]], LAST_DAY)

    assert bool(rows.loc[0, "insufficient_history"]) is True
    assert pd.isna(rows.loc[0, "point_downloads"])


def test_every_row_the_schema_expects_a_figure_from_carries_one(analytical_database):
    panel = ft.derive_features(ft.download_panel(analytical_database, LAST_DAY, with_target=False))
    fitting = ft.derive_features(
        ft.download_panel(
            analytical_database, LAST_DAY - dt.timedelta(days=ft.TARGET_WINDOW), with_target=True
        )
    )
    model = forecast.fit(forecast.modelled(fitting, require_target=True))

    rows = score.forecast_rows(model, panel, LAST_DAY)
    served = rows[~rows["insufficient_history"]]

    # the constraint is an equivalence in both directions, so an absent figure
    # on a row that declares enough history would be rejected outright
    assert not served.empty
    assert served["point_downloads"].notna().all()
    assert (served["point_downloads"] >= 0).all()
    assert (rows["horizon_months"] == score.FORECAST_HORIZON_MONTHS).all()


def test_the_served_horizon_is_one_the_registry_can_measure():
    assert score.FORECAST_HORIZON_MONTHS * 30 <= ft.TARGET_WINDOW + ft.LONG_WINDOW


def test_a_risk_row_carries_a_probability_rather_than_a_hazard(fitted_risk):
    model, panel = fitted_risk

    rows = score.risk_rows(model, panel, AS_OF)

    assert len(rows) == len(panel)
    assert (rows["probability"] >= 0).all()
    assert (rows["probability"] <= 1).all()
    assert (rows["horizon_days"] == risk.HORIZON_DAYS).all()


def test_the_hazard_and_the_probability_rank_packages_alike(fitted_risk):
    """A probability is not a hazard, but it is a monotone function of one."""

    model, panel = fitted_risk
    hazard = risk.risk_score(model, panel)
    probability = score.cessation_probability(model, panel, risk.HORIZON_DAYS)

    # the position each value would take if sorted, which argsort of argsort
    # gives without a scipy dependency for one assertion
    def ranks(values):
        return np.argsort(np.argsort(values))

    assert np.corrcoef(ranks(hazard), ranks(probability))[0, 1] > 0.99


def test_every_factor_is_one_the_catalogue_can_name(fitted_risk):
    """The serving table has a foreign key to the catalogue, so an unknown code
    is a failed write rather than a missing explanation."""

    model, panel = fitted_risk
    catalogue = {code for code, _ in score.FACTORS.values()}

    rows = score.factor_rows(model, panel, panel)

    assert set(rows["factor"]) <= catalogue
    assert set(rows["factor"]) == {
        code for covariate, (code, _) in score.FACTORS.items()
        if covariate in model.params_.index
    }


def test_the_contributions_sum_to_the_score_they_explain(fitted_risk):
    """The Shapley property, which is what makes the decomposition evidence.

    For a model linear in its covariates the contributions are exact, so they
    sum to the log partial hazard of the package less the average one rather
    than approximating it.
    """

    model, panel = fitted_risk
    rows = score.factor_rows(model, panel, panel)

    summed = rows.groupby("package_name")["contribution"].sum()
    linear = pd.Series(
        np.log(np.asarray(model.predict_partial_hazard(panel[risk.COVARIATES]), dtype=float)),
        index=panel["package_name"].to_numpy(),
    )
    expected = linear - linear.mean()

    pd.testing.assert_series_equal(
        summed.sort_index(),
        expected.sort_index(),
        check_names=False,
        atol=1e-4,
    )


def test_an_observed_value_is_shown_in_the_units_it_was_measured_in(fitted_risk):
    model, panel = fitted_risk

    rows = score.factor_rows(model, panel, panel).set_index(["package_name", "factor"])
    first = panel.iloc[0]

    observed = rows.loc[(first["package_name"], "days_since_last_event"), "observed_value"]
    assert observed == pytest.approx(float(first["days_since_last_event"]), abs=1e-4)


def test_the_models_written_are_the_ones_the_schema_allows():
    forecast_measured = {
        "packages": 10,
        "fit_as_of": AS_OF,
        "as_of": LAST_DAY,
        "model": {"smape": 24.8, "mae": 230360.0, "win_rate": 0.664},
        "baseline": {"smape": 33.2, "mae": 300996.0},
    }
    risk_measured = {
        "packages": 8,
        "fit_as_of": AS_OF,
        "as_of": LAST_DAY,
        "model": {"concordance_index": 0.79, "integrated_brier_score": 0.15},
        "baseline": {"concordance_index": 0.74},
    }

    rows = score.model_rows(forecast_measured, risk_measured)

    # one current and one baseline per kind, which the partial unique indexes
    # on the model table enforce
    for kind in ("adoption_forecast", "maintenance_risk"):
        of_kind = [row for row in rows if row.kind == kind]
        assert sum(row.is_current for row in of_kind) == 1
        assert sum(row.is_baseline for row in of_kind) == 1
        assert all(not (row.is_current and row.is_baseline) for row in of_kind)

    for row in rows:
        assert row.train_window_start < row.train_window_end
        assert row.metrics


def test_a_metric_measured_on_nothing_is_not_recorded():
    """evaluated_on_packages has to be positive, so a part with no packages in
    it carries no metric rather than one measured on none."""

    empty = {"packages": 0, "fit_as_of": AS_OF, "as_of": LAST_DAY, "model": {"smape": 1.0}}

    rows = score.model_rows(empty, empty)

    assert all(row.metrics == {} for row in rows)


# --- the write path ---------------------------------------------------------
#
# A fake cursor records what it was asked to do. The statements themselves are
# the database tier's to verify, since it owns the schema they depend on. What
# matters here is that the right statements are issued in the right order and
# that nothing is written outside a transaction.


class FakeCopy:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *failure):
        return False

    def write_row(self, row):
        self.rows.append(row)


class FakeCursor:
    def __init__(self, answers=None):
        self.statements = []
        self.copied = {}
        self.answers = answers or {}
        self.rowcount = 1
        self._last = ""

    def execute(self, statement, parameters=None):
        self._last = " ".join(statement.split())
        self.statements.append((self._last, parameters))

    def fetchone(self):
        for fragment, answer in self.answers.items():
            if fragment in self._last:
                return answer
        return (1,)

    def copy(self, statement):
        table = statement.split()[1]
        self.copied.setdefault(table, [])
        return FakeCopy(self.copied[table])

    def __enter__(self):
        return self

    def __exit__(self, *failure):
        return False

    def issued(self, fragment):
        return [statement for statement, _ in self.statements if fragment in statement]


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.committed = False

    def cursor(self):
        return self._cursor

    def __enter__(self):
        return self

    def __exit__(self, *failure):
        self.committed = failure[0] is None
        return False


def test_the_run_a_score_is_attributed_to_is_the_one_behind_its_data():
    cursor = FakeCursor({"ingestion_run": (7,)})

    assert score.latest_run(cursor, "crates_io_dump") == 7
    assert cursor.statements[0][1] == ("crates_io_dump",)


def test_a_score_with_no_run_behind_it_is_refused():
    cursor = FakeCursor({"ingestion_run": None})

    with pytest.raises(ValueError, match="no succeeded"):
        score.latest_run(cursor, "gh_archive")


def test_claiming_current_releases_the_model_that_held_it():
    """One current and one baseline per kind are partial unique indexes, so the
    flag has to be released before it is claimed rather than after."""

    cursor = FakeCursor()
    model = score.ModelRow(
        kind="maintenance_risk",
        name="cox_proportional_hazards",
        version="1.0.0",
        is_baseline=False,
        is_current=True,
        trained_at=dt.datetime.now(dt.timezone.utc),
        train_window_start=AS_OF - dt.timedelta(days=90),
        train_window_end=AS_OF,
        metrics={"concordance_index": (0.79, 100)},
    )

    score.upsert_model(cursor, model)

    order = [statement for statement, _ in cursor.statements]
    assert "is_current = false" in order[0]
    assert order.index(next(s for s in order if "INSERT INTO dephealth.model " in s)) == 1
    assert not cursor.issued("DELETE FROM dephealth.model_metric")
    assert cursor.issued("INSERT INTO dephealth.model_metric")


def test_a_metric_is_written_over_rather_than_cleared_first():
    """The ingestion role is granted no DELETE anywhere, so a figure is
    corrected by loading the right one over it."""

    cursor = FakeCursor()
    model = score.ModelRow(
        kind="adoption_forecast",
        name="seasonal_naive",
        version="1.0.0",
        is_baseline=True,
        is_current=False,
        trained_at=dt.datetime.now(dt.timezone.utc),
        train_window_start=AS_OF - dt.timedelta(days=62),
        train_window_end=AS_OF,
        metrics={"smape": (33.2, 20), "mae": (300996.0, 20)},
    )

    score.upsert_model(cursor, model)

    inserts = cursor.issued("INSERT INTO dephealth.model_metric")
    assert not cursor.issued("DELETE")
    assert len(inserts) == 2
    assert all("ON CONFLICT (model_id, metric) DO UPDATE" in statement for statement in inserts)
    assert not cursor.issued("is_current = false")


def test_an_empty_frame_is_not_copied():
    cursor = FakeCursor()

    copied = score.copy_frame(cursor, "staging_risk", pd.DataFrame(columns=["a"]), ["a"])

    assert copied == 0
    assert cursor.copied == {}


def test_a_missing_figure_crosses_as_null_rather_than_as_a_number():
    cursor = FakeCursor()
    frame = pd.DataFrame({"package_name": ["serde"], "point_downloads": [np.nan]})

    score.copy_frame(cursor, "staging_forecast", frame, ["package_name", "point_downloads"])

    assert cursor.copied["staging_forecast"] == [("serde", None)]


def test_everything_is_written_before_the_view_is_rebuilt(monkeypatch, analytical_database, activity_database):
    """A refreshed view that precedes the rows it should show would serve the
    previous run's figures as though they were this one's."""

    cursor = FakeCursor({"ingestion_run": (3,)})
    connection = FakeConnection(cursor)
    monkeypatch.setattr(score.psycopg, "connect", lambda url: connection)
    monkeypatch.setattr(
        score, "fit_risk", lambda c, seed: _stub_risk(activity_database, seed)
    )

    written = score.publish(analytical_database, "postgresql://unused", seed=1)

    order = [statement for statement, _ in cursor.statements]
    refresh = next(i for i, s in enumerate(order) if "refresh_serving_view" in s)
    for fragment in ("INSERT INTO dephealth.adoption_forecast",
                     "INSERT INTO dephealth.maintenance_risk",
                     "INSERT INTO dephealth.risk_factor"):
        assert next(i for i, s in enumerate(order) if fragment in s) < refresh

    assert connection.committed
    assert written["models"] == 4


def _stub_risk(activity_database, seed):
    panel = risk.derive_covariates(
        risk.derive_outcome(risk.survival_panel(activity_database, AS_OF))
    )
    split = risk.split_packages(panel, seed=seed)
    model = risk.fit(split.train)
    measured = {
        "packages": len(split.test),
        "as_of": AS_OF,
        "fit_as_of": AS_OF,
        "activity_from": AS_OF - dt.timedelta(days=90),
        "model": {"concordance_index": 0.79},
        "baseline": {"concordance_index": 0.74},
    }
    return model, panel, split.train, measured


def test_the_risk_model_is_fitted_where_a_follow_up_exists_and_applied_at_the_last_day(
    activity_database,
):
    """Scoring reads covariates alone. The outcome is what needs a window to
    the right of the date, and a score speaks about a future not yet observed."""

    model, scoring, training, measured = score.fit_risk(activity_database, seed=1)

    assert measured["fit_as_of"] < measured["as_of"]
    assert set(risk.COVARIATES) <= set(scoring.columns)
    assert "event_time" not in scoring.columns
    assert len(training) < len(scoring)
    assert measured["model"]["concordance_index"] > 0


def test_the_risk_model_is_fitted_where_a_follow_up_exists_and_applied_at_the_last_day(
    activity_database,
):
    """Scoring reads covariates alone. The outcome is what needs a window to
    the right of the date, and a score speaks about a future not yet observed."""

    model, scoring, training, measured = score.fit_risk(activity_database, seed=1)

    assert measured["fit_as_of"] < measured["as_of"]
    assert set(risk.COVARIATES) <= set(scoring.columns)
    assert "event_time" not in scoring.columns
    assert len(training) < len(scoring)
    assert measured["model"]["concordance_index"] > 0
