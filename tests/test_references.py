import pytest

from strictyaml import (
    Bool,
    Diagnostic,
    Enum,
    Int,
    Map,
    Optional,
    Reference,
    Seq,
    Str,
    YAMLValidationError,
    load,
    validate_all,
)

from tests.acceptance_fixture import AFTER, BEFORE, schema


def target_schema():
    return Map(
        {
            Optional("warehouse", default="east"): Enum(["east", "west"]),
            "name": Enum(["daily", "raw", "events"]),
            Optional("partitioned", default=True): Bool(),
            Optional("timeout"): Int(),
        }
    )


def source_schema(target="targets", **kwargs):
    return Map(
        {
            "warehouse": Enum(["east", "west"]),
            "name": Enum(["daily", "raw", "events"]),
            Optional("partition_key"): Str(),
        },
        reference=Reference(target, match=("warehouse", "name"), **kwargs),
    )


def by_code(result, code):
    return [item for item in result.confirmed if item.code == code]


def paths(items):
    return [tuple(item.path) for item in items]


def test_first_round_reports_three_scalar_errors():
    result = validate_all(BEFORE, schema())

    scalars = [item for item in result.confirmed if item.code == "invalid-scalar"]
    assert len(scalars) == 3
    assert paths(scalars) == [
        ("targets", 0, "timeout"),
        ("targets", 1, "name"),
        ("targets", 3, "warehouse"),
    ]
    assert [item.field for item in scalars] == ["timeout", "name", "warehouse"]


def test_first_round_confirms_two_reference_problems():
    result = validate_all(BEFORE, schema())

    assert paths(by_code(result, "missing-partition-key")) == [("sources", 1)]
    assert paths(by_code(result, "missing-target")) == [("sources", 3)]


def test_first_round_defers_unresolved_references():
    result = validate_all(BEFORE, schema())

    pending = [item for item in result.pending]
    assert paths(pending) == [("sources", 0), ("sources", 2)]
    assert all(item.code == "reference-pending" for item in pending)
    assert not [
        item
        for item in result.confirmed
        if item.path in (("sources", 0), ("sources", 2))
    ]


def test_pending_hints_point_at_fields_which_must_be_fixed():
    result = validate_all(BEFORE, schema())
    pending = {tuple(item.path): item for item in result.pending}

    east_daily = pending[("sources", 0)]
    assert [(tuple(field.path), field.field) for field in east_daily.pending_on] == [
        (("targets", 1, "name"), "name")
    ]

    west_raw = pending[("sources", 2)]
    assert [(tuple(field.path), field.field) for field in west_raw.pending_on] == [
        (("targets", 3, "warehouse"), "warehouse")
    ]


def test_second_round_confirms_the_remaining_references():
    result = validate_all(AFTER, schema())

    assert paths(by_code(result, "invalid-scalar")) == [("targets", 0, "timeout")]
    assert paths(by_code(result, "missing-partition-key")) == [
        ("sources", 0),
        ("sources", 1),
    ]
    assert paths(by_code(result, "missing-target")) == [
        ("sources", 2),
        ("sources", 3),
    ]
    assert result.pending == []


def test_default_partitioned_is_mentioned_in_the_hint():
    result = validate_all(AFTER, schema())
    problem = by_code(result, "missing-partition-key")[0]

    assert problem.field == "partition_key"
    assert tuple(problem.path) == ("sources", 0)
    assert "partitioned" in problem.message
    assert "default" in problem.message
    assert problem.defaulted == ("partitioned",)


def test_missing_value_is_anchored_on_the_owning_source_item():
    result = validate_all(AFTER, schema())
    problem = by_code(result, "missing-partition-key")[0]

    assert problem.location.line == 12
    assert problem.location.column == 3
    assert problem.line == 12


def test_every_diagnostic_points_back_into_the_current_input():
    result = validate_all(BEFORE, schema())

    for item in result.diagnostics:
        assert item.location is not None
        assert item.location.line is not None
        assert item.location.path == item.path or item.code in (
            "missing-target",
            "ambiguous-target",
            "reference-pending",
        )
        assert item.pointer.startswith("/")


def test_ambiguity_is_reported_for_two_confirmed_targets():
    text = """targets:
- warehouse: west
  name: daily
- warehouse: west
  name: daily
- name: raw
  timeout: oops
sources:
- warehouse: west
  name: daily
"""
    result = validate_all(text, schema())
    ambiguous = by_code(result, "ambiguous-target")

    assert len(ambiguous) == 1
    assert tuple(ambiguous[0].path) == ("sources", 0)
    assert [tuple(item.path) for item in ambiguous[0].related] == [
        ("targets", 0),
        ("targets", 1),
    ]
    # A scalar error elsewhere does not suppress the ambiguity.
    assert paths(by_code(result, "invalid-scalar")) == [("targets", 2, "timeout")]


