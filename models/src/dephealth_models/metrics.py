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
