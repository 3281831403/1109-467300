"""Tests for ambiguous multi-layout batch import and signature confirmation."""

import io
import json
from pathlib import Path

import pytest

from fixwidth import (
    BatchError,
    BatchFormatError,
    BatchImporter,
    CandidateLayout,
    Column,
    Signature,
    confirm_batch,
    import_batch,
    load_candidate_layout,
    load_signature,
    parse_batch_header,
    preview_batch,
    stage_batch,
    stage_records,
)
from fixwidth.batch import Failure, evaluate_candidate

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_BATCH = REPO_ROOT / 'example' / 'batch'


# Canonical narrative fixture: 3 fixed 20-byte records.  In record 2 (index 1)
# the bytes C3 A9 (UTF-8 for e-acute) sit exactly on layout A's column
# boundary, while layout B keeps them inside one UTF-8 column.
def canonical_records():
    return [
        bytes.fromhex('30303031' + '30303130' + '534b553031' + '4f4b2020202020'),
        bytes.fromhex('30303032' + '30303037' + '41422043c3' + 'a9202020202020'),
        bytes.fromhex('30303033' + '30303231' + '4954454d33' + '444f4e45202020'),
    ]


def layout_a(encoding='windows-1252'):
    # 甲: C3/A9 split across goods[8,13) and mark[13,20); qty is [4,8).
    return CandidateLayout('甲布局', encoding=encoding, columns=[
        Column('id', 0, 4, 'int'),
        Column('qty', 4, 8, 'int'),
        Column('goods', 8, 13, 'str'),
        Column('mark', 13, 20, 'str'),
    ])


def layout_b():
    # 乙: UTF-8 column label[8,14) contains C3 A9 as one character;
    # qty is shifted to [4,7) with a raw firmware_tag skip at [7,8).
    return CandidateLayout('乙布局', encoding='utf-8', columns=[
        Column('id', 0, 4, 'int'),
        Column('qty', 4, 7, 'int'),
        Column('label', 8, 14, 'str'),
        Column('tail', 14, 20, 'str'),
    ], skips=[('firmware_tag', 7, 8)])


def approval_sheet():
    return Signature('审批单', reject_columns=['goods'])


def stamp_sheet():
    return Signature('签章单', correct_ranges={'qty': (4, 8)})


def test_parse_batch_header_forms():
    header = parse_batch_header(b'60 3\n')
    assert header.body_bytes == 60
    assert header.record_count == 3
    assert header.record_length == 20

    keyed = parse_batch_header('body_bytes=60 record_count=3')
    assert keyed[:3] == header[:3]

    chinese = parse_batch_header('正文字节 60 记录数 3')
    assert (chinese.body_bytes, chinese.record_count,
            chinese.record_length) == (60, 3, 20)

    comma = parse_batch_header('120, 4')
    assert (comma.body_bytes, comma.record_count,
            comma.record_length) == (120, 4, 30)

    with pytest.raises(BatchFormatError):
        parse_batch_header(b'no numbers here')
    with pytest.raises(BatchFormatError):
        parse_batch_header(b'61 3')  # 61 not divisible by 3


def test_stage_batch_from_stream_verifies_contract_and_reads_once():
    records = canonical_records()
    stream = io.BytesIO(b'60 3\n' + b''.join(r + b'\n' for r in records))

    staged = stage_batch(stream, source_name='batch.txt')
    assert staged.header.record_length == 20
    assert staged.records == records
    assert len(staged) == 3

    # The same staged copy is reusable; the forward-only source is never
    # revisited by preview/confirmation.
    preview = preview_batch(staged, [layout_a(), layout_b()])
    assert preview.feasible_names == ['甲布局', '乙布局']
    resolution = preview.confirm([approval_sheet(), stamp_sheet()])
    assert resolution.status == 'no_solution'


def test_stage_batch_consumes_generator_once():
    records = canonical_records()
    lines = iter([b'60 3\n'] + [r + b'\n' for r in records])
    consumed = []

    class CountingIterator:
        def __init__(self, inner):
            self._inner = iter(inner)
            self.pulls = 0

        def __iter__(self):
            return self

        def __next__(self):
            value = next(self._inner)
            self.pulls += 1
            consumed.append(value)
            return value

    source = CountingIterator(lines)
    staged = stage_batch(source)
    assert source.pulls == 4  # header + 3 records, each pulled once
    assert staged.records == records

    preview = preview_batch(staged, [layout_a()])
    assert preview.feasible_names == ['甲布局']
    assert source.pulls == 4  # confirmation does not read the source again


