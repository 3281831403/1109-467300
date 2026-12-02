"""Audit Thrift Compact field ordering with the repo's real thriftpy2 0.8.0b1.

Top-level (sensor summary) fields:
  fid 2  : i32, value 23
  fid 14 : nested struct Inner
  fid 25 : bool, value False (explicitly present, must NOT be skipped)

Approval constraint: fid 25 must be written before fid 2.

Inner fields:
  fid 1 : i32, value 7      (must be written last)
  fid 3 : i16, value 120
  fid 6 : bool, value True
"""
from io import BytesIO
from itertools import permutations

from thriftpy2.protocol import compact
from thriftpy2.thrift import TPayload, TType


class Inner(TPayload):
    thrift_spec = {
        1: (TType.I32, "code", False),
        3: (TType.I16, "reading", False),
        6: (TType.BOOL, "flag", False),
    }
    default_spec = [("code", None), ("reading", None), ("flag", None)]


class Top(TPayload):
    thrift_spec = {
        2: (TType.I32, "temp", False),
        14: (TType.STRUCT, "inner", Inner, False),
        25: (TType.BOOL, "alarm", False),
    }
    default_spec = [("temp", None), ("inner", None), ("alarm", None)]


def new_proto():
    buf = BytesIO()
    return buf, compact.TCompactProtocol(buf)


def write_inner_tracked(proto, order, values):
    """Write one Inner struct field-by-field, tracking header/value sizes."""
    proto._write_struct_begin()
    rows = []
    for fid in order:
        spec = Inner.thrift_spec[fid]
        ftype, fname = spec[0], spec[1]
        start = proto.trans.tell()
        proto._write_field_begin(fname, ftype, fid)
        after_header = proto.trans.tell()
        proto._write_val(ftype, values[fname])
        end = proto.trans.tell()
        if ftype == TType.BOOL:
            # BOOL writes nothing at field_begin; its single header byte
            # (delta<<4 | TRUE/FALSE) is emitted inside _write_val.
            hsize, vsize = end - start, 0
        else:
            hsize, vsize = after_header - start, end - after_header
        rows.append(("inner", fid, ftype, hsize, vsize))
        proto._write_field_end()
    proto._write_field_stop()
    proto._write_struct_end()
    return rows


def write_top_tracked(top_order, inner_order):
    buf, proto = new_proto()
    inner_values = {"code": 7, "reading": 120, "flag": True}
    top_values = {
        "temp": 23,
        "alarm": False,
        "inner": Inner(code=7, reading=120, flag=True),
    }
    proto._write_struct_begin()
    rows = []
    for fid in top_order:
        spec = Top.thrift_spec[fid]
        ftype, fname = spec[0], spec[1]
        start = proto.trans.tell()
        proto._write_field_begin(fname, ftype, fid)
        after_header = proto.trans.tell()
        if ftype == TType.STRUCT:
            rows.extend(write_inner_tracked(proto, inner_order,
                                            inner_values))
        else:
            proto._write_val(ftype, top_values[fname])
        end = proto.trans.tell()
        if ftype == TType.BOOL:
            hsize, vsize = end - start, 0
        else:
            hsize, vsize = after_header - start, end - after_header
        rows.append(("top", fid, ftype, hsize, vsize))
        proto._write_field_end()
    proto._write_field_stop()
    proto._write_struct_end()
    return buf.getvalue(), rows


def hexdump(data):
    return " ".join(f"{b:02x}" for b in data)


def encode_via_write_struct(top_order, inner_order):
    """Ordinary library path: one write_struct call, spec dict controls order."""
    inner = Inner(code=7, reading=120, flag=True)
    inner.thrift_spec = {fid: Inner.thrift_spec[fid] for fid in inner_order}
    top = Top(temp=23, alarm=False, inner=inner)
    top.thrift_spec = {fid: Top.thrift_spec[fid] for fid in top_order}
    buf, proto = new_proto()
    proto.write_struct(top)
    return buf.getvalue()


def reopen(data, inner_order):
    inner_spec = {fid: Inner.thrift_spec[fid] for fid in inner_order}
    top = Top()
    Inner.thrift_spec = inner_spec
    buf, proto = new_proto()
    proto.trans.write(data)
    proto.trans.seek(0)
    proto.read_struct(top)
    return top


print("=== A. Every top-level permutation (25 must precede 2 to be legal) ===")
results = []
for order in permutations([2, 14, 25]):
    legal = order.index(25) < order.index(2)
    data, rows = write_top_tracked(order, (3, 6, 1))
    top_headers = sum(r[3] for r in rows if r[0] == "top")
    results.append((legal, order, len(data), top_headers, hexdump(data)))
