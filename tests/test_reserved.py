import fdt
import pytest


CONFLICT_CASE = '''/dts-v1/;
/memreserve/ 0x0 0x100;
/memreserve/ 0x80 0x100;

/ {
    #address-cells = <2>;
    #size-cells = <2>;

    reserved-memory {
        #address-cells = <1>;
        #size-cells = <1>;
        ranges;

        cold@40 {
            reg = <0x40 0x80>;
            no-map;
        };

        temp@80 {
            reg = <0x80 0x80>;
            reusable;
        };
    };
};
'''

DISABLED_CASE = CONFLICT_CASE.replace(
    '            reusable;\n',
    '            reusable;\n            status = "disabled";\n')


def build(text):
    return fdt.audit_reservations(fdt.parse_dts(text))


def test_header_and_tree_declarations_are_separate():
    report = build(CONFLICT_CASE)

    assert len(report.declarations) == 4
    assert [item.uid for item in report.declarations] == [
        'header[0]',
        'header[1]',
        'tree:/reserved-memory/cold@40:reg[0]',
        'tree:/reserved-memory/temp@80:reg[0]',
    ]
    assert report.lookup_origin(0x10) == 'header'
    assert report.lookup_origin(0x50) == 'both'
    assert report.lookup_origin(0x90) == 'both'
    assert report.lookup_origin(0x110) == 'header'
    assert report.lookup_origin(0x200) == 'none'


def test_each_address_returns_each_covering_evidence():
    report = build(CONFLICT_CASE)
    matches = report.lookup(0x90)

    assert [item.uid for item in matches] == [
        'header[0]',
        'tree:/reserved-memory/cold@40:reg[0]',
        'header[1]',
        'tree:/reserved-memory/temp@80:reg[0]',
    ]
    assert set(item.source for item in matches) == {'header', 'tree'}


def test_no_map_and_reusable_overlap_is_pending_review():
    report = build(CONFLICT_CASE)

    assert len(report.pending_review) == 1
    segment = report.pending_review[0]
    assert (segment.start, segment.end) == (0x80, 0xC0)
    assert segment.size == 64
    assert 'tree:/reserved-memory/cold@40:reg[0]' in segment.uids
    assert 'tree:/reserved-memory/temp@80:reg[0]' in segment.uids


def test_header_does_not_choose_tree_qualification():
    report = build(CONFLICT_CASE)
    header_only = [item for item in report.declarations if item.source == 'header']

    assert all(item.flags == () for item in header_only)
    assert not any(segment.pending_review for segment in report.segments
                   if not any(uid.startswith('tree:') for uid in segment.uids))


def test_disabled_tree_declaration_is_evidence_only():
    report = build(DISABLED_CASE)
    temp = report.declarations[3]

    assert temp.uid == 'tree:/reserved-memory/temp@80:reg[0]'
    assert temp.disabled
    assert temp.evidence_only
    assert not temp.active
    assert report.lookup_origin(0x90) == 'both'
    assert any(item.uid == temp.uid for item in report.lookup(0x90))


def test_unique_bytes_counted_once():
    active_report = build(CONFLICT_CASE)
    disabled_report = build(DISABLED_CASE)

    assert active_report.header_bytes == 384
    assert active_report.total_bytes == 384
    assert active_report.tree_bytes == 192
    assert disabled_report.header_bytes == 384
    assert disabled_report.total_bytes == 384
    assert disabled_report.tree_bytes == 128


def test_duplicate_start_header_entries_are_both_retained():
    short_header = (
        '/dts-v1/;\n'
        '/memreserve/ 0x0 0x100;\n'
        '/memreserve/ 0x80 0x100;\n'
        '/memreserve/ 0x80 0x20;\n'
        '\n'
        '/ {\n'
        '    reserved-memory {\n'
        '        #address-cells = <1>;\n'
        '        #size-cells = <1>;\n'
        '        ranges;\n'
        '        leaf {\n'
        '            reg = <0x80 0x40>;\n'
        '            no-map;\n'
        '        };\n'
        '    };\n'
        '};\n'
    )

    report = fdt.audit_reservations(fdt.parse_dts(short_header))
    same_start = [item for item in report.lookup(0x90)
                  if item.source == 'header' and item.start == 0x80]
    assert len(same_start) == 2
    assert sorted(item.size for item in same_start) == [0x20, 0x100]

    blob = fdt.parse_dts(short_header).to_dtb(version=17)
    rebuilt = fdt.audit_reservations(fdt.parse_dtb(blob))
    rebuilt_same = [item for item in rebuilt.lookup(0x90)
                    if item.source == 'header' and item.start == 0x80]
    assert len(rebuilt_same) == 2
    assert sorted(item.size for item in rebuilt_same) == [0x20, 0x100]


