"""验收台场景：全部取材均来自签字值与批准区间，不接触原始卷缺字。

约定：
- 头 8 字节 = batch(1) + mode(1) + P(2) + Q(2) + R(2)
- 节点均为两字节标定；mode=1 走 Int16ub，mode=2 走 Int16ul（Switch 依赖头部模式）
- 校验为 1 字节加法摘要，覆盖除校验字段外的全部物理字节
"""

from construct import Bytes, Checksum, Int8ub, Int16ub, Int16ul, Padding, Pointer, Struct, Switch, this

from .model import ByteRange, FillGrant, PointerField, PointerTarget, SignedField
from .planner import ChecksumSpec, InlineField, RebuildSpec, encode_int


def additive_digest(data: bytes) -> bytes:
    return (sum(data) & 0xFF).to_bytes(1, "big")


def read_range(stream, start: int, length: int) -> bytes:
    fallback = stream.tell()
    stream.seek(start)
    data = stream.read(length)
    stream.seek(fallback)
    return data


def node_switch():
    return Switch(this.mode, {1: Int16ub, 2: Int16ul})


def scenario_pqr():
    """主样本：P 写 12、Q 写 8、R 留 16；P 的首个批准位置会饿死 Q，需回溯。"""
    spec = RebuildSpec(
        record_length=19,
        inline_fields=[
            InlineField("batch", 0, b"\x01", "批号顺读，头内原位置"),
            InlineField("mode", 1, b"\x01", "头部模式，Switch 取 ub 分支"),
        ],
        pointer_fields=[
            PointerField("p", 2, "ub", note="P 槽位已签固定"),
            PointerField("q", 4, "ub", note="Q 槽位已签固定"),
            PointerField("r", 6, "ub", note="R 槽位已签固定"),
        ],
        signed_fields=[
            SignedField(
                "R_node", 16, encode_int(0x5566, 2, "ub"), "ub",
                original_bytes=encode_int(0x5566, 2, "ub"),
                note="R 的原偏移 16 已签，必须原地保留",
                references=("r",),
            ),
        ],
        targets=[
            PointerTarget(
                "P_node", encode_int(0x1122, 2, "ub"), (8, 12), ("p",),
                endian="ub", signed_value=0x1122,
                note="P 批准目标 8 或 12，按批准顺序尝试",
            ),
            PointerTarget(
                "Q_node", encode_int(0x3344, 2, "ub"), (8, 16), ("q",),
                endian="ub", signed_value=0x3344,
                note="Q 批准目标 8 或 16；16 会盖住 R 的不同字节",
            ),
        ],
        fill_grants=[
            FillGrant(ByteRange(8, 10), 0x00, "未用区间独立许可填充"),
        ],
        checksum=ChecksumSpec(
            "checksum", ByteRange(18, 1), ByteRange(0, 18),
            additive_digest, 1,
        ),
    )
    fmt = Struct(
        "batch" / Int8ub,
        "mode" / Int8ub,
        "p" / Int16ub,
        "q" / Int16ub,
        "r" / Int16ub,
        Padding(10),
        "p_node" / Pointer(this.p, node_switch()),
        "q_node" / Pointer(this.q, node_switch()),
        "r_node" / Pointer(this.r, node_switch()),
        "checksum" / Pointer(
            18,
            Checksum(Bytes(1), additive_digest,
                     lambda ctx: read_range(ctx._io, 0, 18)),
        ),
    )
    slots = {"p": 2, "q": 4, "r": 6}
    return spec, fmt, slots


def scenario_p_only_8():
    """无解对照：限定 P 只能指 8，Q 的两个批准位置分别撞 P 与 R。"""
    spec, _fmt, slots = scenario_pqr()
    restricted = RebuildSpec(
        record_length=spec.record_length,
        inline_fields=spec.inline_fields,
        pointer_fields=spec.pointer_fields,
        signed_fields=spec.signed_fields,
        targets=[
            PointerTarget(
                "P_node", encode_int(0x1122, 2, "ub"), (8,), ("p",),
                endian="ub", signed_value=0x1122,
                note="P 被限定只能指 8",
            ),
            PointerTarget(
                "Q_node", encode_int(0x3344, 2, "ub"), (8, 16), ("q",),
                endian="ub", signed_value=0x3344,
            ),
        ],
        fill_grants=spec.fill_grants,
        checksum=spec.checksum,
    )
    return restricted, slots


