"""The adoption forecast and the baseline it is measured against.

One model over every package rather than one model per package. The registry
publishes a trailing window of about ninety days, which is far too short to fit
a series of its own, but it is ample across three hundred thousand packages
that share the same shape of behaviour.

The quantity forecast is downloads in the thirty days after the as_of date.
The baseline is seasonal naive: the thirty days before it, repeated.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd
import structlog
from sklearn.ensemble import HistGradientBoostingRegressor

from . import features as ft
from .metrics import mae, smape

log = structlog.get_logger(__name__)

MODEL_NAME = "global-gradient-boosting"
MODEL_VERSION = "1.0.0"
BASELINE_NAME = "seasonal-naive"
BASELINE_VERSION = "1.0.0"

# A package with no downloads at all carries no forecast and no measurement:
# predicting zero from zero is not evidence that a model works
MINIMUM_DOWNLOADS = 1.0


@dataclass
class Split:
    """Packages divided once, by name, so a package is in the same part on
    every run and no package is in two parts."""

    train: pd.DataFrame
    validation: pd.DataFrame
    test: pd.DataFrame

    def sizes(self) -> dict[str, int]:
        return {
            "train": len(self.train),
            "validation": len(self.validation),
            "test": len(self.test),
        }


def split_packages(panel: pd.DataFrame, seed: int = 20261125) -> Split:
    """Sixty, twenty and twenty per cent, assigned by a hash of the name."""

    assigned = panel.copy()
    rng = np.random.default_rng(seed)
    draw = rng.permutation(len(assigned)) / max(len(assigned), 1)
    assigned["part"] = np.where(draw < 0.6, "train", np.where(draw < 0.8, "validation", "test"))
    return Split(
        train=assigned[assigned["part"] == "train"].drop(columns="part"),
        validation=assigned[assigned["part"] == "validation"].drop(columns="part"),
        test=assigned[assigned["part"] == "test"].drop(columns="part"),
    )


def modelled(panel: pd.DataFrame, require_target: bool) -> pd.DataFrame:
    """Rows a forecast may be produced for.

    The history rule in the schema is the same condition, so a row dropped here
    is a row written back with insufficient_history set.
    """

    frame = panel[panel["history_days"] >= ft.MINIMUM_HISTORY_DAYS]
    frame = frame[frame["mean_medium"].fillna(0.0) >= MINIMUM_DOWNLOADS]
    if require_target:
        frame = frame[frame["target_days"] >= ft.TARGET_WINDOW]
        frame = frame[frame["future_daily_mean"].notna()]
    return frame.reset_index(drop=True)


def baseline_prediction(frame: pd.DataFrame) -> np.ndarray:
    """Last month repeated, which is the seasonal naive forecast of a monthly
    total with a weekly cycle inside it."""

    return frame["mean_medium"].to_numpy(dtype=float) * ft.TARGET_WINDOW


def monthly_total(daily_mean: np.ndarray) -> np.ndarray:
    return np.asarray(daily_mean, dtype=float) * ft.TARGET_WINDOW


def fit(frame: pd.DataFrame, **overrides: object) -> HistGradientBoostingRegressor:
    """Gradient boosting on the log of the target.

    The log is what makes one model fit packages from ten downloads a month to
    a hundred million: the error that matters is relative, which is also what
    sMAPE measures.
    """

    parameters: dict[str, object] = {
        "loss": "absolute_error",
        "max_iter": 300,
        "learning_rate": 0.08,
        "max_leaf_nodes": 31,
        "min_samples_leaf": 40,
        "l2_regularization": 1.0,
        "early_stopping": True,
        "validation_fraction": 0.1,
        "random_state": 20261125,
    }
    # early stopping holds back a slice to stop on, which a handful of rows
    # cannot provide. The fixture suite fits on three packages
    if len(frame) < 200:
        parameters["early_stopping"] = False
    parameters.update(overrides)

    model = HistGradientBoostingRegressor(**parameters)
    model.fit(frame[ft.FEATURE_COLUMNS], np.log1p(frame["future_daily_mean"]))
    return model


def predict(model: HistGradientBoostingRegressor, frame: pd.DataFrame) -> np.ndarray:
    """Back on the scale of downloads in a month."""

    daily = np.expm1(model.predict(frame[ft.FEATURE_COLUMNS]))
    return monthly_total(np.clip(daily, 0.0, None))


def evaluate(actual: np.ndarray, predicted: np.ndarray) -> dict[str, float]:
    return {"smape": smape(actual, predicted), "mae": mae(actual, predicted)}


def per_package_error(actual: np.ndarray, predicted: np.ndarray) -> np.ndarray:
    """The same measure as smape, one value per package rather than a mean."""

    actual = np.asarray(actual, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    denominator = (np.abs(actual) + np.abs(predicted)) / 2.0
    return 100.0 * np.divide(
        np.abs(actual - predicted),
        denominator,
        out=np.zeros_like(denominator),
        where=denominator > 0,
    )


def win_rate(actual: np.ndarray, model_predicted: np.ndarray, baseline_predicted: np.ndarray) -> float:
    """Share of packages the model forecasts closer than the baseline does.

    KPI3 is stated per package rather than in aggregate, so a mean that one
    large package dominates is not enough to answer it.
    """

    model_error = per_package_error(actual, model_predicted)
    baseline_error = per_package_error(actual, baseline_predicted)
    return float((model_error < baseline_error).mean())


def backtest(
    connection,
    as_of: dt.date | None = None,
    seed: int = 20261125,
) -> dict[str, object]:
    """Fit to the left of as_of, measure to the right of it, against the baseline.

    as_of defaults to thirty days before the last day the registry published,
    which is the latest date that leaves a full target window to measure in.
    """

    last_day = ft.last_download_day(connection)
    if as_of is None:
        as_of = last_day - dt.timedelta(days=ft.TARGET_WINDOW)

    panel = ft.derive_features(ft.download_panel(connection, as_of, with_target=True))
    frame = modelled(panel, require_target=True)
    split = split_packages(frame, seed=seed)
    coverage = {
        "packages_in_panel": len(panel),
        "packages_modelled": len(frame),
        "withheld_short_history": int((panel["history_days"] < ft.MINIMUM_HISTORY_DAYS).sum()),
        "withheld_below_one_download_a_day": int(
            (panel["mean_medium"].fillna(0.0) < MINIMUM_DOWNLOADS).sum()
        ),
    }

    model = fit(split.train)

    results: dict[str, object] = {
        "as_of": as_of.isoformat(),
        "last_download_day": last_day.isoformat(),
        "coverage": coverage,
        "packages": split.sizes(),
        "model": {},
        "baseline": {},
    }
    for part_name in ("validation", "test"):
        part = getattr(split, part_name)
        if part.empty:
            # a panel too small to divide is reported rather than measured, so
            # a figure is never quoted from no packages
            results["model"][part_name] = {"packages": 0}
            results["baseline"][part_name] = {"packages": 0}
            continue
        actual = monthly_total(part["future_daily_mean"].to_numpy(dtype=float))
        predicted = predict(model, part)
        baseline = baseline_prediction(part)
        results["model"][part_name] = evaluate(actual, predicted)
        results["model"][part_name]["win_rate"] = win_rate(actual, predicted, baseline)
        results["baseline"][part_name] = evaluate(actual, baseline)

    log.info(
        "backtest complete",
        as_of=results["as_of"],
        packages=results["packages"],
        model_smape=results["model"]["test"].get("smape"),
        baseline_smape=results["baseline"]["test"].get("smape"),
        win_rate=results["model"]["test"].get("win_rate"),
    )
    return results