def test_stage_batch_rejects_count_and_byte_mismatch():
    records = canonical_records()
    wrong_count = io.BytesIO(b'60 2\n' + b''.join(r + b'\n' for r in records))
    with pytest.raises(BatchFormatError, match='declares 2 records'):
        stage_batch(wrong_count)

    wrong_bytes = io.BytesIO(b'57 3\n' + b''.join(r + b'\n' for r in records))
    with pytest.raises(BatchFormatError, match='body bytes'):
        stage_batch(wrong_bytes)

    short_record = stage_records([b'0001', b'0002'])
    assert short_record.header.record_length == 4
    with pytest.raises(BatchFormatError):
        stage_records([b'0001', b'00022'])


def test_preview_reports_common_values_and_divergent_readings():
    staged = stage_records(canonical_records())
    preview = preview_batch(staged, [layout_a(), layout_b()])

    assert preview.feasible_names == ['甲布局', '乙布局']

    # Only the shared first integer column is common to every feasible layout.
    assert [dict(row) for row in preview.common_rows] == [
        {'id': 1}, {'id': 2}, {'id': 3}]
    common = preview.common_columns[0]
    assert common.name == 'id'
    assert common.names == ['id', 'id']
    assert common.values == [1, 2, 3]
    assert common.aligned_by == 'name'

    divergent = {column.position: column for column in preview.divergent_columns}
    qty = divergent[1]
    assert qty.names == ['qty', 'qty']
    assert qty.values_by_layout['甲布局'] == [10, 7, 21]
    assert qty.values_by_layout['乙布局'] == [1, 0, 2]

    text_slot = divergent[2]
    assert text_slot.values_by_layout['甲布局'][1] == 'AB CÃ'  # cp1252 C3
    assert text_slot.values_by_layout['乙布局'][1] == 'AB Cé'  # utf-8 C3 A9


def test_signatures_eliminate_both_candidates_with_evidence():
    preview = preview_batch(stage_records(canonical_records()),
                            [layout_a(), layout_b()])
    resolution = preview.confirm([approval_sheet(), stamp_sheet()])

    assert resolution.status == 'no_solution'
    assert resolution.selected is None
    assert resolution.rows is None
    assert set(resolution.evidence_by_candidate) == {'甲布局', '乙布局'}

    a_evidence = resolution.evidence_by_candidate['甲布局']
    assert len(a_evidence) == 1
    a_failure = a_evidence[0]
    assert isinstance(a_failure, Failure)
    assert a_failure.kind == 'signature'
    assert a_failure.column == 'goods'
    assert a_failure.declaration == '审批单'
    assert 'deprecated' in a_failure.message or 'erroneous' in a_failure.message

    b_evidence = resolution.evidence_by_candidate['乙布局']
    assert len(b_evidence) == 1
    b_failure = b_evidence[0]
    assert b_failure.kind == 'signature'
    assert b_failure.column == 'qty'
    assert b_failure.expected == '[4, 8)'
    assert b_failure.actual == '[4, 7)'
    assert b_failure.declaration == '签章单'

    serialized = json.dumps(resolution.to_dict(), ensure_ascii=False, default=str)
    assert 'no_solution' in serialized
    with pytest.raises(Exception, match='No layout candidate survives'):
        resolution.raise_if_unresolved()


def test_unique_survivor_produces_one_layout_report_only():
    preview = preview_batch(stage_records(canonical_records()),
                            [layout_a(), layout_b()])
    # The stamp confirms A's qty range; B's shifted range is rejected.
    resolution = preview.confirm(stamp_sheet())

    assert resolution.status == 'confirmed'
    assert resolution.selected.layout.name == '甲布局'
    assert resolution.equivalent is False
    assert [dict(row) for row in resolution.rows] == [
        {'id': 1, 'qty': 10, 'goods': 'SKU01', 'mark': 'OK'},
        {'id': 2, 'qty': 7, 'goods': 'AB CÃ', 'mark': '©'},
        {'id': 3, 'qty': 21, 'goods': 'ITEM3', 'mark': 'DONE'},
    ]
    # The formal report belongs to A wholesale: B-only columns never appear.
    assert 'label' not in resolution.rows[0]
    assert 'tail' not in resolution.rows[0]
    assert resolution.confirmed and resolution.raise_if_unresolved() is resolution


