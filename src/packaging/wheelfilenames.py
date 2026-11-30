# This file is dual licensed under the terms of the Apache License, Version
# 2.0, and the BSD License. See the LICENSE file in the root of this repository
# for complete details.
"""
Generate the shortest official list of wheel filenames for an approved set of
compatibility tag triples.

A wheel filename compresses several tags into one name using dot-separated
lists of interpreters, ABIs, and platforms, as allowed by the
:ref:`wheel specification <pypug:binary-distribution-format>`. Every
combination of the three lists must be an approved tag, so a name always
covers a complete Cartesian product of approved tags. Reader tools constrain
how wide those lists may be and how many bytes a name may use.
"""

from __future__ import annotations

__lazy_modules__ = {
    "dataclasses",
    "itertools",
    "re",
    "typing",
    f"{__spec__.parent}.tags",
    f"{__spec__.parent}.utils",
    f"{__spec__.parent}.version",
}

import dataclasses
import itertools
import re
from typing import TYPE_CHECKING

from .tags import Tag
from .utils import BuildTag, canonicalize_name
from .version import Version

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

__all__ = [
    "UnsatisfiableWheelConstraint",
    "UnsatisfiableWheelConstraintsError",
    "WheelFilenameConstraints",
    "generate_wheel_filenames",
]


def __dir__() -> list[str]:
    return __all__


# Mirrors the project-name rule enforced by ``parse_wheel_filename``: the
# escaped name segment may only contain word characters, dots, and underscores.
_escaped_name_regex = re.compile(r"[\w._]+\Z", re.UNICODE)


@dataclasses.dataclass(frozen=True, kw_only=True, slots=True)
class WheelFilenameConstraints:
    """
    The constraints a wheel-reading tool imposes on filenames it must read.

    A tool only has to accept names that carry one of its *required_tags*.
    Each dot-separated component list in such a name may hold at most the
    matching number of values, and the whole filename may use at most
    *max_filename_bytes* bytes when encoded as UTF-8. A limit of ``None``
    means the tool accepts any number of values, or names of any length.

    .. versionadded:: 26.4
    """

    name: str
    required_tags: frozenset[Tag]
    max_interpreters: int | None = None
    max_abis: int | None = None
    max_platforms: int | None = None
    max_filename_bytes: int | None = None


@dataclasses.dataclass(frozen=True, kw_only=True, slots=True)
class UnsatisfiableWheelConstraint:
    """
    A single required tag that no acceptable wheel filename can carry.

    .. versionadded:: 26.4
    """

    reader: str
    tag: Tag
    filename: str
    reason: str


class UnsatisfiableWheelConstraintsError(ValueError):
    """
    Raised when a reader requires a tag that its own limits make it impossible
    to place: even the shortest legal filename containing only that tag is
    rejected by the reader.

    The :attr:`failures` attribute lists every affected reader together with
    the exact tag it cannot be given.

    .. versionadded:: 26.4
    """

    def __init__(self, failures: Sequence[UnsatisfiableWheelConstraint]) -> None:
        self.failures: tuple[UnsatisfiableWheelConstraint, ...] = tuple(failures)
        details = "; ".join(
            f"reader {failure.reader!r} cannot accept required tag "
            f"{failure.tag} in {failure.filename!r}: {failure.reason}"
            for failure in self.failures
        )
        super().__init__(f"No acceptable wheel filename can be generated: {details}")


@dataclasses.dataclass(frozen=True, slots=True)
class _Candidate:
    filename: str
    size: int
    tags: frozenset[Tag]
    interpreters: frozenset[str]
    abis: frozenset[str]
    platforms: frozenset[str]
    mask: int


# Best completion of a remainder: rectangle count, total bytes, sorted names.
_Completion = tuple[int, int, tuple[str, ...]]


def _non_empty_subsets(values: Sequence[str]) -> Iterable[tuple[str, ...]]:
    for width in range(1, len(values) + 1):
        yield from itertools.combinations(values, width)