for legal, order, size, hdr, hexv in sorted(results,
                                            key=lambda x: (not x[0], x[2])):
    tag = "LEGAL " if legal else "REJECT"
    print(f"{tag} order={order} total={size}B top_headers={hdr}B  {hexv}")

print()
print("=== B. Work order header-size claims ===")
for order in [(14, 25, 2), (25, 2, 14)]:
    data, rows = write_top_tracked(order, (3, 6, 1))
    hdr = sum(r[3] for r in rows if r[0] == "top")
    print(f"top order {order}: three headers = {hdr} B, total = {len(data)} B")

print()
print("=== C. Both approved inner orders (fid 1 last in both) ===")
for inner_order in [(3, 6, 1), (6, 3, 1)]:
    data, rows = write_top_tracked((14, 25, 2), inner_order)
    inner_rows = [r for r in rows if r[0] == "inner"]
    inner_hdr = sum(r[3] for r in inner_rows)
    print(f"inner order {inner_order}: inner headers = {inner_hdr} B, "
          f"packet = {len(data)} B")
    for layer, fid, ftype, hsize, vsize in inner_rows:
        print(f"    inner fid {fid:2d} ttype {ftype:2d}: "
              f"header {hsize}B value {vsize}B")

print()
print("=== D. Cheapest legal packet, field-by-field byte accounting ===")
data, rows = write_top_tracked((14, 25, 2), (3, 6, 1))
for layer, fid, ftype, hsize, vsize in rows:
    print(f"{layer:5s} fid {fid:2d} ttype {ftype:2d}: "
          f"header {hsize}B value/payload {vsize}B")
print("plus one STOP byte per struct layer (top 0x00, inner 0x00)")
print("packet hex:", hexdump(data))
print("packet len:", len(data), "B")

print()
print("=== E. Ordinary library write_struct path + reopen round trip ===")
lib_data = encode_via_write_struct((14, 25, 2), (3, 6, 1))
print("write_struct hex:", hexdump(lib_data), "len", len(lib_data))
assert lib_data == data, "tracked low-level write must match library path"
top = reopen(lib_data, (3, 6, 1))
print("reopened top:", top)
print("alarm is False:", top.alarm is False,
      "| temp:", top.temp, "| inner:", top.inner)
assert top.alarm is False and top.temp == 23
assert top.inner.code == 7 and top.inner.reading == 120
assert top.inner.flag is True

print()
print("=== F. Explicit False is a real field; absent optional costs 0 ===")
present, _ = write_top_tracked((14, 25, 2), (3, 6, 1))
Inner.thrift_spec = {fid: Inner.thrift_spec[fid] for fid in (3, 6, 1)}
partial = Top(temp=23, inner=Inner(code=7, reading=120, flag=True),
              alarm=None)
partial.thrift_spec = {14: Top.thrift_spec[14], 2: Top.thrift_spec[2]}
buf, proto = new_proto()
proto.write_struct(partial)
absent_hex = buf.getvalue()
print("with fid25=False   :", hexdump(present), len(present), "B")
print("fid25 not supplied :", hexdump(absent_hex), len(absent_hex), "B")
assert 0xb2 in present and 0xb2 not in absent_hex
Inner.thrift_spec = {fid: Inner.thrift_spec[fid] for fid in (3, 6, 1)}
top2 = reopen(absent_hex, (3, 6, 1))
print("reopened partial alarm:", top2.alarm)
assert top2.alarm is None

print()
print("=== G. delta after nested struct keys off top-level fid 14 ===")
buf, proto = new_proto()
proto._write_struct_begin()
proto._write_field_begin("inner", TType.STRUCT, 14)
print(f"after top fid14 header, _last_fid = {proto._last_fid}")
write_inner_tracked(proto, (3, 6, 1),
                    {"code": 7, "reading": 120, "flag": True})
print(f"after inner struct closed, _last_fid = {proto._last_fid} "
      "(must be 14, not inner fid 1)")
pos = proto.trans.tell()
proto._write_field_begin("alarm", TType.BOOL, 25)
proto._write_val(TType.BOOL, False)
print(f"fid25 header byte = 0x{proto.trans.getvalue()[pos]:02x} "
      "(0xb2 = delta 11 from 14, FALSE ctype 0x02)")
assert proto._last_fid == 25
print()
print("ALL CHECKS PASSED")
