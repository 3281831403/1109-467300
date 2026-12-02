"""Round-trip every legal ordering through a parser-built .thrift module."""
from io import BytesIO
from itertools import product

import thriftpy2
from thriftpy2.protocol import compact
from thriftpy2.thrift import TType

sensor = thriftpy2.load("sensor.thrift", module_name="sensor_thrift")
Inner, Top = sensor.Inner, sensor.SensorSummary

TOP_SPEC = dict(Top.thrift_spec)
INNER_SPEC = dict(Inner.thrift_spec)


def encode(top_order, inner_order):
    inner = Inner(code=7, reading=120, flag=True)
    inner.thrift_spec = {fid: INNER_SPEC[fid] for fid in inner_order}
    top = Top(temp=23, alarm=False, inner=inner)
    top.thrift_spec = {fid: TOP_SPEC[fid] for fid in top_order}
    buf = BytesIO()
    proto = compact.TCompactProtocol(buf)
    proto.write_struct(top)
    return buf.getvalue()


def decode(data):
    # Fresh parser-built class; reader must accept any on-wire field order.
    top = Top()
    buf = BytesIO(data)
    compact.TCompactProtocol(buf).read_struct(top)
    return top


for top_order, inner_order in product(
        [(14, 25, 2), (25, 2, 14), (25, 14, 2)],
        [(3, 6, 1), (6, 3, 1)]):
    wire = encode(top_order, inner_order)
    reopened = decode(wire)
    ok = (reopened.temp == 23 and reopened.alarm is False
          and reopened.inner.code == 7
          and reopened.inner.reading == 120
          and reopened.inner.flag is True)
    print(f"top={top_order} inner={inner_order} -> {len(wire):2d} B "
          f"{wire.hex(' ')} reopen_ok={ok}")
    assert ok

# Forbidden relation check: the only sub-14-byte encoding needs 2 before 25.
inner = Inner(code=7, reading=120, flag=True)
inner.thrift_spec = {fid: INNER_SPEC[fid] for fid in (3, 6, 1)}
cheap = Top(temp=23, alarm=False, inner=inner)
cheap.thrift_spec = {fid: TOP_SPEC[fid] for fid in (2, 14, 25)}
buf = BytesIO()
compact.TCompactProtocol(buf).write_struct(cheap)
print()
print("forbidden (2,14,25) packet:", len(buf.getvalue()), "B",
      buf.getvalue().hex(" "))
assert len(buf.getvalue()) == 13
print("IDL round trips all passed")
