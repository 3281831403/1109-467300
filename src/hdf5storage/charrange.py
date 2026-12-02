"""Read logical character ranges from MATLAB ``char`` data.

MATLAB stores ``char`` data as a two dimensional matrix of code units,
with the row axis last on disk because MATLAB compatibility transposes
arrays (:py:attr:`hdf5storage.Options.reverse_dimension_order`). The
code unit width is given by the ``MATLAB_int_decode`` Attribute: ``2``
for UTF-16 and ``4`` for UTF-32. A character outside the Basic
Multilingual Plane occupies a UTF-16 surrogate doublet of two code
units, so a logical character index is not a code unit index when the
data is UTF-16.

Ranges read by this module are ranges of logical characters. A
surrogate doublet always stays whole, and the code unit interval that
was actually read is reported along with the text. Each ``char``
Dataset also gets the effective character length of every logical row,
the MATLAB logical axes, and the code unit encoding archived next to
it so that ranges can be taken without rescanning the whole matrix.

"""

import collections.abc
import numbers
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

import h5py
import numpy as np

from . import pathesc

#: Number of effective characters (excluding trailing zero padding) of
#: each logical row of a ``char`` Dataset.
EFFECTIVE_LENGTHS_ATTRIBUTE = "MATLAB_char_effective_lengths"

#: Short alias kept for callers that inspect the archived character
#: count directly.
LENGTHS_ATTRIBUTE = "MATLAB_char_lengths"

#: MATLAB logical axes of a ``char`` Dataset. It is ``(1, 2)`` for a
#: matrix and ``(1,)`` for a row vector.
LOGICAL_AXES_ATTRIBUTE = "MATLAB_char_logical_axes"

#: Code unit width (``2`` or ``4``) of each logical row of a ``char``
#: Dataset, which records the encoding of each source object.
ROW_ENCODINGS_ATTRIBUTE = "MATLAB_char_row_encodings"

#: Code unit encoding of a ``char`` Dataset as text (``'UTF-16'`` or
#: ``'UTF-32'``).
ENCODING_ATTRIBUTE = "MATLAB_char_encoding"

#: Encoding names keyed by code unit width.
ENCODINGS: Dict[int, str] = {2: "UTF-16", 4: "UTF-32"}

#: Code unit widths keyed by encoding name.
WIDTHS: Dict[str, int] = {
    "UTF-16": 2,
    "UTF16": 2,
    "UTF-16LE": 2,
    "UTF-16BE": 2,
    "UTF-32": 4,
    "UTF32": 4,
    "UTF-32LE": 4,
    "UTF-32BE": 4,
}


def _width_from_encoding(encoding: str) -> int:
    """Get the code unit width of a supported encoding name."""
    if isinstance(encoding, bytes):
        encoding = encoding.decode()
    name = str(encoding).upper()
    if name not in WIDTHS:
        raise ValueError("encoding must be UTF-16 or UTF-32.")
    return WIDTHS[name]


def _decode_code_units(units: np.ndarray, width: int) -> str:
    """Decode a run of code units to text, keeping every code unit."""
    code_units = np.asarray(units, dtype=np.uint32)
    if len(code_units) == 0:
        return ""
    if width == 2:
        raw = code_units.astype("<u2").tobytes()
        return raw.decode("utf-16-le", errors="surrogatepass")
    if width == 4:
        raw = code_units.astype("<u4").tobytes()
        return raw.decode("utf-32-le", errors="surrogatepass")
    raise ValueError("width must be 2 or 4.")


def _char_starts(units: np.ndarray, width: int) -> np.ndarray:
    """Get the code unit offsets where each logical character starts.

    The returned array has one entry per character plus one entry for
    the end of the run, so ``len(starts) - 1`` is the number of logical
    characters. Lone surrogates count as one character rather than
    making the row undecodable.
    """
    code_units = np.asarray(units, dtype=np.uint32)
    if width == 2:
        starts: List[int] = []
        index = 0
        length = len(code_units)
        while index < length:
            starts.append(index)
            value = int(code_units[index])
            if (
                0xD800 <= value <= 0xDBFF
                and index + 1 < length
                and 0xDC00 <= int(code_units[index + 1]) <= 0xDFFF
            ):
                index += 2
            else:
                index += 1
        starts.append(length)
        return np.array(starts, dtype=np.int64)
    return np.arange(len(code_units) + 1, dtype=np.int64)


def _trim_padding(units: np.ndarray) -> np.ndarray:
    """Drop the trailing zero code units of a fixed width row.

    A zero in the middle of a row is business null text and is kept. A
    zero at the end may be padding. When the source has no explicit
    length the two cannot be told apart, so trailing zeros are treated
    as padding.
    """
    end = len(units)
    while end > 0 and int(units[end - 1]) == 0:
        end -= 1
    return np.asarray(units[:end], dtype=np.uint32)


def effective_length(units: np.ndarray, width: int) -> int:
    """Count the effective logical characters of one fixed width row."""
    trimmed = _trim_padding(np.asarray(units, dtype=np.uint32))
    return len(_char_starts(trimmed, width)) - 1


