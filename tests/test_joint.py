"""Tests for joint segmentation with shared change points."""

import numpy as np
import pytest

import ruptures as rpt
from ruptures import JointDynp, NoJointSegmentation, joint_segmentation
from ruptures.base import BaseCost
from ruptures.detection import JointSegmentation, JointSegmentationResult


def _step(reference, n_samples):
    """A noiseless piecewise-constant signal around ``reference``."""
    seesaw = np.array([0.0, 1.0, -1.0, 2.0, 0.5])
    values = seesaw[np.arange(0, n_samples) % seesaw.size]
    return values + reference


def _two_line_example():
    """甲 changes near 8, 乙 changes near 12; both tolerate a shift at 10."""
    line_a = np.concatenate(
        [
            np.zeros(7),
            np.full(3, 5.0),
            np.full(3, 8.0),
            np.full(7, 12.0),
        ]
    )
    line_b = np.concatenate([np.zeros(12), np.full(8, 6.0)])
    return line_a, line_b


def test_two_line_example_prefers_shared_ten():
    """The shared boundary at 10 beats the misleading overlay boundary at 8."""
    line_a, line_b = _two_line_example()
    algo = JointDynp(
        models=["l2", "l2"],
        min_size=2,
        jump=1,
        line_max_bkps=[3, 2],
        allowed=[
            [3, 7, 10, 13, 14],
            [10, 12, 13, 14],
        ],
    )
    result = algo.fit_predict([line_a, line_b], n_bkps=1)

    assert result.upper_bkps == [10]
    assert result.upper == [10, line_a.size]
    assert result.line_bkps == [[7, 10, 13, line_a.size], [10, 12, line_b.size]]
    assert result.line_extra_bkps == [[7, 13], [12]]
    # The native costs are the ones the individual costs report.
    assert result.line_costs[0] == pytest.approx(0.0)
    assert result.line_costs[1] == pytest.approx(0.0)
    assert result.total_cost == pytest.approx(0.0)

    # The overlay/aggregate choice at 8 cannot force line B, which has no
    # admissible change there, and it does not even win for line A alone.
    with pytest.raises(NoJointSegmentation):
        JointDynp(
            models=["l2", "l2"],
            min_size=2,
            jump=1,
            line_max_bkps=[1, 1],
            allowed=[[8], [10, 12]],
        ).fit_predict([line_a, line_b], n_bkps=1)


def test_result_is_tuple_like_and_has_native_costs():
    line_a, line_b = _two_line_example()
    result = JointDynp(
        models="l2", min_size=2, jump=1, line_max_bkps=[3, 2], allowed=[3, 7, 10, 13]
    ).fit_predict([line_a, line_b], n_bkps=1)

    upper, lines, costs = result
    assert upper == result.upper_bkps
    assert lines == result.line_bkps
    assert costs == result.line_costs
    assert result["upper_bkps"] == result.upper_bkps
    assert isinstance(result, JointSegmentationResult)
    assert isinstance(result.to_dict(), dict)


def test_upper_boundaries_are_present_in_every_line():
    rng = np.random.default_rng(0)
    signals = rng.normal(size=(3, 60))
    for signal in signals:
        signal[20:] += 4
        signal[40:] -= 2
    algo = JointDynp(models="l2", min_size=2, jump=1, line_max_bkps=4).fit(
        list(signals)
    )
    result = algo.predict(n_bkps=2)
    shared = set(result.upper_bkps)
    assert shared.issubset(set(result.line_bkps[0][:-1]))
    assert shared.issubset(set(result.line_bkps[1][:-1]))
    assert shared.issubset(set(result.line_bkps[2][:-1]))
    assert result.upper_bkps


def test_line_specific_boundaries_respect_budget():
    line_a, line_b = _two_line_example()
    result = JointDynp(
        models="l2",
        min_size=2,
        jump=1,
        line_max_bkps=[2, 1],
        allowed=[[3, 7, 10, 13], [10, 12, 13]],
    ).fit_predict([line_a, line_b], n_bkps=1)
    # 甲's total budget is 2: one shared plus one own boundary.
    assert len(result.line_bkps[0]) - 1 == 2
    assert len(result.line_bkps[1]) - 1 == 1


def test_own_budget_mode_counts_only_line_specific_boundaries():
    line_a, line_b = _two_line_example()
    result = JointDynp(
        models="l2",
        min_size=2,
        jump=1,
        line_own_max_bkps=[1, 0],
        allowed=[[3, 7, 10, 13], [10, 12, 13]],
    ).fit_predict([line_a, line_b], n_bkps=1)
    assert len(result.line_extra_bkps[1]) == 0
    assert len(result.line_extra_bkps[0]) <= 1


