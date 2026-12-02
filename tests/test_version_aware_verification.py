# Copyright (c) 2023, Freja Nordsiek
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

"""Tests for format-version aware read verification."""

import os.path
import tempfile

import h5py
import numpy as np
import pytest

import hdf5storage
from hdf5storage import Marshallers
from hdf5storage.Marshallers import (
    FORMAT_VERSION_ATTRIBUTE,
    METHOD_READ,
    METHOD_READ_APPROXIMATE,
    READ_MODE_BROWSE,
    READ_MODE_EXACT,
    STATE_UNVERIFIED,
    STATE_VERIFIED,
)
from hdf5storage.verification import verify_read

TYPE_STRING = "instrument.SensorTrace"
MISSING_MODULE = "sensor_trace_module_that_is_not_installed"

V2_FIRST = "/v2_first"
V1_MIDDLE = "/v1_middle"
V2_THIRD = "/v2_third"
NO_VERSION = "/no_version"
FORWARD_ORDER = (V2_FIRST, V1_MIDDLE, V2_THIRD)
REVERSE_ORDER = (V2_THIRD, V1_MIDDLE, V2_FIRST)


class SensorTraceV2ExactMarshaller(Marshallers.TypeMarshaller):
    """Reader A: approved for exact v2 reads, all modules present."""

    def __init__(self) -> None:
        Marshallers.TypeMarshaller.__init__(self)
        self.types = (TYPE_STRING,)
        self.python_type_strings = (TYPE_STRING,)
        self.matlab_classes = ()
        self.format_version_readers = {"v2": READ_MODE_EXACT}
        self.update_type_lookups()

    def read(self, f, dsetgrp, attributes):
        return {
            "samples": dsetgrp["samples"][()],
            "declarations": dsetgrp["declarations"][()],
        }

    def read_approximate(self, f, dsetgrp, attributes):
        return {"approximate": True, "samples": dsetgrp["samples"][()]}


class SensorTraceV1ExactMarshaller(Marshallers.TypeMarshaller):
    """Reader B: approved for exact v1 reads, but its module is missing."""

    def __init__(self) -> None:
        Marshallers.TypeMarshaller.__init__(self)
        self.required_parent_modules = (MISSING_MODULE,)
        self.required_modules = (MISSING_MODULE,)
        self.types = (TYPE_STRING,)
        self.python_type_strings = (TYPE_STRING,)
        self.matlab_classes = ()
        self.format_version_readers = {"v1": READ_MODE_EXACT}
        self.update_type_lookups()

    def read(self, f, dsetgrp, attributes):
        raise RuntimeError("exact v1 reader must never run without its module")

    def read_approximate(self, f, dsetgrp, attributes):
        # Only the segmented averages are visible without the module.
        return np.asarray(dsetgrp[()])


class SensorTraceV2BrowseMarshaller(Marshallers.TypeMarshaller):
    """Reader C: only approved for browsing v2 data."""

    def __init__(self) -> None:
        Marshallers.TypeMarshaller.__init__(self)
        self.types = (TYPE_STRING,)
        self.python_type_strings = (TYPE_STRING,)
        self.matlab_classes = ()
        self.format_version_readers = {"v2": READ_MODE_BROWSE}
        self.update_type_lookups()

    def read(self, f, dsetgrp, attributes):
        return {
            "samples": dsetgrp["samples"][()],
            "declarations": dsetgrp["declarations"][()],
        }

    def read_approximate(self, f, dsetgrp, attributes):
        return {"browse_only": True, "samples": dsetgrp["samples"][()]}


@pytest.fixture
def archive_and_collection():
    samples = np.arange(12.0)
    declarations = np.array(["calibrated", "sealed"], dtype="S")
    averages = np.array([2.0, 5.0, 8.0, 11.0])

    with tempfile.TemporaryDirectory() as folder:
        filename = os.path.join(folder, "sensor_trace_batch.h5")
        with h5py.File(filename, mode="w") as f:
            for name in (V2_FIRST, V2_THIRD):
                grp = f.create_group(name)
                grp.create_dataset("samples", data=samples)
                grp.create_dataset("declarations", data=declarations)
                grp.attrs.create("Python.Type", TYPE_STRING.encode())
                grp.attrs.create(FORMAT_VERSION_ATTRIBUTE, b"v2")

            dset = f.create_dataset(V1_MIDDLE, data=averages)
            dset.attrs.create("Python.Type", TYPE_STRING.encode())
            dset.attrs.create(FORMAT_VERSION_ATTRIBUTE, b"v1")

            no_version = f.create_dataset(
                NO_VERSION,
                data=np.int64([1]),
            )
            no_version.attrs.create("Python.Type", TYPE_STRING.encode())

        collection = hdf5storage.MarshallerCollection(
            marshallers=(
                SensorTraceV2ExactMarshaller(),
                SensorTraceV1ExactMarshaller(),
                SensorTraceV2BrowseMarshaller(),
            ),
        )
        options = hdf5storage.Options(
            matlab_compatible=False,
            marshaller_collection=collection,
        )
        yield filename, options, samples, declarations, averages


