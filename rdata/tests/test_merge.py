"""Tests of merging several RDS files into one."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pytest

import rdata
from rdata.merge import (
    EnvironmentReference,
    MergeError,
    merge_rdata,
    merge_rds,
)
from rdata.parser import (
    CharFlags,
    EnvironmentValue,
    RData,
    RExtraInfo,
    RObject,
    RObjectInfo,
    RObjectType,
    RVersions,
)

if TYPE_CHECKING:
    from pathlib import Path


def make_info(
    obj_type: RObjectType,
    *,
    object: bool = False,  # noqa: A002
    gp: int = 0,
) -> RObjectInfo:
    """Make a RObjectInfo with the given type."""
    return RObjectInfo(
        type=obj_type,
        object=object,
        attributes=False,
        tag=False,
        gp=gp,
        reference=0,
    )


def make_nilvalue() -> RObject:
    """Make a NILVALUE object."""
    return RObject(
        info=make_info(RObjectType.NILVALUE),
        value=None,
        attributes=None,
    )


def make_globalenv() -> RObject:
    """Make a GLOBALENV object."""
    return RObject(
        info=make_info(RObjectType.GLOBALENV),
        value=None,
        attributes=None,
    )


def make_char(text: bytes) -> RObject:
    """Make a CHAR object."""
    return RObject(
        info=make_info(RObjectType.CHAR, gp=CharFlags.ASCII),
        value=text,
        attributes=None,
    )


def make_sym(name: bytes) -> RObject:
    """Make a SYM object."""
    return RObject(
        info=make_info(RObjectType.SYM),
        value=make_char(name),
        attributes=None,
    )


def make_int(*values: int) -> RObject:
    """Make an INT object."""
    return RObject(
        info=make_info(RObjectType.INT),
        value=np.array(values, dtype=np.int32),
        attributes=None,
    )


def make_vec(*items: RObject) -> RObject:
    """Make a VEC (list) object."""
    return RObject(
        info=make_info(RObjectType.VEC),
        value=list(items),
        attributes=None,
    )


def make_pairlist(entries: list[tuple[bytes, RObject]]) -> RObject:
    """Make a pairlist from a list of (name, value) entries."""
    if not entries:
        return make_nilvalue()

    (name, value), *rest = entries
    return RObject(
        info=RObjectInfo(
            type=RObjectType.LIST,
            object=False,
            attributes=False,
            tag=True,
            gp=0,
            reference=0,
        ),
        value=(value, make_pairlist(rest)),
        attributes=None,
        tag=make_sym(name),
    )


def make_ref(target: RObject) -> RObject:
    """Make a REF object pointing to a target."""
    return RObject(
        info=make_info(RObjectType.REF),
        value=None,
        attributes=None,
        referenced_object=target,
    )


def make_env(
    *,
    locked: bool = False,
    extra_bindings: list[tuple[bytes, RObject]] | None = None,
) -> RObject:
    """Make an environment with a 'self' binding pointing to itself."""
    env = RObject(
        info=make_info(RObjectType.ENV, object=True),
        value=None,
        attributes=make_nilvalue(),
    )
    bindings = [(b"self", make_ref(env))]
    if extra_bindings:
        bindings += extra_bindings
    env.value = EnvironmentValue(
        locked=locked,
        enclosure=make_globalenv(),
        frame=make_pairlist(bindings),
        hash_table=make_nilvalue(),
    )
    return env


def make_rdata(obj: RObject) -> RData:
    """Make a RData wrapping an object."""
    return RData(
        versions=RVersions(format=3, serialized=197888, minimum=131840),
        extra=RExtraInfo(encoding="UTF-8"),
        object=obj,
    )


def make_volume(env: RObject) -> RObject:
    """Make a volume root: an environment and a list referencing it."""
    return make_vec(env, make_vec(make_ref(env)))


def write_input(path: Path, r_data: RData) -> None:
    """Write an input RDS file in XDR format."""
    rdata.unparser.unparse_file(
        path,
        r_data,
        file_format="xdr",
        file_type="rds",
        compression=None,
    )


def env_self_reference(env: RObject) -> RObject:
    """Get the reference of the 'self' binding of an environment."""
    frame = env.value.frame
    assert frame.info.type is RObjectType.LIST
    return frame.value[0]


@pytest.fixture
def input_paths(tmp_path: Path) -> tuple[Path, Path]:
    """Create the two input volumes with equivalent environments."""
    path_first = tmp_path / "first.rds"
    path_second = tmp_path / "second.rds"
    write_input(path_first, make_rdata(make_volume(make_env())))
    write_input(path_second, make_rdata(make_volume(make_env())))
    return path_first, path_second


def test_merge_without_certificate(input_paths: tuple[Path, Path]) -> None:
    """Without certificate each volume keeps its own environment."""
    output_path = input_paths[0].parent / "merged.rds"
    merge_rds(input_paths, output_path, compression=None)

    # The output is a XDR file readable with the usual entry point
    data = output_path.read_bytes()
    assert data[:2] == b"X\n"
    parsed = rdata.parser.parse_file(output_path)

    root = parsed.object
    assert root.info.type is RObjectType.VEC
    assert len(root.value) == len(input_paths)

    # The original objects are listed in input order
    first_volume, second_volume = root.value
    assert first_volume.info.type is RObjectType.VEC
    assert second_volume.info.type is RObjectType.VEC

    env_first = first_volume.value[0]
    env_second = second_volume.value[0]
    assert env_first.info.type is RObjectType.ENV
    assert env_second.info.type is RObjectType.ENV
    assert env_first is not env_second

    # References shared within a volume remain shared
    first_again = first_volume.value[1].value[0]
    assert first_again.info.type is RObjectType.REF
    assert first_again.referenced_object is env_first
    second_again = second_volume.value[1].value[0]
    assert second_again.info.type is RObjectType.REF
    assert second_again.referenced_object is env_second

    # Environments pointing to themselves keep their self-reference
    self_first = env_self_reference(env_first)
    assert self_first.info.type is RObjectType.REF
    assert self_first.referenced_object is env_first
    self_second = env_self_reference(env_second)
    assert self_second.info.type is RObjectType.REF
    assert self_second.referenced_object is env_second


def test_merge_with_certificate(input_paths: tuple[Path, Path]) -> None:
    """With a valid certificate both volumes share one environment."""
    output_path = input_paths[0].parent / "merged.rds"
    certificate = [[
        EnvironmentReference(file=0, reference=1),
        EnvironmentReference(file=1, reference=1),
    ]]
    merge_rds(input_paths, output_path, certificate=certificate,
              compression=None)

    parsed = rdata.parser.parse_file(output_path)
    first_volume, second_volume = parsed.object.value

    env_first = first_volume.value[0]
    assert env_first.info.type is RObjectType.ENV

    # Both volumes point to the same environment
    env_second = second_volume.value[0]
    assert env_second.info.type is RObjectType.REF
    assert env_second.referenced_object is env_first
    second_again = second_volume.value[1].value[0]
    assert second_again.info.type is RObjectType.REF
    assert second_again.referenced_object is env_first

    # The shared environment still points to itself
    self_first = env_self_reference(env_first)
    assert self_first.info.type is RObjectType.REF
    assert self_first.referenced_object is env_first


def test_merge_locked_mismatch(tmp_path: Path) -> None:
    """Environments with different locked status cannot be merged."""
    path_first = tmp_path / "first.rds"
    path_second = tmp_path / "second.rds"
    write_input(path_first, make_rdata(make_volume(make_env())))
    write_input(path_second, make_rdata(make_volume(make_env(locked=True))))

    certificate = [[
        EnvironmentReference(file=0, reference=1),
        EnvironmentReference(file=1, reference=1),
    ]]
    with pytest.raises(
        MergeError,
        match=r"(?i)file 0 reference 1 and file 1 reference 1.*locked",
    ):
        merge_rds(
            [path_first, path_second],
            tmp_path / "merged.rds",
            certificate=certificate,
        )


def test_merge_binding_mismatch(tmp_path: Path) -> None:
    """Environments with different actual bindings cannot be merged."""
    path_first = tmp_path / "first.rds"
    path_second = tmp_path / "second.rds"
    write_input(path_first, make_rdata(make_volume(make_env())))
    write_input(
        path_second,
        make_rdata(make_volume(
            make_env(extra_bindings=[(b"x", make_int(1))]),
        )),
    )

    certificate = [[
        EnvironmentReference(file=0, reference=1),
        EnvironmentReference(file=1, reference=1),
    ]]
    with pytest.raises(
        MergeError,
        match=r"(?i)file 0 reference 1 and file 1 reference 1",
    ):
        merge_rds(
            [path_first, path_second],
            tmp_path / "merged.rds",
            certificate=certificate,
        )


def test_merge_certificate_not_environment(
    input_paths: tuple[Path, Path],
) -> None:
    """Certificate entries must identify environments."""
    # Reference 2 of each volume is the 'self' symbol, not an environment
    certificate = [[
        EnvironmentReference(file=0, reference=2),
        EnvironmentReference(file=1, reference=2),
    ]]
    with pytest.raises(MergeError, match=r"(?i)does not identify"):
        merge_rds(
            input_paths,
            input_paths[0].parent / "merged.rds",
            certificate=certificate,
        )


def test_merge_certificate_out_of_range(
    input_paths: tuple[Path, Path],
) -> None:
    """Certificate reference numbers are only valid within their file."""
    certificate = [[
        EnvironmentReference(file=0, reference=1),
        EnvironmentReference(file=1, reference=99),
    ]]
    with pytest.raises(MergeError, match=r"(?i)does not identify"):
        merge_rds(
            input_paths,
            input_paths[0].parent / "merged.rds",
            certificate=certificate,
        )


def test_merge_readable_str(input_paths: tuple[Path, Path]) -> None:
    """The merged volume is readable without expanding self-pointers."""
    output_path = input_paths[0].parent / "merged.rds"
    certificate = [[
        EnvironmentReference(file=0, reference=1),
        EnvironmentReference(file=1, reference=1),
    ]]
    merge_rds(input_paths, output_path, certificate=certificate,
              compression=None)

    parsed = rdata.parser.parse_file(output_path)

    # The string representation terminates even with self-references
    text = str(parsed)
    assert "..." in text
    assert "ENV" in text


def test_merge_unsupported_type(tmp_path: Path) -> None:
    """Only lists, symbols, basic values and plain environments."""
    path_first = tmp_path / "first.rds"
    write_input(path_first, make_rdata(make_volume(make_env())))
    source_first = rdata.parser.parse_file(path_first)

    closure = RObject(
        info=make_info(RObjectType.CLO),
        value=(make_nilvalue(), make_nilvalue()),
        attributes=None,
    )
    source_second = make_rdata(closure)

    with pytest.raises(MergeError, match=r"(?i)unsupported object type"):
        merge_rdata([source_first, source_second])


def test_merge_inputs_not_mutated(input_paths: tuple[Path, Path]) -> None:
    """Merging does not modify the parsed input data."""
    sources = [
        rdata.parser.parse_file(path) for path in input_paths
    ]
    certificate = [[
        EnvironmentReference(file=0, reference=1),
        EnvironmentReference(file=1, reference=1),
    ]]
    merged = merge_rdata(sources, certificate=certificate)

    env_second = sources[1].object.value[0]
    assert env_second.info.type is RObjectType.ENV
    assert env_self_reference(env_second).referenced_object is env_second

    # The merged root lists the objects in input order
    assert len(merged.object.value) == len(sources)
    env_second_merged = merged.object.value[1].value[0]
    assert env_second_merged.info.type is RObjectType.REF
    assert (
        env_second_merged.referenced_object
        is merged.object.value[0].value[0]
    )