def test_ambiguous_solutions_hand_back_reviewable_candidates():
    resolution = import_batch(stage_records(canonical_records()),
                              [layout_a(), layout_b()])
    assert resolution.status == 'ambiguous'
    assert resolution.rows is None
    assert len(resolution.candidates) == 2
    names = [report.layout.name for report in resolution.candidates]
    assert names == ['甲布局', '乙布局']
    for report in resolution.candidates:
        assert report.feasible and report.rows is not None
    with pytest.raises(BatchError, match='Multiple layout candidates'):
        resolution.raise_if_unresolved()


def test_equivalent_survivors_confirmed_without_mixing():
    records = stage_records(canonical_records())
    # Two differently named candidates with identical ranges and values.
    first = CandidateLayout('A', encoding='windows-1252', columns=[
        Column('id', 0, 4, 'int'), Column('qty', 4, 8, 'int'),
        Column('goods', 8, 13, 'str'), Column('mark', 13, 20, 'str')])
    second = CandidateLayout('A-twin', encoding='windows-1252', columns=[
        Column('id', 0, 4, 'int'), Column('qty', 4, 8, 'int'),
        Column('goods', 8, 13, 'str'), Column('mark', 13, 20, 'str')])
    resolution = confirm_batch(preview_batch(records, [first, second]))
    assert resolution.status == 'confirmed'
    assert resolution.equivalent is True
    assert resolution.selected.layout.name == 'A'
    assert len(resolution.rows) == 3


def test_hard_decode_failure_is_collected_as_candidate_evidence():
    # If A's goods column is declared UTF-8, the lone trailing C3 in record 2
    # is an incomplete multibyte sequence: A is infeasible at preview time.
    broken_a = layout_a(encoding='utf-8')
    report = evaluate_candidate(broken_a, stage_records(canonical_records()))
    assert report.feasible is False
    decode_failures = [f for f in report.failures if f.kind == 'decode']
    goods_failures = [f for f in decode_failures if f.column == 'goods']
    assert len(goods_failures) == 1
    failure = goods_failures[0]
    assert failure.record_index == 1
    assert failure.raw_hex == '41422043c3'
    assert failure.encoding == 'utf-8'
    assert ('end of data' in failure.message
            or 'incomplete' in failure.message
            or 'invalid' in failure.message)
    # The stray A9 continuation byte at the start of A's mark column fails too.
    mark_failures = [f for f in decode_failures if f.column == 'mark']
    assert mark_failures and mark_failures[0].raw_hex.startswith('a9')

    preview = preview_batch(stage_records(canonical_records()),
                            [broken_a, layout_b()])
    assert preview.feasible_names == ['乙布局']

    # The stamp then eliminates B too; A's decode evidence survives in the
    # no-solution evidence alongside the signature range evidence for B.
    resolution = preview.confirm([approval_sheet(), stamp_sheet()])
    assert resolution.status == 'no_solution'
    a_kinds = [f.kind for f in resolution.evidence_by_candidate['甲布局']]
    assert 'decode' in a_kinds
    b_kinds = [f.kind for f in resolution.evidence_by_candidate['乙布局']]
    assert 'signature' in b_kinds


def test_conversion_and_range_failures_are_evidence():
    staged = stage_records(canonical_records())
    bad_type = CandidateLayout('bad-int', columns=[
        Column('id', 0, 4, 'int'),
        Column('qty', 8, 13, 'int'),  # text bytes at [8,13) are not integers
    ])
    report = evaluate_candidate(bad_type, staged)
    assert not report.feasible
    kinds = {failure.kind for failure in report.failures}
    assert 'convert' in kinds

    out_of_range = CandidateLayout('too-wide', columns=[
        Column('id', 0, 4, 'int'),
        Column('phantom', 18, 25, 'str'),
    ])
    report = evaluate_candidate(out_of_range, staged)
    assert any(f.kind == 'range' and f.column == 'phantom'
               for f in report.failures)


