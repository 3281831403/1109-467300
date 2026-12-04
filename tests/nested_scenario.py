#!/usr/bin/env python3
"""
End-to-end evidence verification for GSB1109-PERSONAL-59504.

Drives the exact cold-archive narrative from the task prompt through
``zipp.NestedVolume`` / ``zipp.Path``:

1. raw.zip (outer stored) is browsed from the approved outer local
   header, inner tail/central-directory and report.csv member window;
   the unnamed large member is listed but never read.  Its Deflate
   report is decoded from a physical window covering only the inner
   compressed bytes.
2. packed.zip (outer Deflate) is sealed under the first grant (outer
   table + late compressed-body segments); the raw linear offset
   formula is not used to guess its ranges.
3. After the whole packed body is approved it is decompressed into an
   independent inner volume; inner offsets are labelled logical.
4. The two report.csv values are equal but remain separately
   re-checkable by outer entry and original inner member number.
5. Ordinary single-layer ``zipp.Path`` keeps working.

Run:

    .venv/bin/python tests/nested_scenario.py
    python3 tests/nested_scenario.py [--json report.json]

Exit status is 0 only when every evidence check passes.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import io
import json
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Optional

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for path in (str(ROOT), str(HERE)):
    if path not in sys.path:
        sys.path.insert(0, path)

import nested_fixture as fx  # noqa: E402

import zipp  # noqa: E402
from zipp.nested import (  # noqa: E402
    AVAILABLE,
    INNER_LOGICAL,
    MODE_SEALED_DEFLATED,
    OUTER_PHYSICAL,
    InnerNotAvailable,
    NestedVolume,
    RangeGrant,
    RangeNotGranted,
    open_inner_path,
    survey_nested,
)


@dataclasses.dataclass
class Check:
    cid: str
    title: str
    ok: bool
    detail: str = ''

    def as_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class Evidence:
    scenario: fx.Scenario
    checks: list[Check]
    stage_raw: Optional[dict[str, Any]] = None
    stage_partial: Optional[dict[str, Any]] = None
    stage_final: Optional[dict[str, Any]] = None


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def collect_evidence(scenario: Optional[fx.Scenario] = None) -> Evidence:
    s = scenario or fx.build_scenario()
    checks: list[Check] = []

    def check(cid: str, title: str, condition: bool, detail: str = '') -> bool:
        checks.append(Check(cid, title, bool(condition), detail))
        return bool(condition)

    # -- Sample integrity (handover-side ground truth) -------------------
    full_outer = zipfile.ZipFile(io.BytesIO(s.outer))
    outer_names = full_outer.namelist()
    check(
        'A1',
        '外卷恰有 raw.zip 与 packed.zip 两个真实条目',
        outer_names == [fx.RAW_ENTRY, fx.PACKED_ENTRY],
        f'outer namelist={outer_names}',
    )
    check(
        'A2',
        'raw.zip 外卷条目为 stored，packed.zip 为普通 Deflate',
        s.raw_outer['compress_type'] == zipfile.ZIP_STORED
        and s.packed_outer['compress_type'] == zipfile.ZIP_DEFLATED,
        f"raw method={s.raw_outer['compress_type']}, "
        f"packed method={s.packed_outer['compress_type']}",
    )
    raw_direct = zipfile.ZipFile(io.BytesIO(s.raw_inner))
    packed_direct = zipfile.ZipFile(io.BytesIO(s.packed_inner))
    raw_report_direct = raw_direct.read(fx.REPORT_NAME)
    packed_report_direct = packed_direct.read(fx.REPORT_NAME)
    check(
        'A3',
        '两个内卷的 report.csv 同值且与小样清单一致',
        raw_report_direct == s.report == packed_report_direct,
        f'report bytes={len(s.report)} sha256={_sha(s.report)[:16]}',
    )
    check(
        'A4',
        'raw 内卷 report.csv 自身采用 Deflate',
        raw_direct.getinfo(fx.REPORT_NAME).compress_type == zipfile.ZIP_DEFLATED,
        f"inner report compress_type={raw_direct.getinfo(fx.REPORT_NAME).compress_type}",
    )

    # -- Stage 1: raw handover windows only ------------------------------
    raw_volume = NestedVolume(s.outer, s.grant_raw, outer_name=s.outer_name)
    raw_entries = raw_volume.outer_entries()
    check(
        'B1',
        '仅凭 raw 的三段批准窗口解析出外卷条目 raw.zip(stored)',
        len(raw_entries) == 1
        and raw_entries[0].name == fx.RAW_ENTRY
        and raw_entries[0].compress_type == zipfile.ZIP_STORED
        and raw_entries[0].data_offset == s.raw_outer['data_offset']
        and raw_entries[0].file_size == s.raw_outer['file_size'],
        f'entries={[(e.name, e.compression_name, e.data_offset) for e in raw_entries]}',
    )

    raw_inner = raw_volume.inner(fx.RAW_ENTRY)
    check(
        'B2',
        'raw 内卷以 windowed-stored 模式给出独立 zipp.Path 与目录',
        raw_inner.mode == 'windowed-stored' and isinstance(raw_inner.path, zipp.Path),
        f'mode={raw_inner.mode} path={raw_inner.path!r}',
    )
    listed = [p.at for p in raw_inner.path.iterdir()]
    check(
        'B3',
        'raw 目录含 manifest.json、report.csv 与 bulk/ 目录',
        'manifest.json' in listed and fx.REPORT_NAME in listed and 'bulk/' in listed,
        f'iterdir={listed}',
    )
    member_by_index = {m.index: m for m in raw_inner.members}
    check(
        'B4',
        '目录按内卷原成员号编号：#0 manifest #1 report.csv #2 大成员',
        [m.name for m in raw_inner.members]
        == ['manifest.json', fx.REPORT_NAME, 'bulk/warehouse-dump.bin']
        and member_by_index[fx.RAW_REPORT_INDEX].compress_type == zipfile.ZIP_DEFLATED,
        f'members={[(m.index, m.name, m.compression_name, m.status) for m in raw_inner.members]}',
    )
    check(
        'B5',
        'report.csv 状态 available；未点名的大成员仅 directory-only',
        member_by_index[fx.RAW_REPORT_INDEX].status == AVAILABLE
        and member_by_index[fx.RAW_BIG_INDEX].status == 'directory-only'
        and member_by_index[0].status == 'directory-only',
        f"report={member_by_index[1].status}, big={member_by_index[2].status}",
    )

    raw_report_bytes = raw_inner.read(fx.RAW_REPORT_INDEX)
    raw_evidence = raw_inner.evidence(fx.RAW_REPORT_INDEX, raw_report_bytes)
    check(
        'B6',
        '据窗口查出的 raw report.csv 正文正确',
        raw_report_bytes == s.report,
        f'read {len(raw_report_bytes)} bytes sha256={_sha(raw_report_bytes)[:16]}',
    )

    report_window = s.windows['raw_report_member']
    report_read_spans = [
        (e['offset'], e['offset'] + e['size']) for e in raw_evidence.observed_reads
    ]
    all_within_window = all(
        report_window.contains(event['offset'], event['size'])
        for event in raw_evidence.observed_reads
    )
    check(
        'B7',
        'report 的实际读取只落在“真实内卷头+压缩正文”外卷窗口内',
        len(raw_evidence.observed_reads) == 3
        and report_read_spans[0] == (report_window.start, report_window.start + 30)
        and all_within_window,
        f'observed={report_read_spans} window=[{report_window.start},{report_window.stop})',
    )

    big_data_start, big_data_stop = s.raw_big['data_physical_span']
    big_touches = [
        event.as_dict()
        for event in raw_volume.source.audit
        if event.offset < big_data_stop and event.offset + event.size > big_data_start
    ]
    check(
        'B8',
        '没点名的另一大成员正文全程未被读取',
        big_touches == [],
        f'big data physical span=[{big_data_start},{big_data_stop}); '
        f'audit events={len(raw_volume.source.audit)}; touching={big_touches}',
    )

    check(
        'B9',
        '前者 Deflate report 的外卷物理范围仍仅对应内卷压缩字节',
        report_window.length
        == s.raw_report['local_header_length'] + s.raw_report['compress_size']
        and s.raw_report['compress_size'] < len(s.report)
        and raw_evidence.logical_offsets['compressed_size']
        == s.raw_report['compress_size']
        and raw_evidence.physical_ranges[0]['start'] == report_window.start
        and raw_evidence.physical_ranges[0]['stop'] == report_window.stop,
        f"window_len={report_window.length} = header "
        f"{s.raw_report['local_header_length']} + compressed "
        f"{s.raw_report['compress_size']}; decompressed={len(s.report)}",
    )

    denied_raised = False
    denied_detail = ''
    try:
        raw_volume.source.read_at(big_data_start, 16, layer='verification-denied-probe')
    except RangeNotGranted as exc:
        denied_raised = True
        denied_detail = str(exc)
    check(
        'B10',
        '越过批准窗口的直读被 RangeNotGranted 拒绝并留审计',
        denied_raised
        and any(
            not e.allowed and e.layer == 'verification-denied-probe'
            for e in raw_volume.source.audit
        ),
        denied_detail[:160],
    )

    raw_catalog_json = json.dumps(raw_volume.catalog().as_dict(), ensure_ascii=False)
    check(
        'B11',
        'raw 目录/状态/来源可序列化为报告',
        len(raw_catalog_json) > 0,
        f'catalog json {len(raw_catalog_json)} bytes',
    )

    # -- Stage 2: packed partial grant (table + late body segments) -------
    partial_volume = NestedVolume(
        s.outer, s.grant_packed_partial, outer_name=s.outer_name
    )
    partial_entries = partial_volume.outer_entries()
    check(
        'C1',
        '初次许可下外卷表给出两个实际条目及各自压缩写法',
        [(e.index, e.name, e.compression_name) for e in partial_entries]
        == [
            (fx.OUTER_RAW_INDEX, fx.RAW_ENTRY, 'stored'),
            (fx.OUTER_PACKED_INDEX, fx.PACKED_ENTRY, 'deflate'),
        ],
        f'entries={[(e.index, e.name, e.compression_name) for e in partial_entries]}',
    )
    check(
        'C2',
        '外卷表中的 packed 几何与小样一致',
        partial_entries[1].local_header_offset == s.packed_outer['local_header_offset']
        and partial_entries[1].data_offset == s.packed_outer['data_offset']
        and partial_entries[1].compress_size == s.packed_outer['compress_size']
        and partial_entries[1].file_size == s.packed_outer['file_size'],
        f"packed={partial_entries[1].as_dict()}",
    )

    packed_partial = partial_volume.inner(fx.PACKED_ENTRY)
    segment_starts = [(r.start, r.stop) for r in packed_partial.granted_segments]
    expected_segments = [(r.start, r.stop) for r in s.packed_tail_segments]
    check(
        'C3',
        'packed 初次状态为 sealed：无独立内卷 Path、成员目录不可得',
        packed_partial.mode == MODE_SEALED_DEFLATED
        and packed_partial.path is None
        and packed_partial.members == []
        and segment_starts == expected_segments,
        f'mode={packed_partial.mode}, segments={segment_starts}',
    )
    sealed_read_blocked = False
    try:
        packed_partial.read(fx.REPORT_NAME)
    except InnerNotAvailable:
        sealed_read_blocked = True
    check(
        'C4',
        'sealed 状态下查询 packed report 被明确拒绝',
        sealed_read_blocked,
        'InnerNotAvailable raised',
    )

    naive_guess = s.packed_outer['data_offset'] + s.packed_report['header_offset']
    naive_blocked = False
    try:
        partial_volume.source.read_at(
            naive_guess, 40, layer='verification-raw-formula-guess'
        )
    except RangeNotGranted:
        naive_blocked = True
    check(
        'C5',
        '不拿 raw 的内卷偏移公式猜 packed 的可领范围：猜测区间未获批',
        naive_blocked,
        f'naive stored-map guess physical offset={naive_guess} '
        f'(packed data_offset + inner report header_offset) is denied',
    )

    partial_catalog = partial_volume.catalog()
    packed_cat = partial_catalog.get_entry(fx.PACKED_ENTRY)
    raw_cat_partial = partial_catalog.get_entry(fx.RAW_ENTRY)
    check(
        'C6',
        '目录报告对 sealed packed 给状态与原因，对缺窗口的 raw 给 incomplete 且不崩溃',
        packed_cat.inner.mode == MODE_SEALED_DEFLATED
        and 'linear' in packed_cat.inner.sealed_reason
        and raw_cat_partial.inner.mode in ('evidence-incomplete', 'unavailable'),
        f"packed={packed_cat.inner.mode}; raw={raw_cat_partial.inner.mode}; "
        f"raw_error={raw_cat_partial.inner.error[:80]}",
    )

    # -- Stage 2b: grant expanded with the whole packed body --------------
    expanded_grant = s.grant_packed_partial.union(
        RangeGrant([s.windows['packed_full_body']])
    )
    expanded_volume = NestedVolume(s.outer, expanded_grant, outer_name=s.outer_name)
    packed_expanded = expanded_volume.inner(fx.PACKED_ENTRY)
    check(
        'D0',
        '整段压缩正文获准后 packed 正常解出独立内卷',
        packed_expanded.mode == 'deflated-image'
        and isinstance(packed_expanded.path, zipp.Path)
        and packed_expanded.inner_bytes == s.packed_inner,
        f'mode={packed_expanded.mode}, inner_bytes={len(packed_expanded.inner_bytes or b"")}',
    )

    # -- Stage 3: full final grant (all approvals) ------------------------
    final_volume = NestedVolume(s.outer, s.grant_final, outer_name=s.outer_name)
    final_catalog = final_volume.catalog()
    raw_final = final_volume.inner(fx.RAW_ENTRY)
    packed_final = final_volume.inner(fx.PACKED_ENTRY)

    check(
        'D1',
        '最终目录按实际外卷条目给出两套内卷成员号与状态',
        [c.entry.name for c in final_catalog.entries] == [fx.RAW_ENTRY, fx.PACKED_ENTRY]
        and [(m.index, m.name, m.status) for m in raw_final.members]
        == [
            (0, 'manifest.json', 'directory-only'),
            (1, fx.REPORT_NAME, AVAILABLE),
            (2, 'bulk/warehouse-dump.bin', 'directory-only'),
        ]
        and [(m.index, m.name, m.status) for m in packed_final.members]
        == [(0, fx.REPORT_NAME, AVAILABLE), (1, 'notes.txt', AVAILABLE)],
        json.dumps(final_catalog.as_dict()['outer_entries'], ensure_ascii=False)[:400],
    )

    packed_report_bytes = packed_final.read(fx.PACKED_REPORT_INDEX)
    packed_notes_bytes = packed_final.read(1)
    packed_evidence = packed_final.evidence(fx.PACKED_REPORT_INDEX, packed_report_bytes)
    check(
        'D2',
        'packed 解出后查到的 report.csv 与 notes.txt 正文正确',
        packed_report_bytes == s.report
        and packed_notes_bytes == b'packed inner notes: the outer entry is Deflate\n',
        f'packed report {len(packed_report_bytes)} bytes; notes={packed_notes_bytes!r}',
    )

    raw_recheck = NestedVolume(s.outer, s.grant_final, outer_name=s.outer_name)
    packed_recheck = NestedVolume(s.outer, s.grant_final, outer_name=s.outer_name)
    raw_member = raw_recheck.inner(fx.RAW_ENTRY).read_member(fx.RAW_REPORT_INDEX)
    packed_member = packed_recheck.inner(fx.PACKED_ENTRY).read_member(
        fx.PACKED_REPORT_INDEX
    )
    check(
        'D3',
        '两个 report.csv 同值同哈希但身份独立、可分别复查',
        raw_member.data == packed_member.data == s.report
        and raw_member.evidence.sha256 == packed_member.evidence.sha256
        and raw_member.evidence.identity != packed_member.evidence.identity
        and raw_member.evidence.outer_entry == fx.RAW_ENTRY
        and packed_member.evidence.outer_entry == fx.PACKED_ENTRY
        and raw_member.evidence.member_index == fx.RAW_REPORT_INDEX
        and packed_member.evidence.member_index == fx.PACKED_REPORT_INDEX,
        f"raw identity={raw_member.evidence.identity} sha={raw_member.evidence.sha256[:16]}; "
        f"packed identity={packed_member.evidence.identity} sha={packed_member.evidence.sha256[:16]}",
    )

    body_window = s.windows['packed_full_body']
    check(
        'D4',
        'packed 证据把解出位置标为内卷逻辑偏移，外卷物理来源仅为整段 Deflate 正文窗口',
        packed_evidence.coordinate_note.startswith('logical_offsets')
        and packed_evidence.logical_offsets['header_offset']
        == s.packed_report['header_offset']
        and packed_evidence.logical_offsets['data_offset']
        == s.packed_report['data_offset']
        and any(
            r['kind'] == fx.KIND_OUTER_BODY
            and r['start'] == body_window.start
            and r['stop'] == body_window.stop
            for r in packed_evidence.physical_ranges
        )
        and packed_final.build_reads[0].offset == body_window.start
        and packed_final.build_reads[0].size == body_window.length
        and all(r['space'] == OUTER_PHYSICAL for r in packed_evidence.physical_ranges),
        f'logical={packed_evidence.logical_offsets}; '
        f'physical={[(r["start"], r["stop"], r["kind"]) for r in packed_evidence.physical_ranges]}; '
        f'build_read={packed_final.build_reads[0].as_dict()}',
    )

    final_json = json.dumps(final_catalog.as_dict(), ensure_ascii=False, indent=2)
    check(
        'D5',
        '最终目录/状态/来源完整序列化为 JSON',
        'member_index' in final_json
        and 'backing_outer_ranges' in final_json
        and INNER_LOGICAL in final_json
        and OUTER_PHYSICAL in final_json,
        f'final catalog json {len(final_json)} bytes',
    )

    # -- Backward compatibility: ordinary single-layer Path --------------
    plain_buf = io.BytesIO()
    with zipfile.ZipFile(plain_buf, 'w') as plain_zf:
        plain_zf.writestr('plain/report.csv', b'ordinary single-layer value\n')
    plain_zf = zipfile.ZipFile(io.BytesIO(plain_buf.getvalue()))
    plain_zf.filename = 'plain.zip'
    plain_path = zipp.Path(plain_zf)
    plain_read = (plain_path / 'plain' / 'report.csv').read_bytes()
    check(
        'E1',
        '普通单层 zipp.Path 仍按现有方式打开',
        plain_read == b'ordinary single-layer value\n'
        and (plain_path / 'plain' / 'report.csv').exists(),
        f'plain read={plain_read!r}',
    )

    with tempfile.TemporaryDirectory(prefix='zipp-nested-') as tmp:
        on_disk = Path(tmp) / 'single.zip'
        with zipfile.ZipFile(on_disk, 'w') as disk_zf:
            disk_zf.writestr('a.txt', b'on-disk single layer')
        disk_path = zipp.Path(str(on_disk))
        disk_read = (disk_path / 'a.txt').read_bytes()
        check(
            'E2',
            '磁盘上的普通单层 Path 行为不变',
            disk_read == b'on-disk single layer',
            f'on-disk read={disk_read!r}',
        )

    # -- Helper entry points ----------------------------------------------
    helper_path = open_inner_path(s.outer, s.grant_raw, fx.RAW_ENTRY)
    check(
        'E3',
        'open_inner_path 直接返回可浏览的 zipp.Path',
        isinstance(helper_path, zipp.Path)
        and (helper_path / fx.REPORT_NAME).read_bytes() == s.report,
        f'helper path repr={helper_path!r}',
    )
    survey = survey_nested(s.outer, s.grant_final)
    check(
        'E4',
        'survey_nested 返回同一最终目录',
        [c.entry.name for c in survey.entries] == [fx.RAW_ENTRY, fx.PACKED_ENTRY],
        'survey entries match',
    )

    return Evidence(
        scenario=s,
        checks=checks,
        stage_raw={
            'catalog': raw_volume.catalog().as_dict(),
            'report_evidence': raw_evidence.as_dict(),
        },
        stage_partial={'catalog': partial_catalog.as_dict()},
        stage_final={
            'catalog': final_catalog.as_dict(),
            'raw_report_evidence': raw_member.evidence.as_dict(),
            'packed_report_evidence': packed_member.evidence.as_dict(),
        },
    )


def _print_report(evidence: Evidence) -> None:
    s = evidence.scenario
    print('=' * 78)
    print(f'GSB1109-PERSONAL-59504 嵌套外卷/内卷证据核查  ({fx.QUESTION_ID})')
    print(f'外卷: {s.outer_name}  {len(s.outer)} bytes  sha256={_sha(s.outer)[:24]}...')
    print('=' * 78)

    print('\n[阶段 1] raw.zip —— 外卷 stored，三段批准窗口')
    raw_cat = evidence.stage_raw['catalog']['outer_entries'][0]
    print(
        f"  外卷条目 #{raw_cat['entry']['index']} {raw_cat['entry']['name']} "
        f"method={raw_cat['entry']['compression']} "
        f"physical data_offset={raw_cat['entry']['data_offset']}"
    )
    for member in raw_cat['inner']['members']:
        ranges = (
            ','.join(
                f"[{r['start']},{r['stop']})/{r['kind']}"
                for r in member['backing_outer_ranges']
            )
            or '（无正文窗口）'
        )
        print(
            f"  内卷成员 #{member['member_index']} {member['name']:<32} "
            f"{member['compression']:<8} 状态={member['status']:<14} 来源={ranges}"
        )

    print('\n[阶段 2] packed.zip —— 外卷 Deflate，初次仅外卷表 + 压缩正文靠后几段')
    partial_packed = evidence.stage_partial['catalog']['outer_entries'][1]['inner']
    print(
        f"  状态={partial_packed['inner_mode']}  尾段数={len(partial_packed['granted_segments'])}"
    )
    for seg in partial_packed['granted_segments']:
        print(f"    批准尾段 [{seg['start']},{seg['stop']}) {seg['label']}")
    print(f"  原因: {partial_packed['sealed_reason']}")

    print('\n[阶段 3] 整段压缩正文获准 —— 解出独立内卷后复查')
    final_entries = evidence.stage_final['catalog']['outer_entries']
    for entry_cat in final_entries:
        entry = entry_cat['entry']
        inner = entry_cat['inner']
        print(
            f"  外卷条目 #{entry['index']} {entry['name']} "
            f"method={entry['compression']} -> 内卷模式={inner['inner_mode']}"
        )
        for member in inner['members']:
            ranges = ','.join(
                f"[{r['start']},{r['stop']})"
                for r in member['backing_outer_ranges'][:2]
            )
            print(
                f"    内卷成员 #{member['member_index']} {member['name']:<24} "
                f"{member['compression']:<8} 状态={member['status']:<10} "
                f"逻辑头偏移={member['logical_header_offset']} "
                f"外卷物理窗口={ranges}"
            )

    print('\n[两个 report.csv 分别复查]')
    for key in ('raw_report_evidence', 'packed_report_evidence'):
        ev = evidence.stage_final[key]
        print(f"  {ev['identity']}")
        print(
            f"    status={ev['status']} sha256={ev['sha256']} bytes={ev['content_length']}"
        )
        print(f"    layers={' -> '.join(ev['layers'])}")
        print(f"    logical_offsets={ev['logical_offsets']}")
        print(
            '    physical_ranges='
            + json.dumps(ev['physical_ranges'], ensure_ascii=False)
        )

    print('\n[核查项]')
    passed = sum(1 for c in evidence.checks if c.ok)
    for check in evidence.checks:
        mark = 'PASS' if check.ok else 'FAIL'
        print(f'  [{mark}] {check.cid} {check.title}')
        if not check.ok or '--verbose' in sys.argv:
            print(f'         {check.detail}')
    print('-' * 78)
    print(f'结果: {passed}/{len(evidence.checks)} 项通过')
    if passed == len(evidence.checks):
        print('全部题面要求均有可复跑证据。')
    else:
        print('存在失败项，见上方 FAIL 详情。')


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--json', metavar='PATH', help='write the full evidence report as JSON'
    )
    parser.add_argument(
        '--quiet', action='store_true', help='only print the check summary'
    )
    args = parser.parse_args(argv)

    evidence = collect_evidence()
    if args.json:
        payload = {
            'question_id': fx.QUESTION_ID,
            'outer_name': evidence.scenario.outer_name,
            'outer_sha256': _sha(evidence.scenario.outer),
            'all_passed': all(c.ok for c in evidence.checks),
            'checks': [c.as_dict() for c in evidence.checks],
            'stage_raw': evidence.stage_raw,
            'stage_partial': evidence.stage_partial,
            'stage_final': evidence.stage_final,
        }
        Path(args.json).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8'
        )
        print(f'JSON evidence written to {args.json}')

    if not args.quiet:
        _print_report(evidence)
    else:
        for check in evidence.checks:
            print(f"[{'PASS' if check.ok else 'FAIL'}] {check.cid} {check.title}")
        print(
            f"{sum(1 for c in evidence.checks if c.ok)}/{len(evidence.checks)} passed"
        )

    return 0 if all(c.ok for c in evidence.checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