def test_ambiguity_waits_for_an_unresolved_target():
    text = """targets:
- warehouse: west
  name: daily
- warehouse: unknown
  name: daily
sources:
- warehouse: west
  name: daily
"""
    result = validate_all(text, schema())

    assert by_code(result, "ambiguous-target") == []
    pending = [item for item in result.pending if item.code == "reference-pending"]
    assert len(pending) == 1
    assert [(tuple(field.path), field.field) for field in pending[0].pending_on] == [
        (("targets", 1, "warehouse"), "warehouse")
    ]


def test_missing_partition_key_is_not_reported_when_target_is_not_partitioned():
    text = """targets:
- warehouse: west
  name: raw
  partitioned: no
sources:
- warehouse: west
  name: raw
"""
    result = validate_all(text, schema())

    assert result.diagnostics == []


def test_load_still_stops_at_the_first_error():
    with pytest.raises(YAMLValidationError):
        load(BEFORE, schema())


def test_diagnostic_objects_are_structured():
    result = validate_all(BEFORE, schema())
    problem = by_code(result, "missing-partition-key")[0]

    assert isinstance(problem, Diagnostic)
    assert problem.status == "confirmed"
    assert problem.confirmed is True
    assert problem.pending is False
    data = problem.as_dict()
    assert data["code"] == "missing-partition-key"
    assert data["path"] == ["sources", 1]
    assert data["field"] == "partition_key"
    assert data["related"][0]["path"] == ["targets", 2]


def test_reference_can_be_attached_after_construction():
    validator = Map(
        {
            "warehouse": Enum(["east", "west"]),
            "name": Enum(["daily", "raw", "events"]),
            Optional("partition_key"): Str(),
        }
    )
    validator.reference = Reference("targets")
    text = """targets:
- name: daily
sources:
- warehouse: east
  name: daily
"""
    result = validate_all(
        text, Map({"targets": Seq(target_schema()), "sources": Seq(validator)})
    )

    assert paths(by_code(result, "missing-partition-key")) == [("sources", 0)]


def test_defaults_apply_when_optional_fields_have_no_explicit_default():
    targets = Map(
        {
            Optional("warehouse"): Enum(["east", "west"]),
            "name": Enum(["daily", "raw", "events"]),
            Optional("partitioned"): Bool(),
        }
    )
    sources = Map(
        {
            "name": Enum(["daily", "raw", "events"]),
            Optional("partition_key"): Str(),
        },
        reference=Reference("targets", match=("name",)),
    )
    text = """targets:
- name: daily
sources:
- name: daily
"""
    result = validate_all(text, Map({"targets": Seq(targets), "sources": Seq(sources)}))

    problem = by_code(result, "missing-partition-key")[0]
    assert "default" in problem.message
    assert "yes" in problem.message


def test_ambiguity_appears_once_the_pending_field_is_resolved():
    text = """targets:
- warehouse: west
  name: daily
- warehouse: west
  name: daily
sources:
- warehouse: west
  name: daily
"""
    result = validate_all(text, schema())

    ambiguous = by_code(result, "ambiguous-target")
    assert len(ambiguous) == 1
    assert [tuple(item.path) for item in ambiguous[0].related] == [
        ("targets", 0),
        ("targets", 1),
    ]


def test_a_source_is_not_reported_twice_for_the_same_reference():
    result = validate_all(BEFORE, schema())

    keys = [(item.status, tuple(item.path), item.code) for item in result.diagnostics]
    assert len(keys) == len(set(keys))


def test_targets_wrapper_can_be_used_as_a_reference_target():
    from strictyaml import Targets

    targets = Targets(
        Seq(
            Map(
                {
                    "name": Enum(["daily"]),
                    Optional("partitioned", default=True): Bool(),
                }
            )
        ),
        name="targets",
    )
    sources = Seq(
        Map(
            {"name": Enum(["daily"]), Optional("partition_key"): Str()},
            reference=Reference(targets, match=("name",)),
        )
    )
    text = """targets:
- name: daily
sources:
- name: daily
"""
    result = validate_all(text, Map({"targets": targets, "sources": sources}))

    assert paths(by_code(result, "missing-partition-key")) == [("sources", 0)]
