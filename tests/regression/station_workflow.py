"""Reusable scenario harness for the station scheduling import workflow.

The harness intentionally models the *desired* workflow semantics: every
import of the loaded template station produces an independent station value.
It checks both open documents after every operation, both in memory (``data``)
and through a save/load round trip.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import (
    Dict,
    FrozenSet,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from strictyaml import Int, Map, MapPattern
from strictyaml import Optional as OptionalKey
from strictyaml import Seq, Str, load

ENDORSEMENT = "班长签发"
TEMPLATE_ENDPOINT = "template"

STATION_SCHEMA = Map(
    {
        "endpoint": Str(),
        OptionalKey("retry"): Int(),
        "window": Seq(Int()),
    }
)
TEMPLATE_SCHEMA = Map({"station": STATION_SCHEMA})
MANIFEST_SCHEMA = MapPattern(Str(), STATION_SCHEMA)

ABSENT = "<absent>"


@dataclass(frozen=True)
class StationData:
    endpoint: str
    retry: Optional[int]
    window: Tuple[int, ...]
    endpoint_comment: Optional[str] = None
    window_comment: Optional[str] = None

    @property
    def value(self) -> Tuple[str, Optional[int], Tuple[int, ...]]:
        """Station data without presentation metadata such as comments."""

        return (self.endpoint, self.retry, self.window)

    def without_retry(self) -> "StationData":
        return replace(self, retry=None)

    def with_window_item(self, index: int, value: int) -> "StationData":
        window = list(self.window)
        window[index] = value
        return replace(self, window=tuple(window))


def _comment_suffix(comment: Optional[str]) -> str:
    return "" if comment is None else " # {0}".format(comment)


def render_station_body(station: StationData, indent: int = 2) -> str:
    padding = " " * indent
    lines = [
        "{0}endpoint: {1}{2}".format(
            padding, station.endpoint, _comment_suffix(station.endpoint_comment)
        )
    ]
    if station.retry is not None:
        lines.append("{0}retry: {1}".format(padding, station.retry))
    lines.append(
        "{0}window:{1}".format(padding, _comment_suffix(station.window_comment))
    )
    lines.extend("{0}- {1}".format(padding, value) for value in station.window)
    return "\n".join(lines) + "\n"


def render_template(station: StationData) -> str:
    return "station:\n" + render_station_body(station)


def render_manifest(stations: Mapping[str, StationData]) -> str:
    chunks = []
    for name, station in stations.items():
        chunks.append("{0}:\n{1}".format(name, render_station_body(station)))
    return "\n".join(chunks)


def canonical_template() -> StationData:
    return StationData(
        endpoint=TEMPLATE_ENDPOINT,
        retry=3,
        window=(4, 5),
        endpoint_comment=ENDORSEMENT,
        window_comment=None,
    )


def canonical_manifest() -> Dict[str, StationData]:
    return {
        "north": StationData("north", 1, (11, 12), "北站自注", "北站窗口"),
        "south": StationData("south", 2, (21, 22), "南站自注", "南站窗口"),
        "steady": StationData(
            "steady", None, (31, 32), "稳定站自注", "稳定站窗口"
        ),
    }


@dataclass(frozen=True)
class Scenario:
    case_id: str
    template: StationData
    manifest: Mapping[str, StationData]
    order: Tuple[str, str]
    delete_target: str = "north"
    window_target: str = "south"
    window_index: int = 0
    window_value: int = 9


class Operation:
    kind = "operation"

    def describe(self) -> str:
        raise NotImplementedError

    def changed_stations(self) -> FrozenSet[str]:
        raise NotImplementedError

    def apply_to_documents(self, documents: "OpenDocuments") -> None:
        raise NotImplementedError

    def apply_to_model(self, model: "ExpectedModel") -> None:
        raise NotImplementedError


@dataclass(frozen=True)
class ImportTemplateStation(Operation):
    target: str
    kind = "import"

    def describe(self) -> str:
        return "import template station into '{0}'".format(self.target)

    def changed_stations(self) -> FrozenSet[str]:
        return frozenset([self.target])

    def apply_to_documents(self, documents: "OpenDocuments") -> None:
        documents.manifest[self.target] = documents.template_station

    def apply_to_model(self, model: "ExpectedModel") -> None:
        model.stations[self.target] = replace(model.template)


@dataclass(frozen=True)
class DeleteRetry(Operation):
    target: str
    kind = "delete_retry"

    def describe(self) -> str:
        return "delete '{0}.retry'".format(self.target)

    def changed_stations(self) -> FrozenSet[str]:
        return frozenset([self.target])

    def apply_to_documents(self, documents: "OpenDocuments") -> None:
        del documents.manifest[self.target]["retry"]

    def apply_to_model(self, model: "ExpectedModel") -> None:
        model.stations[self.target] = model.stations[self.target].without_retry()


@dataclass(frozen=True)
class SetWindowItem(Operation):
    target: str
    index: int
    value: int
    kind = "set_window"

    def describe(self) -> str:
        return "set '{0}.window[{1}]' to {2}".format(
            self.target, self.index, self.value
        )

    def changed_stations(self) -> FrozenSet[str]:
        return frozenset([self.target])

    def apply_to_documents(self, documents: "OpenDocuments") -> None:
        documents.manifest[self.target]["window"][self.index] = self.value

    def apply_to_model(self, model: "ExpectedModel") -> None:
        model.stations[self.target] = model.stations[
            self.target
        ].with_window_item(self.index, self.value)


class ExpectedModel:
    def __init__(self, template: StationData, manifest: Mapping[str, StationData]):
        self.template = replace(template)
        self.stations = {name: replace(value) for name, value in manifest.items()}

    def snapshot(self) -> Dict[str, StationData]:
        return {name: replace(value) for name, value in self.stations.items()}


@dataclass
class OpenDocuments:
    template: object
    manifest: object
    template_station: object


# Failure categories deliberately distinguish the three symptoms called out in
# the regression brief.
WRONG_STATION = "wrong_station"
TARGET_NOT_UPDATED = "target_not_updated"
IMPORT_WRONG_SNAPSHOT = "import_wrong_snapshot"
TEMPLATE_MEMORY_CHANGED = "template_memory_changed"
TEMPLATE_SAVED_DIVERGENCE = "template_saved_divergence"
MANIFEST_SAVED_DIVERGENCE = "manifest_saved_divergence"
COMMENT_LOST = "comment_lost"
COMMENT_CHANGED = "comment_changed"
OPERATION_EXCEPTION = "operation_exception"
MISSING_STATION = "missing_station"

COMMENT_CATEGORIES = frozenset([COMMENT_LOST, COMMENT_CHANGED])
KNOWN_ALIAS_CATEGORIES = frozenset(
    [TEMPLATE_SAVED_DIVERGENCE, IMPORT_WRONG_SNAPSHOT]
)


@dataclass(frozen=True)
class Failure:
    """One classification of a wrong value or comment at a given stage."""

    category: str
    stage: str
    message: str


class WorkflowReport:
    def __init__(self, scenario: Scenario, operations: Sequence[Operation]):
        self.scenario = scenario
        self.operations = operations
        self.failures: List[Failure] = []
        self.final_template = None
        self.final_manifest = {}
        self.final_nodes = {}
        self.final_saved_template = None
        self.final_saved_manifest = {}
        self.final_saved_nodes = {}

    def add(self, category: str, stage: str, message: str) -> None:
        """Record one failure; callers keep running to explain later imports."""

        self.failures.append(Failure(category, stage, message))

    @property
    def ok(self) -> bool:
        return not self.failures

    @property
    def categories(self) -> FrozenSet[str]:
        return frozenset(failure.category for failure in self.failures)

    @property
    def is_known_alias_deviation(self) -> bool:
        """True only for the known shared-template-node deviation.

        A wrong station, a lost comment, or a target that failed to take its
        own edit must never be folded into this exception.
        """

        return (
            bool(self.failures)
            and TEMPLATE_SAVED_DIVERGENCE in self.categories
            and self.categories.issubset(KNOWN_ALIAS_CATEGORIES)
        )

    def known_deviation_reason(self) -> str:
        return (
            "known deviation: the last target imported from the still-open "
            "template shares its node with the template, so template.data is "
            "unchanged while template.as_yaml() and later imports are corrupted"
            " ({0})".format(", ".join(sorted(self.categories)))
        )

    def format(self) -> str:
        if self.ok:
            return "workflow passed: {0}".format(self.scenario.case_id)

        lines = [
            "workflow regression failed: {0}".format(self.scenario.case_id),
            "import order: {0}".format(" -> ".join(self.scenario.order)),
            "operations: {0}".format(
                "; ".join(operation.describe() for operation in self.operations)
            ),
            "failure categories: {0}".format(", ".join(sorted(self.categories))),
        ]
        if self.categories.issubset(COMMENT_CATEGORIES):
            lines.append(
                "diagnosis: only comments were lost/changed; station values "
                "are otherwise correct"
            )
        if (
            TEMPLATE_SAVED_DIVERGENCE in self.categories
            and TEMPLATE_MEMORY_CHANGED not in self.categories
        ):
            lines.append(
                "diagnosis: template data reads unchanged in memory, but the "
                "saved template would hand different values to the next shift"
            )
        if WRONG_STATION in self.categories:
            lines.append(
                "diagnosis: at least one station changed although the current "
                "operation should not have touched it"
            )
        if TARGET_NOT_UPDATED in self.categories:
            lines.append(
                "diagnosis: the intended station did not receive the current "
                "operation's change"
            )
        if IMPORT_WRONG_SNAPSHOT in self.categories:
            lines.append(
                "diagnosis: a station imported after an earlier operation "
                "received a changed template snapshot"
            )

        grouped = {}
        for failure in self.failures:
            grouped.setdefault(failure.category, []).append(failure)
        for category in sorted(grouped):
            lines.append("[{0}]".format(category))
            for failure in grouped[category]:
                lines.append(
                    "  at {0}: {1}".format(failure.stage, failure.message)
                )
        return "\n".join(lines)


def _read_station(node) -> StationData:
    data = node.data
    retry = data.get("retry") if "retry" in data else None
    return StationData(
        endpoint=str(data["endpoint"]),
        retry=retry,
        window=tuple(int(item) for item in data["window"]),
    )


def _manifest_values(root, names: Iterable[str]):
    actual_names = list(root.data.keys())
    values = {}
    nodes = {}
    missing = []
    for name in names:
        if name in actual_names:
            values[name] = _read_station(root[name])
            nodes[name] = root[name]
        else:
            missing.append(name)
    extra = [name for name in actual_names if name not in set(names)]
    return values, nodes, missing, extra


def _same_value(left: StationData, right: StationData) -> bool:
    return left.value == right.value


def _format_station(value: Optional[StationData]) -> str:
    if value is None:
        return ABSENT
    retry = ABSENT if value.retry is None else value.retry
    return "endpoint={0!r}, retry={1!r}, window={2!r}".format(
        value.endpoint, retry, list(value.window)
    )


def comment_for_key(node, key: str):
    """Return the end-of-line comment text attached to ``key``.

    Returns ``None`` when the key has no comment and ``"<key missing>"`` when
    the key itself is absent. Tests use this to assert the inherited
    ``# 班长签发`` comment independently from station values.
    """

    for line in node.as_yaml().splitlines():
        stripped = line.strip()
        if stripped.startswith(key + ":"):
            if "#" not in stripped:
                return None
            return stripped.split("#", 1)[1].strip()
    return "<key missing>"


def _check_comments(
    report: WorkflowReport,
    stage: str,
    document_label: str,
    expected: Mapping[str, StationData],
    nodes: Mapping[str, object],
    comment_field: str,
) -> None:
    for name in sorted(expected):
        node = nodes.get(name)
        if node is None:
            continue
        expected_comment = getattr(expected[name], comment_field)
        key = "endpoint" if comment_field == "endpoint_comment" else "window"
        actual_comment = comment_for_key(node, key)
        where = "{0} station '{1}' {2}".format(document_label, name, key)
        if expected_comment is None:
            if actual_comment is not None:
                report.add(
                    COMMENT_CHANGED,
                    stage,
                    "{0}: expected no comment but found {1!r}".format(
                        where, actual_comment
                    ),
                )
        elif actual_comment is None:
            report.add(
                COMMENT_LOST,
                stage,
                "{0}: expected '# {1}' but the comment is gone".format(
                    where, expected_comment
                ),
            )
        elif actual_comment != expected_comment:
            report.add(
                COMMENT_CHANGED,
                stage,
                "{0}: expected '# {1}', found {2!r}".format(
                    where, expected_comment, actual_comment
                ),
            )


def _check_manifest_values(
    report: WorkflowReport,
    stage: str,
    label: str,
    expected: Mapping[str, StationData],
    actual: Mapping[str, StationData],
    missing: Sequence[str],
    extra: Sequence[str],
    changed: FrozenSet[str],
    operation: Optional[Operation],
    memory_actual: Optional[Mapping[str, StationData]] = None,
) -> None:
    for name in missing:
        report.add(
            MISSING_STATION,
            stage,
            "{0} station '{1}' disappeared".format(label, name),
        )
    for name in extra:
        report.add(
            WRONG_STATION,
            stage,
            "{0} contains unexpected station '{1}'".format(label, name),
        )

    for name in sorted(expected):
        if name not in actual:
            continue
        if _same_value(actual[name], expected[name]):
            continue

        if label == "manifest saved view" and memory_actual is not None:
            if name in memory_actual and _same_value(
                memory_actual[name], expected[name]
            ):
                report.add(
                    MANIFEST_SAVED_DIVERGENCE,
                    stage,
                    "{0} station '{1}' reads {2} in memory but the reloaded "
                    "manifest hands {3}".format(
                        label,
                        name,
                        _format_station(expected[name]),
                        _format_station(actual[name]),
                    ),
                )
                continue

        if operation is not None and isinstance(operation, ImportTemplateStation):
            if name == operation.target:
                report.add(
                    IMPORT_WRONG_SNAPSHOT,
                    stage,
                    "{0} station '{1}' should have received {2} but received "
                    "{3}".format(
                        label,
                        name,
                        _format_station(expected[name]),
                        _format_station(actual[name]),
                    ),
                )
                continue

        if name not in changed:
            report.add(
                WRONG_STATION,
                stage,
                "{0} station '{1}' should be unchanged at {2} but hands {3}".format(
                    label,
                    name,
                    _format_station(expected[name]),
                    _format_station(actual[name]),
                ),
            )
        else:
            report.add(
                TARGET_NOT_UPDATED,
                stage,
                "{0} station '{1}' should now be {2} but hands {3}".format(
                    label,
                    name,
                    _format_station(expected[name]),
                    _format_station(actual[name]),
                ),
            )


def check_documents(
    report: WorkflowReport,
    documents: OpenDocuments,
    expected_template: StationData,
    expected_manifest: Mapping[str, StationData],
    stage: str,
    changed: FrozenSet[str],
    operation: Optional[Operation] = None,
) -> None:
    names = list(expected_manifest.keys())

    # What the application currently sees from the two open objects.
    template_memory = _read_station(documents.template["station"])
    manifest_memory, manifest_nodes, missing_memory, extra_memory = _manifest_values(
        documents.manifest, names
    )

    # What saving and reopening each open object would hand to the next shift.
    try:
        saved_template_document = load(
            documents.template.as_yaml(), TEMPLATE_SCHEMA
        )
        template_saved = _read_station(saved_template_document["station"])
    except Exception as error:  # pragma: no cover - defensive diagnostics
        report.add(
            OPERATION_EXCEPTION,
            stage,
            "saving and reloading the template failed: {0!r}".format(error),
        )
        template_saved = None

    try:
        saved_manifest_document = load(
            documents.manifest.as_yaml(), MANIFEST_SCHEMA
        )
        (
            manifest_saved,
            manifest_saved_nodes,
            missing_saved,
            extra_saved,
        ) = _manifest_values(saved_manifest_document, names)
    except Exception as error:  # pragma: no cover - defensive diagnostics
        report.add(
            OPERATION_EXCEPTION,
            stage,
            "saving and reloading the manifest failed: {0!r}".format(error),
        )
        manifest_saved = None
        manifest_saved_nodes = {}
        missing_saved = []
        extra_saved = []

    if not _same_value(template_memory, expected_template):
        report.add(
            TEMPLATE_MEMORY_CHANGED,
            stage,
            "template data should be {0} but reads {1}".format(
                _format_station(expected_template),
                _format_station(template_memory),
            ),
        )
    if template_saved is not None and not _same_value(
        template_saved, expected_template
    ):
        if _same_value(template_memory, expected_template):
            detail = (
                "template data is still {0} in memory, but template.as_yaml() "
                "followed by load() hands {1}".format(
                    _format_station(expected_template),
                    _format_station(template_saved),
                )
            )
        else:
            detail = "template saved view should be {0} but hands {1}".format(
                _format_station(expected_template),
                _format_station(template_saved),
            )
        report.add(TEMPLATE_SAVED_DIVERGENCE, stage, detail)

    _check_manifest_values(
        report,
        stage,
        "manifest memory",
        expected_manifest,
        manifest_memory,
        missing_memory,
        extra_memory,
        changed,
        operation,
    )
    if manifest_saved is not None:
        _check_manifest_values(
            report,
            stage,
            "manifest saved view",
            expected_manifest,
            manifest_saved,
            missing_saved,
            extra_saved,
            changed,
            operation,
            memory_actual=manifest_memory,
        )

    _check_comments(
        report,
        stage,
        "template memory",
        {"station": expected_template},
        {"station": documents.template["station"]},
        "endpoint_comment",
    )
    if template_saved is not None:
        _check_comments(
            report,
            stage,
            "template saved view",
            {"station": expected_template},
            {"station": saved_template_document["station"]},
            "endpoint_comment",
        )

    _check_comments(
        report,
        stage,
        "manifest memory",
        expected_manifest,
        manifest_nodes,
        "endpoint_comment",
    )
    _check_comments(
        report,
        stage,
        "manifest memory",
        expected_manifest,
        manifest_nodes,
        "window_comment",
    )
    if manifest_saved is not None:
        _check_comments(
            report,
            stage,
            "manifest saved view",
            expected_manifest,
            manifest_saved_nodes,
            "endpoint_comment",
        )
        _check_comments(
            report,
            stage,
            "manifest saved view",
            expected_manifest,
            manifest_saved_nodes,
            "window_comment",
        )


def execute_workflow(
    scenario: Scenario,
    operations: Sequence[Operation],
    reopen_after: Iterable[int] = (),
) -> WorkflowReport:
    """Run one scenario, checking both documents after every operation.

    ``reopen_after`` contains zero-based operation indexes after which
    the manifest is saved and reopened. The template stays open throughout,
    exactly as in the operator workflow.
    """

    reopen_after = frozenset(reopen_after)
    template_text = render_template(scenario.template)
    manifest_text = render_manifest(scenario.manifest)

    template = load(template_text, TEMPLATE_SCHEMA)
    manifest = load(manifest_text, MANIFEST_SCHEMA)
    documents = OpenDocuments(
        template=template,
        manifest=manifest,
        template_station=template["station"],
    )
    model = ExpectedModel(scenario.template, scenario.manifest)
    report = WorkflowReport(scenario, operations)

    check_documents(
        report,
        documents,
        model.template,
        model.snapshot(),
        stage="initial load",
        changed=frozenset(),
        operation=None,
    )

    for index, operation in enumerate(operations):
        try:
            operation.apply_to_documents(documents)
        except Exception as error:
            report.add(
                OPERATION_EXCEPTION,
                operation.describe(),
                "operation raised {0!r}".format(error),
            )
            break
        operation.apply_to_model(model)

        if index in reopen_after:
            try:
                documents.manifest = load(
                    documents.manifest.as_yaml(), MANIFEST_SCHEMA
                )
            except Exception as error:  # pragma: no cover - defensive
                report.add(
                    OPERATION_EXCEPTION,
                    operation.describe(),
                    "saving and reopening the manifest raised {0!r}".format(error),
                )
                break

        check_documents(
            report,
            documents,
            model.template,
            model.snapshot(),
            stage=operation.describe(),
            changed=operation.changed_stations(),
            operation=operation,
        )

    names = list(model.stations.keys())
    report.final_template = _read_station(documents.template["station"])
    (
        report.final_manifest,
        report.final_nodes,
        _missing,
        _extra,
    ) = _manifest_values(documents.manifest, names)
    try:
        saved_template = load(documents.template.as_yaml(), TEMPLATE_SCHEMA)
        report.final_saved_template = _read_station(saved_template["station"])
        saved_manifest = load(documents.manifest.as_yaml(), MANIFEST_SCHEMA)
        (
            report.final_saved_manifest,
            report.final_saved_nodes,
            _missing,
            _extra,
        ) = _manifest_values(saved_manifest, names)
    except Exception as error:  # pragma: no cover - defensive diagnostics
        report.add(
            OPERATION_EXCEPTION,
            "final save/reload",
            "final save and reload raised {0!r}".format(error),
        )

    return report
