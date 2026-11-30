# This file is dual licensed under the terms of the Apache License, Version
# 2.0, and the BSD License. See the LICENSE file in the root of this repository
# for complete details.

from __future__ import annotations

import pytest

from packaging.tags import Tag
from packaging.utils import parse_wheel_filename
from packaging.version import Version
from packaging.wheelfilenames import (
    UnsatisfiableWheelConstraintsError,
    WheelFilenameConstraints,
    generate_wheel_filenames,
)

PY3_ANY = Tag("py3", "none", "any")
PY3_MANYLINUX = Tag("py3", "none", "manylinux_2_17_x86_64")
CP311_MANYLINUX = Tag("cp311", "none", "manylinux_2_17_x86_64")
APPROVED = frozenset({PY3_ANY, PY3_MANYLINUX, CP311_MANYLINUX})

# Combining both interpreters and both platforms in one name would also
# expand to cp311-none-any, which is not an approved tag, so it must never
# appear in any generated filename.
FORBIDDEN_COMBINATION = "foo-1.0-cp311.py3-none-any.manylinux_2_17_x86_64.whl"


def assert_covers_exactly(filenames: tuple[str, ...], approved: frozenset[Tag]) -> None:
    covered: set[Tag] = set()
    for filename in filenames:
        _, _, _, tags = parse_wheel_filename(filename, validate_order=True)
        assert tags <= approved
        assert not (covered & tags)
        covered |= tags
    assert covered == set(approved)


def test_generates_two_names_without_reader_limits() -> None:
    assert generate_wheel_filenames("foo", "1.0", APPROVED, ()) == (
        "foo-1.0-cp311.py3-none-manylinux_2_17_x86_64.whl",
        "foo-1.0-py3-none-any.whl",
    )


def test_platform_limit_forces_the_pure_python_tag_apart() -> None:
    old_tool = WheelFilenameConstraints(
        name="old-py3",
        required_tags=frozenset({PY3_ANY}),
        max_platforms=1,
    )
    filenames = generate_wheel_filenames("foo", "1.0", APPROVED, (old_tool,))

    # The two platform values can still share one name because the old tool
    # only requires the single-platform pure-Python wheel.
    assert filenames == (
        "foo-1.0-cp311.py3-none-manylinux_2_17_x86_64.whl",
        "foo-1.0-py3-none-any.whl",
    )
    assert FORBIDDEN_COMBINATION not in filenames
    assert_covers_exactly(filenames, APPROVED)


def test_interpreter_limit_forces_three_names() -> None:
    platform_tool = WheelFilenameConstraints(
        name="old-py3",
        required_tags=frozenset({PY3_ANY}),
        max_platforms=1,
    )
    interpreter_tool = WheelFilenameConstraints(
        name="old-cp311",
        required_tags=frozenset({CP311_MANYLINUX}),
        max_interpreters=1,
    )
    filenames = generate_wheel_filenames(
        "foo", "1.0", APPROVED, (platform_tool, interpreter_tool)
    )

    assert filenames == (
        "foo-1.0-cp311-none-manylinux_2_17_x86_64.whl",
        "foo-1.0-py3-none-any.whl",
        "foo-1.0-py3-none-manylinux_2_17_x86_64.whl",
    )
    assert FORBIDDEN_COMBINATION not in filenames
    assert_covers_exactly(filenames, APPROVED)


def test_per_reader_shortest_lists_do_not_concatenate_into_official_list() -> None:
    platform_tool = WheelFilenameConstraints(
        name="old-py3",
        required_tags=frozenset({PY3_ANY}),
        max_platforms=1,
    )
    interpreter_tool = WheelFilenameConstraints(
        name="old-cp311",
        required_tags=frozenset({CP311_MANYLINUX}),
        max_interpreters=1,
    )
    official = generate_wheel_filenames(
        "foo", "1.0", APPROVED, (platform_tool, interpreter_tool)
    )
    for_py3 = generate_wheel_filenames(
        "foo", "1.0", frozenset({PY3_ANY}), (platform_tool,)
    )
    for_cp311 = generate_wheel_filenames(
        "foo",
        "1.0",
        frozenset({CP311_MANYLINUX}),
        (interpreter_tool,),
    )

    concatenated = tuple(sorted((*for_py3, *for_cp311)))
    # Each per-reader list only carries the tags that reader needs, so gluing
    # them together drops the approved tag no reader named; the official list
    # is the single shared list that still covers every approved tag.
    tags_in_concatenation: set[Tag] = set()
    for filename in concatenated:
        tags_in_concatenation |= parse_wheel_filename(filename)[3]
    assert tags_in_concatenation != set(APPROVED)
    assert PY3_MANYLINUX not in tags_in_concatenation
    assert tuple(sorted(official)) != concatenated
    assert_covers_exactly(official, APPROVED)


def test_byte_limit_reports_reader_and_exact_tag() -> None:
    singleton = "foo-1.0-cp311-none-manylinux_2_17_x86_64.whl"
    tight_tool = WheelFilenameConstraints(
        name="old-cp311",
        required_tags=frozenset({CP311_MANYLINUX}),
        max_filename_bytes=len(singleton.encode()) - 1,
    )
    with pytest.raises(UnsatisfiableWheelConstraintsError) as exc_info:
        generate_wheel_filenames("foo", "1.0", APPROVED, (tight_tool,))

    (failure,) = exc_info.value.failures
    assert failure.reader == "old-cp311"
    assert failure.tag == CP311_MANYLINUX
    assert failure.filename == singleton
    assert "44 bytes" in failure.reason


