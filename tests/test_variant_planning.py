from __future__ import annotations

import pytest

from pipefunc import (
    VariantPipeline,
    VariantPlanResult,
    pipefunc,
    plan_variants,
)


def _station_pipeline() -> VariantPipeline:
    """A station calibration pipeline with cleaning, calibration, and QC groups."""

    @pipefunc(output_name="normalized", variant={"cleaning": "standard"})
    def clean_standard(counts, offset=0.0):
        # `normalized` is produced by cleaning; `offset` is a function default.
        return counts - offset

    @pipefunc(output_name="raw_counts", variant={"cleaning": "legacy"})
    def clean_legacy(counts):
        return counts

    @pipefunc(output_name="calibrated", variant={"calibration": "alpha"})
    def calibrate_alpha(normalized, gain=1.0):
        return normalized * gain

    @pipefunc(output_name="calibrated", variant={"calibration": "beta"})
    def calibrate_beta(raw_counts, gain=1.0):
        return raw_counts * gain

    @pipefunc(output_name="calibrated", variant={"calibration": "gamma"})
    def calibrate_gamma(station_flags, gain=1.0):
        return station_flags * gain

    @pipefunc(output_name=("corrected", "flags"), variant={"qc": "strict"})
    def qc_strict(calibrated, flag_multiplier=2):
        return calibrated > flag_multiplier, calibrated < flag_multiplier

    @pipefunc(output_name=("corrected", "flags"), variant={"qc": "loose"})
    def qc_loose(calibrated, flag_multiplier=5):
        return calibrated > flag_multiplier, calibrated < flag_multiplier

    @pipefunc(output_name=("corrected", "flags"), variant={"qc": "table"})
    def qc_table(calibration_table, normalized, flag_multiplier=2):
        # `calibration_table` is an uploaded input, but publishing flags requires
        # the real `normalized` output for provenance. An uploaded `normalized`
        # column must not stand in for a cleaning variant that did not produce it.
        return calibration_table > flag_multiplier, normalized < flag_multiplier

    return VariantPipeline(
        [
            clean_standard,
            clean_legacy,
            calibrate_alpha,
            calibrate_beta,
            calibrate_gamma,
            qc_strict,
            qc_loose,
            qc_table,
        ],
        default_variant={"cleaning": "standard", "calibration": "alpha", "qc": "strict"},
    )


def test_plan_locked_legacy_offers_two_output_sources() -> None:
    pipeline = _station_pipeline()
    result = pipeline.plan(
        ["corrected", "flags"],
        available_inputs={"counts", "calibration_table"},
        locked={"cleaning": "legacy"},
    )

    assert isinstance(result, VariantPlanResult)
    assert result.feasible
    assert result.locked == {"cleaning": "legacy"}

    routes = {tuple(sorted(plan.selection.items())): plan for plan in result.plans}
    assert set(routes) == {
        tuple(sorted({"cleaning": "legacy", "calibration": "beta", "qc": "loose"}.items())),
        tuple(sorted({"cleaning": "legacy", "calibration": "beta", "qc": "strict"}.items())),
    }
    # legacy -> raw_counts -> beta calibration is the only calibration route
    # that can feed either QC variant; both strict and loose QC are publishable.
    loose = routes[
        tuple(sorted({"cleaning": "legacy", "calibration": "beta", "qc": "loose"}.items()))
    ]
    assert loose.uploaded_columns == ("counts",)
    assert loose.missing == ()
    assert all(read.source != "uploaded" or read.column == "counts" for read in loose.reads)
    assert set(loose.default_parameters) == {"gain", "flag_multiplier"}

    # QC's calibration_table variant reads the uploaded table, but publishing
    # flags also requires the real normalized output. Locked legacy cleaning
    # cannot produce it, so this route is structurally resolvable but infeasible.
    table = next(
        plan
        for plan in result.candidates
        if plan.selection == {"cleaning": "legacy", "calibration": "gamma", "qc": "table"}
    )
    assert table.uploaded_columns == ("calibration_table",)
    assert table.missing == ("normalized",)
    assert not table.feasible
    assert "calibrate_gamma" not in table.functions
    assert "clean_legacy" not in table.functions
    assert all(read.source != "uploaded" for read in table.reads if read.parameter == "normalized")


