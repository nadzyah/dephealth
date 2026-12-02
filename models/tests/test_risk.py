"""The maintenance risk model, against a fixture whose outcomes are known."""

import datetime as dt

import duckdb
import pytest

from dephealth_models import risk

from conftest import LAST_DAY

AS_OF = LAST_DAY - dt.timedelta(days=90)


def panel_of(connection):
    frame = risk.derive_outcome(risk.survival_panel(connection, AS_OF))
    return frame.set_index("package_name")


def test_the_observation_date_leaves_room_either_side(activity_database):
    assert risk.default_as_of(activity_database) == AS_OF


def test_a_series_too_short_for_a_panel_is_refused(tmp_path):
    path = tmp_path / "short.duckdb"
    connection = duckdb.connect(str(path))
    connection.execute(
        """
        CREATE SCHEMA mart;
        CREATE TABLE mart.fct_activity_daily (
            crates_id BIGINT, day DATE, event_count BIGINT,
            distinct_contributors BIGINT, commit_event_count BIGINT,
            issue_event_count BIGINT, review_event_count BIGINT,
            top_contributor_share DOUBLE
        );
        INSERT INTO mart.fct_activity_daily VALUES
            (1, DATE '2026-11-01', 1, 1, 1, 0, 0, 1.0),
            (1, DATE '2026-11-24', 1, 1, 1, 0, 0, 1.0);
        """
    )
    connection.close()

    with duckdb.connect(str(path), read_only=True) as reader:
        with pytest.raises(ValueError, match="covers 24 days"):
            risk.default_as_of(reader)


def test_cessation_is_dated_from_the_last_event(activity_database):
    panel = panel_of(activity_database)

    # stopped ten days after the observation date, with eighty days of silence
    # after it, which is more than the gap the rule asks for
    assert panel.loc["ceases", "event_time"] == 10
    assert panel.loc["ceases", "event"] == 1

    # nothing at all in the follow up, so it ceased on the day itself
    assert panel.loc["silent", "event_time"] == 0
    assert panel.loc["silent", "event"] == 1


def test_a_package_still_active_at_the_end_is_censored(activity_database):
    panel = panel_of(activity_database)

    assert panel.loc["active", "event"] == 0
    assert panel.loc["active", "event_time"] > risk.LAST_OBSERVABLE_DAY


def test_a_package_with_no_repository_is_not_in_the_panel(activity_database):
    assert "nohost" not in panel_of(activity_database).index


def test_a_package_younger_than_the_window_carries_no_nan(activity_database):
    panel = risk.derive_covariates(panel_of(activity_database))

    # registered after the observation date, so its age is negative
    assert panel.loc["infant", "package_age"] < 0
    assert panel[risk.COVARIATES].notna().all().all()


def test_the_baseline_is_the_quiet_time_itself(activity_database):
    panel = risk.derive_covariates(panel_of(activity_database)).reset_index()
    scored = risk.baseline_score(panel)

    assert (scored == panel["days_since_last_event"].fillna(0.0).to_numpy()).all()


def test_a_fit_orders_packages_better_than_chance(activity_database):
    results = risk.backtest(activity_database)

    assert results["as_of"] == AS_OF.isoformat()
    assert results["definition"]["cessation_gap_days"] == risk.GAP_DAYS
    assert 0.0 < results["observed_cessation_rate"] < 1.0

    for part in ("validation", "test"):
        concordance = results["model"][part]["concordance_index"]
        assert 0.5 < concordance <= 1.0, part
        assert 0.0 <= results["model"][part]["integrated_brier_score"] <= 1.0

    assert set(results["coefficients"]) == set(risk.COVARIATES)


def test_every_package_lands_in_exactly_one_part(activity_database):
    panel = risk.derive_covariates(panel_of(activity_database)).reset_index()
    split = risk.split_packages(panel)

    names = [
        set(part["package_name"])
        for part in (split.train, split.validation, split.test)
    ]
    assert sum(len(part) for part in names) == len(panel)
    assert names[0] & names[1] == set()
    assert names[0] & names[2] == set()
    assert names[1] & names[2] == set()