def _rejection_reason(
    reader: WheelFilenameConstraints, candidate: _Candidate
) -> str | None:
    if (
        reader.max_interpreters is not None
        and len(candidate.interpreters) > reader.max_interpreters
    ):
        return (
            f"uses {len(candidate.interpreters)} interpreter values, "
            f"limit is {reader.max_interpreters}"
        )
    if reader.max_abis is not None and len(candidate.abis) > reader.max_abis:
        return f"uses {len(candidate.abis)} ABI values, limit is {reader.max_abis}"
    if (
        reader.max_platforms is not None
        and len(candidate.platforms) > reader.max_platforms
    ):
        return (
            f"uses {len(candidate.platforms)} platform values, "
            f"limit is {reader.max_platforms}"
        )
    if (
        reader.max_filename_bytes is not None
        and candidate.size > reader.max_filename_bytes
    ):
        return (
            f"filename is {candidate.size} bytes, limit is {reader.max_filename_bytes}"
        )
    return None


def _validate_readers(readers: Sequence[WheelFilenameConstraints]) -> None:
    for reader in readers:
        for field in dataclasses.fields(reader):
            if field.name in ("name", "required_tags"):
                continue
            value = getattr(reader, field.name)
            if value is not None and value < 1:
                raise ValueError(f"{field.name} must be a positive integer or None")


def _build_candidates(
    approved: frozenset[Tag],
    prefix: str,
    tag_bits: dict[Tag, int],
) -> list[_Candidate]:
    interpreter_values = sorted({tag.interpreter for tag in approved})
    abi_values = sorted({tag.abi for tag in approved})
    platform_values = sorted({tag.platform for tag in approved})

    candidates: list[_Candidate] = []
    for interpreters in _non_empty_subsets(interpreter_values):
        interpreter_set = frozenset(interpreters)
        for abis in _non_empty_subsets(abi_values):
            abi_set = frozenset(abis)
            for platforms in _non_empty_subsets(platform_values):
                platform_set = frozenset(platforms)
                product = frozenset(
                    Tag(interpreter, abi, platform)
                    for interpreter in interpreter_set
                    for abi in abi_set
                    for platform in platform_set
                )
                if not product <= approved:
                    continue
                tag_part = (
                    f"{'.'.join(interpreters)}-{'.'.join(abis)}-{'.'.join(platforms)}"
                )
                filename = f"{prefix}{tag_part}.whl"
                candidates.append(
                    _Candidate(
                        filename=filename,
                        size=len(filename.encode("utf-8")),
                        tags=product,
                        interpreters=interpreter_set,
                        abis=abi_set,
                        platforms=platform_set,
                        mask=sum(tag_bits[tag] for tag in product),
                    )
                )
    return candidates


def _collect_failures(
    candidates: Sequence[_Candidate],
    feasible: Sequence[_Candidate],
    ordered_tags: Sequence[Tag],
    readers: Sequence[WheelFilenameConstraints],
) -> list[UnsatisfiableWheelConstraint]:
    failures: list[UnsatisfiableWheelConstraint] = []
    for tag in ordered_tags:
        if any(tag in candidate.tags for candidate in feasible):
            continue
        singleton = next(
            candidate for candidate in candidates if candidate.tags == frozenset({tag})
        )
        for reader in readers:
            if tag not in reader.required_tags:
                continue
            reason = _rejection_reason(reader, singleton)
            if reason is None:
                continue
            failures.append(
                UnsatisfiableWheelConstraint(
                    reader=reader.name,
                    tag=tag,
                    filename=singleton.filename,
                    reason=reason,
                )
            )
    return failures