def decode_rows(
    units: np.ndarray,
    width: int,
    lengths: Optional[Sequence[int]] = None,
    row_axis: int = -1,
) -> List[str]:
    """Decode code unit rows by logical character count.

    `units` is an array holding logical rows of code units. When
    `lengths` is given it is the effective character count of each row,
    so trailing code units beyond that count (padding) are dropped while
    a business null inside the count is kept. When it is not given,
    trailing zero code units are treated as padding, which leaves a
    final business null ambiguous exactly as the source does.

    Parameters
    ----------
    units : numpy.ndarray
        Code unit array.
    width : int
        Code unit width, ``2`` or ``4``.
    lengths : sequence of int or None, optional
        Effective character count per row.
    row_axis : int, optional
        Axis holding the logical rows. ``-1`` (the default) uses the
        last axis. ``0`` uses the first axis.

    Returns
    -------
    strings : list of str
        One decoded string per row.

    """
    array = np.asarray(units)
    if array.ndim == 0:
        rows = [array.reshape(-1)]
    elif array.ndim == 1:
        rows = [array]
    else:
        axis = row_axis % array.ndim
        rows = [
            array[(slice(None),) * axis + (index,)].reshape(-1)
            for index in range(array.shape[axis])
        ]
    if lengths is not None and len(lengths) != len(rows):
        lengths = None
    strings: List[str] = []
    for index, row in enumerate(rows):
        starts = _char_starts(row, width)
        nchars = len(starts) - 1
        if lengths is None:
            length = effective_length(row, width)
        else:
            length = max(0, min(int(lengths[index]), nchars))
        strings.append(_decode_code_units(row[: starts[length]], width))
    return strings


def _row_units(dset: h5py.Dataset, row: int) -> np.ndarray:
    """Read the code units of one logical row of a ``char`` Dataset."""
    layout, nrows, row_width = _layout(dset)
    if row < 0:
        row += nrows
    if row < 0 or row >= nrows:
        return np.zeros((0,), dtype=np.uint32)
    if layout == "flat":
        flat = np.asarray(dset[...], dtype=np.uint32).reshape(-1, order="C")
        start = row * row_width
        return flat[start : start + row_width]
    if len(dset.shape) == 1:
        return np.atleast_1d(dset[...]).astype(np.uint32)
    units = np.asarray(dset[..., row], dtype=np.uint32)
    return units.reshape(-1, order="C")


def _layout(dset: h5py.Dataset) -> Tuple[str, int, int]:
    """Determine how the stored code units are laid out.

    Returns the layout kind, the number of logical rows, and the code
    unit width of a row. A Dataset written by this package for a one
    dimensional original has all rows concatenated along the flattened
    axes, while a true MATLAB character matrix has its row axis last on
    disk.
    """
    shape = tuple(dset.shape)
    if len(shape) == 0:
        return "flat", 1, 1
    pshape = _as_attribute_array(dset.attrs.get("Python.Shape"))
    # A one dimensional original is written along its only axis before
    # any transposition, so its strings are concatenated in the flattened
    # Dataset. A true matrix keeps its last axis as the logical row axis.
    if pshape is not None and len(pshape) == 1 and int(pshape[0]) > 0:
        total = int(np.prod(shape))
        nrows = int(pshape[0])
        if total % nrows == 0:
            return "flat", nrows, total // nrows
    if len(shape) == 1:
        return "flat", 1, shape[0]
    return "last", int(shape[-1]), int(shape[0])
    if len(shape) == 1:
        return "flat", 1, shape[0]
    return "last", int(shape[-1]), int(shape[0])


def _normalize_width_mapping(value: Any) -> Optional[np.ndarray]:
    """Convert an archived row encoding Attribute into widths."""
    if value is None:
        return None
    arr = np.atleast_1d(value)
    try:
        widths = np.array([int(x) for x in arr.ravel()], dtype=np.int64)
    except (TypeError, ValueError):
        try:
            widths = np.array(
                [_width_from_encoding(str(x)) for x in arr.ravel()],
                dtype=np.int64,
            )
        except ValueError:
            return None
    if np.any(~np.isin(widths, (2, 4))):
        return None
    return widths


