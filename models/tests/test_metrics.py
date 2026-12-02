"""The two KPI measures, against figures worked by hand.

A metric a model is judged by is the last thing that should be taken on trust,
which is why neither of these is imported from a library.
"""

import numpy as np
import pytest

from dephealth_models.metrics import concordance_index, mae, smape


def test_smape_of_a_perfect_forecast_is_zero():
    assert smape(np.array([100.0, 2000.0]), np.array([100.0, 2000.0])) == 0.0


def test_smape_is_worked_by_hand():
    # one pair: |100 - 150| / ((100 + 150) / 2) = 50 / 125 = 0.4
    assert smape(np.array([100.0]), np.array([150.0])) == pytest.approx(40.0)


def test_smape_is_symmetric_in_its_arguments():
    actual, predicted = np.array([10.0, 500.0]), np.array([25.0, 400.0])
    assert smape(actual, predicted) == pytest.approx(smape(predicted, actual))


def test_a_pair_that_is_zero_on_both_sides_contributes_nothing():
    # rather than dividing by zero, which is what a package with no downloads
    # in both windows would otherwise do
    assert smape(np.array([0.0, 100.0]), np.array([0.0, 100.0])) == 0.0


def test_mae_is_the_mean_absolute_difference():
    assert mae(np.array([10.0, 20.0]), np.array([12.0, 26.0])) == pytest.approx(4.0)


def test_concordance_index_orders_two_failures_correctly():
    # the one that failed sooner carries the higher score, so the single
    # comparable pair is concordant
    index = concordance_index(
        event_time=np.array([10.0, 50.0]),
        score=np.array([0.9, 0.1]),
        event=np.array([True, True]),
    )
    assert index == 1.0


def test_concordance_index_of_a_reversed_ranking_is_zero():
    index = concordance_index(
        event_time=np.array([10.0, 50.0]),
        score=np.array([0.1, 0.9]),
        event=np.array([True, True]),
    )
    assert index == 0.0


def test_a_tie_in_the_score_counts_as_half():
    index = concordance_index(
        event_time=np.array([10.0, 50.0]),
        score=np.array([0.5, 0.5]),
        event=np.array([True, True]),
    )
    assert index == 0.5


def test_a_censored_pair_is_not_comparable():
    # the shorter follow up did not fail, so nothing is known about the order
    index = concordance_index(
        event_time=np.array([10.0, 50.0, 60.0]),
        score=np.array([0.2, 0.9, 0.1]),
        event=np.array([False, True, True]),
    )
    # only the pair (50, 60) is comparable, and it is concordant
    assert index == 1.0


def test_no_comparable_pairs_is_refused_rather_than_guessed():
    with pytest.raises(ValueError):
        concordance_index(
            event_time=np.array([10.0, 50.0]),
            score=np.array([0.5, 0.5]),
            event=np.array([False, False]),
        )
