"""The measures the two models are held to.

sMAPE is KPI3 and the concordance index is KPI4, so both are implemented here
rather than taken from a library, and both are tested against figures worked
by hand.
"""

from __future__ import annotations

import numpy as np


def smape(actual: np.ndarray, predicted: np.ndarray) -> float:
    """Symmetric mean absolute percentage error, in per cent.

    A pair that is zero on both sides contributes nothing rather than a
    division by zero, which is the convention a series of a package with no
    downloads needs.
    """

    actual = np.asarray(actual, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    denominator = (np.abs(actual) + np.abs(predicted)) / 2.0
    ratio = np.divide(
        np.abs(actual - predicted),
        denominator,
        out=np.zeros_like(denominator),
        where=denominator > 0,
    )
    return float(100.0 * ratio.mean())


def mae(actual: np.ndarray, predicted: np.ndarray) -> float:
    actual = np.asarray(actual, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    return float(np.abs(actual - predicted).mean())


def concordance_index(event_time: np.ndarray, score: np.ndarray, event: np.ndarray) -> float:
    """Share of comparable pairs the score orders correctly.

    Comparable means the earlier of the two was observed to fail, so a pair
    where the shorter follow-up was censored is skipped. A tie in the score
    counts as half, which is what makes an uninformative model score 0.5.
    """

    event_time = np.asarray(event_time, dtype=float)
    score = np.asarray(score, dtype=float)
    event = np.asarray(event, dtype=bool)

    concordant = 0.0
    comparable = 0.0
    for i in range(len(event_time)):
        if not event[i]:
            continue
        later = event_time > event_time[i]
        if not later.any():
            continue
        comparable += float(later.sum())
        concordant += float((score[later] < score[i]).sum())
        concordant += 0.5 * float((score[later] == score[i]).sum())
    if comparable == 0:
        raise ValueError("no comparable pairs, so no concordance index exists")
    return concordant / comparable


def censoring_survival(event_time: np.ndarray, event: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Kaplan-Meier estimate of the censoring distribution, as a step function.

    The Brier score below weights each observation by the chance of it still
    being under observation when it was, which is what stops censoring from
    flattering a model that only scores the packages it kept.
    """

    time = np.asarray(event_time, dtype=float)
    censored = ~np.asarray(event, dtype=bool)
    order = np.argsort(time, kind="stable")
    time = time[order]
    censored = censored[order]

    distinct = np.unique(time)
    survival = np.ones(len(distinct), dtype=float)
    running = 1.0
    for index, moment in enumerate(distinct):
        at_risk = float((time >= moment).sum())
        lost = float((censored & (time == moment)).sum())
        if at_risk > 0 and lost > 0:
            running *= 1.0 - lost / at_risk
        survival[index] = running
    return distinct, survival


def step_value(times: np.ndarray, values: np.ndarray, at: np.ndarray) -> np.ndarray:
    """The value of a right continuous step function at each point of at."""

    position = np.searchsorted(times, np.asarray(at, dtype=float), side="right") - 1
    position = np.clip(position, 0, len(values) - 1)
    return values[position]


def integrated_brier_score(
    grid: np.ndarray,
    survival: np.ndarray,
    event_time: np.ndarray,
    event: np.ndarray,
) -> float:
    """Graf's integrated Brier score, lower being better.

    survival holds one column per observation and one row per point of grid,
    which is the shape a fitted survival function comes in. An observation
    already censored before a point contributes nothing there, and the rest are
    weighted by the inverse of the censoring survival.
    """

    grid = np.asarray(grid, dtype=float)
    survival = np.asarray(survival, dtype=float)
    time = np.asarray(event_time, dtype=float)
    observed = np.asarray(event, dtype=bool)

    if survival.shape[0] != len(grid):
        raise ValueError("survival needs one row per point of the grid")
    if len(grid) < 2:
        raise ValueError("an integral needs at least two points")

    moments, censor_survival = censoring_survival(time, observed)
    weight_at_failure = step_value(moments, censor_survival, time)
    scores = np.empty(len(grid), dtype=float)

    for index, moment in enumerate(grid):
        probability = survival[index]
        weight_now = max(float(step_value(moments, censor_survival, np.array([moment]))[0]), 1e-12)
        failed = observed & (time <= moment)
        surviving = time > moment

        contribution = np.zeros(len(time), dtype=float)
        contribution[failed] = (probability[failed] ** 2) / np.maximum(
            weight_at_failure[failed], 1e-12
        )
        contribution[surviving] = ((1.0 - probability[surviving]) ** 2) / weight_now
        scores[index] = contribution.mean()

    return float(np.trapezoid(scores, grid) / (grid[-1] - grid[0]))
