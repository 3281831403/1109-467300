"""
Deterministic cold-archive sample for GSB1109-PERSONAL-59504.

This is the "handover side" builder: it constructs the quarterly outer
volume (外卷) with exactly two real entries, then computes the approved
original byte windows (in OUTER PHYSICAL coordinates) that the cold
archive opens.

Structure
---------
outer-quarterly.zip (outer volume)
├── raw.zip   (outer entry, method=stored)
│   ├── manifest.json                 inner member #0
│   ├── report.csv                    inner member #1, method=Deflate,
│   │                                 same bytes as packed's report
│   └── bulk/warehouse-dump.bin       inner member #2, the unnamed large
│                                     member whose body is never approved
└── packed.zip (outer entry, method=Deflate)
    ├── report.csv                    inner member #0, identical value
    └── notes.txt                     inner member #1

Approval stages
---------------
* ``grant_raw`` -- raw handover: outer local header of raw.zip, the
  outer range covering raw's inner EOCD + central directory, and the
  outer window for report.csv's real inner local header plus its
  Deflate-compressed body.
* ``grant_packed_partial`` -- first packed permission: the outer central
  directory (外卷表) plus several late segments of packed's outer
  Deflate body.
* ``grant_final`` -- everything above plus raw's windows and the whole
  packed compressed body.
"""

from __future__ import annotations

import dataclasses
import io
import struct
import zipfile
from typing import Any

from zipp.nested import (
    KIND_INNER_MEMBER_WINDOW,
    KIND_INNER_TAIL_DIRECTORY,
    KIND_OUTER_BODY,
    KIND_OUTER_BODY_TAIL,
    KIND_OUTER_CENTRAL_DIRECTORY,
    KIND_OUTER_LOCAL_HEADER,
    ByteRange,
    RangeGrant,
)

QUESTION_ID = 'GSB1109-PERSONAL-59504'
OUTER_NAME = 'outer-quarterly.zip'
RAW_ENTRY = 'raw.zip'
PACKED_ENTRY = 'packed.zip'
REPORT_NAME = 'report.csv'
RAW_REPORT_INDEX = 1
PACKED_REPORT_INDEX = 0
RAW_BIG_INDEX = 2
OUTER_RAW_INDEX = 0
OUTER_PACKED_INDEX = 1

_FIXED_DATE = (2026, 12, 5, 9, 0, 0)


def make_report_csv(rows: int = 180) -> bytes:
    """The duty manifest list that both inner volumes carry (same value)."""
    lines = [
        'report_id,shard,member_no,status,records,checksum,note',
        f'# {QUESTION_ID} quarterly inner manifest report (identical value in raw.zip and packed.zip)',
    ]
    for i in range(rows):
        shard = f'shard-{i % 9:02d}'
        member_no = RAW_REPORT_INDEX if i % 2 == 0 else PACKED_REPORT_INDEX
        checksum = f'{(i * 2654435761) & 0xFFFFFFFF:08x}'
        lines.append(
            f'R-{i:04d},{shard},{member_no},approved,{120 + (i % 40)},{checksum},'
            f'quarterly handover evidence row {i:04d} {QUESTION_ID}'
        )
    return ('\n'.join(lines) + '\n').encode('utf-8')


def _deterministic_big_bytes(size: int = 180_000) -> bytes:
    """Non-repeating-looking payload for the un-named large raw member."""
    state = 59504
    out = bytearray(size)
    for i in range(size):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        out[i] = state & 0xFF
    return bytes(out)


def eocd_info(data: bytes) -> dict[str, int]:
    """Locate the (comment-free) EOCD and return CD offset/size."""
    offset = data.rfind(zipfile.stringEndArchive)
    if offset < 0:
        raise AssertionError('EOCD not found in built archive')
    fields = struct.unpack(
        zipfile.structEndArchive, data[offset : offset + zipfile.sizeEndCentDir]
    )
    return {
        'eocd_offset': offset,
        'cd_offset': fields[zipfile._ECD_OFFSET],
        'cd_size': fields[zipfile._ECD_SIZE],
        'comment_length': fields[zipfile._ECD_COMMENT_SIZE],
    }