def scenario_partial_overlap():
    """一字节部分重叠：同数 0x1122，X 用 ub、Y 用 ul，仅重叠字节相同才共用。"""
    spec = RebuildSpec(
        record_length=19,
        inline_fields=[
            InlineField("batch", 0, b"\x02", "批号顺读，头内原位置"),
            InlineField("mode", 1, b"\x01", "头部模式"),
            InlineField("reserved", 6, b"\x00\x00", "头内保留字节，固定取值"),
        ],
        pointer_fields=[
            PointerField("p", 2, "ub"),
            PointerField("q", 4, "ub"),
        ],
        targets=[
            PointerTarget(
                "X_node", encode_int(0x1122, 2, "ub"), (8,), ("p",),
                endian="ub", signed_value=0x1122,
                note="X 批准落位 8，编码 11 22",
            ),
            PointerTarget(
                "Y_node", encode_int(0x1122, 2, "ul"), (9, 13), ("q",),
                endian="ul", signed_value=0x1122,
                note="Y 同数但批准 ul，编码 22 11；与 X 仅在偏移 9 一字节重叠",
            ),
        ],
        fill_grants=[
            FillGrant(ByteRange(8, 10), 0x00, "未用区间独立许可填充"),
        ],
        checksum=ChecksumSpec(
            "checksum", ByteRange(18, 1), ByteRange(0, 18),
            additive_digest, 1,
        ),
    )
    fmt = Struct(
        "batch" / Int8ub,
        "mode" / Int8ub,
        "p" / Int16ub,
        "q" / Int16ub,
        "reserved" / Int16ub,
        Padding(10),
        "x_node" / Pointer(this.p, Int16ub),
        "y_node" / Pointer(this.q, Int16ul),
        "checksum" / Pointer(
            18,
            Checksum(Bytes(1), additive_digest,
                     lambda ctx: read_range(ctx._io, 0, 18)),
        ),
    )
    slots = {"p": 2, "q": 4}
    return spec, fmt, slots


def scenario_overlap_rejected():
    """反例：重叠字节不同则禁止共用，节点改用下一个批准区间。"""
    spec = RebuildSpec(
        record_length=19,
        inline_fields=[
            InlineField("batch", 0, b"\x03", "批号顺读，头内原位置"),
            InlineField("mode", 1, b"\x01", "头部模式"),
            InlineField("reserved", 6, b"\x00\x00", "头内保留字节"),
        ],
        pointer_fields=[
            PointerField("p", 2, "ub"),
            PointerField("q", 4, "ub"),
        ],
        targets=[
            PointerTarget(
                "X_node", encode_int(0x1122, 2, "ub"), (8,), ("p",),
                endian="ub", signed_value=0x1122,
            ),
            PointerTarget(
                "Z_node", encode_int(0x4455, 2, "ub"), (9, 13), ("q",),
                endian="ub", signed_value=0x4455,
                note="首位 9 与 X 的 0x22 不同，必须让到 13",
            ),
        ],
        fill_grants=[
            FillGrant(ByteRange(8, 10), 0x00, "未用区间独立许可填充"),
        ],
        checksum=ChecksumSpec(
            "checksum", ByteRange(18, 1), ByteRange(0, 18),
            additive_digest, 1,
        ),
    )
    fmt = Struct(
        "batch" / Int8ub,
        "mode" / Int8ub,
        "p" / Int16ub,
        "q" / Int16ub,
        "reserved" / Int16ub,
        Padding(10),
        "x_node" / Pointer(this.p, Int16ub),
        "z_node" / Pointer(this.q, Int16ub),
        "checksum" / Pointer(
            18,
            Checksum(Bytes(1), additive_digest,
                     lambda ctx: read_range(ctx._io, 0, 18)),
        ),
    )
    slots = {"p": 2, "q": 4}
    return spec, fmt, slots