class CharMatrix:
    """A logical character range read from a ``char`` Dataset.

    Instances are returned by :py:func:`char_range`,
    :py:func:`char_ranges`, :py:meth:`hdf5storage.File.char_range`, and
    :py:meth:`CharRangeReader.read`.

    .. versionadded:: 0.2

    Attributes
    ----------
    variable : str or numpy.ndarray of numpy.str\\_
        The original variable read the way :py:func:`hdf5storage.read`
        reads it. This is the full variable, not just the requested
        range.
    data : str or numpy.ndarray of numpy.str\\_
        Alias of `variable`.
    matrix : numpy.ndarray of numpy.object\\_
        The full logical character matrix, one character per element,
        shaped like `logical_shape`. Business nulls are kept as
        ``'\\x00'`` elements.
    strings : list of str
        The full text of each logical row up to its effective length.
    rows : int or slice or numpy.ndarray of numpy.int64
        The logical row indices that were read, zero based. A ``slice``
        is used for a contiguous increasing range, an ``int`` for a
        single row, and otherwise an ``int`` array. The order reflects
        the requested order, so a reversed request keeps reversed rows.
    columns : int or slice or numpy.ndarray of numpy.int64
        The logical column indices that were read, in the same forms and
        order as `rows`.
    matlab_rows : int or numpy.ndarray of numpy.int64
        The same as `rows` but one based, as MATLAB indexes logical axes.
    matlab_columns : int or numpy.ndarray of numpy.int64
        The same as `columns` but one based.
    text : str or numpy.ndarray of numpy.object\\_
        The requested text. A single row and single column selection
        gives a ``str``. A multiple row selection gives a one
        dimensional array with one string per row. A single row with
        several columns gives the concatenated string. A single column
        with several rows gives one character per row.
    cell_text : numpy.ndarray of numpy.object\\_
        The individual characters read, shaped ``(number of rows,
        number of columns)`` and in the requested order.
    unit_intervals : numpy.ndarray of numpy.int64
        For each read row, the half open ``[start, stop)`` code unit
        interval that was actually read, shaped ``(number of rows, 2)``.
        The interval starts and ends on a logical character boundary.
    units : numpy.ndarray of numpy.int64
        Alias of `unit_intervals`.
    cell_unit_intervals : numpy.ndarray of numpy.int64
        The code unit interval of each individual character, shaped
        ``(number of rows, number of columns, 2)``.
    effective_lengths : numpy.ndarray of numpy.int64
        The effective character count of every logical row of the full
        source, excluding trailing zero padding.
    logical_shape : tuple of int
        The logical ``(rows, columns)`` shape of the source.
    logical_axes : tuple of int
        The MATLAB logical axes of the source, either ``(1, 2)`` for a
        matrix or ``(1,)`` for a row vector.
    encodings : tuple of str
        The code unit encoding of each read row, in requested row order.
    encoding : str
        The encoding shared by the read rows. If they differ this is
        ``'mixed'``.
    width : int
        The code unit width of the source (``2`` or ``4``).
    path : str
        The path of the Dataset.

    See Also
    --------
    CharRangeReader
    char_range
    hdf5storage.read

    """

    def __init__(
        self: "CharMatrix",
        variable: Any,
        matrix: np.ndarray,
        strings: List[str],
        rows: Union[int, slice, np.ndarray],
        columns: Union[int, slice, np.ndarray],
        text: Union[str, np.ndarray],
        cell_text: np.ndarray,
        unit_intervals: np.ndarray,
        cell_unit_intervals: np.ndarray,
        effective_lengths: np.ndarray,
        logical_shape: Tuple[int, int],
        logical_axes: Tuple[int, ...],
        encodings: Tuple[str, ...],
        width: int,
        path: str,
        source_encodings: Optional[Tuple[str, ...]] = None,
    ) -> None:
        self.variable = variable
        self.data = variable
        self.matrix = matrix
        self.strings = strings
        self.rows = rows
        self.columns = columns
        self.text = text
        self.cell_text = cell_text
        self.unit_intervals = unit_intervals
        self.units = unit_intervals
        self.cell_unit_intervals = cell_unit_intervals
        self.effective_lengths = effective_lengths
        self.logical_shape = logical_shape
        self.logical_axes = logical_axes
        self.encodings = encodings
        self.source_encodings = (
            tuple(source_encodings) if source_encodings is not None else tuple(encodings)
        )
        unique = set(encodings)
        self.encoding = encodings[0] if len(unique) == 1 else "mixed"
        self.width = width
        self.path = path

    @property
    def original(self: "CharMatrix") -> Any:
        """Alias of `variable`."""
        return self.variable

    @property
    def logical_rows(self: "CharMatrix") -> Union[int, slice, np.ndarray]:
        """Alias of `rows` (zero based logical row indexes)."""
        return self.rows

    @property
    def logical_columns(self: "CharMatrix") -> Union[int, slice, np.ndarray]:
        """Alias of `columns` (zero based logical column indexes)."""
        return self.columns

    @property
    def row_indices(self: "CharMatrix") -> Union[int, slice, np.ndarray]:
        """Alias of `rows`."""
        return self.rows

    @property
    def column_indices(self: "CharMatrix") -> Union[int, slice, np.ndarray]:
        """Alias of `columns`."""
        return self.columns

    @property
    def matlab_rows(self: "CharMatrix") -> Union[int, np.ndarray]:
        """The one based MATLAB logical row indices."""
        return _add_one(self.rows)

    @property
    def matlab_columns(self: "CharMatrix") -> Union[int, np.ndarray]:
        """The one based MATLAB logical column indices."""
        return _add_one(self.columns)

    @property
    def char_lengths(self: "CharMatrix") -> np.ndarray:
        """Alias of `effective_lengths`."""
        return self.effective_lengths

    @property
    def read_intervals(self: "CharMatrix") -> np.ndarray:
        """Alias of `unit_intervals`."""
        return self.unit_intervals

    def as_dict(self: "CharMatrix") -> Dict[str, Any]:
        """Present the result as a mapping of field names to values."""
        return {
            "variable": self.variable,
            "original": self.original,
            "matrix": self.matrix,
            "strings": self.strings,
            "rows": self.rows,
            "columns": self.columns,
            "logical_rows": self.logical_rows,
            "logical_columns": self.logical_columns,
            "matlab_rows": self.matlab_rows,
            "matlab_columns": self.matlab_columns,
            "text": self.text,
            "cell_text": self.cell_text,
            "unit_intervals": self.unit_intervals,
            "units": self.unit_intervals,
            "cell_unit_intervals": self.cell_unit_intervals,
            "effective_lengths": self.effective_lengths,
            "char_lengths": self.char_lengths,
            "logical_shape": self.logical_shape,
            "logical_axes": self.logical_axes,
            "encodings": self.encodings,
            "source_encodings": self.source_encodings,
            "encoding": self.encoding,
            "width": self.width,
            "path": self.path,
        }

    def __getitem__(self: "CharMatrix", key: str) -> Any:
        """Get a result field by name."""
        if key not in self.as_dict():
            raise KeyError(key)
        return self.as_dict()[key]

    def __iter__(self: "CharMatrix") -> Any:
        """Iterate over the primary fields in order.

        The order is the original variable, logical rows, logical
        columns, text, and the code unit intervals that were read.
        """
        return iter(
            (
                self.variable,
                self.rows,
                self.columns,
                self.text,
                self.unit_intervals,
            )
        )

    def __len__(self: "CharMatrix") -> int:
        return 5

    def __repr__(self: "CharMatrix") -> str:
        return (
            f"CharMatrix(path={self.path!r}, encoding={self.encoding!r}, "
            f"rows={self.rows!r}, columns={self.columns!r}, text={self.text!r})"
        )