def test_all_unsatisfiable_readers_and_tags_are_reported() -> None:
    py3_singleton = "foo-1.0-py3-none-any.whl"
    cp311_singleton = "foo-1.0-cp311-none-manylinux_2_17_x86_64.whl"
    readers = (
        WheelFilenameConstraints(
            name="old-py3",
            required_tags=frozenset({PY3_ANY}),
            max_filename_bytes=len(py3_singleton.encode()) - 1,
        ),
        WheelFilenameConstraints(
            name="old-cp311",
            required_tags=frozenset({CP311_MANYLINUX}),
            max_filename_bytes=len(cp311_singleton.encode()) - 1,
        ),
    )
    with pytest.raises(UnsatisfiableWheelConstraintsError) as exc_info:
        generate_wheel_filenames("foo", "1.0", APPROVED, readers)

    assert {(failure.reader, failure.tag) for failure in exc_info.value.failures} == {
        ("old-py3", PY3_ANY),
        ("old-cp311", CP311_MANYLINUX),
    }


def test_generated_names_roundtrip_through_parse_wheel_filename() -> None:
    readers = (
        WheelFilenameConstraints(
            name="old-py3",
            required_tags=frozenset({PY3_ANY}),
            max_platforms=1,
        ),
        WheelFilenameConstraints(
            name="old-cp311",
            required_tags=frozenset({CP311_MANYLINUX}),
            max_interpreters=1,
        ),
    )
    filenames = generate_wheel_filenames(
        "Some_Package",
        "1.0.0",
        APPROVED,
        readers,
        build=(2, "abc"),
    )

    seen: set[Tag] = set()
    for filename in filenames:
        name, version, build, tags = parse_wheel_filename(filename, validate_order=True)
        assert name == "some-package"
        assert version == Version("1.0.0")
        assert build == (2, "abc")
        assert tags <= APPROVED
        assert not (seen & tags)
        seen |= tags
    assert seen == set(APPROVED)


def test_empty_build_tag_roundtrips() -> None:
    filenames = generate_wheel_filenames("foo", "1.0", APPROVED, (), build=())
    assert all(parse_wheel_filename(filename)[2] == () for filename in filenames)


def test_unicode_distribution_name_roundtrips() -> None:
    (filename,) = generate_wheel_filenames("foo_bár", "1.0", frozenset({PY3_ANY}), ())
    name, _, _, tags = parse_wheel_filename(filename)
    assert name == "foo-bár"
    assert tags == frozenset({PY3_ANY})


def test_tie_breaking_prefers_fewer_bytes_then_lexicographic_order() -> None:
    # These three tags admit two valid two-name partitions. The solver must
    # take the one with the smaller total byte count; both outputs are already
    # emitted as sorted name tuples for the final lexicographic comparison.
    approved = frozenset(
        {
            Tag("py3", "none", "any"),
            Tag("py3", "abi3", "any"),
            Tag("cp311", "abi3", "any"),
        }
    )
    filenames = generate_wheel_filenames("foo", "1.0", approved, ())

    assert_covers_exactly(filenames, approved)
    assert filenames == tuple(sorted(filenames))
    assert filenames == (
        "foo-1.0-cp311.py3-abi3-any.whl",
        "foo-1.0-py3-none-any.whl",
    )
    alternative = (
        "foo-1.0-cp311-abi3-any.whl",
        "foo-1.0-py3-abi3.none-any.whl",
    )
    assert sum(len(name.encode()) for name in filenames) < sum(
        len(name.encode()) for name in alternative
    )


def test_output_is_deterministic() -> None:
    first = generate_wheel_filenames("foo", "1.0", APPROVED, ())
    second = generate_wheel_filenames("foo", "1.0", APPROVED, ())
    assert first == second


def test_empty_approved_tags_rejected() -> None:
    with pytest.raises(ValueError, match="at least one approved tag"):
        generate_wheel_filenames("foo", "1.0", frozenset(), ())


def test_reader_cannot_require_unapproved_tag() -> None:
    reader = WheelFilenameConstraints(
        name="old", required_tags=frozenset({PY3_MANYLINUX})
    )
    with pytest.raises(ValueError, match="unapproved tags"):
        generate_wheel_filenames("foo", "1.0", frozenset({PY3_ANY}), (reader,))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_interpreters": 0},
        {"max_abis": -1},
        {"max_platforms": 0},
        {"max_filename_bytes": -2},
    ],
)
def test_limits_must_be_positive(kwargs: dict[str, int]) -> None:
    reader = WheelFilenameConstraints(
        name="old", required_tags=frozenset({PY3_ANY}), **kwargs
    )
    with pytest.raises(ValueError, match="positive integer"):
        generate_wheel_filenames("foo", "1.0", APPROVED, (reader,))


def test_name_that_cannot_escape_into_a_filename_rejected() -> None:
    with pytest.raises(ValueError, match="wheel filename"):
        generate_wheel_filenames("foo bar", "1.0", APPROVED, ())
