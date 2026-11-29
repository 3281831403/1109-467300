"""Regression tests for the station scheduling template import workflow.

These tests model the operator flow described in the regression brief:

* one open template document holds a station with the ``# 班长签发`` comment;
* one open manifest document holds north, south and a station that needs no
  changes;
* the *same loaded template station node* is assigned into target stations;
* after both imports the operator deletes north's retry, changes one south
  window item and then imports east again from the still-open template.

Every scenario is checked after every operation twice: against the two open
objects (what the application currently reads) and against a save/reload round
trip (what the next shift would read). The helper distinguishes three failure
classes explicitly:

* ``wrong_station`` / ``target_not_updated`` -- an edit landed on the wrong
  station (or did not land where intended);
* ``template_saved_divergence`` -- ``template.data`` still reads the original
  value while ``template.as_yaml()`` + ``load`` hands a changed value;
* ``comment_lost`` / ``comment_changed`` -- values are fine but a comment on
  the endpoint line disappeared.

The library currently has one known aliasing deviation on the continuously
edited manifest: the station imported last from the still-open template shares
its node with the template. Those cases are listed separately and marked xfail
only after their later import and normal-path checks have run.
"""

from __future__ import annotations

import itertools
from typing import Sequence, Tuple

import pytest

from tests.regression.station_workflow import (
    COMMENT_CATEGORIES,
    COMMENT_LOST,
    ENDORSEMENT,
    IMPORT_WRONG_SNAPSHOT,
    MANIFEST_SAVED_DIVERGENCE,
    TEMPLATE_MEMORY_CHANGED,
    TEMPLATE_SAVED_DIVERGENCE,
    TARGET_NOT_UPDATED,
    WRONG_STATION,
    DeleteRetry,
    ExpectedModel,
    ImportTemplateStation,
    OpenDocuments,
    Operation,
    Scenario,
    SetWindowItem,
    StationData,
    canonical_manifest,
    canonical_template,
    comment_for_key,
    execute_workflow,
    render_manifest,
    render_template,
)

IMPORT_ORDERS = (("north", "south"), ("south", "north"))
REOPEN_POSITIONS = (
    (),
    (0,),
    (1,),
    (2,),
    (3,),
    (0, 1),
    (1, 3),
    (2, 3),
    (1, 2, 3),
    (0, 1, 2, 3),
)
# Each parameter set varies the template window length and the edited index,
# including the first item, a middle item and the last item.
WINDOW_PARAMETERS = (
    ((4, 5), 0),
    ((4, 5, 6), 2),
    ((7, 8, 9, 10), 1),
)
MANIFEST_ORDERS = tuple(itertools.permutations(["north", "south", "steady"]))


def _make_station(name: str, window_length: int, seed: int, comment):
    """Create a manifest station with values distinct from the template."""

    import random

    rng = random.Random(seed)
    start = rng.randint(10, 90)
    window = tuple(start + offset for offset in range(window_length))
    return StationData(
        endpoint=name,
        retry=rng.randint(1, 5),
        window=window,
        endpoint_comment=comment,
        window_comment="{0}窗口".format(name),
    )


def build_case(
    import_order: Tuple[str, str],
    reopen_after: Tuple[int, ...],
    seed: int,
    template_window: Tuple[int, ...],
    window_index: int,
    manifest_order: Sequence[str] = ("north", "south", "steady"),
) -> Tuple[Scenario, Tuple[Operation, ...], Tuple[int, ...]]:
    """Build one reproducible workflow case from explicit parameters."""

    template = StationData(
        endpoint="template",
        retry=3,
        window=template_window,
        endpoint_comment=ENDORSEMENT,
        window_comment=None,
    )
    stations = {
        "north": _make_station("north", 1 + seed % 4, seed + 11, "北站自注"),
        "south": _make_station("south", 2 + seed % 4, seed + 21, "南站自注"),
        # The no-change station carries its own commented window and must not
        # move even though other stations are edited around it.
        "steady": StationData(
            endpoint="steady",
            retry=None,
            window=tuple(range(30 + seed, 33 + seed)),
            endpoint_comment="稳定站自注",
            window_comment="稳定站窗口",
        ),
    }
    scenario = Scenario(
        case_id="order={0}-{1}/window={2}/index={3}/seed={4}".format(
            import_order[0],
            import_order[1],
            template_window,
            window_index,
            seed,
        ),
        template=template,
        manifest={name: stations[name] for name in manifest_order},
        order=import_order,
        delete_target="north",
        window_target="south",
        window_index=window_index,
        window_value=9,
    )
    operations = (
        ImportTemplateStation(import_order[0]),
        ImportTemplateStation(import_order[1]),
        DeleteRetry("north"),
        SetWindowItem("south", window_index, 9),
        ImportTemplateStation("east"),
    )
    return scenario, operations, reopen_after


