# Copyright (c) 2013-2023, Freja Nordsiek
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are
# met:
#
# 1. Redistributions of source code must retain the above copyright
# notice, this list of conditions and the following disclaimer.
#
# 2. Redistributions in binary form must reproduce the above copyright
# notice, this list of conditions and the following disclaimer in the
# documentation and/or other materials provided with the distribution.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
# "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
# LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
# A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
# HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
# SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
# LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
# DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
# THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
# (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

import os.path
import tempfile

import h5py
import numpy as np
import pytest

import hdf5storage
from hdf5storage.charrange import (
    EFFECTIVE_LENGTHS_ATTRIBUTE,
    LOGICAL_AXES_ATTRIBUTE,
    ROW_ENCODINGS_ATTRIBUTE,
    char_range,
    char_ranges,
    write_char_matrix,
)

# The two row example: one row is a name with a character outside the
# Basic Multilingual Plane, and the other starts with that character,
# keeps a business null, and ends with a letter. A UTF-16 surrogate
# doublet must count as one logical character, so the second logical
# character of the first row is the whole doublet and of the second row
# is the business null.
DOUBLE_WIDE = "\U0002000b"
ROW_A = "测" + DOUBLE_WIDE + "A"
ROW_B = DOUBLE_WIDE + "\x00B"
ROWS = [ROW_A, ROW_B]
LENGTHS = [3, 3]


def write_rows(filename, encoding):
    write_char_matrix(
        filename,
        "/a",
        ROWS,
        encoding=encoding,
        effective_lengths=LENGTHS,
    )


@pytest.mark.parametrize("encoding", ["UTF-16", "UTF-32"])
def test_second_logical_character(encoding):
    with tempfile.TemporaryDirectory() as folder:
        filename = os.path.join(folder, "data.mat")
        write_rows(filename, encoding)
        result = char_range("/a", rows=[0, 1], columns=1, file=filename)

    assert list(result.text) == [DOUBLE_WIDE, "\x00"]
    assert result.width == (2 if encoding == "UTF-16" else 4)
    assert result.encodings == (encoding, encoding)
    assert result.effective_lengths.tolist() == LENGTHS
    assert result.logical_shape == (2, 3)
    assert result.logical_axes == (1, 2)


@pytest.mark.parametrize("encoding", ["UTF-16", "UTF-32"])
def test_reverse_row_order_keeps_character_order(encoding):
    with tempfile.TemporaryDirectory() as folder:
        filename = os.path.join(folder, "data.mat")
        write_rows(filename, encoding)
        reversed_rows = char_range(
            "/a",
            rows=slice(None, None, -1),
            columns=slice(1, 2),
            file=filename,
        )
        forward = char_range(
            "/a",
            rows=[0, 1],
            columns=slice(1, 2),
            file=filename,
        )

    assert np.array_equal(reversed_rows.rows, np.array([1, 0]))
    assert list(reversed_rows.text) == list(forward.text)[::-1]
    assert reversed_rows.cell_text[0, 0] == "\x00"
    assert reversed_rows.cell_text[1, 0] == DOUBLE_WIDE


@pytest.mark.parametrize("encoding", ["UTF-16", "UTF-32"])
def test_encodings_agree_on_logical_text(encoding):
    with tempfile.TemporaryDirectory() as folder:
        utf16_name = os.path.join(folder, "utf16.mat")
        utf32_name = os.path.join(folder, "utf32.mat")
        write_char_matrix(utf16_name, "/a", ROWS, encoding="UTF-16", effective_lengths=LENGTHS)
        write_char_matrix(utf32_name, "/a", ROWS, encoding="UTF-32", effective_lengths=LENGTHS)
        from_utf16 = char_range("/a", rows=[0, 1], columns=1, file=utf16_name)
        from_utf32 = char_range("/a", rows=[0, 1], columns=1, file=utf32_name)

    assert list(from_utf16.text) == list(from_utf32.text)
    assert from_utf16.cell_text.shape == from_utf32.cell_text.shape


@pytest.mark.parametrize("encoding", ["UTF-16", "UTF-32"])
def test_explicit_length_keeps_business_null(encoding):
    with tempfile.TemporaryDirectory() as folder:
        filename = os.path.join(folder, "data.mat")
        write_char_matrix(
            filename,
            "/a",
            ["测" + DOUBLE_WIDE + "A", DOUBLE_WIDE + "\x00"],
            encoding=encoding,
            effective_lengths=[3, 2],
        )
        result = char_range("/a", rows=1, columns=1, file=filename)

    assert result.text == "\x00"
    assert result.unit_intervals.tolist() == (
        [[2, 3]] if encoding == "UTF-16" else [[1, 2]]
    )
    assert result.effective_lengths.tolist() == [3, 2]