def _by_path(receipts):
    return {r.path: r for r in receipts}


def test_query_requires_declared_format_version(archive_and_collection):
    _, options, _, _, _ = archive_and_collection
    mc = options.marshaller_collection
    # An undeclared version has no approved reader at all.
    assert mc.query_versioned_marshaller(TYPE_STRING, "v9", READ_MODE_EXACT) == (
        None,
        False,
        READ_MODE_EXACT,
    )


def test_query_invalid_read_mode(archive_and_collection):
    _, options, _, _, _ = archive_and_collection
    with pytest.raises(ValueError):
        options.marshaller_collection.query_versioned_marshaller(
            TYPE_STRING,
            "v2",
            "peek",
        )


def test_exact_mode_v2_verified_through_exact_reader(archive_and_collection):
    filename, options, samples, declarations, _ = archive_and_collection
    receipt = verify_read(filename, V2_FIRST, options=options)
    assert receipt.format_version == "v2"
    assert receipt.type_string == TYPE_STRING
    assert receipt.verification_state == STATE_VERIFIED
    assert receipt.read_mode == READ_MODE_EXACT
    assert receipt.read_method == METHOD_READ
    assert receipt.marshaller == "SensorTraceV2ExactMarshaller"
    assert receipt.missing_capability is None
    np.testing.assert_array_equal(receipt.data["samples"], samples)
    np.testing.assert_array_equal(receipt.data["declarations"], declarations)


def test_exact_mode_v1_stops_at_missing_capability(archive_and_collection):
    filename, options, _, _, _ = archive_and_collection
    receipt = verify_read(filename, V1_MIDDLE, options=options)
    assert receipt.format_version == "v1"
    assert receipt.verification_state == STATE_UNVERIFIED
    assert receipt.read_mode == READ_MODE_EXACT
    assert receipt.read_method is None
    assert receipt.data is None
    assert receipt.marshaller == "SensorTraceV1ExactMarshaller"
    assert MISSING_MODULE in receipt.missing_capability
    # The averages must not have been handed out as an accepted value.
    assert receipt.data is None


def test_browse_mode_v1_returns_averages_unverified(archive_and_collection):
    filename, options, _, _, averages = archive_and_collection
    receipt = verify_read(filename, V1_MIDDLE, options=options, browse_only=True)
    assert receipt.verification_state == STATE_UNVERIFIED
    assert receipt.read_mode == READ_MODE_BROWSE
    assert receipt.read_method == METHOD_READ_APPROXIMATE
    assert receipt.marshaller == "SensorTraceV1ExactMarshaller"
    np.testing.assert_array_equal(receipt.data, averages)
    assert receipt.missing_capability is not None


def test_browse_mode_v2_uses_browse_only_reader(archive_and_collection):
    filename, options, samples, _, _ = archive_and_collection
    receipt = verify_read(filename, V2_FIRST, options=options, browse_only=True)
    assert receipt.verification_state == STATE_UNVERIFIED
    assert receipt.read_mode == READ_MODE_BROWSE
    assert receipt.marshaller == "SensorTraceV2BrowseMarshaller"
    assert receipt.read_method == METHOD_READ_APPROXIMATE
    assert receipt.data["browse_only"] is True
    np.testing.assert_array_equal(receipt.data["samples"], samples)


def test_browse_switch_on_options(archive_and_collection):
    filename, options, _, _, _ = archive_and_collection
    options.browse_only_reads = True
    receipt = verify_read(filename, V2_THIRD, options=options)
    assert receipt.read_mode == READ_MODE_BROWSE
    assert receipt.verification_state == STATE_UNVERIFIED
    assert receipt.marshaller == "SensorTraceV2BrowseMarshaller"


def test_browse_only_argument_does_not_mutate_options(archive_and_collection):
    filename, options, _, _, _ = archive_and_collection
    assert options.browse_only_reads is False
    verify_read(filename, V2_THIRD, options=options, browse_only=True)
    assert options.browse_only_reads is False
    # The same options still drive an exact, verified read.
    receipt = verify_read(filename, V2_THIRD, options=options)
    assert receipt.read_mode == READ_MODE_EXACT
    assert receipt.verification_state == STATE_VERIFIED


def test_no_discernible_version_keeps_location_unverified(archive_and_collection):
    filename, options, _, _, _ = archive_and_collection
    receipt = verify_read(filename, NO_VERSION, options=options)
    assert receipt.path == NO_VERSION
    assert receipt.type_string == TYPE_STRING
    assert receipt.format_version is None
    assert receipt.verification_state == STATE_UNVERIFIED
    assert receipt.read_method is None
    assert receipt.marshaller is None
    assert receipt.data is None
    assert FORMAT_VERSION_ATTRIBUTE in receipt.missing_capability


