"""The anomaly detector, against a fixture whose disturbances were put there.

There are no labels in the real series, so the detector is measured on
anomalies planted on purpose. These tests check that the planting is faithful,
that the comparison between the two detectors is fair, and that each detector
reports the kind of day it claims to.
"""

import datetime as dt

import duckdb
import pandas as pd
import pytest

from dephealth_models import anomaly

from conftest import LAST_DAY


@pytest.fixture
def writable(analytical_database_path):
    """The measurement copies series into a temporary table, which a read only
    connection cannot create."""

    with duckdb.connect(str(analytical_database_path)) as connection:
        yield connection


def test_a_planted_day_is_the_only_one_changed(writable):
    before = writable.execute(
        "SELECT sum(downloads) FROM mart.fct_download_daily"
    ).fetchone()[0]

    truth = anomaly.plant(writable, LAST_DAY, multiplier=5.0, packages=50)

    after = writable.execute(
        "SELECT sum(downloads) FROM mart.fct_download_daily"
    ).fetchone()[0]
    assert after == before, "the series the pipeline produced was modified"
    assert not truth.empty
    assert truth["package_name"].is_unique, "a package carries at most one planted day"


def test_a_planted_day_leaves_room_for_the_cycle_behind_it(writable):
    truth = anomaly.plant(writable, LAST_DAY, packages=50)

    span = writable.execute(
        "SELECT package_name, min(day) FROM planted GROUP BY 1"
    ).fetchall()
    first = {name: day for name, day in span}

    for name, day in truth.to_numpy():
        assert (day - first[name]).days >= anomaly.SEASON_DAYS


def test_a_disturbance_large_enough_is_found(writable):
    truth = anomaly.plant(writable, LAST_DAY, multiplier=20.0, packages=50)
    found = anomaly.detect(writable, LAST_DAY, table="planted")

    reported = set(zip(found["package_name"], pd.to_datetime(found["day"]).dt.date))
    planted = set(zip(truth["package_name"], truth["day"]))

    assert reported & planted, "nothing planted was recovered at all"


def test_a_spike_and_a_drop_are_told_apart(writable):
    anomaly.plant(writable, LAST_DAY, multiplier=20.0, packages=50)
    found = anomaly.detect(writable, LAST_DAY, table="planted")

    assert set(found["direction"]) <= {"spike", "drop"}
    # the planted disturbance multiplies, so at least one day rises
    assert "spike" in set(found["direction"])


def test_a_flat_series_reports_nothing(tmp_path):
    """A package downloaded the same number of times every day has no spread
    to measure a surprise against, and dividing by that spread would invent
    one."""

    path = tmp_path / "flat.duckdb"
    connection = duckdb.connect(str(path))
    connection.execute("CREATE TABLE flat (package_name VARCHAR, day DATE, downloads BIGINT)")
    connection.executemany(
        "INSERT INTO flat VALUES (?, ?, ?)",
        [("steady", LAST_DAY - dt.timedelta(days=offset), 100) for offset in range(60)],
    )

    found = anomaly.detect(connection, LAST_DAY, table="flat")

    assert found.empty


def test_a_series_too_short_to_judge_is_left_alone(tmp_path):
    path = tmp_path / "short.duckdb"
    connection = duckdb.connect(str(path))
    connection.execute("CREATE TABLE brief (package_name VARCHAR, day DATE, downloads BIGINT)")
    connection.executemany(
        "INSERT INTO brief VALUES (?, ?, ?)",
        [
            ("new", LAST_DAY - dt.timedelta(days=offset), 100 + offset * 40)
            for offset in range(anomaly.MINIMUM_DAYS - 1)
        ],
    )

    found = anomaly.detect(connection, LAST_DAY, table="brief")

    assert found.empty


def test_the_seasonal_echo_is_neither_a_hit_nor_a_false_alarm():
    """One planted spike shows up twice, once at the day and once a season
    later when the lag reaches back to it. Counting the second as a false
    alarm would raise the threshold in proportion to the planted size and make
    a larger disturbance look harder to find."""

    day = dt.date(2026, 11, 1)
    truth = pd.DataFrame({"package_name": ["serde"], "day": [day]})
    scored = pd.DataFrame(
        {
            "package_name": ["serde", "serde", "serde"],
            "day": [day, day + dt.timedelta(days=anomaly.SEASON_DAYS), day - dt.timedelta(days=3)],
            "score": [30.0, 28.0, 1.0],
        }
    )

    measured = anomaly.recall_at(scored, truth, false_positive_rate=0.5)

    # only the ordinary day is left to set the threshold from, so the planted
    # one clears it and the echo never enters the calculation
    assert measured["detection_recall"] == 1.0
    assert measured["threshold"] == pytest.approx(1.0)


def test_both_detectors_are_compared_at_the_same_rate_of_false_alarms(writable):
    """Comparing at one threshold compares the thresholds as much as the
    judgement, so each is tuned to the agreed rate first."""

    results = anomaly.backtest(writable, as_of=LAST_DAY, packages=50, multiplier=10.0)

    assert results["definition"]["false_positive_rate"] == 0.01
    assert 0.0 <= results["model"]["detection_recall"] <= 1.0
    assert 0.0 <= results["baseline"]["detection_recall"] <= 1.0
    assert results["packages"]["planted"] > 0


def test_nothing_planted_means_nothing_recovered():
    empty = pd.DataFrame(columns=["package_name", "day"])
    scored = pd.DataFrame({"package_name": ["serde"], "day": [LAST_DAY], "score": [9.0]})

    assert anomaly.recall_at(scored, empty, 0.01)["detection_recall"] == 0.0
    assert anomaly.recall_at(scored.iloc[0:0], empty, 0.01)["detection_recall"] == 0.0
