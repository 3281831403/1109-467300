import os
from zipfile import ZipFile

_ROOT = os.path.join(os.path.dirname(__file__), '..', '..')
OUT = os.path.join(_ROOT, 'test_files', 'parts')
XLSB_OUT = os.path.join(_ROOT, 'test_files', 'rich.xlsb')


def varint(value):
    out = b''
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out += bytes([byte | 0x80])
        else:
            return out + bytes([byte])


def record(rectype, payload=b''):
    return varint(rectype) + varint(len(payload)) + payload


def i32(value):
    return value.to_bytes(4, 'little')


def xstring(text):
    units = text.encode('utf-16-le')
    return i32(len(units) // 2) + units


def rich_string(text, runs):
    payload = bytes([1]) + i32(len(runs)) + xstring(text)
    for char_index, font_index in runs:
        payload += i32(char_index) + i32(font_index)
    return payload


def plain_string(text):
    return bytes([0]) + xstring(text)


def sst_item(text, runs=None):
    if runs is None:
        return record(19, plain_string(text))
    return record(19, rich_string(text, runs))


TEXT = 'A\U0002000BB'

# 0: record Jia, B (UTF-16 unit 3) uses font 7.
# 1: record Yi, same text, the run uses font 0 (not strike-through).
# 2: a plain shared string used by an ordinary text column.
sst = b''.join([
    record(159, i32(3) + i32(3)),
    sst_item(TEXT, [(3, 7)]),
    sst_item(TEXT, [(3, 0)]),
    sst_item('PLAIN'),
    record(160),
])
with open(os.path.join(OUT, 'richSharedStrings.bin'), 'wb') as fp:
    fp.write(sst)


def row_header(row):
    return record(0, i32(row))


def cell_isst(col, style, index):
    return record(7, i32(col) + i32(style) + i32(index))


def cell_st(col, style, payload):
    return record(6, i32(col) + i32(style) + payload)


def dimension(r1, c1, r2, c2):
    return record(148, i32(r1) + i32(c1) + i32(r2) + i32(c2))


# Sheet1: A1 and B3 both reference shared record Jia (index 0).
# D4 is an inline rich cell where only A uses font 8. E4 is plain inline text.
sheet1 = b''.join([
    record(129),
    dimension(0, 0, 3, 4),
    record(145),
    row_header(0),
    cell_isst(0, 0, 0),
    row_header(2),
    cell_isst(1, 0, 0),
    row_header(3),
    cell_st(3, 0, rich_string(TEXT, [(0, 8), (1, 0)])),
    cell_st(4, 0, plain_string('PLAIN')),
    record(146),
    record(130),
])
with open(os.path.join(OUT, 'richSheet1.bin'), 'wb') as fp:
    fp.write(sheet1)

# Sheet2: C7 references shared record Yi (index 1).
sheet2 = b''.join([
    record(129),
    dimension(0, 0, 6, 2),
    record(145),
    row_header(6),
    cell_isst(2, 0, 1),
    record(146),
    record(130),
])
with open(os.path.join(OUT, 'richSheet2.bin'), 'wb') as fp:
    fp.write(sheet2)


def bundle_sheet(sheet_id, rid, name):
    return record(156, i32(0) + i32(sheet_id) + xstring(rid) + xstring(name))


workbook = b''.join([
    record(131),
    record(153, i32(0) + i32(0) + xstring('')),
    record(143),
    bundle_sheet(1, 'rId1', 'Sheet1'),
    bundle_sheet(2, 'rId2', 'Sheet2'),
    record(144),
    record(132),
])
with open(os.path.join(OUT, 'richWorkbook.bin'), 'wb') as fp:
    fp.write(workbook)

# A run boundary at unit 2 lands inside the surrogate pair of U+2000B: only
# this shared string becomes unverifiable, neighbours stay readable.
split_sst = b''.join([
    record(159, i32(2) + i32(2)),
    sst_item('X\U0002000BBY', [(2, 7)]),
    sst_item('OK'),
    record(160),
])
with open(os.path.join(OUT, 'surrogateSharedStrings.bin'), 'wb') as fp:
    fp.write(split_sst)


CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="bin" ContentType="application/vnd.ms-excel.sheet.binary.macroEnabled.main"/>'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.bin" ContentType="application/vnd.ms-excel.sheet.binary.macroEnabled.main"/>'
    '<Override PartName="/xl/worksheets/sheet1.bin" ContentType="application/vnd.ms-excel.worksheet"/>'
    '<Override PartName="/xl/worksheets/sheet2.bin" ContentType="application/vnd.ms-excel.worksheet"/>'
    '<Override PartName="/xl/sharedStrings.bin" ContentType="application/vnd.ms-excel.sharedStrings"/>'
    '</Types>'
)
ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.bin"/>'
    '</Relationships>'
)
WORKBOOK_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.bin"/>'
    '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.bin"/>'
    '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.bin"/>'
    '</Relationships>'
)

with ZipFile(XLSB_OUT, 'w') as zf:
    zf.writestr('[Content_Types].xml', CONTENT_TYPES)
    zf.writestr('_rels/.rels', ROOT_RELS)
    zf.writestr('xl/_rels/workbook.bin.rels', WORKBOOK_RELS)
    zf.writestr('xl/workbook.bin', workbook)
    zf.writestr('xl/sharedStrings.bin', sst)
    zf.writestr('xl/worksheets/sheet1.bin', sheet1)
    zf.writestr('xl/worksheets/sheet2.bin', sheet2)

print('generated', len(sst), len(sheet1), len(sheet2), len(workbook))