def test_order_independence_exact(archive_and_collection):
    filename, options, samples, declarations, _ = archive_and_collection
    forward = _by_path(
        [verify_read(filename, p, options=options) for p in FORWARD_ORDER],
    )
    reverse = _by_path(
        [verify_read(filename, p, options=options) for p in REVERSE_ORDER],
    )
    assert set(forward) == set(FORWARD_ORDER)
    assert set(reverse) == set(REVERSE_ORDER)
    for path in FORWARD_ORDER:
        a = forward[path]
        b = reverse[path]
        assert (a.verification_state, a.marshaller, a.read_method) == (
            b.verification_state,
            b.marshaller,
            b.read_method,
        )
    assert forward[V1_MIDDLE].verification_state == STATE_UNVERIFIED
    assert forward[V2_FIRST].verification_state == STATE_VERIFIED
    assert forward[V2_THIRD].verification_state == STATE_VERIFIED
    np.testing.assert_array_equal(
        forward[V2_FIRST].data["samples"],
        samples,
    )
    np.testing.assert_array_equal(
        reverse[V2_THIRD].data["declarations"],
        declarations,
    )


def test_order_independence_browse(archive_and_collection):
    filename, options, _, _, averages = archive_and_collection
    forward = _by_path(
        [
            verify_read(filename, p, options=options, browse_only=True)
            for p in FORWARD_ORDER
        ],
    )
    reverse = _by_path(
        [
            verify_read(filename, p, options=options, browse_only=True)
            for p in REVERSE_ORDER
        ],
    )
    for path in FORWARD_ORDER:
        a = forward[path]
        b = reverse[path]
        assert a.verification_state == STATE_UNVERIFIED
        assert b.verification_state == STATE_UNVERIFIED
        assert a.marshaller == b.marshaller
        assert a.read_method == b.read_method
    np.testing.assert_array_equal(forward[V1_MIDDLE].data, averages)
    assert forward[V2_FIRST].marshaller == "SensorTraceV2BrowseMarshaller"
    assert reverse[V2_THIRD].marshaller == "SensorTraceV2BrowseMarshaller"


def test_default_entry_point_keeps_priority_behavior(archive_and_collection):
    # The original hdf5storage.read entry point must continue to use the
    # first matching marshaller by priority; the verification entry is
    # separate and must not change that behavior.
    filename, options, samples, declarations, _ = archive_and_collection
    out = hdf5storage.read(
        V2_FIRST,
        filename=filename,
        options=hdf5storage.Options(
            matlab_compatible=False,
            marshaller_collection=options.marshaller_collection,
        ),
    )
    np.testing.assert_array_equal(out["samples"], samples)
    np.testing.assert_array_equal(out["declarations"], declarations)


def test_missing_path_raises(archive_and_collection):
    filename, options, _, _, _ = archive_and_collection
    with pytest.raises(KeyError):
        verify_read(filename, "/does_not_exist", options=options)


def test_default_collection_for_unknown_type_string(archive_and_collection):
    filename, _, _, _, _ = archive_and_collection
    # With the default collection, no marshaller declares the type, so
    # the variable stays unverified rather than being force-read.
    receipt = verify_read(filename, V2_FIRST)
    assert receipt.verification_state == STATE_UNVERIFIED
    assert receipt.marshaller is None
    assert receipt.format_version == "v2"


def test_browse_falls_back_to_exact_reader(archive_and_collection):
    # With only an exact-approved v2 reader available, browse reads use
    # its accurate port but still cannot be verified.
    filename, options, samples, _, _ = archive_and_collection
    exact_only = hdf5storage.MarshallerCollection(
        marshallers=(SensorTraceV2ExactMarshaller(),),
    )
    options = hdf5storage.Options(
        matlab_compatible=False,
        marshaller_collection=exact_only,
        browse_only_reads=True,
    )
    receipt = verify_read(filename, V2_FIRST, options=options)
    assert receipt.read_mode == READ_MODE_BROWSE
    assert receipt.verification_state == STATE_UNVERIFIED
    assert receipt.marshaller == "SensorTraceV2ExactMarshaller"
    assert receipt.read_method == METHOD_READ
    np.testing.assert_array_equal(receipt.data["samples"], samples)


def test_browse_without_approximate_reader_stops(archive_and_collection):
    # A browse-only marshaller whose module is missing and that does not
    # implement read_approximate cannot deliver even a browse value.
    filename, _, _, _, _ = archive_and_collection

    class BrokenBrowseMarshaller(Marshallers.TypeMarshaller):
        def __init__(self) -> None:
            Marshallers.TypeMarshaller.__init__(self)
            self.required_parent_modules = (MISSING_MODULE,)
            self.required_modules = (MISSING_MODULE,)
            self.types = (TYPE_STRING,)
            self.python_type_strings = (TYPE_STRING,)
            self.matlab_classes = ()
            self.format_version_readers = {"v2": READ_MODE_BROWSE}
            self.update_type_lookups()

    collection = hdf5storage.MarshallerCollection(
        marshallers=(BrokenBrowseMarshaller(),),
    )
    options = hdf5storage.Options(
        matlab_compatible=False,
        marshaller_collection=collection,
        browse_only_reads=True,
    )
    receipt = verify_read(filename, V2_FIRST, options=options)
    assert receipt.verification_state == STATE_UNVERIFIED
    assert receipt.read_method is None
    assert receipt.data is None
    assert "browse reader unavailable" in receipt.missing_capability
    assert MISSING_MODULE in receipt.missing_capability