def test_plan_does_not_accept_uploaded_normalized_as_legacy_output() -> None:
    pipeline = _station_pipeline()
    result = pipeline.plan(
        ["corrected", "flags"],
        available_inputs={"counts", "normalized", "calibration_table"},
        locked={"cleaning": "legacy"},
    )
    alpha = next(
        plan
        for plan in result.candidates
        if plan.selection == {"cleaning": "legacy", "calibration": "alpha", "qc": "strict"}
    )
    assert not alpha.feasible
    assert alpha.missing == ("normalized",)
    normalized_reads = [read for read in alpha.reads if read.parameter == "normalized"]
    assert normalized_reads
    assert all(read.source == "missing" for read in normalized_reads)
    assert "normalized" not in alpha.uploaded_columns


def test_plan_prefers_defaults_then_configuration_order() -> None:
    pipeline = _station_pipeline()
    result = pipeline.plan(
        ["corrected", "flags"],
        available_inputs={"counts"},
        locked={"cleaning": "legacy"},
    )
    # No default selection remains feasible under legacy cleaning; ordering
    # keeps the most default groups first, then configuration order.
    orders = [plan.selection for plan in result.candidates]
    assert orders[0]["cleaning"] == "legacy"
    assert orders[0]["calibration"] == "alpha"
    # Within the same default-match count, beta precedes gamma.
    calibration_orders = {
        tuple(plan["calibration"] for plan in orders if plan["qc"] == qc)
        for qc in ("strict", "loose", "table")
    }
    assert all(order.index("beta") < order.index("gamma") for order in calibration_orders)


def test_plan_reports_minimal_unlock_groups_and_missing_columns() -> None:
    pipeline = _station_pipeline()
    result = pipeline.plan(
        ["corrected", "flags"],
        available_inputs={"counts"},
        locked={"cleaning": "legacy", "calibration": "gamma", "qc": "loose"},
    )
    assert not result.feasible
    assert result.unlock_suggestions
    first = result.unlock_suggestions[0]
    # Unlocking calibration is enough (legacy still cannot feed gamma, but
    # switching to beta unlocks the loose QC route).
    assert first.unlock == ("calibration",)
    assert first.feasible
    route = first.plans[0]
    assert route.missing == ()
    assert route.uploaded_columns == ("counts",)

    # Every suggestion lists the preferred routes and their missing columns.
    assert all(suggestion.missing_columns_by_route for suggestion in result.unlock_suggestions)


def test_plan_side_branch_missing_column_is_ignored() -> None:
    @pipefunc(output_name="a", variant={"g": "one"})
    def a_one(x):
        return x

    @pipefunc(output_name="a", variant={"g": "two"})
    def a_two(x, y):
        return x + y

    @pipefunc(output_name="publish")
    def publish(a):
        return a

    @pipefunc(output_name="side")
    def side(other):
        return other

    pipeline = VariantPipeline([a_one, a_two, publish, side], default_variant={"g": "one"})
    result = pipeline.plan(["publish"], available_inputs={"x"}, locked={"g": "one"})
    assert result.feasible
    assert result.plans[0].missing == ()


def test_plan_bound_inputs_and_defaults() -> None:
    @pipefunc(output_name="a", variant={"g": "one"})
    def a_one(x, gain=2):
        return x * gain

    @pipefunc(output_name="publish")
    def publish(a):
        return a

    a1 = a_one.copy(bound={"x": 10})
    pipeline = VariantPipeline([a1, publish], default_variant={"g": "one"})
    result = pipeline.plan(["publish"], available_inputs=set())
    assert result.feasible
    plan = result.plans[0]
    assert plan.selection == {"g": "one"}
    assert plan.bound_parameters == ("x",)
    assert plan.default_parameters == ("gain",)


def test_plan_partial_pipeline_and_unresolved_options() -> None:
    pipeline = _station_pipeline()

    with pytest.raises(ValueError, match="outputs"):
        pipeline.plan(None)

    first = pipeline.plan(
        ["corrected", "flags"],
        available_inputs={"counts"},
        locked={"cleaning": "legacy", "calibration": "beta"},
    )
    assert first.feasible
    assert first.plans[0].selection == {"cleaning": "legacy", "calibration": "beta", "qc": "strict"}
    assert first.plans[0].variant == first.plans[0].selection


