"""Merge several R data files into a single RDS file."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeAlias

import numpy as np

from .parser import (
    EnvironmentValue,
    RData,
    RObject,
    RObjectInfo,
    RObjectType,
    parse_file,
)
from .unparser import unparse_file

if TYPE_CHECKING:
    import os

    from .unparser import Compression


class MergeError(ValueError):
    """Error raised when the merge cannot be performed."""


@dataclass(frozen=True)
class EnvironmentReference:
    """
    Pointer to an environment inside one of the input files.

    Attributes:
        file: Index of the input file (0-based).
        reference: Reference number of the environment within that
            file (1-based). Reference numbers are only valid within
            their own file.

    """

    file: int
    reference: int

    def __str__(self) -> str:
        """Represent the reference as 'file F reference R'."""
        return f"file {self.file} reference {self.reference}"


#: A same-source certificate: groups of environment references
#: (one per file) declared to be the same original environment.
SameSourceCertificate: TypeAlias = Iterable[Iterable[EnvironmentReference]]

_SUPPORTED_TYPES = frozenset({
    RObjectType.NIL,
    RObjectType.NILVALUE,
    RObjectType.SYM,
    RObjectType.CHAR,
    RObjectType.LIST,
    RObjectType.VEC,
    RObjectType.STR,
    RObjectType.LGL,
    RObjectType.INT,
    RObjectType.REAL,
    RObjectType.CPLX,
    RObjectType.ENV,
    RObjectType.REF,
    RObjectType.GLOBALENV,
    RObjectType.EMPTYENV,
    RObjectType.BASEENV,
})

_ATOMIC_TYPES = frozenset({
    RObjectType.LGL,
    RObjectType.INT,
    RObjectType.REAL,
    RObjectType.CPLX,
})


def _collect_references(  # noqa: C901
    root: RObject,
    file_index: int,
) -> list[RObject]:
    """
    Collect the reference table of a parsed object.

    The objects that can be referenced (environments and symbols) are
    collected in the same order in which they are numbered when the
    file is parsed, so that the 1-based position of an object in the
    returned list matches its reference number in the original file.
    """
    references: list[RObject] = []
    seen: set[int] = set()

    def visit(obj: RObject) -> None:  # noqa: C901
        obj_type = obj.info.type
        if obj_type not in _SUPPORTED_TYPES:
            msg = (
                f"Unsupported object type {obj_type} "
                f"in file {file_index}"
            )
            raise MergeError(msg)

        if obj_type is RObjectType.REF or id(obj) in seen:
            return
        seen.add(id(obj))

        if obj_type is RObjectType.ENV:
            # Environments are numbered before their contents
            references.append(obj)
            env_value: EnvironmentValue = obj.value
            visit(env_value.enclosure)
            visit(env_value.frame)
            visit(env_value.hash_table)
            if obj.attributes is not None:
                visit(obj.attributes)
        elif obj_type is RObjectType.SYM:
            visit(obj.value)
            # Symbols are numbered after their name
            references.append(obj)
        elif obj_type is RObjectType.LIST:
            if obj.attributes is not None:
                visit(obj.attributes)
            if obj.tag is not None:
                visit(obj.tag)
            car, cdr = obj.value
            visit(car)
            visit(cdr)
        elif obj_type in {RObjectType.VEC, RObjectType.STR}:
            for element in obj.value:
                visit(element)

    visit(root)
    return references


def _arrays_equal(
    first: np.ndarray[Any, Any],
    second: np.ndarray[Any, Any],
) -> bool:
    """Compare two arrays, considering NA values as equal."""
    if first.shape != second.shape or first.dtype != second.dtype:
        return False

    if np.ma.is_masked(first) or np.ma.is_masked(second):
        return bool(
            np.array_equal(
                np.ma.getmaskarray(first),
                np.ma.getmaskarray(second),
            )
            and np.array_equal(
                np.ma.getdata(first),
                np.ma.getdata(second),
            ),
        )

    return bool(np.array_equal(first, second, equal_nan=True))


def _equivalent(
    first: RObject,
    second: RObject,
    canonical: dict[int, RObject],
    seen: set[tuple[int, int]],
    path: str,
    mismatches: list[str],
) -> bool:
    """
    Check structural equality of two objects modulo the merge groups.

    References to environments declared to be the same original
    environment (including self-references) are considered equal.
    """
    first = canonical.get(id(first), first)
    second = canonical.get(id(second), second)

    if first is second:
        return True

    key = (id(first), id(second))
    if key in seen:
        # Already being compared upwards in the recursion: assume
        # equality to break reference cycles
        return True
    seen.add(key)

    return _compare(first, second, canonical, seen, path, mismatches)


def _compare_environments(
    first: RObject,
    second: RObject,
    canonical: dict[int, RObject],
    seen: set[tuple[int, int]],
    path: str,
    mismatches: list[str],
) -> bool:
    """Compare two environments, including their locked status."""
    first_value: EnvironmentValue = first.value
    second_value: EnvironmentValue = second.value

    ok = True
    if first_value.locked != second_value.locked:
        mismatches.append(
            f"locked status differs "
            f"({first_value.locked} != {second_value.locked})",
        )
        ok = False
    for name in ("enclosure", "frame", "hash_table"):
        ok &= _equivalent(
            getattr(first_value, name),
            getattr(second_value, name),
            canonical,
            seen,
            f"{path}.{name}",
            mismatches,
        )

    ok &= _compare_attributes(first, second, canonical, seen, path, mismatches)

    return ok


def _compare_attributes(
    first: RObject,
    second: RObject,
    canonical: dict[int, RObject],
    seen: set[tuple[int, int]],
    path: str,
    mismatches: list[str],
) -> bool:
    """Compare the attributes of two objects."""
    if (first.attributes is None) != (second.attributes is None):
        mismatches.append(f"attributes differ at {path}")
        return False

    if first.attributes is not None and second.attributes is not None:
        return _equivalent(
            first.attributes,
            second.attributes,
            canonical,
            seen,
            f"{path}.attributes",
            mismatches,
        )

    return True


def _compare(  # noqa: C901, PLR0912
    first: RObject,
    second: RObject,
    canonical: dict[int, RObject],
    seen: set[tuple[int, int]],
    path: str,
    mismatches: list[str],
) -> bool:
    """Compare two objects without canonicalizing them first."""
    def fail(reason: str) -> bool:
        mismatches.append(f"{reason} at {path}")
        return False

    first_type = first.info.type
    second_type = second.info.type
    if first_type is not second_type:
        return fail(f"object types {first_type} and {second_type} differ")

    if first_type is RObjectType.REF:
        assert first.referenced_object is not None
        assert second.referenced_object is not None
        return _equivalent(
            first.referenced_object,
            second.referenced_object,
            canonical,
            seen,
            path,
            mismatches,
        )

    ok = True

    if first_type is RObjectType.ENV:
        ok = _compare_environments(
            first, second, canonical, seen, path, mismatches,
        )
    elif first_type is RObjectType.SYM:
        ok = _equivalent(
            first.value,
            second.value,
            canonical,
            seen,
            path,
            mismatches,
        )
    elif first_type is RObjectType.CHAR:
        if first.value != second.value:
            ok = fail(f"names {first.value!r} and {second.value!r} differ")
    elif first_type is RObjectType.LIST:
        first_car, first_cdr = first.value
        second_car, second_cdr = second.value
        tag_name = None
        if first.tag is not None and first.tag.info.type is RObjectType.SYM:
            tag_name = first.tag.value.value
        car_path = (
            f"{path} binding {tag_name!r}" if tag_name is not None
            else f"{path}.car"
        )
        ok = _equivalent(
            first_car, second_car, canonical, seen, car_path, mismatches,
        )
        ok &= _equivalent(
            first_cdr, second_cdr, canonical, seen, f"{path}.cdr", mismatches,
        )
    elif first_type in {RObjectType.VEC, RObjectType.STR}:
        if len(first.value) != len(second.value):
            ok = fail(
                f"lengths {len(first.value)} and {len(second.value)} differ",
            )
        else:
            for index, (first_elem, second_elem) in enumerate(
                zip(first.value, second.value, strict=True),
            ):
                ok &= _equivalent(
                    first_elem,
                    second_elem,
                    canonical,
                    seen,
                    f"{path}[{index}]",
                    mismatches,
                )
    elif first_type in _ATOMIC_TYPES and not _arrays_equal(
        first.value, second.value,
    ):
        ok = fail("values differ")

    if first_type is not RObjectType.ENV:
        ok &= _compare_attributes(
            first, second, canonical, seen, path, mismatches,
        )

    return ok


def _resolve_certificate(
    certificate: SameSourceCertificate,
    all_references: Sequence[Sequence[RObject]],
    n_files: int,
) -> list[tuple[list[EnvironmentReference], list[RObject]]]:
    """
    Resolve a same-source certificate to groups of environment objects.

    Raises:
        MergeError: If a certificate entry does not identify an
            environment of the corresponding file.

    """
    groups: list[tuple[list[EnvironmentReference], list[RObject]]] = []

    for group in certificate:
        keys: list[EnvironmentReference] = []
        objects: list[RObject] = []

        for key in group:
            if not 0 <= key.file < n_files:
                msg = (
                    f"Invalid certificate: {key} does not identify "
                    f"an environment, as there is no file {key.file}"
                )
                raise MergeError(msg)

            references = all_references[key.file]
            if not 1 <= key.reference <= len(references):
                msg = (
                    f"Invalid certificate: {key} does not identify "
                    f"an environment, as file {key.file} only has "
                    f"{len(references)} references"
                )
                raise MergeError(msg)

            target = references[key.reference - 1]
            if target.info.type is not RObjectType.ENV:
                msg = (
                    f"Invalid certificate: {key} does not identify "
                    f"an environment, but an object of type "
                    f"{target.info.type}"
                )
                raise MergeError(msg)

            keys.append(key)
            objects.append(target)

        if len(objects) > 1:
            groups.append((keys, objects))

    return groups


def _build_canonical(
    groups: Iterable[tuple[list[EnvironmentReference], list[RObject]]],
) -> dict[int, RObject]:
    """Map each merged environment to the canonical one of its group."""
    canonical: dict[int, RObject] = {}

    for keys, objects in groups:
        canonical_object = objects[0]
        for key, obj in zip(keys[1:], objects[1:], strict=True):
            previous = canonical.get(id(obj))
            if previous is not None and previous is not canonical_object:
                msg = (
                    f"Invalid certificate: {key} is declared to be part "
                    f"of two different original environments"
                )
                raise MergeError(msg)
            canonical[id(obj)] = canonical_object

    return canonical


def _validate_groups(
    groups: Iterable[tuple[list[EnvironmentReference], list[RObject]]],
    canonical: dict[int, RObject],
) -> None:
    """
    Check that the environments of each group are really the same.

    Raises:
        MergeError: If the locked status, the actual bindings or any
            other part of the environments do not match, pointing to
            the original positions of both sides.

    """
    for keys, objects in groups:
        canonical_key = keys[0]
        canonical_object = objects[0]

        for key, obj in zip(keys[1:], objects[1:], strict=True):
            mismatches: list[str] = []
            if not _compare_environments(
                canonical_object,
                obj,
                canonical,
                seen=set(),
                path="environment",
                mismatches=mismatches,
            ):
                reasons = "; ".join(mismatches)
                msg = (
                    f"Cannot merge environments declared identical by "
                    f"the certificate: {canonical_key} and {key} "
                    f"differ: {reasons}"
                )
                raise MergeError(msg)


def _resolve_graph(
    obj: RObject,
    canonical: dict[int, RObject],
    memo: dict[int, RObject],
) -> RObject:
    """Copy the object graph, replacing merged environments."""
    target = canonical.get(id(obj))
    if target is not None:
        # This object is merged with the canonical environment of its
        # group: replace it with a reference to that environment
        return RObject(
            info=RObjectInfo(
                type=RObjectType.REF,
                object=False,
                attributes=False,
                tag=False,
                gp=0,
                reference=0,
            ),
            value=None,
            attributes=None,
            referenced_object=_resolve_definition(target, canonical, memo),
        )

    return _resolve_definition(obj, canonical, memo)


def _resolve_definition(  # noqa: C901, PLR0911
    obj: RObject,
    canonical: dict[int, RObject],
    memo: dict[int, RObject],
) -> RObject:
    """Copy an object definition, resolving its contents."""
    resolved = memo.get(id(obj))
    if resolved is not None:
        return resolved

    target = canonical.get(id(obj))
    if target is not None:
        return _resolve_definition(target, canonical, memo)

    obj_type = obj.info.type

    if obj_type is RObjectType.ENV:
        new_obj = RObject(
            info=obj.info,
            value=None,
            attributes=None,
            tag=obj.tag,
        )
        memo[id(obj)] = new_obj
        env_value: EnvironmentValue = obj.value
        new_obj.value = EnvironmentValue(
            locked=env_value.locked,
            enclosure=_resolve_graph(env_value.enclosure, canonical, memo),
            frame=_resolve_graph(env_value.frame, canonical, memo),
            hash_table=_resolve_graph(env_value.hash_table, canonical, memo),
        )
        if obj.attributes is not None:
            new_obj.attributes = _resolve_graph(
                obj.attributes, canonical, memo,
            )
        return new_obj

    if obj_type is RObjectType.REF:
        new_obj = RObject(
            info=obj.info,
            value=None,
            attributes=None,
            referenced_object=None,
        )
        memo[id(obj)] = new_obj
        assert obj.referenced_object is not None
        new_obj.referenced_object = _resolve_definition(
            obj.referenced_object, canonical, memo,
        )
        return new_obj

    if obj_type is RObjectType.LIST:
        new_obj = RObject(
            info=obj.info,
            value=None,
            attributes=None,
            tag=None,
        )
        memo[id(obj)] = new_obj
        if obj.attributes is not None:
            new_obj.attributes = _resolve_graph(
                obj.attributes, canonical, memo,
            )
        if obj.tag is not None:
            new_obj.tag = _resolve_graph(obj.tag, canonical, memo)
        car, cdr = obj.value
        new_obj.value = (
            _resolve_graph(car, canonical, memo),
            _resolve_graph(cdr, canonical, memo),
        )
        return new_obj

    if obj_type in {RObjectType.VEC, RObjectType.STR}:
        new_obj = RObject(
            info=obj.info,
            value=None,
            attributes=None,
            tag=obj.tag,
        )
        memo[id(obj)] = new_obj
        new_obj.value = [
            _resolve_graph(element, canonical, memo)
            for element in obj.value
        ]
        if obj.attributes is not None:
            new_obj.attributes = _resolve_graph(
                obj.attributes, canonical, memo,
            )
        return new_obj

    if obj_type is RObjectType.SYM:
        new_obj = RObject(
            info=obj.info,
            value=None,
            attributes=None,
            tag=obj.tag,
        )
        memo[id(obj)] = new_obj
        new_obj.value = _resolve_graph(obj.value, canonical, memo)
        return new_obj

    if obj.attributes is not None:
        new_obj = RObject(
            info=obj.info,
            value=obj.value,
            attributes=_resolve_graph(obj.attributes, canonical, memo),
            tag=obj.tag,
        )
        memo[id(obj)] = new_obj
        return new_obj

    # Basic values and special environments can be reused as they are
    return obj


def merge_rdata(
    sources: Sequence[RData],
    *,
    certificate: SameSourceCertificate | None = None,
) -> RData:
    """
    Merge several R data objects into one.

    The resulting object is a list of the original objects, in input
    order. References shared within each input remain shared in the
    output, including environments that point to themselves.
    Environments of different inputs are only merged when a valid
    same-source certificate declares them to be the same original
    environment.

    Args:
        sources: Data of the input files, in the order in which they
            should appear in the merged output.
        certificate: Groups of environment references declared to be
            the same original environment. Reference numbers are only
            valid within their own file.

    Returns:
        The merged data, with the original objects as elements of the
        root list.

    Raises:
        MergeError: If the inputs contain unsupported object types, or
            the certificate is invalid, or the environments declared
            identical do not match in locked status, actual bindings
            or reference attribution.

    """
    sources = list(sources)
    if not sources:
        msg = "At least one input is required"
        raise MergeError(msg)

    all_references = [
        _collect_references(source.object, file_index)
        for file_index, source in enumerate(sources)
    ]

    groups = _resolve_certificate(
        certificate or (),
        all_references,
        n_files=len(sources),
    )
    canonical = _build_canonical(groups)
    _validate_groups(groups, canonical)

    memo: dict[int, RObject] = {}
    root = RObject(
        info=RObjectInfo(
            type=RObjectType.VEC,
            object=False,
            attributes=False,
            tag=False,
            gp=0,
            reference=0,
        ),
        value=[
            _resolve_graph(source.object, canonical, memo)
            for source in sources
        ],
        attributes=None,
    )

    return RData(sources[0].versions, sources[0].extra, root)


def merge_rds(
    paths: Sequence[os.PathLike[Any] | str],
    output_path: os.PathLike[Any] | str,
    *,
    certificate: SameSourceCertificate | None = None,
    compression: Compression = "gzip",
) -> None:
    """
    Merge several RDS files into a single XDR RDS file.

    The root of the merged file is a list of the original objects, in
    input order. Only lists, symbols, basic values and plain
    environments are supported. See :func:`merge_rdata` for details.

    Args:
        paths: Paths of the input RDS files.
        output_path: Path of the merged RDS file to be created.
        certificate: Groups of environment references declared to be
            the same original environment.
        compression: Compression of the output file.

    """
    sources = [
        parse_file(path, extension=".rds")
        for path in paths
    ]
    merged = merge_rdata(sources, certificate=certificate)

    unparse_file(
        output_path,
        merged,
        file_format="xdr",
        file_type="rds",
        compression=compression,
    )