def local_header_span(data: bytes, offset: int) -> dict[str, int]:
    """Return exact local-header geometry and recorded sizes."""
    fixed = data[offset : offset + zipfile.sizeFileHeader]
    if fixed[:4] != zipfile.stringFileHeader:
        raise AssertionError(f'bad local header at {offset}')
    fields = struct.unpack(zipfile.structFileHeader, fixed)
    name_length = fields[zipfile._FH_FILENAME_LENGTH]
    extra_length = fields[zipfile._FH_EXTRA_FIELD_LENGTH]
    return {
        'offset': offset,
        'name_length': name_length,
        'extra_length': extra_length,
        'header_length': zipfile.sizeFileHeader + name_length + extra_length,
        'data_offset': offset + zipfile.sizeFileHeader + name_length + extra_length,
        'method': fields[zipfile._FH_COMPRESSION_METHOD],
        'compress_size': fields[zipfile._FH_COMPRESSED_SIZE],
        'file_size': fields[zipfile._FH_UNCOMPRESSED_SIZE],
    }


def _zip_info(name: str, method: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=_FIXED_DATE)
    info.compress_type = method
    info.create_system = 3
    return info


@dataclasses.dataclass
class Scenario:
    outer: bytes
    outer_name: str
    report: bytes
    raw_inner: bytes
    packed_inner: bytes
    raw_outer: dict[str, Any]
    packed_outer: dict[str, Any]
    outer_cd: dict[str, int]
    raw_report: dict[str, Any]
    raw_big: dict[str, Any]
    packed_report: dict[str, Any]
    packed_notes: dict[str, Any]
    windows: dict[str, ByteRange]
    packed_tail_segments: list[ByteRange]
    grant_raw: RangeGrant
    grant_packed_partial: RangeGrant
    grant_final: RangeGrant

    def window(self, key: str) -> ByteRange:
        return self.windows[key]