def test_plan_unknown_locked_group_and_variant_errors() -> None:
    pipeline = _station_pipeline()
    with pytest.raises(ValueError, match="Unknown variant group"):
        pipeline.plan(["corrected"], available_inputs={"counts"}, locked={"nope": "x"})
    with pytest.raises(ValueError, match="Unknown variant"):
        pipeline.plan(["corrected"], available_inputs={"counts"}, locked={"cleaning": "nope"})

    @pipefunc(output_name="a", variant={"g1": "shared"})
    def a_shared(x):
        return x

    @pipefunc(output_name="a", variant={"g2": "shared"})
    def a_shared_other(x):
        return x

    ambiguous = VariantPipeline([a_shared, a_shared_other])
    with pytest.raises(ValueError, match="Ambiguous variant"):
        ambiguous.plan(["a"], available_inputs={"x"}, locked="shared")


def test_module_level_plan_variants_matches_method() -> None:
    pipeline = _station_pipeline()
    via_method = pipeline.plan(
        ["corrected", "flags"],
        available_inputs={"counts", "calibration_table"},
        locked={"cleaning": "legacy"},
    )
    via_function = plan_variants(
        pipeline,
        ["corrected", "flags"],
        available_inputs={"counts", "calibration_table"},
        locked={"cleaning": "legacy"},
    )
    assert [plan.selection for plan in via_method.candidates] == [
        plan.selection for plan in via_function.candidates
    ]


def test_plan_reads_expose_actual_columns_and_producers() -> None:
    pipeline = _station_pipeline()
    result = pipeline.plan(
        ["corrected", "flags"],
        available_inputs={"counts"},
        locked={"cleaning": "legacy", "calibration": "beta", "qc": "loose"},
    )
    plan = result.plans[0]
    reads = {(read.function, read.parameter): read for read in plan.reads}
    raw = reads[("clean_legacy", "counts")]
    assert raw.source == "uploaded"
    assert raw.column == "counts"
    calibrated = reads[("calibrate_beta", "raw_counts")]
    assert calibrated.source == "produced"
    assert calibrated.producer == "raw_counts"
    assert calibrated.column == "raw_counts"
    qc = reads[("qc_loose", "calibrated")]
    assert qc.source == "produced"
    assert qc.producer == "calibrated"
    assert qc.column == "calibrated"


def test_plan_only_selected_variant_functions_are_considered() -> None:
    pipeline = _station_pipeline()
    result = pipeline.plan(
        ["corrected"],
        available_inputs={"counts", "calibration_table"},
        locked={"cleaning": "legacy"},
    )
    functions = {plan.functions for plan in result.candidates}
    assert ("qc_strict", "qc_strict_flags") not in functions
    assert all("flags" in output for plan in result.candidates for output in plan.missing_outputs)


def test_plan_result_helpers() -> None:
    pipeline = _station_pipeline()
    result = pipeline.plan(
        ["corrected", "flags"],
        available_inputs={"counts"},
        locked={"cleaning": "legacy", "calibration": "beta"},
    )
    plan = result.plans[0]
    assert plan.is_feasible is plan.feasible is bool(result)
    assert plan.columns == plan.uploaded_columns
    assert plan.required_columns
    assert plan.produced_columns
    assert plan.reads_for("counts")
    assert plan.selection == plan.variant
    assert result.options == result.feasible_plans


def test_plan_does_not_execute_functions() -> None:
    calls: list[str] = []

    @pipefunc(output_name="a", variant={"g": "one"})
    def a_one(x):
        calls.append("a_one")
        return x

    @pipefunc(output_name="publish")
    def publish(a):
        calls.append("publish")
        return a

    pipeline = VariantPipeline([a_one, publish], default_variant={"g": "one"})
    pipeline.plan(["publish"], available_inputs={"x"})
    assert calls == []


def test_plan_single_group_and_multi_group_configuration() -> None:
    @pipefunc(output_name="a", variant="one")
    def a_one(x):
        return x

    @pipefunc(output_name="a", variant="two")
    def a_two(x):
        return x

    pipeline = VariantPipeline([a_one, a_two], default_variant="one")
    result = pipeline.plan(["a"], available_inputs={"x"})
    assert [plan.selection for plan in result.candidates] == [
        {None: "one"},
        {None: "two"},
    ]
    assert result.plans[0].selection == {None: "one"}
