"""Minimal, dependency-light reader for real ``.npy`` headers.

Only the header block is parsed; the payload is never loaded.  The parser
supports NPY format versions 1.0 (uint16 header length, latin-1), 2.0 and
3.0 (uint32 header length; 3.0 uses utf-8), matching the header variants
used by :mod:`npy_append_array.format`.
"""

from __future__ import annotations

import ast
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.lib.format import descr_to_dtype

NPY_MAGIC = b"\x93NUMPY"

_HEADER_LENGTH_STRUCT = {
    (1, 0): ("<H", "latin1", 2),
    (2, 0): ("<I", "latin1", 4),
    (3, 0): ("<I", "utf-8", 4),
}


@dataclass(frozen=True)
class NpyHeader:
    """Parsed NPY header plus the byte offset of the payload."""

    path: str | None
    version: tuple[int, int]
    shape: tuple[int, ...]
    fortran_order: bool
    dtype: np.dtype
    itemsize: int
    header_length_field: int
    data_offset: int
    header_block_size: int
    header_text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "version": list(self.version),
            "shape": list(self.shape),
            "fortran_order": self.fortran_order,
            "descr": self.dtype.str,
            "itemsize": self.itemsize,
            "header_length_field": self.header_length_field,
            "data_offset": self.data_offset,
            "header_block_size": self.header_block_size,
        }


def read_npy_header(path: str | Path) -> NpyHeader:
    """Read and parse the NPY header of ``path`` without reading data."""

    path = Path(path)
    with path.open("rb") as fp:
        magic = fp.read(len(NPY_MAGIC))
        if magic != NPY_MAGIC:
            raise ValueError(f"{path}: not an NPY file (bad magic {magic!r})")

        version_bytes = fp.read(2)
        if len(version_bytes) != 2:
            raise ValueError(f"{path}: truncated NPY version")
        version = (version_bytes[0], version_bytes[1])

        try:
            length_fmt, encoding, length_prefix = _HEADER_LENGTH_STRUCT[version]
        except KeyError as exc:  # pragma: no cover - defensive
            raise ValueError(f"{path}: unsupported NPY version {version}") from exc

        (header_length,) = struct.unpack(length_fmt, fp.read(struct.calcsize(length_fmt)))
        header_bytes = fp.read(header_length)
        if len(header_bytes) != header_length:
            raise ValueError(
                f"{path}: truncated header: expected {header_length} bytes, "
                f"got {len(header_bytes)}"
            )
        header_text = header_bytes.decode(encoding)

    try:
        header_dict = ast.literal_eval(header_text)
    except (SyntaxError, ValueError) as exc:
        raise ValueError(f"{path}: cannot parse NPY header literal: {exc}") from exc

    if not isinstance(header_dict, dict):
        raise ValueError(f"{path}: header is not a dict: {type(header_dict)!r}")

    shape = header_dict.get("shape")
    fortran_order = header_dict.get("fortran_order")
    descr = header_dict.get("descr")
    if not isinstance(shape, tuple) or not all(isinstance(x, int) for x in shape):
        raise ValueError(f"{path}: invalid shape in header: {shape!r}")
    if not isinstance(fortran_order, bool):
        raise ValueError(f"{path}: invalid fortran_order in header: {fortran_order!r}")
    dtype = descr_to_dtype(descr)

    data_offset = len(NPY_MAGIC) + 2 + length_prefix + header_length
    return NpyHeader(
        path=str(path),
        version=version,
        shape=tuple(int(x) for x in shape),
        fortran_order=fortran_order,
        dtype=dtype,
        itemsize=int(dtype.itemsize),
        header_length_field=header_length,
        data_offset=data_offset,
        header_block_size=data_offset,
        header_text=header_text,
    )


def read_element_at(
    path: str | Path,
    data_offset: int,
    element_index: int,
    dtype: np.dtype,
) -> int | float | bytes | None:
    """Read one scalar element at ``data_offset + element_index*itemsize``.

    Returns ``None`` when the file does not contain that byte range (e.g. a
    header-only large-header artifact).
    """

    path = Path(path)
    byte_offset = data_offset + element_index * dtype.itemsize
    try:
        file_size = path.stat().st_size
    except OSError:
        return None
    if byte_offset < 0 or byte_offset + dtype.itemsize > file_size:
        return None
    try:
        with path.open("rb") as fp:
            fp.seek(byte_offset)
            raw = fp.read(dtype.itemsize)
    except (OSError, OverflowError, ValueError):
        return None
    if len(raw) != dtype.itemsize:
        return None
    return np.frombuffer(raw, dtype=dtype)[0].item()


def read_raw_bytes_at(
    path: str | Path, byte_offset: int, length: int
) -> bytes | None:
    """Read ``length`` raw bytes at an absolute file offset."""

    with Path(path).open("rb") as fp:
        fp.seek(byte_offset)
        raw = fp.read(length)
    return raw if len(raw) == length else None
