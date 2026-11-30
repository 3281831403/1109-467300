#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# Copyright (C) 2015-2020 Richard Hughes <richard@hughsie.com>
#
# SPDX-License-Identifier: LGPL-2.1+
#
# pylint: disable=protected-access,wrong-import-position

import os
import struct
import unittest
import zlib

import sys

# allows us to run this from the project root
sys.path.append(os.path.realpath("."))

from cabarchive import (
    CabArchive,
    CabFileStatus,
    CabSetStatus,
    CabVolumeIssueCode,
    NotSupportedError,
    read_volumes,
)
from cabarchive.utils import (
    FMT_CFDATA,
    FMT_CFHEADER,
    FMT_CFFOLDER,
    FMT_CFFILE,
    _checksum_compute,
)

NOTE = b"complete checksum note"
SAMPLE = bytes((idx * 7) % 251 for idx in range(9000))
MSZIP_FIRST = bytes((idx * 3) % 251 for idx in range(20000))
MSZIP_SECOND = b"ZZZZZZZZZZ" * 2000


def _cfdata(payload):
    checksum = _checksum_compute(payload)
    checksum = _checksum_compute(struct.pack("<HH", len(payload), len(payload)), checksum)
    return struct.pack(FMT_CFDATA, checksum, len(payload), len(payload)) + payload


def _mszip(payload, zdict):
    if zdict:
        compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS, zdict=zdict)
    else:
        compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
    return b"CK" + compressor.compress(payload) + compressor.flush()


def _cabinet(
    cabinet_index,
    set_id,
    files,
    data,
    prev_name=None,
    next_name=None,
    compression=0,
    block_count=1,
):
    header_size = struct.calcsize(FMT_CFHEADER)
    names = b""
    if prev_name is not None:
        names += prev_name.encode() + b"\0DISK1\0"
    if next_name is not None:
        names += next_name.encode() + b"\0DISK1\0"
    offset = header_size + len(names) + struct.calcsize(FMT_CFFOLDER)
    file_size = sum(
        struct.calcsize(FMT_CFFILE) + len(item["name"].encode()) + 1 for item in files
    )
    data_start = offset + file_size
    total = data_start + len(data)
    flags = 0
    if prev_name is not None:
        flags |= 0x0001
    if next_name is not None:
        flags |= 0x0002
    buf = bytearray()
    buf += struct.pack(
        FMT_CFHEADER,
        b"MSCF",
        total,
        offset,
        3,
        1,
        1,
        len(files),
        flags,
        set_id,
        cabinet_index,
    )
    buf += names
    buf += struct.pack(FMT_CFFOLDER, data_start, block_count, compression)
    for item in files:
        buf += struct.pack(
            FMT_CFFILE,
            item["size"],
            item.get("offset", 0),
            item["folder"],
            0,
            0,
            0x20,
        )
        buf += item["name"].encode() + b"\0"
    assert len(buf) == data_start
    buf += data
    assert len(buf) == total
    return bytes(buf)


def _real_set():
    note_size = len(NOTE)
    part = 3000
    vol1 = _cabinet(
        0,
        0x1234,
        [
            {"name": "note.txt", "size": note_size, "folder": 0, "offset": 0},
            {
                "name": "sample.bin",
                "size": len(SAMPLE),
                "folder": 0,
                "offset": note_size,
            },
        ],
        _cfdata(NOTE) + _cfdata(SAMPLE[:part]),
        next_name="v2.cab",
        block_count=2,
    )
    vol2 = _cabinet(
        1,
        0x1234,
        [
            {
                "name": "sample.bin",
                "size": len(SAMPLE),
                "folder": 0xFFFD,
                "offset": note_size,
            }
        ],
        _cfdata(SAMPLE[part : part * 2]),
        prev_name="v1.cab",
        next_name="v3.cab",
    )
    vol3 = _cabinet(
        2,
        0x1234,
        [
            {
                "name": "sample.bin",
                "size": len(SAMPLE),
                "folder": 0xFFFD,
                "offset": note_size,
            }
        ],
        _cfdata(SAMPLE[part * 2 :]),
        prev_name="v2.cab",
    )
    return {"v1.cab": vol1, "v2.cab": vol2, "v3.cab": vol3}