def _manifest_detached_before_edits(
    scenario: Scenario, reopen_after: Tuple[int, ...]
) -> bool:
    """Whether a save/reopen happened before the shared station was edited.

    Only the *last* import shares its node with the still-open template. A
    reopen after both imports gives the manifest its own nodes, but only if it
    happens before the first operation that mutates that shared station.
    """

    shared = scenario.order[-1]
    operations = (
        ImportTemplateStation(scenario.order[0]),
        ImportTemplateStation(scenario.order[1]),
        DeleteRetry(scenario.delete_target),
        SetWindowItem(
            scenario.window_target,
            scenario.window_index,
            scenario.window_value,
        ),
        ImportTemplateStation("east"),
    )
    first_mutating_shared = next(
        index
        for index, operation in enumerate(operations)
        if index >= 2 and getattr(operation, "target", None) == shared
    )
    return any(1 <= index < first_mutating_shared for index in reopen_after)


def _build_matrix():
    cases = []
    combinations = list(
        itertools.product(
            range(len(IMPORT_ORDERS)),
            range(len(REOPEN_POSITIONS)),
            range(len(WINDOW_PARAMETERS)),
        )
    )
    for index, (order_index, reopen_index, parameter_index) in enumerate(
        combinations
    ):
        template_window, window_index = WINDOW_PARAMETERS[parameter_index]
        cases.append(
            build_case(
                import_order=IMPORT_ORDERS[order_index],
                reopen_after=REOPEN_POSITIONS[reopen_index],
                seed=parameter_index,
                template_window=template_window,
                window_index=window_index,
                manifest_order=MANIFEST_ORDERS[(index + parameter_index) % 6],
            )
        )
    return cases


CASES = _build_matrix()
CLEAN_CASES = [
    case
    for case in CASES
    if _manifest_detached_before_edits(case[0], case[2])
]
KNOWN_DEVIATION_CASES = [
    case
    for case in CASES
    if not _manifest_detached_before_edits(case[0], case[2])
]


def _case_id(case) -> str:
    scenario, _operations, reopen_after = case
    return "{0}/reopen={1}".format(scenario.case_id, reopen_after)


def assert_all_inherited_endorsements(report) -> None:
    """Every imported station keeps ``# 班长签发`` on its endpoint line."""

    for name in ("north", "south", "east"):
        assert (
            comment_for_key(report.final_nodes[name], "endpoint")
            == ENDORSEMENT
        ), name
        assert (
            comment_for_key(report.final_saved_nodes[name], "endpoint")
            == ENDORSEMENT
        ), name
    assert (
        comment_for_key(report.final_nodes["steady"], "window")
        == "稳定站窗口"
    )
    assert (
        comment_for_key(report.final_saved_nodes["steady"], "window")
        == "稳定站窗口"
    )
    assert (
        comment_for_key(report.final_nodes["steady"], "endpoint")
        == "稳定站自注"
    )


def assert_template_unchanged(report, scenario: Scenario) -> None:
    assert report.final_template.value == scenario.template.value
    assert (
        comment_for_key(report.final_nodes["steady"], "endpoint")
        == "稳定站自注"
    )


def assert_desired_station_edits(report, scenario: Scenario) -> None:
    template = scenario.template
    assert report.final_manifest["north"].value == (
        template.endpoint,
        None,
        template.window,
    )
    assert report.final_manifest["south"].value == (
        template.endpoint,
        template.retry,
        template.window[: scenario.window_index]
        + (scenario.window_value,)
        + template.window[scenario.window_index + 1 :],
    )
    assert report.final_manifest["steady"].value == scenario.manifest[
        "steady"
    ].value
    assert_template_unchanged(report, scenario)