def _add_one(value: Union[int, slice, np.ndarray]) -> Union[int, np.ndarray]:
    """Add one to an index description for MATLAB indexing."""
    if isinstance(value, numbers.Integral):
        return int(value) + 1
    if isinstance(value, slice):
        start = value.start if value.start is not None else 0
        stop = value.stop if value.stop is not None else start
        step = value.step if value.step is not None else 1
        return np.arange(start, stop, step, dtype=np.int64) + 1
    return np.asarray(value, dtype=np.int64) + 1


def _indices_to_public(
    requested: Union[int, slice, Sequence[int]],
    selected: np.ndarray,
    length: int,
) -> Union[int, slice, np.ndarray]:
    """Describe selected indices in a stable public form."""
    if isinstance(requested, numbers.Integral):
        index = int(requested)
        if index < 0:
            index += length
        return index
    if isinstance(requested, slice):
        if (
            requested.step in (None, 1)
            and requested.start is not None
            and requested.stop is not None
        ):
            return slice(int(requested.start), int(requested.stop))
        if selected is not None and len(selected) > 0:
            return selected.astype(np.int64)
        return slice(0, 0)
    return np.asarray(selected, dtype=np.int64)


def _selected_indices(
    requested: Union[int, slice, Sequence[int]],
    length: int,
    name: str,
) -> Tuple[np.ndarray, np.ndarray]:
    """Resolve a request into selected indices and a validity mask."""
    if isinstance(requested, numbers.Integral):
        index = int(requested)
        if index < 0:
            index += length
        return (
            np.array([index], dtype=np.int64),
            np.array([0 <= index < length], dtype=bool),
        )
    if isinstance(requested, slice):
        available = np.arange(length, dtype=np.int64)
        selected = available[requested]
        return selected, np.ones(len(selected), dtype=bool)
    if isinstance(requested, (str, bytes)):
        raise TypeError(f"{name} must be an int, slice, or sequence of int.")
    try:
        raw = np.asarray(list(requested), dtype=np.int64)
    except (TypeError, ValueError):
        raise TypeError(f"{name} must be an int, slice, or sequence of int.")
    normalized = np.where(raw < 0, raw + length, raw)
    valid = (normalized >= 0) & (normalized < length)
    return normalized, valid


def _as_attribute_array(value: Any, dtype: Any = np.int64) -> Optional[np.ndarray]:
    """Convert an Attribute value to a one dimensional array."""
    if value is None:
        return None
    arr = np.atleast_1d(value)
    if arr.ndim == 0:
        arr = arr.reshape(1)
    try:
        return np.asarray(arr, dtype=dtype).ravel()
    except (TypeError, ValueError):
        return None


def _dataset_width(dset: h5py.Dataset) -> int:
    """Get the code unit width recorded on a ``char`` Dataset."""
    value = dset.attrs.get("MATLAB_int_decode")
    if isinstance(value, np.ndarray) and value.shape == ():
        value = value[()]
    if isinstance(value, numbers.Integral):
        width = int(value)
        if width in ENCODINGS:
            return width
    if dset.dtype.itemsize in ENCODINGS and dset.dtype.type in (np.uint16, np.uint32):
        return int(dset.dtype.itemsize)
    raise TypeError(dset.name + " is not a UTF-16 or UTF-32 char Dataset.")


def _matlab_class(dset: h5py.Dataset) -> Optional[str]:
    """Get the MATLAB class Attribute as text."""
    value = dset.attrs.get("MATLAB_class")
    if isinstance(value, bytes):
        return value.decode()
    if isinstance(value, np.bytes_):
        return value.decode()
    if isinstance(value, str):
        return value
    return None


def _logical_axes(dset: h5py.Dataset) -> Tuple[int, ...]:
    """Get the archived MATLAB logical axes or infer them."""
    value = _as_attribute_array(dset.attrs.get(LOGICAL_AXES_ATTRIBUTE))
    if value is not None and len(value) > 0:
        return tuple(int(x) for x in value)
    if len(dset.shape) >= 2:
        return (1, 2)
    return (1,)


def _effective_lengths(dset: h5py.Dataset, width: int, nrows: int) -> np.ndarray:
    """Get the effective character count of each logical row."""
    archived = _as_attribute_array(dset.attrs.get(EFFECTIVE_LENGTHS_ATTRIBUTE))
    if archived is not None and len(archived) == nrows:
        return np.maximum(archived, 0).astype(np.int64)
    if archived is not None and nrows > 0 and len(archived) > 0:
        # A flat layout has one archived length per original string.
        if _layout(dset)[0] == "flat":
            flat = np.asarray(dset[...], dtype=np.uint32).reshape(-1, order="C")
            row_width = len(flat) // len(archived)
            return np.array(
                [
                    effective_length(flat[row * row_width : (row + 1) * row_width], width)
                    for row in range(len(archived))
                ],
                dtype=np.int64,
            )
    archived = _as_attribute_array(dset.attrs.get(LENGTHS_ATTRIBUTE))
    if archived is not None and len(archived) == nrows:
        return np.maximum(archived, 0).astype(np.int64)
    return np.array(
        [effective_length(_row_units(dset, row), width) for row in range(nrows)],
        dtype=np.int64,
    )


def _row_encodings(dset: h5py.Dataset, width: int, nrows: int) -> Tuple[int, ...]:
    """Get the code unit width of each logical row."""
    value = _normalize_width_mapping(dset.attrs.get(ROW_ENCODINGS_ATTRIBUTE))
    if value is not None and len(value) == nrows:
        return tuple(int(x) for x in value)
    value = _as_attribute_array(dset.attrs.get(ENCODING_ATTRIBUTE), dtype=object)
    if value is not None and len(value) == nrows:
        return tuple(_width_from_encoding(str(x)) for x in value)
    return tuple(width for _ in range(nrows))