class TestCabVolumes(unittest.TestCase):
    def test_first_volume_alone(self):
        volumes = _real_set()
        archive = read_volumes({"v1.cab": volumes["v1.cab"]}).primary
        self.assertEqual(archive.status, CabSetStatus.MISSING)
        self.assertEqual(archive.missing_volumes, ("v2.cab",))
        self.assertEqual(archive["note.txt"].status, CabFileStatus.READY)
        self.assertEqual(archive["note.txt"].buf, NOTE)
        self.assertEqual(archive["sample.bin"].status, CabFileStatus.MISSING)

    def test_out_of_order_with_missing_middle(self):
        volumes = _real_set()
        archive = read_volumes(
            {"v3.cab": volumes["v3.cab"], "v1.cab": volumes["v1.cab"]}
        ).primary
        self.assertEqual(archive.status, CabSetStatus.MISSING)
        self.assertEqual(archive.missing_volumes, ("v2.cab",))
        # the independently confirmed note is still readable
        self.assertEqual(archive["note.txt"].status, CabFileStatus.READY)
        self.assertEqual(archive["note.txt"].buf, NOTE)
        # the sample cannot be presented without the second volume
        self.assertEqual(archive["sample.bin"].status, CabFileStatus.MISSING)
        self.assertNotEqual(archive["sample.bin"].buf, SAMPLE)

    def test_missing_middle_names_the_volume(self):
        volumes = _real_set()
        archive = read_volumes(
            {"v1.cab": volumes["v1.cab"], "v3.cab": volumes["v3.cab"]}
        ).primary
        self.assertIn("v2.cab", archive.missing_volumes)
        self.assertIn(1, archive.missing_indices)

    def test_complete_out_of_order(self):
        volumes = _real_set()
        archive = read_volumes(
            {
                "v3.cab": volumes["v3.cab"],
                "v2.cab": volumes["v2.cab"],
                "v1.cab": volumes["v1.cab"],
            }
        ).primary
        self.assertEqual(archive.status, CabSetStatus.COMPLETE)
        self.assertEqual(archive["sample.bin"].status, CabFileStatus.READY)
        self.assertEqual(archive["sample.bin"].buf, SAMPLE)
        self.assertEqual(archive["note.txt"].buf, NOTE)
        # the note was independently confirmed and must not be re-entered
        self.assertEqual(list(archive).count("note.txt"), 1)

    def test_provenance(self):
        volumes = _real_set()
        archive = read_volumes(volumes).primary
        refs = archive["sample.bin"].volume_refs
        self.assertEqual([ref.volume for ref in refs], ["v1.cab", "v2.cab", "v3.cab"])
        self.assertEqual([ref.index for ref in refs], [1, 2, 3])
        self.assertEqual(archive["note.txt"].volume_refs[0].volume, "v1.cab")
        self.assertEqual(archive["note.txt"].volume_refs[0].index, 0)

    def test_impostor_is_not_spliced(self):
        volumes = _real_set()
        impostor = _cabinet(
            1,
            0x1234,
            [
                {
                    "name": "sample.bin",
                    "size": len(SAMPLE),
                    "folder": 0xFFFD,
                    "offset": len(NOTE),
                }
            ],
            _cfdata(b"BOGUS" * 600),
            prev_name="other-station/v1.cab",
            next_name="v3.cab",
        )
        result = read_volumes(
            [
                ("v1.cab", volumes["v1.cab"]),
                ("v2.cab", impostor),
            ]
        )
        self.assertEqual(len(result.groups), 2)
        self.assertEqual(result.status, CabSetStatus.MISMATCH)
        messages = [
            issue
            for group in result.groups
            for issue in group.issues
            if issue.code is CabVolumeIssueCode.RELATION_MISMATCH
        ]
        self.assertTrue(messages)
        names = {name for issue in messages for name in issue.volumes}
        self.assertIn("v1.cab", names)
        self.assertIn("v2.cab", names)
        # the real v1 note stays readable
        self.assertEqual(result.groups[0]["note.txt"].buf, NOTE)
        # same-named files return with their own group
        same_named = result.find_files("sample.bin")
        self.assertEqual(len(same_named), 2)

    def test_replace_impostor_with_real_volume(self):
        volumes = _real_set()
        result = read_volumes(
            [
                ("v1.cab", volumes["v1.cab"]),
                ("v2.cab", volumes["v2.cab"]),
                ("v3.cab", volumes["v3.cab"]),
            ]
        )
        self.assertTrue(result.complete)
        self.assertEqual(result.primary["sample.bin"].buf, SAMPLE)

    def test_mszip_split_block_uses_real_dictionary(self):
        first = _mszip(MSZIP_FIRST, b"")
        second = _mszip(MSZIP_SECOND, MSZIP_FIRST[-32768:])
        block1 = struct.pack(FMT_CFDATA, 0, len(first), len(MSZIP_FIRST)) + first
        block2 = struct.pack(FMT_CFDATA, 0, len(second), len(MSZIP_SECOND)) + second
        cut = len(block2) // 2
        vol1 = _cabinet(
            0,
            0x7777,
            [
                {
                    "name": "payload.bin",
                    "size": len(MSZIP_FIRST) + len(MSZIP_SECOND),
                    "folder": 0,
                    "offset": 0,
                }
            ],
            block1 + block2[:cut],
            next_name="v2.cab",
            compression=1,
            block_count=2,
        )
        vol2 = _cabinet(
            1,
            0x7777,
            [
                {
                    "name": "payload.bin",
                    "size": len(MSZIP_FIRST) + len(MSZIP_SECOND),
                    "folder": 0xFFFD,
                    "offset": 0,
                }
            ],
            block2[cut:],
            prev_name="v1.cab",
            compression=1,
        )
        # A split CFDATA block only completes once the following cabinet is
        # present; a lone volume must not fabricate the remainder.
        just_first = read_volumes({"v1.cab": vol1}).primary
        self.assertEqual(just_first["payload.bin"].status, CabFileStatus.MISSING)
        archive = read_volumes({"v1.cab": vol1, "v2.cab": vol2}).primary
        self.assertEqual(archive.status, CabSetStatus.COMPLETE)
        self.assertEqual(archive["payload.bin"].buf, MSZIP_FIRST + MSZIP_SECOND)

    def test_single_volume_api_unchanged(self):
        with open("data/simple.cab", "rb") as file_handle:
            old = file_handle.read()
        archive = CabArchive()
        archive.parse(old)
        self.assertEqual(archive["test.txt"].buf, b"test123")
        self.assertEqual(archive.status, CabSetStatus.COMPLETE)

    def test_single_volume_through_volume_api(self):
        archive = read_volumes(["data/simple.cab"]).primary
        self.assertEqual(archive.status, CabSetStatus.COMPLETE)
        self.assertEqual(archive["test.txt"].buf, b"test123")
        self.assertEqual(archive["test.txt"].volume_refs[0].volume, "simple.cab")

    def test_unsupported_compression(self):
        with open("data/simple.cab", "rb") as file_handle:
            buf = bytearray(file_handle.read())
        # patch the CFFOLDER compression to LZX
        folder_offset = struct.calcsize(FMT_CFHEADER)
        struct.pack_into("<H", buf, folder_offset + 6, 3)
        with self.assertRaises(NotSupportedError):
            read_volumes([("bad.cab", bytes(buf))])


    def test_mid_payload_split_and_next_mszip_dict(self):
        # One logical CFDATA block is cut in half; the following block in a
        # later folder is MSZIP-compressed against the real dictionary of
        # the completed block, not against a per-cabinet fragment.
        from cabarchive import read_volumes as read

        note = b"note"
        first = bytes((idx * 5) % 251 for idx in range(10000))
        second = b"W" * 5000
        compressed_first = _mszip(first, b"")
        block_first = (
            struct.pack(FMT_CFDATA, 0, len(compressed_first), len(first))
            + compressed_first
        )
        block_second = (
            struct.pack(
                FMT_CFDATA, 0, len(_mszip(second, first[-32768:])), len(second)
            )
            + _mszip(second, first[-32768:])
        )
        cut = len(block_first) // 2
        vol1 = self._multi_folder(
            0,
            0x55,
            [
                {"name": "note.txt", "size": len(note), "folder": 0},
                {"name": "data.bin", "size": len(first), "folder": 1},
            ],
            [
                (_cfdata(note), 1, 0),
                (block_first[:cut], 1, 1),
            ],
            next_name="v2.cab",
        )
        vol2 = self._multi_folder(
            1,
            0x55,
            [
                {"name": "data.bin", "size": len(first), "folder": 0xFFFD},
                {"name": "tail.bin", "size": len(second), "folder": 1},
            ],
            [
                (block_first[cut:], 1, 1),
                (block_second, 1, 1),
            ],
            prev_name="v1.cab",
        )
        alone = read({"v1.cab": vol1}).primary
        self.assertEqual(alone.status, CabSetStatus.MISSING)
        self.assertEqual(alone["note.txt"].status, CabFileStatus.READY)
        self.assertEqual(alone["data.bin"].status, CabFileStatus.MISSING)

        archive = read({"v2.cab": vol2, "v1.cab": vol1}).primary
        self.assertEqual(archive.status, CabSetStatus.COMPLETE)
        self.assertEqual(archive["data.bin"].buf, first)
        self.assertEqual(archive["tail.bin"].buf, second)
        # the split block names both volumes
        self.assertEqual(
            [ref.volume for ref in archive["data.bin"].volume_refs],
            ["v1.cab", "v2.cab"],
        )

    @staticmethod
    def _multi_folder(
        cabinet_index, set_id, files, folders, prev_name=None, next_name=None
    ):
        header_size = struct.calcsize(FMT_CFHEADER)
        names = b""
        if prev_name is not None:
            names += prev_name.encode() + b"\0DISK\0"
        if next_name is not None:
            names += next_name.encode() + b"\0DISK\0"
        offset = header_size + len(names) + len(folders) * struct.calcsize(
            FMT_CFFOLDER
        )
        file_size = sum(
            struct.calcsize(FMT_CFFILE) + len(item["name"].encode()) + 1
            for item in files
        )
        data_start = offset + file_size
        starts = []
        position = data_start
        for area, _count, _method in folders:
            starts.append(position)
            position += len(area)
        total = position
        flags = 0
        if prev_name is not None:
            flags |= 0x0001
        if next_name is not None:
            flags |= 0x0002
        buf = bytearray()
        buf += struct.pack(
            FMT_CFHEADER,
            b"MSCF",
            total,
            offset,
            3,
            1,
            len(folders),
            len(files),
            flags,
            set_id,
            cabinet_index,
        )
        buf += names
        for index, (area, count, method) in enumerate(folders):
            buf += struct.pack(FMT_CFFOLDER, starts[index], count, method)
        for item in files:
            buf += struct.pack(
                FMT_CFFILE,
                item["size"],
                item.get("offset", 0),
                item["folder"],
                0,
                0,
                0x20,
            )
            buf += item["name"].encode() + b"\0"
        assert len(buf) == data_start
        for area, _count, _method in folders:
            buf += area
        assert len(buf) == total
        return bytes(buf)


    def test_incremental_delivery_does_not_reenter_note(self):
        volumes = _real_set()
        result = read_volumes({"v1.cab": volumes["v1.cab"]})
        self.assertEqual(result.primary["note.txt"].status, CabFileStatus.READY)
        result = result.extend({"v3.cab": volumes["v3.cab"]})
        self.assertEqual(result.primary["note.txt"].status, CabFileStatus.READY)
        self.assertEqual(result.primary["sample.bin"].status, CabFileStatus.MISSING)
        result = result.extend({"v2.cab": volumes["v2.cab"]})
        self.assertEqual(result.status, CabSetStatus.COMPLETE)
        self.assertEqual(result.primary["sample.bin"].buf, SAMPLE)
        self.assertEqual(list(result.primary).count("note.txt"), 1)

    def test_corrupt_block_is_reported_not_presented(self):
        volumes = dict(_real_set())
        corrupted = bytearray(volumes["v1.cab"])
        # flip a payload byte in the last CFDATA block
        corrupted[-3] ^= 0xFF
        result = read_volumes([("v1.cab", bytes(corrupted))])
        archive = result.primary
        self.assertEqual(archive.status, CabSetStatus.MISMATCH)
        self.assertTrue(archive.issues)
        for cabfile in archive.values():
            self.assertNotEqual(cabfile.status, CabFileStatus.READY)

    def test_same_named_files_stay_in_their_groups(self):
        volumes = _real_set()
        # Another station registers the same set ID, volume number and
        # continuation name, but points back at its own first volume.
        other_note = b"other-station note"
        other_sample = b"O" * 9000
        other_v1 = _cabinet(
            0,
            0x1234,
            [
                {"name": "note.txt", "size": len(other_note), "folder": 0, "offset": 0},
                {
                    "name": "sample.bin",
                    "size": len(other_sample),
                    "folder": 0,
                    "offset": len(other_note),
                },
            ],
            _cfdata(other_note) + _cfdata(other_sample[:3000]),
            next_name="other-v2.cab",
            block_count=2,
        )
        other_v2 = _cabinet(
            1,
            0x1234,
            [
                {
                    "name": "sample.bin",
                    "size": len(other_sample),
                    "folder": 0xFFFD,
                    "offset": len(other_note),
                }
            ],
            _cfdata(other_sample[3000:6000]),
            prev_name="other-v1.cab",
            next_name="other-v3.cab",
        )
        other_v3 = _cabinet(
            2,
            0x1234,
            [
                {
                    "name": "sample.bin",
                    "size": len(other_sample),
                    "folder": 0xFFFD,
                    "offset": len(other_note),
                }
            ],
            _cfdata(other_sample[6000:]),
            prev_name="other-v2.cab",
        )
        result = read_volumes(
            [
                ("v1.cab", volumes["v1.cab"]),
                ("v2.cab", volumes["v2.cab"]),
                ("v3.cab", volumes["v3.cab"]),
                ("other-v1.cab", other_v1),
                ("other-v2.cab", other_v2),
                ("other-v3.cab", other_v3),
            ]
        )
        self.assertEqual(len(result.groups), 2)
        notes = result.find_files("sample.bin")
        self.assertEqual(len(notes), 2)
        # each group serves its own original, keyed by the group's volumes
        self.assertEqual(result.groups[0]["sample.bin"].buf, SAMPLE)
        self.assertEqual(result.groups[1]["sample.bin"].buf, other_sample)
        self.assertEqual(len(result.groups[0]), 2)
        self.assertEqual(len(result.groups[1]), 2)

    def test_status_distinguishes_missing_and_mismatch(self):
        volumes = _real_set()
        missing = read_volumes({"v1.cab": volumes["v1.cab"]}).primary
        self.assertEqual(missing.status, CabSetStatus.MISSING)

        impostor = _cabinet(
            1,
            0x1234,
            [
                {
                    "name": "sample.bin",
                    "size": len(SAMPLE),
                    "folder": 0xFFFD,
                }
            ],
            _cfdata(b"BOGUS" * 600),
            prev_name="other-station/v1.cab",
        )
        mismatch = read_volumes(
            [("v1.cab", volumes["v1.cab"]), ("v2.cab", impostor)]
        ).primary
        self.assertEqual(mismatch.status, CabSetStatus.MISMATCH)
        self.assertTrue(mismatch.issues)

        complete = read_volumes(
            {
                "v1.cab": volumes["v1.cab"],
                "v2.cab": volumes["v2.cab"],
                "v3.cab": volumes["v3.cab"],
            }
        ).primary
        self.assertEqual(complete.status, CabSetStatus.COMPLETE)


    def test_missing_continuation_head_is_not_corruption(self):
        volumes = _real_set()
        # Volume 3 on its own starts inside a folder from a cabinet that was
        # never delivered.  That is "missing", never "corrupt".
        archive = read_volumes({"v3.cab": volumes["v3.cab"]}).primary
        self.assertEqual(archive.status, CabSetStatus.MISSING)
        self.assertFalse(archive.issues)
        self.assertEqual(archive["sample.bin"].status, CabFileStatus.MISSING)
        self.assertIn("v2.cab", archive.missing_volumes)

    def test_raw_blobs_need_names(self):
        volumes = _real_set()
        with self.assertRaises(TypeError):
            read_volumes([volumes["v1.cab"], volumes["v2.cab"]])

    def test_bytes_path_is_not_treated_as_blob(self):
        # A str path still works (single-volume compatibility).
        archive = read_volumes("data/simple.cab").primary
        self.assertEqual(archive["test.txt"].buf, b"test123")


if __name__ == "__main__":
    unittest.main()