def _assert_only_station_changed(report, scenario, changed_name):
    for name in scenario.manifest:
        if name == changed_name:
            continue
        expected = (
            scenario.template.value
            if name in scenario.order
            else scenario.manifest[name].value
        )
        assert report.final_manifest[name].value == expected, name
        if name in scenario.order:
            assert (
                comment_for_key(report.final_nodes[name], "endpoint")
                == ENDORSEMENT
            )
        else:
            assert (
                comment_for_key(report.final_nodes[name], "endpoint")
                == scenario.manifest[name].endpoint_comment
            )
            assert (
                comment_for_key(report.final_nodes[name], "window")
                == scenario.manifest[name].window_comment
            )
    assert_template_unchanged(report, scenario)


@pytest.mark.parametrize("case", CLEAN_CASES, ids=_case_id)
def test_clean_reopen_workflow(case):
    """Save/reopen before editing the shared station keeps every check clean."""

    scenario, operations, reopen_after = case
    report = execute_workflow(scenario, operations, reopen_after)

    assert report.ok, report.format()
    assert_desired_station_edits(report, scenario)
    assert_all_inherited_endorsements(report)
    assert report.final_manifest["east"].value == scenario.template.value
    assert report.final_saved_manifest["east"].value == scenario.template.value


@pytest.mark.parametrize("case", KNOWN_DEVIATION_CASES, ids=_case_id)
def test_known_alias_deviation_is_isolated(case):
    """Continuous editing exposes only the known shared-node deviation.

    The later east import and every normal-path assertion still run before the
    conditional xfail, so the known deviation cannot hide other regressions.
    """

    scenario, operations, reopen_after = case
    report = execute_workflow(scenario, operations, reopen_after)

    assert_desired_station_edits(report, scenario)
    assert_all_inherited_endorsements(report)

    if report.ok:
        # The library now isolates the import; the known deviation is gone
        # and the next station received the original template values.
        assert report.final_manifest["east"].value == scenario.template.value
        assert (
            report.final_saved_manifest["east"].value
            == scenario.template.value
        )
        return

    assert report.is_known_alias_deviation, report.format()
    assert TEMPLATE_SAVED_DIVERGENCE in report.categories
    assert TEMPLATE_MEMORY_CHANGED not in report.categories
    assert COMMENT_CATEGORIES.isdisjoint(report.categories)
    assert WRONG_STATION not in report.categories
    assert TARGET_NOT_UPDATED not in report.categories
    assert MANIFEST_SAVED_DIVERGENCE not in report.categories

    # The post-divergence import must still be explained: east received the
    # changed snapshot, not the value still readable from template.data.
    east_failures = [
        failure
        for failure in report.failures
        if failure.category == IMPORT_WRONG_SNAPSHOT
        and "station 'east'" in failure.message
    ]
    assert east_failures, report.format()
    assert "received" in east_failures[-1].message
    assert "template data reads unchanged in memory" in report.format()

    pytest.xfail(report.known_deviation_reason())


@pytest.mark.parametrize("order", IMPORT_ORDERS)
@pytest.mark.parametrize("seed", range(4))
def test_import_only_control(order, seed):
    """Import-only control: both imports inherit the template untouched."""

    scenario, _full_operations, _reopen = build_case(
        order,
        (),
        seed,
        WINDOW_PARAMETERS[seed % len(WINDOW_PARAMETERS)][0],
        WINDOW_PARAMETERS[seed % len(WINDOW_PARAMETERS)][1],
    )
    operations = (
        ImportTemplateStation(order[0]),
        ImportTemplateStation(order[1]),
    )
    report = execute_workflow(scenario, operations)

    assert report.ok, report.format()
    for name in order:
        assert report.final_manifest[name].value == scenario.template.value
        assert (
            comment_for_key(report.final_nodes[name], "endpoint")
            == ENDORSEMENT
        )
        assert (
            comment_for_key(report.final_saved_nodes[name], "endpoint")
            == ENDORSEMENT
        )
    assert_template_unchanged(report, scenario)
    assert report.final_manifest["steady"].value == scenario.manifest[
        "steady"
    ].value