def test_budget_is_not_reset_between_shared_intervals():
    """A per-interval budget would admit far more own boundaries than allowed."""
    n_samples = 60
    line_a = np.zeros(n_samples)
    line_b = np.zeros(n_samples)
    line_a[[5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55]] = 1
    line_b[[8, 18, 28, 38, 48, 58]] = 1
    common = dict(
        models="l2",
        min_size=2,
        jump=1,
        allowed=[range(1, n_samples), range(1, n_samples)],
    )
    tight = JointDynp(line_max_bkps=[4, 10], **common).fit_predict(
        [line_a, line_b], n_bkps=2
    )
    assert len(tight.line_bkps[0]) - 1 == 4

    # If the budget were reset per shared interval, line A, with three
    # intervals, could use up to three budgets.
    roomy = JointDynp(line_max_bkps=[7, 10], **common).fit_predict(
        [line_a, line_b], n_bkps=2
    )
    assert len(roomy.line_bkps[0]) - 1 == 7
    assert roomy.total_cost <= tight.total_cost


def test_min_size_changes_which_shared_boundary_is_feasible():
    """The short minimum admits 10; the long one forces a later shared point
    and needs extra local boundaries to meet the minimum segment length."""
    line_a = np.concatenate([np.zeros(6), np.full(6, 5.0), np.full(18, 9.0)])
    line_b = np.concatenate([np.zeros(13), np.full(17, 6.0)])
    common = dict(
        models="l2",
        jump=1,
        line_max_bkps=[3, 3],
        allowed=[
            [6, 10, 12, 14],
            [10, 13, 14],
        ],
    )
    relaxed = JointDynp(min_size=3, **common).fit_predict([line_a, line_b], n_bkps=1)
    strict = JointDynp(min_size=6, **common).fit_predict([line_a, line_b], n_bkps=1)
    assert relaxed.upper_bkps == [10]
    assert strict.upper_bkps == [14]
    assert strict.total_cost > relaxed.total_cost
    assert len(strict.line_extra_bkps[0]) >= 1


def test_tie_break_is_lexicographic_on_boundaries():
    """On a constant signal every layout costs zero, so boundaries decide."""
    n_samples = 20
    signal = np.zeros(n_samples)
    result = JointDynp(
        models="l2",
        min_size=2,
        jump=1,
        line_max_bkps=[4, 4],
        allowed=[range(1, n_samples), range(1, n_samples)],
    ).fit_predict([signal, signal], n_bkps=2)
    assert result.total_cost == pytest.approx(0.0)
    assert result.upper_bkps == [2, 4]
    # With zero-cost ties the earliest actual boundaries win.
    assert result.line_bkps[0] == [2, 4, n_samples]
    assert result.line_bkps[1] == [2, 4, n_samples]


def test_tie_break_uses_all_lines_in_order():
    n_samples = 12
    line_a = np.zeros(n_samples)
    line_b = np.arange(n_samples, dtype=float)
    result = JointDynp(
        models=["l2", "l2"],
        min_size=1,
        jump=1,
        line_max_bkps=[1, 2],
        allowed=[range(1, n_samples), range(1, n_samples)],
    ).fit_predict([line_a, line_b], n_bkps=1)
    # Line A is flat, so the shared boundary is chosen by the earliest
    # feasible position; line B may add a second boundary later.
    assert result.line_bkps[0][0] == result.upper_bkps[0]


def test_candidates_exposes_alternative_shared_boundaries():
    line_a, line_b = _two_line_example()
    algo = JointDynp(
        models="l2",
        min_size=2,
        jump=1,
        line_max_bkps=[4, 4],
        allowed=[
            [3, 7, 10, 13, 14],
            [3, 10, 12, 13, 14],
        ],
    ).fit([line_a, line_b])
    solutions = algo.candidates(n_bkps=1)
    assert solutions
    costs = [solution.total_cost for solution in solutions]
    assert costs == sorted(costs)
    for solution in solutions:
        assert solution.upper_bkps[0] in set(solution.line_bkps[0])
        assert solution.upper_bkps[0] in set(solution.line_bkps[1])


def test_conflicts_name_actual_requirements():
    line_a, line_b = _two_line_example()
    algo = JointDynp(
        models="l2",
        min_size=2,
        jump=1,
        line_max_bkps=[0, 5],
        allowed=[[10], [10]],
    )
    algo.fit([line_a, line_b])
    conflicts = algo.explain_infeasibility(n_bkps=1)
    assert conflicts
    kinds = {conflict["type"] for conflict in conflicts}
    assert "line_budget_below_shared_count" in kinds
    with pytest.raises(NoJointSegmentation) as error:
        algo.predict(n_bkps=1)
    assert error.value.conflicts


def test_shared_candidate_shortfall_is_reported():
    line_a, line_b = _two_line_example()
    algo = JointDynp(
        models="l2",
        min_size=2,
        jump=1,
        line_max_bkps=[3, 3],
        allowed=[[7], [12]],
    ).fit([line_a, line_b])
    conflicts = algo.explain_infeasibility(n_bkps=1)
    kinds = {conflict["type"] for conflict in conflicts}
    assert (
        "shared_positions_shortfall" in kinds or "empty_shared_candidate_set" in kinds
    )