def build_scenario() -> Scenario:
    report = make_report_csv()
    big = _deterministic_big_bytes()

    # -- inner volume of raw.zip ---------------------------------------
    raw_buf = io.BytesIO()
    with zipfile.ZipFile(raw_buf, 'w', compression=zipfile.ZIP_DEFLATED) as raw_zf:
        raw_zf.writestr(
            _zip_info('manifest.json', zipfile.ZIP_DEFLATED),
            (
                '{"question": "%s", "outer": "%s", "entry": "%s", '
                '"members": ["manifest.json", "report.csv", "bulk/warehouse-dump.bin"]}\n'
                % (QUESTION_ID, OUTER_NAME, RAW_ENTRY)
            ).encode('utf-8'),
        )
        raw_zf.writestr(_zip_info(REPORT_NAME, zipfile.ZIP_DEFLATED), report)
        raw_zf.writestr(_zip_info('bulk/warehouse-dump.bin', zipfile.ZIP_STORED), big)
    raw_inner = raw_buf.getvalue()
    raw_zf.close()

    raw_infos = {
        info.filename: info
        for info in zipfile.ZipFile(io.BytesIO(raw_inner)).infolist()
    }
    raw_report_info = raw_infos[REPORT_NAME]
    raw_big_info = raw_infos['bulk/warehouse-dump.bin']
    raw_eocd = eocd_info(raw_inner)
    raw_report_lh = local_header_span(raw_inner, raw_report_info.header_offset)
    raw_big_lh = local_header_span(raw_inner, raw_big_info.header_offset)
    assert raw_report_info.compress_type == zipfile.ZIP_DEFLATED
    assert raw_big_info.compress_type == zipfile.ZIP_STORED

    # -- inner volume of packed.zip ------------------------------------
    packed_buf = io.BytesIO()
    with zipfile.ZipFile(
        packed_buf, 'w', compression=zipfile.ZIP_DEFLATED
    ) as packed_zf:
        packed_zf.writestr(_zip_info(REPORT_NAME, zipfile.ZIP_DEFLATED), report)
        packed_zf.writestr(
            _zip_info('notes.txt', zipfile.ZIP_DEFLATED),
            b'packed inner notes: the outer entry is Deflate\n',
        )
    packed_inner = packed_buf.getvalue()
    packed_infos = {
        info.filename: info
        for info in zipfile.ZipFile(io.BytesIO(packed_inner)).infolist()
    }
    packed_report_info = packed_infos[REPORT_NAME]
    packed_notes_info = packed_infos['notes.txt']
    packed_report_lh = local_header_span(packed_inner, packed_report_info.header_offset)
    assert packed_report_info.compress_type == zipfile.ZIP_DEFLATED

    # -- outer quarterly volume ----------------------------------------
    outer_buf = io.BytesIO()
    with zipfile.ZipFile(outer_buf, 'w') as outer_zf:
        outer_zf.writestr(_zip_info(RAW_ENTRY, zipfile.ZIP_STORED), raw_inner)
        outer_zf.writestr(_zip_info(PACKED_ENTRY, zipfile.ZIP_DEFLATED), packed_inner)
    outer = outer_buf.getvalue()

    outer_infos = {
        info.filename: info for info in zipfile.ZipFile(io.BytesIO(outer)).infolist()
    }
    raw_outer_info = outer_infos[RAW_ENTRY]
    packed_outer_info = outer_infos[PACKED_ENTRY]
    outer_eocd = eocd_info(outer)
    raw_outer_lh = local_header_span(outer, raw_outer_info.header_offset)
    packed_outer_lh = local_header_span(outer, packed_outer_info.header_offset)

    assert raw_outer_info.compress_type == zipfile.ZIP_STORED
    assert raw_outer_info.compress_size == len(raw_inner)
    assert raw_outer_info.file_size == len(raw_inner)
    assert packed_outer_info.compress_type == zipfile.ZIP_DEFLATED
    assert packed_outer_info.file_size == len(packed_inner)

    raw_data = raw_outer_lh['data_offset']
    packed_data = packed_outer_lh['data_offset']
    packed_body_end = packed_data + packed_outer_info.compress_size
    assert packed_body_end <= outer_eocd['cd_offset'] or packed_body_end <= len(outer)

    # -- approved windows in outer physical coordinates -----------------
    windows: dict[str, ByteRange] = {}

    windows['raw_outer_local_header'] = ByteRange(
        raw_outer_lh['offset'],
        raw_outer_lh['offset'] + raw_outer_lh['header_length'],
        kind=KIND_OUTER_LOCAL_HEADER,
        label=f'{RAW_ENTRY}:outer-local-header',
    )

    # Inner tail + central directory of raw.zip, mapped through the
    # stored outer entry's linear coordinate map.
    raw_tail_start = raw_data + raw_eocd['cd_offset']
    raw_tail_stop = raw_data + len(raw_inner)
    windows['raw_inner_tail_directory'] = ByteRange(
        raw_tail_start,
        raw_tail_stop,
        kind=KIND_INNER_TAIL_DIRECTORY,
        label=f'{RAW_ENTRY}:inner-eocd-and-central-directory',
    )

    # report.csv's REAL inner local header plus its compressed body,
    # again expressed as the corresponding outer physical window.
    raw_report_phys_start = raw_data + raw_report_lh['offset']
    raw_report_phys_stop = (
        raw_data
        + raw_report_lh['offset']
        + raw_report_lh['header_length']
        + raw_report_info.compress_size
    )
    windows['raw_report_member'] = ByteRange(
        raw_report_phys_start,
        raw_report_phys_stop,
        kind=KIND_INNER_MEMBER_WINDOW,
        label=f'{RAW_ENTRY}:{REPORT_NAME}:inner-local-header+deflate-body',
    )

    windows['outer_central_directory'] = ByteRange(
        outer_eocd['cd_offset'],
        outer_eocd['cd_offset'] + outer_eocd['cd_size'],
        kind=KIND_OUTER_CENTRAL_DIRECTORY,
        label=f'{OUTER_NAME}:outer-central-directory',
    )

    # Several LATE segments of packed.zip's outer Deflate body.
    segment_specs = [(0.70, 56), (0.83, 80), (0.94, 44)]
    packed_tail_segments: list[ByteRange] = []
    cursor_guard = -1
    for number, (fraction, wanted) in enumerate(segment_specs, start=1):
        start = packed_data + int(packed_outer_info.compress_size * fraction)
        length = min(wanted, packed_body_end - start)
        stop = start + length
        if start <= cursor_guard:
            start = cursor_guard + 1
            stop = min(start + length, packed_body_end)
        cursor_guard = stop
        segment = ByteRange(
            start,
            stop,
            kind=KIND_OUTER_BODY_TAIL,
            label=f'{PACKED_ENTRY}:outer-deflate-body-tail#{number}',
        )
        packed_tail_segments.append(segment)
        windows[f'packed_tail_segment_{number}'] = segment

    windows['packed_full_body'] = ByteRange(
        packed_data,
        packed_body_end,
        kind=KIND_OUTER_BODY,
        label=f'{PACKED_ENTRY}:outer-deflate-compressed-body',
    )

    grant_raw = RangeGrant([
        windows['raw_outer_local_header'],
        windows['raw_inner_tail_directory'],
        windows['raw_report_member'],
    ])
    grant_packed_partial = RangeGrant([
        windows['outer_central_directory'],
        *packed_tail_segments,
    ])
    grant_final = RangeGrant(
        list(grant_raw.ranges)
        + list(grant_packed_partial.ranges)
        + [windows['packed_full_body']]
    )

    raw_report = {
        'member_index': RAW_REPORT_INDEX,
        'header_offset': raw_report_info.header_offset,
        'name_length': raw_report_lh['name_length'],
        'extra_length': raw_report_lh['extra_length'],
        'local_header_length': raw_report_lh['header_length'],
        'data_offset': raw_report_lh['data_offset'],
        'compress_type': raw_report_info.compress_type,
        'compress_size': raw_report_info.compress_size,
        'file_size': raw_report_info.file_size,
        'physical_window_start': raw_report_phys_start,
        'physical_window_stop': raw_report_phys_stop,
        'compressed_span_outer': (
            raw_data + raw_report_lh['data_offset'],
            raw_data + raw_report_lh['data_offset'] + raw_report_info.compress_size,
        ),
    }
    raw_big = {
        'member_index': RAW_BIG_INDEX,
        'header_offset': raw_big_info.header_offset,
        'local_header_length': raw_big_lh['header_length'],
        'data_offset': raw_big_lh['data_offset'],
        'compress_size': raw_big_info.compress_size,
        'physical_span': (
            raw_data + raw_big_lh['offset'],
            raw_data + raw_big_lh['data_offset'] + raw_big_info.compress_size,
        ),
        'data_physical_span': (
            raw_data + raw_big_lh['data_offset'],
            raw_data + raw_big_lh['data_offset'] + raw_big_info.compress_size,
        ),
    }
    packed_report = {
        'member_index': PACKED_REPORT_INDEX,
        'header_offset': packed_report_info.header_offset,
        'local_header_length': packed_report_lh['header_length'],
        'data_offset': packed_report_lh['data_offset'],
        'compress_type': packed_report_info.compress_type,
        'compress_size': packed_report_info.compress_size,
        'file_size': packed_report_info.file_size,
    }
    packed_notes = {
        'member_index': 1,
        'header_offset': packed_notes_info.header_offset,
    }

    raw_outer = {
        'index': OUTER_RAW_INDEX,
        'name': RAW_ENTRY,
        'compress_type': raw_outer_info.compress_type,
        'compress_size': raw_outer_info.compress_size,
        'file_size': raw_outer_info.file_size,
        'local_header_offset': raw_outer_info.header_offset,
        'local_header_length': raw_outer_lh['header_length'],
        'data_offset': raw_data,
    }
    packed_outer = {
        'index': OUTER_PACKED_INDEX,
        'name': PACKED_ENTRY,
        'compress_type': packed_outer_info.compress_type,
        'compress_size': packed_outer_info.compress_size,
        'file_size': packed_outer_info.file_size,
        'local_header_offset': packed_outer_info.header_offset,
        'local_header_length': packed_outer_lh['header_length'],
        'data_offset': packed_data,
        'body_end': packed_body_end,
    }

    return Scenario(
        outer=outer,
        outer_name=OUTER_NAME,
        report=report,
        raw_inner=raw_inner,
        packed_inner=packed_inner,
        raw_outer=raw_outer,
        packed_outer=packed_outer,
        outer_cd=outer_eocd,
        raw_report=raw_report,
        raw_big=raw_big,
        packed_report=packed_report,
        packed_notes=packed_notes,
        windows=windows,
        packed_tail_segments=packed_tail_segments,
        grant_raw=grant_raw,
        grant_packed_partial=grant_packed_partial,
        grant_final=grant_final,
    )