def _row_count(dset: h5py.Dataset) -> int:
    """Get the number of logical rows of a ``char`` Dataset."""
    archived = _as_attribute_array(dset.attrs.get(EFFECTIVE_LENGTHS_ATTRIBUTE))
    if archived is not None and len(archived) > 0:
        return len(archived)
    archived = _as_attribute_array(dset.attrs.get(LENGTHS_ATTRIBUTE))
    if archived is not None and len(archived) > 0:
        return len(archived)
    return _layout(dset)[1]


def _source_matrix(
    dset: h5py.Dataset,
    width: int,
    nrows: int,
    effective: np.ndarray,
    row_widths: Optional[Sequence[int]] = None,
) -> Tuple[np.ndarray, List[str]]:
    """Build the full logical character matrix and per-row strings."""
    ncols = int(effective.max()) if len(effective) else 0
    matrix = np.full((nrows, ncols), "", dtype=object)
    strings: List[str] = []
    for row in range(nrows):
        row_width = width if row_widths is None else int(row_widths[row])
        units = _row_units(dset, row)
        starts = _char_starts(units, row_width)
        nchars = len(starts) - 1
        length = max(0, min(int(effective[row]), nchars))
        strings.append(_decode_code_units(units[: starts[length]], row_width))
        for column in range(min(length, ncols)):
            matrix[row, column] = _decode_code_units(
                units[starts[column] : starts[column + 1]], row_width
            )
    return matrix, strings