def test_multi_reg_and_two_cell_addresses():
    text = '''/dts-v1/;
/ {
    reserved-memory {
        #address-cells = <2>;
        #size-cells = <2>;
        ranges;

        big@100000000 {
            reg = <0x1 0x00000000 0x0 0x1000>,
                  <0x2 0x00000000 0x0 0x2000>;
            no-map;
        };
    };
};
'''
    report = fdt.audit_reservations(fdt.parse_dts(text))

    assert len(report.declarations) == 2
    assert report.declarations[0].start == 0x100000000
    assert report.declarations[0].end == 0x100001000
    assert report.declarations[1].start == 0x200000000
    assert report.declarations[1].end == 0x200002000
    assert report.total_bytes == 0x3000
    assert report.lookup_origin(0x100000100) == 'tree'

    blob = fdt.parse_dts(text).to_dtb(version=17)
    rebuilt = fdt.audit_reservations(fdt.parse_dtb(blob))
    assert [(item.start, item.end) for item in rebuilt.declarations] == [
        (0x100000000, 0x100001000),
        (0x200000000, 0x200002000),
    ]
    assert rebuilt.declarations[0].address_cells == 2
    assert rebuilt.declarations[0].size_cells == 2


def test_ranges_must_be_explicitly_empty():
    text = '''/dts-v1/;
/ {
    reserved-memory {
        #address-cells = <1>;
        #size-cells = <1>;
        ranges = <0x0 0x0 0x1000>;

        child@0 {
            reg = <0x0 0x100>;
            no-map;
        };
    };
};
'''
    report = fdt.audit_reservations(fdt.parse_dts(text))

    assert report.declarations == []
    assert report.issues
    assert 'ranges is not an explicit empty value' in report.issues[0]


def test_acceptance_replay_across_dtb_round_trips():
    report = build(CONFLICT_CASE)
    assert report.total_bytes == 384
    assert report.header_bytes == 384
    assert report.tree_bytes == 192
    assert report.lookup_origin(0x90) == 'both'

    disabled = build(DISABLED_CASE)
    assert disabled.total_bytes == 384
    assert disabled.header_bytes == 384
    assert disabled.tree_bytes == 128
    assert disabled.pending_review == []
    assert [item.uid for item in disabled.lookup(0x90)] == [
        'header[0]',
        'tree:/reserved-memory/cold@40:reg[0]',
        'header[1]',
        'tree:/reserved-memory/temp@80:reg[0]',
    ]

    for text in (CONFLICT_CASE, DISABLED_CASE):
        obj = fdt.parse_dts(text)
        reparsed = fdt.parse_dtb(obj.to_dtb(version=17))
        rebuilt = fdt.audit_reservations(reparsed)
        assert rebuilt.total_bytes == 384
        assert rebuilt.header_bytes == 384
        assert rebuilt.header_bytes == 384


def test_ranges_and_cells_inherited_from_root():
    text = '''/dts-v1/;
/ {
    #address-cells = <1>;
    #size-cells = <1>;
    reserved-memory {
        ranges;
        region@100 {
            reg = <0x100 0x40>;
            no-map;
        };
    };
};
'''
    report = fdt.audit_reservations(fdt.parse_dts(text))

    assert len(report.declarations) == 1
    assert report.declarations[0].start == 0x100
    assert report.declarations[0].end == 0x140


def test_identical_duplicate_ranges_remain_individually_queryable():
    text = '''/dts-v1/;
/memreserve/ 0x100 0x40;
/memreserve/ 0x100 0x40;
/ {
    reserved-memory {
        #address-cells = <1>;
        #size-cells = <1>;
        ranges;
        pair@100 {
            reg = <0x100 0x40>;
            no-map;
        };
    };
};
'''
    report = fdt.audit_reservations(fdt.parse_dts(text))

    assert report.total_bytes == 0x40
    matches = report.lookup_exact(0x100, 0x40)
    assert len(matches) == 3
    assert len({item.uid for item in matches}) == 3


def test_two_address_one_size_cell():
    text = '''/dts-v1/;
/ {
    reserved-memory {
        #address-cells = <2>;
        #size-cells = <1>;
        ranges;

        wide@100000000 {
            reg = <0x1 0x0 0x1000>;
            no-map;
        };
    };
};
'''
    report = fdt.audit_reservations(fdt.parse_dts(text))

    assert len(report.declarations) == 1
    assert report.declarations[0].start == 0x100000000
    assert report.declarations[0].end == 0x100001000
    assert report.declarations[0].size == 0x1000


def test_json_report_lookup_origin():
    report = build(CONFLICT_CASE)
    parsed = __import__('json').loads(report.to_json(addresses=[0x90]))

    assert parsed['lookups'][0]['origin'] == 'both'
    assert parsed['totals']['total_bytes'] == 384
    assert len(parsed['pending_review']) == 1