def test_legacy_width_spec_continues_to_work_through_new_entry():
    records = [b'01Bob  ', b'02Susan', b'03Amy  ']
    staged = stage_records(records)
    legacy = CandidateLayout.from_spec(
        [(2, 'int', 'row_id'), (5, 'str', 'name')], name='legacy')
    report = evaluate_candidate(legacy, staged)
    assert report.feasible
    assert report.rows == [
        dict(row) for row in [
            {'row_id': 1, 'name': 'Bob'},
            {'row_id': 2, 'name': 'Susan'},
            {'row_id': 3, 'name': 'Amy'},
        ]
    ]

    resolution = import_batch(staged, [
        [(2, 'int', 'row_id'), (5, 'str', 'name')]])
    assert resolution.status == 'confirmed'
    assert resolution.rows[0]['row_id'] == 1

    # A bare legacy column spec is accepted as one candidate layout too.
    direct = preview_batch(staged, [(2, 'int', 'row_id'), (5, 'str', 'name')])
    assert direct.feasible_names == ['layout']
    assert direct.common_rows[0] == {'row_id': 1, 'name': 'Bob'}

    # A bare rich range spec is likewise wrapped as one layout.
    rich = preview_batch(stage_records(canonical_records()), [
        (0, 4, 'int', 'id'), (4, 8, 'int', 'qty')])
    assert rich.feasible_names == ['layout']
    assert rich.common_columns[0].values == [1, 2, 3]


def test_batch_importer_stateful_two_phase_flow():
    importer = BatchImporter([layout_a(), layout_b()])
    preview = importer.preview(io.BytesIO(
        b'60 3\n' + b''.join(r + b'\n' for r in canonical_records())))
    assert len(preview.common_rows) == 3
    resolution = importer.confirm([approval_sheet(), stamp_sheet()])
    assert resolution.status == 'no_solution'

    fresh = BatchImporter([layout_a(), layout_b()])
    resolution_once = fresh.import_once(
        io.BytesIO(b'60 3\n' + b''.join(r + b'\n' for r in canonical_records())),
        [stamp_sheet()])
    assert resolution_once.status == 'confirmed'
    assert resolution_once.selected.name == '甲布局'

    with pytest.raises(BatchError):
        BatchImporter([layout_a()]).confirm()


def test_signature_from_mapping_and_json(tmp_path):
    sheet = Signature.from_mapping({
        'name': 'dict-sheet',
        'reject_columns': ['goods'],
        'correct_ranges': {'qty': [4, 8]},
    })
    assert sheet.name == 'dict-sheet'
    assert sheet.correct_ranges['qty'] == (4, 8)

    sig_path = tmp_path / 'sig.json'
    sig_path.write_text(json.dumps(sheet.to_dict()), encoding='utf-8')
    loaded = load_signature(str(sig_path))
    assert loaded.name == 'dict-sheet'
    assert loaded.reject_columns == ('goods',)
    assert loaded.correct_ranges['qty'] == (4, 8)


def test_disk_spool_writes_raw_records(tmp_path):
    spool = tmp_path / 'spool'
    staged = stage_batch(
        io.BytesIO(b'60 3\n' + b''.join(r + b'\n' for r in canonical_records())),
        spool_dir=str(spool))
    assert staged.staging_dir == str(spool)
    record_files = sorted((spool / 'records').glob('record-*.bin'))
    assert len(record_files) == 3
    assert record_files[1].read_bytes() == canonical_records()[1]
    assert (spool / 'batch-header.txt').read_bytes().startswith(b'60 3')