class CharRangeReader:
    """Read logical character ranges from ``char`` Datasets.

    Instances are bound to an opened HDF5 file and the
    :py:class:`hdf5storage.Options` it was opened with. The usual way
    to get one is :py:attr:`hdf5storage.File.char_reader`, or
    :py:func:`char_range` for a file name.

    .. versionadded:: 0.2

    Parameters
    ----------
    file : h5py.File
        The opened file.
    options : hdf5storage.Options
        The options the file is opened with.

    Raises
    ------
    TypeError
        If an argument has the wrong type.

    See Also
    --------
    CharMatrix
    char_range

    """

    def __init__(self: "CharRangeReader", file: h5py.File, options: Any) -> None:
        if not isinstance(file, h5py.File):
            raise TypeError("file must be an h5py.File.")
        self._file = file
        self._options = options
        self._variable_cache: Dict[str, Any] = {}

    @property
    def file(self: "CharRangeReader") -> h5py.File:
        """The opened HDF5 file."""
        return self._file

    @property
    def options(self: "CharRangeReader") -> Any:
        """The options the file is opened with."""
        return self._options

    def dataset(self: "CharRangeReader", path: Any) -> h5py.Dataset:
        """Resolve `path` to a Dataset."""
        try:
            groupname, targetname = pathesc.process_path(path)
        except TypeError:
            raise TypeError("path must be a str, bytes, pathlib.PurePath, or Sequence.")
        group = self._file if not groupname else self._file.get(groupname)
        if group is None or not isinstance(group, h5py.Group):
            raise KeyError("Could not find the Group containing " + str(path) + ".")
        dset = group.get(targetname)
        if dset is None:
            raise KeyError("Could not find " + str(path) + ".")
        if not isinstance(dset, h5py.Dataset):
            raise TypeError(str(path) + " is not a Dataset.")
        return dset

    def char_dataset(self: "CharRangeReader", dset: h5py.Dataset) -> h5py.Dataset:
        """Validate that a Dataset holds logical ``char`` data."""
        width = _dataset_width(dset)
        matlab_class = _matlab_class(dset)
        if matlab_class != "char":
            if dset.dtype.type not in (np.uint8, np.uint16, np.uint32):
                raise TypeError(dset.name + " is not a MATLAB char Dataset.")
            if int(dset.dtype.itemsize) != width:
                raise TypeError(dset.name + " has an inconsistent code unit width.")
        if dset.dtype.type not in (np.uint16, np.uint32):
            raise TypeError(dset.name + " does not hold UTF-16 or UTF-32 code units.")
        if int(dset.dtype.itemsize) != width:
            raise TypeError(dset.name + " has an inconsistent code unit width.")
        return dset

    def _variable(self: "CharRangeReader", dset: h5py.Dataset) -> Any:
        """Read the full original variable using the normal marshaller."""
        name = dset.name
        if name in self._variable_cache:
            return self._variable_cache[name]
        from . import utilities

        wrapper = utilities.LowLevelFile(self._file, self._options)
        variable = wrapper.read_data(None, None, dsetgrp=dset)
        self._variable_cache[name] = variable
        return variable

    def read(
        self: "CharRangeReader",
        path: Any,
        rows: Union[int, slice, Sequence[int]] = slice(None),
        columns: Union[int, slice, Sequence[int]] = slice(None),
        variable: Any = None,
    ) -> CharMatrix:
        """Read one logical character range from a ``char`` Dataset.

        `rows` and `columns` are logical character indexes, zero based
        (negative indexes count from the end). A UTF-16 surrogate
        doublet occupies two code units but is a single logical
        character, and a range bound is never placed between its two
        code units. Range bounds that would fall inside a doublet are
        moved outwards to the nearest character boundary, so returned
        text always contains whole characters.

        A requested row or column that does not exist yields empty text
        and an empty code unit interval; it is never filled from a
        neighbouring row or column.

        Parameters
        ----------
        path : str or bytes or pathlib.PurePath or Sequence
            Path of the ``char`` Dataset. POSIX style ``str`` and
            ``bytes`` paths are assumed to be already escaped.
        rows : int or slice or sequence of int, optional
            Logical row indexes. An ``int`` selects one row. A
            ``sequence`` keeps its order, so reversing it reverses the
            returned rows without changing the character order inside
            each row.
        columns : int or slice or sequence of int, optional
            Logical column indexes, with the same rules as `rows`.
        variable : any, optional
            The already read full original variable. When omitted it is
            read with the normal marshaller.

        Returns
        -------
        result : CharMatrix
            The full original variable, selected logical rows and
            columns, text, and the code unit intervals that were read.

        Raises
        ------
        TypeError
            If `path` or a range is invalid, or the Dataset is not a
            ``char`` Dataset.
        KeyError
            If `path` cannot be found.

        See Also
        --------
        CharMatrix
        read_ranges

        """
        dset = self.char_dataset(self.dataset(path))
        width = _dataset_width(dset)
        nrows = _row_count(dset)
        effective = _effective_lengths(dset, width, nrows)
        row_widths = _row_encodings(dset, width, nrows)
        ncols = int(effective.max()) if len(effective) else 0

        selected_rows, rows_valid = _selected_indices(rows, nrows, "rows")
        selected_columns, columns_valid = _selected_indices(columns, ncols, "columns")

        if variable is None:
            variable = self._variable(dset)
        matrix, strings = _source_matrix(
            dset, width, nrows, effective, row_widths=row_widths
        )
        encodings = tuple(
            ENCODINGS[row_widths[int(row)]]
            for row, valid in zip(selected_rows, rows_valid)
            if valid
        )

        cell_text = np.full((len(selected_rows), len(selected_columns)), "", dtype=object)
        cell_intervals = np.zeros((len(selected_rows), len(selected_columns), 2), np.int64)
        unit_intervals = np.zeros((len(selected_rows), 2), np.int64)

        # Only read the requested rows. A row that is cached carries its
        # units and character starts so a contiguous run of columns does
        # not decode more than it has to.
        unit_cache: Dict[int, Tuple[np.ndarray, np.ndarray]] = {}
        for i, (row, row_valid) in enumerate(zip(selected_rows, rows_valid)):
            if not row_valid:
                continue
            row_index = int(row)
            row_width = int(row_widths[row_index])
            if row_index not in unit_cache:
                units = _row_units(dset, row_index)
                unit_cache[row_index] = (units, _char_starts(units, row_width))
            units, starts = unit_cache[row_index]
            nchars = len(starts) - 1
            row_effective = max(0, min(int(effective[row_index]), nchars))
            row_start: Optional[int] = None
            row_stop: Optional[int] = None
            for j, (column, column_valid) in enumerate(
                zip(selected_columns, columns_valid)
            ):
                if not column_valid:
                    continue
                column_index = int(column)
                if column_index < 0 or column_index >= row_effective:
                    continue
                start = int(starts[column_index])
                stop = int(starts[column_index + 1])
                cell_text[i, j] = _decode_code_units(units[start:stop], row_width)
                cell_intervals[i, j] = (start, stop)
                row_start = start if row_start is None else min(row_start, start)
                row_stop = stop if row_stop is None else max(row_stop, stop)
            if row_start is not None and row_stop is not None:
                unit_intervals[i] = (row_start, row_stop)

        text = _build_text(cell_text, rows, columns)
        public_rows = _indices_to_public(rows, selected_rows, nrows)
        public_columns = _indices_to_public(columns, selected_columns, ncols)

        return CharMatrix(
            variable=variable,
            matrix=matrix,
            strings=strings,
            rows=public_rows,
            columns=public_columns,
            text=text,
            cell_text=cell_text,
            unit_intervals=unit_intervals,
            cell_unit_intervals=cell_intervals,
            effective_lengths=effective,
            logical_shape=(nrows, ncols),
            logical_axes=_logical_axes(dset),
            encodings=encodings,
            width=width,
            path=dset.name,
            source_encodings=tuple(ENCODINGS[x] for x in row_widths),
        )

    def read_ranges(
        self: "CharRangeReader",
        path: Any,
        ranges: Iterable[Any],
    ) -> List[CharMatrix]:
        """Read several logical character ranges in one call.

        Each element of `ranges` can be a mapping with ``'rows'`` and/or
        ``'columns'`` keys, a ``(rows, columns)`` pair, or a
        ``(row, column_start, column_stop)`` triple for one row.

        Parameters
        ----------
        path : str or bytes or pathlib.PurePath or Sequence
            Path of the ``char`` Dataset.
        ranges : iterable
            The ranges to read, in the order they should be returned.

        Returns
        -------
        results : list of CharMatrix
            One result per range.

        See Also
        --------
        read
        char_ranges

        """
        parsed = [_parse_range(item) for item in ranges]
        variable = self._variable(self.char_dataset(self.dataset(path)))
        return [
            self.read(
                path,
                rows=rows,
                columns=columns,
                variable=variable,
            )
            for rows, columns in parsed
        ]

    def read_units(
        self: "CharRangeReader",
        path: Any,
        row: Union[int, slice, Sequence[int]] = slice(None),
        unit_start: int = 0,
        unit_stop: Optional[int] = None,
    ) -> List[str]:
        """Read rows by raw code unit interval without splitting doublets.

        This is a lower level helper for callers that hold code unit
        intervals from an earlier call. Each interval is widened to
        whole logical characters before it is decoded.
        """
        dset = self.char_dataset(self.dataset(path))
        width = _dataset_width(dset)
        nrows = _row_count(dset)
        selected, valid = _selected_indices(row, nrows, "row")
        result: List[str] = []
        for index, row_valid in zip(selected, valid):
            if not row_valid:
                result.append("")
                continue
            units = _row_units(dset, int(index))
            starts = _char_starts(units, width)
            stop = len(units) if unit_stop is None else unit_stop
            first = int(starts[np.searchsorted(starts, max(unit_start, 0), "right") - 1])
            last = int(starts[np.searchsorted(starts, min(stop, len(units)), "left")])
            result.append(_decode_code_units(units[first:last], width))
        return result