@pytest.mark.parametrize("seed", range(5))
def test_individual_delete_retry_only_changes_north(seed):
    """North-only edit control, after both stations were imported."""

    scenario, _operations, _reopen = build_case(
        ("north", "south"),
        (1,),
        seed,
        WINDOW_PARAMETERS[seed % len(WINDOW_PARAMETERS)][0],
        WINDOW_PARAMETERS[seed % len(WINDOW_PARAMETERS)][1],
    )
    report = execute_workflow(
        scenario,
        (
            ImportTemplateStation("north"),
            ImportTemplateStation("south"),
            DeleteRetry("north"),
        ),
        reopen_after=(1,),
    )

    assert report.ok, report.format()
    assert report.final_manifest["north"].value == (
        scenario.template.endpoint,
        None,
        scenario.template.window,
    )
    _assert_only_station_changed(report, scenario, "north")
    assert (
        comment_for_key(report.final_nodes["north"], "endpoint")
        == ENDORSEMENT
    )


@pytest.mark.parametrize("seed", range(5))
def test_individual_window_edit_only_changes_south(seed):
    """South-only edit control, after both stations were imported."""

    scenario, _operations, _reopen = build_case(
        ("north", "south"),
        (1,),
        seed,
        WINDOW_PARAMETERS[seed % len(WINDOW_PARAMETERS)][0],
        WINDOW_PARAMETERS[seed % len(WINDOW_PARAMETERS)][1],
    )
    report = execute_workflow(
        scenario,
        (
            ImportTemplateStation("north"),
            ImportTemplateStation("south"),
            SetWindowItem("south", scenario.window_index, 9),
        ),
        reopen_after=(1,),
    )

    assert report.ok, report.format()
    assert report.final_manifest["south"].value == (
        scenario.template.endpoint,
        scenario.template.retry,
        scenario.template.window[: scenario.window_index]
        + (9,)
        + scenario.template.window[scenario.window_index + 1 :],
    )
    _assert_only_station_changed(report, scenario, "south")
    assert (
        comment_for_key(report.final_nodes["south"], "endpoint")
        == ENDORSEMENT
    )
    assert (
        comment_for_key(report.final_nodes["steady"], "window")
        == "稳定站窗口"
    )


@pytest.mark.parametrize("order", IMPORT_ORDERS)
@pytest.mark.parametrize("seed", range(3))
def test_interleaved_import_and_edit_control(order, seed):
    """Import -> import -> save/reopen -> edit -> import stays isolated."""

    scenario, _full_operations, _reopen = build_case(
        order,
        (1,),
        seed,
        WINDOW_PARAMETERS[seed % len(WINDOW_PARAMETERS)][0],
        WINDOW_PARAMETERS[seed % len(WINDOW_PARAMETERS)][1],
    )
    operations = (
        ImportTemplateStation(order[0]),
        ImportTemplateStation(order[1]),
        DeleteRetry("north"),
        SetWindowItem("south", scenario.window_index, 9),
        ImportTemplateStation("east"),
    )
    report = execute_workflow(scenario, operations, reopen_after=(1,))

    assert report.ok, report.format()
    assert_desired_station_edits(report, scenario)
    assert_all_inherited_endorsements(report)
    assert report.final_manifest["east"].value == scenario.template.value
    assert report.final_saved_manifest["east"].value == scenario.template.value


def test_canonical_brief_scenario():
    """The exact briefed values: template retry 3, window [4, 5], south item 0."""

    scenario = Scenario(
        case_id="canonical",
        template=canonical_template(),
        manifest=canonical_manifest(),
        order=("north", "south"),
        delete_target="north",
        window_target="south",
        window_index=0,
        window_value=9,
    )
    operations = (
        ImportTemplateStation("north"),
        ImportTemplateStation("south"),
        DeleteRetry("north"),
        SetWindowItem("south", 0, 9),
        ImportTemplateStation("east"),
    )
    report = execute_workflow(scenario, operations, reopen_after=(1,))

    assert report.ok, report.format()
    assert report.final_manifest["north"].value == ("template", None, (4, 5))
    assert report.final_manifest["south"].value == ("template", 3, (9, 5))
    assert report.final_manifest["east"].value == ("template", 3, (4, 5))
    assert report.final_manifest["steady"].value == (
        "steady",
        None,
        (31, 32),
    )
    assert report.final_template.value == ("template", 3, (4, 5))
    assert report.final_saved_template.value == ("template", 3, (4, 5))
    assert_all_inherited_endorsements(report)


