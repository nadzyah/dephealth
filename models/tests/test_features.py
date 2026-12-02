import datetime as dt

import pandas as pd
import pytest

from dephealth_models import features as ft

from conftest import LAST_DAY


def test_the_last_download_day_is_read_from_the_series(analytical_database):
    assert ft.last_download_day(analytical_database) == LAST_DAY


def test_an_unresolved_package_is_not_in_the_panel(analytical_database):
    panel = ft.download_panel(analytical_database, LAST_DAY, with_target=False)
    # nohost declares a repository on a host the project does not read, so it
    # is never scored and never modelled
    assert "nohost" not in set(panel["package_name"])
    assert {"busy", "young", "quiet"} <= set(panel["package_name"])


def test_the_panel_carries_the_windows_and_the_release_history(analytical_database):
    panel = ft.download_panel(analytical_database, LAST_DAY, with_target=False)
    busy = panel[panel["package_name"] == "busy"].iloc[0]

    assert busy["observed_days"] == 92
    assert busy["history_days"] == 91
    assert busy["releases_total"] == 2          # the yanked release is not one
    assert busy["releases_year"] == 1
    assert busy["days_since_last_release"] == 24
    assert busy["mean_short"] > 0


def test_the_target_window_is_only_read_when_it_is_asked_for(analytical_database):
    as_of = LAST_DAY - dt.timedelta(days=ft.TARGET_WINDOW)
    with_target = ft.download_panel(analytical_database, as_of, with_target=True)
    without = ft.download_panel(analytical_database, as_of, with_target=False)

    assert "future_daily_mean" in with_target.columns
    assert "future_daily_mean" not in without.columns
    busy = with_target[with_target["package_name"] == "busy"].iloc[0]
    assert busy["target_days"] == ft.TARGET_WINDOW


def test_every_declared_feature_is_derived(analytical_database):
    frame = ft.derive_features(
        ft.download_panel(analytical_database, LAST_DAY, with_target=False)
    )
    assert not set(ft.FEATURE_COLUMNS) - set(frame.columns)
    assert frame[ft.FEATURE_COLUMNS].notna().all().all()


def test_a_weekly_cycle_shows_in_the_weekend_ratio(analytical_database):
    frame = ft.derive_features(
        ft.download_panel(analytical_database, LAST_DAY, with_target=False)
    )
    busy = frame[frame["package_name"] == "busy"].iloc[0]
    assert busy["weekend_ratio"] == pytest.approx(0.6, abs=0.05)


def test_a_package_never_released_is_given_a_long_gap():
    panel = pd.DataFrame(
        {
            "mean_short": [0.0], "mean_medium": [0.0], "mean_long": [0.0],
            "sd_medium": [None], "mean_weekend": [None], "mean_weekday": [None],
            "zero_days": [0], "days_since_last_release": [None],
            "age_days": [None], "history_days": [10],
            "releases_total": [0], "releases_year": [0],
        }
    )
    frame = ft.derive_features(panel)
    assert frame["days_since_last_release"].iloc[0] == 5000
    assert frame["age_days"].iloc[0] == 10


def test_a_ratio_with_nothing_underneath_it_is_one():
    result = ft.ratio(pd.Series([5.0, 1.0]), pd.Series([0.0, 2.0]))
    assert result.tolist() == [1.0, 0.5]


def test_a_ratio_is_bounded_so_one_package_cannot_dominate():
    assert ft.ratio(pd.Series([1000.0]), pd.Series([1.0])).iloc[0] == 10.0