def _build_text(
    cell_text: np.ndarray,
    rows: Any,
    columns: Any,
) -> Union[str, np.ndarray]:
    """Assemble the requested text from individual characters."""
    single_row = isinstance(rows, numbers.Integral)
    single_column = isinstance(columns, numbers.Integral)
    if single_row and single_column:
        return str(cell_text[0, 0])
    if single_row:
        return "".join(str(x) for x in cell_text[0])
    if single_column:
        return np.array([str(x[0]) for x in cell_text], dtype=object)
    return np.array(
        ["".join(str(x) for x in row) for row in cell_text],
        dtype=object,
    )


def _parse_range(item: Any) -> Tuple[Any, Any]:
    """Normalize one range description."""
    if isinstance(item, collections.abc.Mapping):
        return item.get("rows", slice(None)), item.get("columns", slice(None))
    if isinstance(item, (tuple, list)):
        if len(item) == 2:
            return item[0], item[1]
        if len(item) == 3:
            return item[0], slice(item[1], item[2])
    raise TypeError(
        "Each range must be a mapping, a (rows, columns) pair, or a "
        "(row, column_start, column_stop) triple."
    )


class CharRangeSpec:
    """Description of one logical character range.

    .. versionadded:: 0.2

    Parameters
    ----------
    rows : int or slice or sequence of int, optional
        Logical row indexes.
    columns : int or slice or sequence of int, optional
        Logical column indexes.

    See Also
    --------
    char_ranges
    """

    def __init__(
        self: "CharRangeSpec",
        rows: Union[int, slice, Sequence[int]] = slice(None),
        columns: Union[int, slice, Sequence[int]] = slice(None),
    ) -> None:
        self.rows = rows
        self.columns = columns


def char_range(
    path: Any = "/",
    rows: Union[int, slice, Sequence[int]] = slice(None),
    columns: Union[int, slice, Sequence[int]] = slice(None),
    file: Any = "data.h5",
    variable: Any = None,
    **keywords: Any,
) -> CharMatrix:
    """Read one logical character range from a ``char`` variable.

    This is the file level convenience function for
    :py:meth:`CharRangeReader.read`.

    .. versionadded:: 0.2

    Parameters
    ----------
    path : str or bytes or pathlib.PurePath or Sequence, optional
        Path of the ``char`` Dataset. The default is ``'/'``.
    rows : int or slice or sequence of int, optional
        Logical row indexes.
    columns : int or slice or sequence of int, optional
        Logical column indexes.
    file : str or h5py.File or hdf5storage.File, optional
        File name, opened ``h5py.File``, or opened
        :py:class:`hdf5storage.File`. The default is ``'data.h5'``.
        `filename` may be used in its place.
    variable : any, optional
        The already read full original variable.
    **keywords :
        Extra arguments used when opening a file.

    Returns
    -------
    result : CharMatrix
        The read range.

    Raises
    ------
    TypeError
        If an argument has the wrong type or the Dataset is not a
        ``char`` Dataset.
    KeyError
        If `path` cannot be found.
    OSError
        If the file cannot be opened.

    See Also
    --------
    CharRangeReader
    char_ranges
    hdf5storage.read

    """
    import hdf5storage

    filename = keywords.pop("filename", None)
    if filename is not None:
        file = filename

    if isinstance(file, hdf5storage.File):
        return file.char_range(
            path, rows=rows, columns=columns, variable=variable
        )
    if isinstance(file, h5py.File):
        options = keywords.pop("options", None)
        if options is None:
            options = hdf5storage.Options(**keywords)
        reader = CharRangeReader(file, options)
        return reader.read(path, rows=rows, columns=columns, variable=variable)
    if not isinstance(file, str):
        raise TypeError("file must be a str, h5py.File, or hdf5storage.File.")
    options = keywords.pop("options", None)
    reader_keywords = {}
    if options is None:
        reader_keywords = dict(keywords)
    with hdf5storage.File(
        file, writable=False, options=options, **reader_keywords
    ) as opened:
        return opened.char_range(
            path, rows=rows, columns=columns, variable=variable
        )


def char_ranges(
    path: Any = "/",
    ranges: Optional[Iterable[Any]] = None,
    file: Any = "data.h5",
    **keywords: Any,
) -> List[CharMatrix]:
    """Read several logical character ranges from a ``char`` variable.

    Each element of `ranges` may be a :py:class:`CharRangeSpec`, a
    mapping with ``'rows'`` and/or ``'columns'`` keys, a
    ``(rows, columns)`` pair, or a ``(row, column_start, column_stop)``
    triple.

    .. versionadded:: 0.2

    Parameters
    ----------
    path : str or bytes or pathlib.PurePath or Sequence, optional
        Path of the ``char`` Dataset. The default is ``'/'``.
    ranges : iterable, optional
        The ranges to read. When omitted, no ranges are read.
    file : str or h5py.File or hdf5storage.File, optional
        File name, opened ``h5py.File``, or opened
        :py:class:`hdf5storage.File`. The default is ``'data.h5'``.
    **keywords :
        Extra arguments used when opening a file.

    Returns
    -------
    results : list of CharMatrix
        One result per range, in the requested order.

    See Also
    --------
    char_range
    CharRangeReader.read_ranges

    """
    import hdf5storage

    filename = keywords.pop("filename", None)
    if filename is not None:
        file = filename
    if ranges is None:
        ranges = []
    if isinstance(file, hdf5storage.File):
        return file.char_ranges(path, ranges)
    if isinstance(file, h5py.File):
        options = keywords.pop("options", None)
        if options is None:
            options = hdf5storage.Options(**keywords)
        return CharRangeReader(file, options).read_ranges(path, ranges)
    if not isinstance(file, str):
        raise TypeError("file must be a str, h5py.File, or hdf5storage.File.")
    options = keywords.pop("options", None)
    reader_keywords = dict(keywords) if options is None else {}
    with hdf5storage.File(
        file, writable=False, options=options, **reader_keywords
    ) as opened:
        return opened.char_ranges(path, ranges)