def _minimum_cover(
    feasible: Sequence[_Candidate], tag_count: int
) -> tuple[_Candidate, ...]:
    """Partition the approved tags into the fewest feasible rectangles.

    Every tag must appear exactly once, so the rectangles in a solution are
    pairwise disjoint. A memoized branch-and-bound search keyed on the
    remaining tag bit mask minimizes the tuple (rectangle count, total bytes,
    sorted names). A greedy incumbent, an independent-set lower bound, and
    most-constrained-tag branching keep the explored state space small.
    """
    masks = [candidate.mask for candidate in feasible]
    sizes = [candidate.size for candidate in feasible]
    names = [candidate.filename for candidate in feasible]
    universe_mask = (1 << tag_count) - 1
    widest = max(mask.bit_count() for mask in masks)

    coverers: list[list[int]] = [[] for _ in range(tag_count)]
    # Union of every rectangle containing a given tag: tags that never share
    # a rectangle cannot be placed in the same filename.
    co_occurrence = [0] * tag_count
    for index, mask in enumerate(masks):
        pending = mask
        while pending:
            bit = pending & -pending
            tag_index = bit.bit_length() - 1
            coverers[tag_index].append(index)
            co_occurrence[tag_index] |= mask
            pending ^= bit
    for indices in coverers:
        indices.sort(key=lambda index: (-masks[index].bit_count(), names[index]))

    def usable_branches(remaining: int) -> list[int] | None:
        """Rectangles covering the most constrained remaining tag."""
        pivot = -1
        branches: list[int] = []
        todo = remaining
        while todo:
            bit = todo & -todo
            todo ^= bit
            tag_index = bit.bit_length() - 1
            usable = [
                index
                for index in coverers[tag_index]
                if not (masks[index] & ~remaining)
            ]
            if not usable:
                return None
            if pivot == -1 or len(usable) < len(branches):
                pivot = tag_index
                branches = usable
                if len(usable) == 1:
                    break
        branches.sort(
            key=lambda index: (
                -(masks[index] & remaining).bit_count(),
                sizes[index],
                names[index],
            )
        )
        return branches

    def packing_lower_bound(remaining: int) -> int:
        """A greedy independent-set bound on the rectangle count.

        Pick the tag that shares a rectangle with the fewest remaining tags,
        count one rectangle for it, and discard every tag it can be grouped
        with. The selected tags never co-occur in a rectangle, so each needs
        its own filename.
        """
        count = 0
        todo = remaining
        while todo:
            bit = todo & -todo
            pending = todo ^ bit
            chosen = bit
            chosen_neighbors = (co_occurrence[bit.bit_length() - 1] & todo).bit_count()
            while pending:
                candidate = pending & -pending
                pending ^= candidate
                neighbors = (
                    co_occurrence[candidate.bit_length() - 1] & todo
                ).bit_count()
                if neighbors < chosen_neighbors:
                    chosen, chosen_neighbors = candidate, neighbors
            count += 1
            todo &= ~co_occurrence[chosen.bit_length() - 1]
        return count

    def count_lower_bound(remaining: int) -> int:
        return max(
            -(-remaining.bit_count() // widest),
            packing_lower_bound(remaining),
        )

    # Greedy disjoint partition: the first, always-available upper bound on
    # the minimum number of filenames.
    incumbent = 0
    remaining = universe_mask
    while remaining:
        index = max(
            (index for index, mask in enumerate(masks) if not (mask & ~remaining)),
            key=lambda index: (masks[index] & remaining).bit_count(),
        )
        remaining ^= masks[index]
        incumbent += 1

    # Successful completions are independent of the depth reached from, so they
    # are reused everywhere. A pruned failure depends on the incumbent at that
    # depth, so the shallowest failing depth is recorded and the failure is
    # reused only at the same or a greater depth.
    successes: dict[int, _Completion] = {0: (0, 0, ())}
    failed_at: dict[int, int] = {}

    def solve(remaining: int, depth: int) -> _Completion | None:
        nonlocal incumbent
        if remaining in successes:
            return successes[remaining]
        failed_depth = failed_at.get(remaining)
        if failed_depth is not None and depth >= failed_depth:
            return None
        if depth + count_lower_bound(remaining) > incumbent:
            failed_at[remaining] = (
                depth if failed_depth is None else min(failed_depth, depth)
            )
            return None
        branches = usable_branches(remaining)
        if branches is None:
            failed_at[remaining] = (
                depth if failed_depth is None else min(failed_depth, depth)
            )
            return None

        best: _Completion | None = None
        for index in branches:
            sub_remaining = remaining ^ masks[index]
            if best is not None and 1 + count_lower_bound(sub_remaining) > best[0]:
                continue
            completion = solve(sub_remaining, depth + 1)
            if completion is None:
                continue
            candidate: _Completion = (
                completion[0] + 1,
                completion[1] + sizes[index],
                tuple(sorted((names[index], *completion[2]))),
            )
            if best is None or candidate < best:
                best = candidate
        if best is not None:
            successes[remaining] = best
            failed_at.pop(remaining, None)
            incumbent = min(incumbent, depth + best[0])
        else:
            failed_at[remaining] = (
                depth if failed_depth is None else min(failed_depth, depth)
            )
        return best

    result = solve(universe_mask, 0)
    assert result is not None  # The feasibility check guarantees a partition.

    by_name = {candidate.filename: candidate for candidate in feasible}
    return tuple(by_name[filename] for filename in result[2])


def generate_wheel_filenames(
    name: str,
    version: Version | str,
    tags: Iterable[Tag],
    readers: Iterable[WheelFilenameConstraints],
    *,
    build: BuildTag | None = None,
) -> tuple[str, ...]:
    """
    Generate the shortest official list of wheel filenames for one wheel.

    Every approved *tags* triple appears exactly once across the returned
    filenames, and expanding any filename with
    :func:`~packaging.utils.parse_wheel_filename` only yields approved tags.
    A filename may only carry a tag that a reader requires if that reader's
    interpreter, ABI, platform, and byte limits accept the whole filename.

    The shortest list wins; ties are broken by the fewest total filename
    bytes and then by the lexicographic order of the sorted filenames.

    :param str name: The distribution name. It is normalized and escaped for
        use in a wheel filename.
    :param version: The distribution version.
    :param tags: The approved compatibility tag triples.
    :param readers: The reader tools whose required tags and limits must be
        satisfied.
    :param build: An optional wheel build tag.
    :raises ValueError: If no tags are approved, a reader requires an
        unapproved tag, a limit is not a positive integer, or the name is
        empty.
    :raises UnsatisfiableWheelConstraintsError: If a required tag cannot fit
        into any filename that the requiring reader accepts.

    .. versionadded:: 26.4
    """
    approved = frozenset(tags)
    if not approved:
        raise ValueError("at least one approved tag is required")

    constraints = tuple(readers)
    _validate_readers(constraints)
    for reader in constraints:
        unapproved = reader.required_tags - approved
        if unapproved:
            raise ValueError(
                f"reader {reader.name!r} requires unapproved tags: "
                f"{sorted(str(tag) for tag in unapproved)}"
            )

    normalized_name = canonicalize_name(name)
    escaped_name = normalized_name.replace("-", "_")
    if "__" in escaped_name or _escaped_name_regex.match(escaped_name) is None:
        raise ValueError(
            f"distribution name cannot appear in a wheel filename: {name!r}"
        )
    if isinstance(version, str):
        version = Version(version)
    build_part = f"{build[0]}{build[1]}-" if build else ""
    prefix = f"{escaped_name}-{version}-{build_part}"

    ordered_tags = sorted(approved, key=str)
    tag_bits = {tag: 1 << index for index, tag in enumerate(ordered_tags)}
    candidates = _build_candidates(approved, prefix, tag_bits)

    def acceptable(candidate: _Candidate, reader: WheelFilenameConstraints) -> bool:
        return not (
            candidate.tags & reader.required_tags
            and _rejection_reason(reader, candidate) is not None
        )

    feasible = [
        candidate
        for candidate in candidates
        if all(acceptable(candidate, reader) for reader in constraints)
    ]

    failures = _collect_failures(candidates, feasible, ordered_tags, constraints)
    if failures:
        raise UnsatisfiableWheelConstraintsError(failures)

    cover = _minimum_cover(feasible, len(ordered_tags))
    return tuple(sorted(candidate.filename for candidate in cover))