def scenario_multi_pointer():
    """多指针多引用：N1 被 p、s 两个条目引用，复用同一物理区间，不独立覆盖。"""
    spec = RebuildSpec(
        record_length=21,
        inline_fields=[
            InlineField("batch", 0, b"\x04", "批号顺读，头内原位置"),
            InlineField("mode", 1, b"\x01", "头部模式，Switch 取 ub 分支"),
        ],
        pointer_fields=[
            PointerField("p", 2, "ub"),
            PointerField("q", 4, "ub"),
            PointerField("r", 6, "ub"),
            PointerField("s", 8, "ub"),
        ],
        signed_fields=[
            SignedField(
                "R_node", 16, encode_int(0x5566, 2, "ub"), "ub",
                original_bytes=encode_int(0x5566, 2, "ub"),
                note="R 原偏移 16 已签，最少改动原则下不动",
                references=("r",),
            ),
        ],
        targets=[
            PointerTarget(
                "N1", encode_int(0x7788, 2, "ub"), (12, 10), ("p",),
                endian="ub", signed_value=0x7788, reuse_key="N1",
                note="批准顺序 12 优先于 10",
            ),
            PointerTarget(
                "N2", encode_int(0x99AA, 2, "ub"), (10, 16), ("q",),
                endian="ub", signed_value=0x99AA,
                note="16 与 R 不同字节，正常落 10",
            ),
            PointerTarget(
                "N1_dup", encode_int(0x7788, 2, "ub"), (), ("s",),
                endian="ub", signed_value=0x7788, reuse_key="N1",
                note="同一节点在第二个条目出现，复用 N1 物理区间",
            ),
        ],
        fill_grants=[
            FillGrant(ByteRange(10, 10), 0x00, "未用区间独立许可填充"),
        ],
        checksum=ChecksumSpec(
            "checksum", ByteRange(20, 1), ByteRange(0, 20),
            additive_digest, 1,
        ),
    )
    fmt = Struct(
        "batch" / Int8ub,
        "mode" / Int8ub,
        "p" / Int16ub,
        "q" / Int16ub,
        "r" / Int16ub,
        "s" / Int16ub,
        Padding(10),
        "p_node" / Pointer(this.p, node_switch()),
        "q_node" / Pointer(this.q, node_switch()),
        "r_node" / Pointer(this.r, node_switch()),
        "s_node" / Pointer(this.s, node_switch()),
        "checksum" / Pointer(
            20,
            Checksum(Bytes(1), additive_digest,
                     lambda ctx: read_range(ctx._io, 0, 20)),
        ),
    )
    slots = {"p": 2, "q": 4, "r": 6, "s": 8}
    return spec, fmt, slots


def scenario_pending_material():
    """材料未给足：目标节点无签字编码，必须待核且不得暗取原卷。"""
    spec = RebuildSpec(
        record_length=19,
        inline_fields=[
            InlineField("batch", 0, b"\x05", "批号顺读，头内原位置"),
            InlineField("mode", 1, b"\x01", "头部模式"),
        ],
        pointer_fields=[
            PointerField("p", 2, "ub"),
            PointerField("q", 4, "ub"),
            PointerField("r", 6, "ub"),
        ],
        signed_fields=[
            SignedField("R_node", 16, b"", "ub",
                        note="原字节材料缺失，禁止从原卷暗取"),
        ],
        targets=[
            PointerTarget("P_node", b"", (8, 12), ("p",),
                          note="签字值缺失，待核"),
            PointerTarget(
                "Q_node", encode_int(0x3344, 2, "ub"), (8, 16), ("q",),
                endian="ub", signed_value=0x3344,
            ),
        ],
        fill_grants=[
            FillGrant(ByteRange(8, 10), 0x00, "未用区间独立许可填充"),
        ],
        checksum=ChecksumSpec(
            "checksum", ByteRange(18, 1), ByteRange(0, 18),
            additive_digest, 1,
        ),
    )
    return spec
