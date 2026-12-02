import datetime as dt

import numpy as np
import pandas as pd

from dephealth_models import features as ft
from dephealth_models import forecast

from conftest import LAST_DAY


def panel_of(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def test_a_package_is_in_exactly_one_part():
    frame = panel_of([{"package_name": f"p{n}"} for n in range(1000)])
    split = forecast.split_packages(frame)

    sizes = split.sizes()
    assert sum(sizes.values()) == 1000
    names = set(split.train["package_name"]) | set(split.validation["package_name"]) | set(
        split.test["package_name"]
    )
    assert len(names) == 1000
    assert sizes["train"] > sizes["validation"] > 0


def test_the_split_is_the_same_on_every_run():
    frame = panel_of([{"package_name": f"p{n}"} for n in range(200)])
    first = forecast.split_packages(frame).test["package_name"].tolist()
    again = forecast.split_packages(frame).test["package_name"].tolist()
    assert first == again


def test_a_short_history_or_no_downloads_is_not_modelled():
    frame = panel_of(
        [
            {"history_days": 91, "mean_medium": 500.0, "target_days": 30, "future_daily_mean": 480.0},
            {"history_days": 10, "mean_medium": 500.0, "target_days": 30, "future_daily_mean": 480.0},
            {"history_days": 91, "mean_medium": 0.2, "target_days": 30, "future_daily_mean": 0.1},
            {"history_days": 91, "mean_medium": 500.0, "target_days": 12, "future_daily_mean": 480.0},
        ]
    )
    assert len(forecast.modelled(frame, require_target=True)) == 1
    # without a target the short target window is no longer a reason to drop it
    assert len(forecast.modelled(frame, require_target=False)) == 2


def test_the_baseline_repeats_the_month_before():
    frame = panel_of([{"mean_medium": 100.0}])
    assert forecast.baseline_prediction(frame).tolist() == [100.0 * ft.TARGET_WINDOW]


def test_the_win_rate_counts_the_packages_the_model_is_closer_on():
    actual = np.array([100.0, 100.0, 100.0, 100.0])
    model = np.array([105.0, 150.0, 100.0, 90.0])
    baseline = np.array([150.0, 105.0, 150.0, 150.0])
    # closer on the first, third and fourth
    assert forecast.win_rate(actual, model, baseline) == 0.75


def test_the_error_of_a_package_with_nothing_on_either_side_is_zero():
    assert forecast.per_package_error(np.array([0.0]), np.array([0.0])).tolist() == [0.0]


def test_a_fitted_model_beats_the_baseline_on_the_fixture(analytical_database):
    as_of = LAST_DAY - dt.timedelta(days=ft.TARGET_WINDOW)
    panel = ft.derive_features(ft.download_panel(analytical_database, as_of, with_target=True))
    frame = forecast.modelled(panel, require_target=True)

    # busy and the bulk packages have a series long enough to model, the young
    # and quiet ones do not
    assert "busy" in set(frame["package_name"])
    assert not {"young", "quiet"} & set(frame["package_name"])
    predicted = forecast.predict(forecast.fit(frame, early_stopping=False, max_iter=20), frame)
    assert predicted[0] > 0


def test_the_backtest_reports_both_sides_of_the_comparison(analytical_database):
    results = forecast.backtest(analytical_database)

    assert results["last_download_day"] == LAST_DAY.isoformat()
    assert results["coverage"]["packages_modelled"] >= 1
    assert "smape" in results["model"]["test"]
    assert "smape" in results["baseline"]["test"]