@pytest.mark.parametrize("encoding", ["UTF-16", "UTF-32"])
def test_missing_row_is_empty(encoding):
    with tempfile.TemporaryDirectory() as folder:
        filename = os.path.join(folder, "data.mat")
        write_rows(filename, encoding)
        result = char_range("/a", rows=2, columns=1, file=filename)

    assert result.text == ""
    assert result.unit_intervals.tolist() == [[0, 0]]


@pytest.mark.parametrize("encoding", ["UTF-16", "UTF-32"])
def test_read_returns_original_variable(encoding):
    with tempfile.TemporaryDirectory() as folder:
        filename = os.path.join(folder, "data.mat")
        write_rows(filename, encoding)
        result = char_range("/a", rows=1, columns=1, file=filename)
        plain = hdf5storage.read("/a", filename=filename, matlab_compatible=True)

    assert result.variable.shape == plain.shape
    assert np.array_equal(result.variable, plain)
    assert result.text == "\x00"


@pytest.mark.parametrize("encoding", ["UTF-16", "UTF-32"])
def test_string_attrs_are_archived(encoding):
    with tempfile.TemporaryDirectory() as folder:
        filename = os.path.join(folder, "data.mat")
        write_rows(filename, encoding)
        with h5py.File(filename, mode="r") as f:
            dset = f["/a"]
            assert dset.attrs["MATLAB_class"] == np.bytes_("char")
            assert int(dset.attrs["MATLAB_int_decode"]) == (2 if encoding == "UTF-16" else 4)
            assert dset.attrs[EFFECTIVE_LENGTHS_ATTRIBUTE].tolist() == LENGTHS
            assert dset.attrs[LOGICAL_AXES_ATTRIBUTE].tolist() == [1, 2]
            assert dset.attrs[ROW_ENCODINGS_ATTRIBUTE].tolist() == [
                dset.attrs["MATLAB_int_decode"]
            ] * 2


@pytest.mark.parametrize("encoding", ["UTF-16", "UTF-32"])
def test_char_ranges_multiple_requests(encoding):
    with tempfile.TemporaryDirectory() as folder:
        filename = os.path.join(folder, "data.mat")
        write_rows(filename, encoding)
        results = char_ranges(
            "/a",
            ranges=[(0, 1, 2), (1, 1, 2), {"rows": [1, 0], "columns": 1}],
            file=filename,
        )

    assert results[0].text == DOUBLE_WIDE
    assert results[1].text == "\x00"
    assert list(results[2].text) == ["\x00", DOUBLE_WIDE]


def test_native_string_array_layout():
    with tempfile.TemporaryDirectory() as folder:
        filename = os.path.join(folder, "data.mat")
        hdf5storage.write(
            np.array(ROWS, dtype="U3"),
            path="/a",
            filename=filename,
            matlab_compatible=True,
        )
        result = char_range("/a", rows=[1, 0], columns=1, file=filename)

        assert list(result.text) == ["\x00", DOUBLE_WIDE]


@pytest.mark.parametrize("encoding", ["UTF-16", "UTF-32"])
def test_matlab_indexes_are_one_based(encoding):
    with tempfile.TemporaryDirectory() as folder:
        filename = os.path.join(folder, "data.mat")
        write_rows(filename, encoding)
        result = char_range("/a", rows=[0, 1], columns=1, file=filename)

    assert result.rows.tolist() == [0, 1]
    assert result.columns == 1
    assert result.matlab_rows.tolist() == [1, 2]
    assert result.matlab_columns == 2


@pytest.mark.parametrize("encoding", ["UTF-16", "UTF-32"])
def test_plain_read_is_unchanged(encoding):
    with tempfile.TemporaryDirectory() as folder:
        filename = os.path.join(folder, "data.mat")
        write_rows(filename, encoding)
        whole = hdf5storage.read("/a", filename=filename, matlab_compatible=True)
        ranged = hdf5storage.read(
            "/a", rows=1, columns=1, filename=filename, matlab_compatible=True
        )

    assert isinstance(whole, np.ndarray)
    assert whole.tolist() == [[ROW_A], [ROW_B]]
    assert ranged.text == "\x00"