def write_char_matrix(
    file: Any,
    path: Any,
    text: Union[str, Sequence[str]],
    encoding: str = "UTF-16",
    effective_lengths: Optional[Sequence[int]] = None,
    logical_axes: Optional[Sequence[int]] = None,
) -> h5py.Dataset:
    """Write a MATLAB ``char`` matrix with its character metadata.

    The matrix is stored the way MATLAB expects: the row axis is last
    on disk and the code unit width is recorded in
    ``MATLAB_int_decode``. The effective character count, logical axes,
    and row encoding are archived as Attributes, so the same fixture
    can be written in UTF-16 and UTF-32 and read back identically at
    the logical character level.

    .. versionadded:: 0.2

    Parameters
    ----------
    file : str or h5py.File or hdf5storage.File
        File name, opened ``h5py.File``, or opened
        :py:class:`hdf5storage.File`.
    path : str or bytes or pathlib.PurePath or Sequence
        Path to write. Plain ``str`` and ``bytes`` paths are used as is;
        separated paths have each part escaped.
    text : str or sequence of str
        One row per string.
    encoding : str, optional
        ``'UTF-16'`` (default) or ``'UTF-32'``.
    effective_lengths : sequence of int or None, optional
        Effective character count per row, or ``None`` to count the
        decoded text. A row that ends in a business null can use this
        to keep that null from being mistaken for padding.
    logical_axes : sequence of int or None, optional
        MATLAB logical axes to archive. The default is ``(1, 2)`` for
        more than one row or for an explicit length row, and ``(1,)``
        for a single row.

    Returns
    -------
    dset : h5py.Dataset
        The Dataset that was written.

    Raises
    ------
    TypeError
        If an argument has the wrong type.
    ValueError
        If `encoding` is unsupported or the input rows are not
        consistent with `effective_lengths`.

    See Also
    --------
    char_range
    char_ranges

    """
    import hdf5storage

    width = _width_from_encoding(encoding)

    if isinstance(text, str):
        rows = [text]
    else:
        rows = []
        for row in text:
            if isinstance(row, str):
                rows.append(row)
            elif isinstance(row, collections.abc.Sequence) and not isinstance(
                row, (bytes, bytearray)
            ):
                if not all(isinstance(x, str) for x in row):
                    raise TypeError("text rows must be str.")
                rows.append("".join(row))
            else:
                raise TypeError("text must be a str or a sequence of str.")

    byte_encoding = "utf-16-le" if width == 2 else "utf-32-le"
    unit_dtype: Any = "<u2" if width == 2 else "<u4"
    encoded_rows = [
        np.frombuffer(row.encode(byte_encoding, errors="surrogatepass"), dtype=unit_dtype)
        for row in rows
    ]
    unit_counts = [len(row) for row in encoded_rows]
    if effective_lengths is None:
        effective = [
            effective_length(np.asarray(row, dtype=np.uint32), width)
            for row in encoded_rows
        ]
        # With no explicit length, trailing zero code units are
        # ambiguous. Strip them so the stored width is the decoded width.
        stored = [int(np.trim_zeros(np.asarray(row), "b").size) for row in encoded_rows]
    else:
        effective = [int(x) for x in effective_lengths]
        if len(effective) != len(rows):
            raise ValueError("effective_lengths must have one entry per row.")
        for length, row in zip(effective, encoded_rows):
            if length < 0:
                raise ValueError("effective_lengths must not be negative.")
            raw_length = len(_char_starts(np.asarray(row, dtype=np.uint32), width)) - 1
            if length > raw_length:
                raise ValueError("An effective length exceeds its row text.")
        stored = unit_counts
    columns = max(stored, default=0)
    # MATLAB stores the row axis last.
    units = np.zeros((columns, len(rows)), dtype=unit_dtype)
    for index, (row, count) in enumerate(zip(encoded_rows, stored)):
        units[:count, index] = row[:count]

    if logical_axes is None:
        logical_axes = (1, 2) if len(rows) != 1 or effective_lengths is not None else (1,)
    axes = tuple(int(x) for x in logical_axes)

    def write(dset_group: h5py.Group) -> h5py.Dataset:
        if str(path) in dset_group:
            del dset_group[str(path)]
        dset = dset_group.create_dataset(str(path), data=units)
        dset.attrs["MATLAB_class"] = np.bytes_("char")
        dset.attrs["MATLAB_int_decode"] = np.int64(width)
        dset.attrs[EFFECTIVE_LENGTHS_ATTRIBUTE] = np.array(effective, dtype=np.int64)
        dset.attrs[LENGTHS_ATTRIBUTE] = np.array(effective, dtype=np.int64)
        dset.attrs[LOGICAL_AXES_ATTRIBUTE] = np.array(axes, dtype=np.int64)
        dset.attrs[ROW_ENCODINGS_ATTRIBUTE] = np.array(
            [width] * len(rows), dtype=np.int64
        )
        dset.attrs[ENCODING_ATTRIBUTE] = np.array(
            [ENCODINGS[width]] * len(rows), dtype=object
        )
        return dset

    if isinstance(file, hdf5storage.File):
        with file._lock:
            if file._file is None:
                raise OSError("File is closed.")
            return write(file._file)
    if isinstance(file, h5py.File):
        return write(file)
    if not isinstance(file, str):
        raise TypeError("file must be a str, h5py.File, or hdf5storage.File.")
    with h5py.File(file, mode="a") as opened:
        return write(opened)


# Aliases that read naturally for callers coming from the read side.
read_char_range = char_range
read_char_ranges = char_ranges