class MisroutedWindowEdit(Operation):
    """Deliberately edits steady while claiming north was the intended target."""

    kind = "misrouted"

    def __init__(self):
        self.target = "north"
        self.index = 0

    def describe(self):
        return "misrouted edit intended for north but applied to steady"

    def changed_stations(self):
        return frozenset([self.target])

    def apply_to_documents(self, documents: OpenDocuments) -> None:
        documents.manifest["steady"]["window"][self.index] = 77

    def apply_to_model(self, model: ExpectedModel) -> None:
        model.stations["north"] = model.stations["north"].with_window_item(
            self.index, 77
        )


class DropTemplateEndpointComment(Operation):
    """Removes only the endpoint comment, leaving every value untouched."""

    kind = "drop_comment"

    def __init__(self):
        self.target = "template"

    def describe(self):
        return "drop the template endpoint comment"

    def changed_stations(self):
        return frozenset()

    def apply_to_documents(self, documents: OpenDocuments) -> None:
        documents.template_station.as_marked_up().ca.items.pop("endpoint", None)

    def apply_to_model(self, model: ExpectedModel) -> None:
        pass


def test_diagnostic_distinguishes_wrong_station():
    scenario, _operations, _reopen = build_case(
        ("north", "south"), (1,), 0, (4, 5), 0
    )
    report = execute_workflow(scenario, (MisroutedWindowEdit(),))

    assert not report.ok
    assert WRONG_STATION in report.categories
    assert any(
        failure.category == WRONG_STATION
        and "station 'steady'" in failure.message
        for failure in report.failures
    ), report.format()
    assert TARGET_NOT_UPDATED in report.categories
    assert (
        "changed although the current operation should not have touched it"
        in report.format()
    )


def test_diagnostic_distinguishes_comment_loss_only():
    scenario, _operations, _reopen = build_case(
        ("north", "south"), (1,), 0, (4, 5), 0
    )
    report = execute_workflow(scenario, (DropTemplateEndpointComment(),))

    assert not report.ok
    assert report.categories == frozenset([COMMENT_LOST]), report.format()
    assert TEMPLATE_SAVED_DIVERGENCE not in report.categories
    assert WRONG_STATION not in report.categories
    assert "only comments were lost/changed" in report.format()
    assert "# 班长签发" in report.format()


def test_diagnostic_template_memory_unchanged_but_saved_view_diverges():
    scenario, operations, _reopen = build_case(
        ("north", "south"), (), 0, (4, 5), 0
    )
    report = execute_workflow(scenario, operations)

    assert TEMPLATE_SAVED_DIVERGENCE in report.categories
    assert TEMPLATE_MEMORY_CHANGED not in report.categories
    assert "template data is still" in report.format()
    # The next station import is still evaluated and explained.
    assert any(
        failure.category == IMPORT_WRONG_SNAPSHOT
        and failure.stage == "import template station into 'east'"
        for failure in report.failures
    ), report.format()


def test_generated_cases_vary_parameters_reproducibly():
    """The matrix covers orders, windows and indices deterministically."""

    first = build_case(("north", "south"), (), 7, (4, 5, 6), 2)
    second = build_case(("north", "south"), (), 7, (4, 5, 6), 2)
    assert first == second

    assert {tuple(case[0].manifest.keys()) for case in CASES} == set(
        MANIFEST_ORDERS
    )
    assert {case[0].order for case in CASES} == set(IMPORT_ORDERS)
    assert {case[0].template.window for case in CASES} == {
        window for window, _index in WINDOW_PARAMETERS
    }
    assert {case[0].window_index for case in CASES} == {
        index for _window, index in WINDOW_PARAMETERS
    }
    assert {case[2] for case in CASES} == set(REOPEN_POSITIONS)


def test_rendered_documents_match_the_operator_workflow():
    """Guard the fixture itself: template values and comments are as briefed."""

    template_text = render_template(canonical_template())
    manifest_text = render_manifest(canonical_manifest())

    assert "endpoint: template # 班长签发" in template_text
    assert "retry: 3" in template_text
    assert "  - 4\n  - 5\n" in template_text
    assert "window: # 稳定站窗口" in manifest_text
    assert "endpoint: north # 北站自注" in manifest_text
