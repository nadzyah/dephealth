"""The two KPI measures, against figures worked by hand.

A metric a model is judged by is the last thing that should be taken on trust,
which is why neither of these is imported from a library.
"""

import numpy as np
import pytest

from dephealth_models import metrics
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


def test_the_censoring_curve_falls_only_where_something_was_censored():
    moments, survival = metrics.censoring_survival(
        np.array([1.0, 2.0, 3.0]), np.array([1, 0, 1])
    )

    # nothing censored at 1, one of the two still at risk censored at 2, and
    # the last one observed rather than censored
    assert list(moments) == [1.0, 2.0, 3.0]
    assert survival == pytest.approx([1.0, 0.5, 0.5])


def test_a_step_function_holds_its_value_until_the_next_point():
    times = np.array([0.0, 5.0, 10.0])
    values = np.array([1.0, 0.8, 0.4])

    read = metrics.step_value(times, values, np.array([-1.0, 0.0, 4.9, 5.0, 99.0]))
    assert list(read) == [1.0, 1.0, 1.0, 0.8, 0.4]


def test_the_brier_score_of_an_indifferent_model_is_a_quarter():
    # no censoring, so every weight is one, and a model that says one half
    # everywhere is wrong by one half everywhere
    grid = np.array([0.0, 1.0])
    survival = np.full((2, 2), 0.5)

    score = metrics.integrated_brier_score(
        grid, survival, np.array([0.5, 2.0]), np.array([1, 1])
    )
    assert score == pytest.approx(0.25)


def test_a_model_that_knows_the_outcome_scores_better_than_one_that_does_not():
    grid = np.array([0.0, 1.0, 2.0])
    event_time = np.array([0.5, 2.5])
    event = np.array([1, 1])

    # the first fails early and the second late, and the curves say so
    knowing = np.array([[1.0, 1.0], [0.0, 1.0], [0.0, 1.0]])
    indifferent = np.full((3, 2), 0.5)

    assert metrics.integrated_brier_score(
        grid, knowing, event_time, event
    ) < metrics.integrated_brier_score(grid, indifferent, event_time, event)


def test_an_integral_needs_more_than_one_point():
    with pytest.raises(ValueError, match="at least two points"):
        metrics.integrated_brier_score(
            np.array([0.0]), np.zeros((1, 1)), np.array([1.0]), np.array([1])
        )