def test_example_files_end_to_end_and_no_hybrid_report():
    data_path = EXAMPLE_BATCH / 'batch-order.txt'
    layout_a_path = EXAMPLE_BATCH / 'layout-a.layout'
    layout_b_path = EXAMPLE_BATCH / 'layout-b.layout'
    approval_path = EXAMPLE_BATCH / 'approval.signature'
    stamp_path = EXAMPLE_BATCH / 'stamp.signature'

    candidates = [load_candidate_layout(str(layout_a_path)),
                  load_candidate_layout(str(layout_b_path))]
    assert candidates[0].name == '甲布局'
    assert candidates[1].name == '乙布局'
    assert candidates[0].columns[2].encoding == 'windows-1252'
    assert candidates[1].skips[0].name == 'firmware_tag'

    approval = load_signature(str(approval_path))
    stamp = load_signature(str(stamp_path))
    assert approval.reject_columns == ('goods',)
    assert stamp.correct_ranges['qty'] == (4, 8)

    preview = preview_batch(str(data_path), candidates)
    assert preview.feasible_names == ['甲布局', '乙布局']
    assert [row['id'] for row in preview.common_rows] == [1, 2, 3]

    resolved = confirm_batch(preview, [approval, stamp])
    assert resolved.status == 'no_solution'
    assert {f.kind for f in resolved.evidence_by_candidate['甲布局']} == {'signature'}
    assert {f.kind for f in resolved.evidence_by_candidate['乙布局']} == {'signature'}

    stamped = confirm_batch(preview, stamp)
    assert stamped.status == 'confirmed'
    assert list(stamped.rows[1].keys()) == ['id', 'qty', 'goods', 'mark']
    assert stamped.rows[1]['goods'] == 'AB CÃ'
    assert stamped.rows[1]['mark'] == '©'


def test_package_exports_and_aliases():
    import fixwidth

    assert fixwidth.import_batch is fixwidth.parse_batch
    assert fixwidth.read_batch is fixwidth.import_batch
    assert fixwidth.load_batch is fixwidth.import_batch
    assert fixwidth.BatchReader is fixwidth.BatchImporter
    assert fixwidth.LayoutCandidate is fixwidth.CandidateLayout
    assert fixwidth.StampSheet is fixwidth.Signature
    assert fixwidth.BatchPreview is fixwidth.Preview
    assert fixwidth.ImportResult is fixwidth.Resolution

    # Raw whole-file bytes are accepted as a one-shot source.
    raw = b'60 3\n' + b''.join(r + b'\n' for r in canonical_records())
    resolution = fixwidth.import_batch(raw, [layout_a(), layout_b()])
    assert resolution.status == 'ambiguous'
    assert [row['id'] for row in resolution.candidates[0].rows] == [1, 2, 3]


def test_batch_cli_preview_and_confirm_exit_codes(capsys, tmp_path):
    from fixwidth.batch_cli import cli

    data = str(EXAMPLE_BATCH / 'batch-order.txt')
    la = str(EXAMPLE_BATCH / 'layout-a.layout')
    lb = str(EXAMPLE_BATCH / 'layout-b.layout')
    approval = str(EXAMPLE_BATCH / 'approval.signature')
    stamp = str(EXAMPLE_BATCH / 'stamp.signature')

    stdout = io.StringIO()
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr('sys.stdout', stdout)
        code = cli(['preview', data, '--layout', la, '--layout', lb])
    assert code == 0
    assert stdout.getvalue().splitlines()[0] == 'id'
    assert stdout.getvalue().splitlines()[1:] == ['1', '2', '3']

    json_out = io.StringIO()
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr('sys.stdout', json_out)
        code = cli(['preview', data, '--layout', la, '--layout', lb, '--json'])
    assert code == 0
    report = json.loads(json_out.getvalue())
    assert report['common_rows'] == [{'id': 1}, {'id': 2}, {'id': 3}]

    err = io.StringIO()
    out = io.StringIO()
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr('sys.stderr', err)
        monkeypatch.setattr('sys.stdout', out)
        code = cli(['confirm', data, '--layout', la, '--layout', lb,
                    '--signature', approval, '--signature', stamp])
    assert code == 3
    assert 'no_solution' in err.getvalue()
    assert out.getvalue() == ''

    out = io.StringIO()
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr('sys.stdout', out)
        code = cli(['confirm', data, '--layout', la, '--layout', lb,
                    '--signature', stamp])
    assert code == 0
    header_line, second_line = out.getvalue().splitlines()[:2]
    assert header_line == 'id\tqty\tgoods\tmark'
    assert second_line == '1\t10\tSKU01\tOK'