def test_upper_count_is_exact_by_default_and_maximum_on_request():
    rng = np.random.default_rng(1)
    signal = rng.normal(size=50)
    algo = JointDynp(
        models="l2", min_size=3, jump=1, line_max_bkps=5, allowed=range(1, 50)
    ).fit([signal])
    exact = algo.predict(n_bkps=2)
    assert exact.upper_n_bkps == 2
    bounded = algo.predict(max_n_bkps=2)
    assert bounded.upper_n_bkps <= 2
    relaxed = algo.predict(n_bkps=2, exact=False)
    assert relaxed.upper_n_bkps <= 2


def test_unknown_model_and_bad_shapes_raise_clearly():
    line_a, line_b = _two_line_example()
    with pytest.raises(ValueError):
        JointDynp(models="not-a-model").fit([line_a, line_b])
    with pytest.raises(Exception):
        JointDynp(models="l2").fit([line_a, np.zeros(5)])
    with pytest.raises(ValueError):
        JointDynp(models="l2", n_bkps=1, max_n_bkps=2).fit([line_a, line_b])


def test_custom_cost_objects_are_not_shared_between_lines():
    line_a, line_b = _two_line_example()

    class CountingCost(BaseCost):
        model = "counting"

        def __init__(self):
            self.signal = None
            self.min_size = 1

        def fit(self, signal):
            self.signal = np.asarray(signal).reshape(-1, 1)
            return self

        def error(self, start, end):
            return float(np.var(self.signal[start:end]))

    cost = CountingCost()
    algo = JointDynp(
        custom_costs=[cost, cost],
        min_size=1,
        jump=1,
        line_max_bkps=[2, 2],
        allowed=[range(1, 20), range(1, 20)],
    )
    algo.fit([line_a, line_b])
    # The caller's cost object keeps the line it was fitted with last only
    # through our copies; the estimator's own objects are distinct.
    assert algo.costs[0] is not algo.costs[1]
    assert algo.costs[0] is not cost
    assert algo.costs[1] is not cost

    class Cost1D(BaseCost):
        model = "cost1d"

        def __init__(self):
            self.signal = None
            self.min_size = 1

        def fit(self, signal):
            array = np.asarray(signal)
            self.signal = array.reshape(-1, 1) if array.ndim == 1 else array
            return self

        def error(self, start, end):
            return float(np.var(self.signal[start:end]))

    single = Cost1D()
    result = JointDynp(
        custom_costs=single, min_size=1, jump=1, line_max_bkps=[2], allowed=range(1, 20)
    ).fit_predict([line_a], n_bkps=1)
    assert result.upper_n_bkps == 1


def test_functional_entry_point_and_alias():
    line_a, line_b = _two_line_example()
    result = joint_segmentation(
        [line_a, line_b],
        n_bkps=1,
        models=["l2", "l2"],
        min_size=2,
        jump=1,
        line_max_bkps=[3, 2],
        allowed=[[3, 7, 10, 13], [10, 12, 13]],
    )
    assert result.upper_bkps == [10]
    assert isinstance(result, JointSegmentationResult)
    assert JointSegmentation is JointDynp
    assert hasattr(rpt, "JointDynp")


def test_result_cost_is_sum_of_native_segment_costs():
    line_a, line_b = _two_line_example()
    algo = JointDynp(
        models="l2", min_size=2, jump=1, line_max_bkps=[3, 2], allowed=[3, 7, 10, 13]
    )
    result = algo.fit_predict([line_a, line_b], n_bkps=1)
    for line, boundaries in enumerate(result.line_bkps):
        costs = [
            algo.costs[line].error(start, end)
            for start, end in zip([0, *boundaries[:-1]], boundaries)
        ]
        assert result.line_costs[line] == pytest.approx(sum(costs))
    assert result.total_cost == pytest.approx(sum(result.line_costs))


def test_mixed_models_and_min_sizes():
    n_samples = 40
    rng = np.random.default_rng(2)
    line_a = np.concatenate([rng.normal(0, 1, 20), rng.normal(5, 1, 20)])
    line_b = np.cumsum(rng.normal(size=n_samples))
    result = JointDynp(
        models=["l2", "l2"],
        min_size=[4, 6],
        jump=1,
        line_max_bkps=[3, 3],
        allowed=[range(1, n_samples), range(1, n_samples)],
    ).fit_predict([line_a, line_b], n_bkps=1)
    assert all(
        end - start >= minimum
        for minimum, boundaries in zip([4, 6], result.line_bkps)
        for start, end in zip([0, *boundaries[:-1]], boundaries)
    )


def test_fit_predict_with_separate_positional_signals():
    line_a, line_b = _two_line_example()
    algo = JointDynp(
        models="l2", min_size=2, jump=1, line_max_bkps=[3, 2], allowed=[3, 7, 10, 13]
    )
    result = algo.fit_predict(line_a, line_b, n_bkps=1)
    assert result.upper_bkps == [10]
