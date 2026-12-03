# -*- coding: utf-8 -*-
"""Build the canonical old-sensor cabinet used by the demo and the tests.

The generated roll reproduces every boundary case called out in the task:

* BOX-A: first two records share context tag ``[7]`` with contents
  ``2b 06 01`` (OID 1.3.6.1) and ``2b 06 0b`` (OID 1.3.6.11); the tail
  version-control signs only the second object number (1.3.6.11), so the whole
  homogeneous box adopts the implicit-OID board generation.
* BOX-B: the same two windows without the disambiguating signature; both
  interpretations stay readable and are both preserved (never chosen by hit
  count).
* BOX-C: an explicit tail version-control plus one extra attestation visa that
  conflicts on sequence 2 (1.3.6.11 vs 1.3.6.99); the conflict is reported
  with the original sequence, the true byte range and both sources; neighbour
  boxes stay registrable.
* BOX-D: an OID whose first two arcs combine to 168 and therefore use a
  multi-byte first sub-identifier (``81 28`` -> arcs 2.88).
* BOX-E: one ordinary numeric value (shared content ``2a`` = INTEGER 42,
  also readable as OID 1.2) adjudicated by an INTEGER signature.

Every box is an indefinite-length private outer container; the records live in
an indefinite context inner container whose EOC precedes the tail
version-control records, which in turn precede the outer box EOC.
"""

from __future__ import absolute_import

import json
from pathlib import Path
from typing import Dict, List

from asn1.core import Encoder, Numbers

from .oidcodec import encode_integer_content, encode_oid_arcs


SHARED_TAG = 0x87          # [CONTEXT 7] primitive, the shared own tag
SEQ_TAG = 0x02             # universal INTEGER
BODY_TAG = 0x04            # universal OCTET STRING
RECORD_TAG = 0x30          # universal SEQUENCE
BOX_OUTER_TAG = 0xE1       # [PRIVATE 1] constructed (0xc0 | 0x20 | 1)
RECORDS_INNER_TAG = 0xA2   # [CONTEXT 2] constructed
VC_TAG = 0xAC              # [CONTEXT 12] constructed (explicit version control)
VISA_TAG = 0xAD            # [CONTEXT 13] constructed (extra attestation visa)
OID_TAG = 0x06
INTEGER_TAG = 0x02
EOC = b"\x00\x00"


def encode_length(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    body = length.to_bytes((length.bit_length() + 7) // 8, byteorder="big")
    return bytes([0x80 | len(body)]) + body


def tlv(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + encode_length(len(content)) + content


def indefinite(tag: int, content: bytes) -> bytes:
    return bytes([tag, 0x80]) + content + EOC


def oid_tlv(arcs) -> bytes:
    encoder = Encoder()
    encoder.start()
    encoder.write(".".join(str(a) for a in arcs), Numbers.ObjectIdentifier)
    return encoder.output()


def integer_tlv(value: int) -> bytes:
    encoder = Encoder()
    encoder.start()
    encoder.write(int(value), Numbers.Integer)
    return encoder.output()


def sensor_record(seq: int, shared_content: bytes, body: bytes) -> bytes:
    seq_field = tlv(SEQ_TAG, encode_integer_content(seq))
    shared_field = tlv(SHARED_TAG, shared_content)
    body_field = tlv(BODY_TAG, body)
    return tlv(RECORD_TAG, seq_field + shared_field + body_field)


def sig_entry(seq: int, signed_tlv: bytes) -> bytes:
    return tlv(RECORD_TAG, tlv(SEQ_TAG, encode_integer_content(seq)) + signed_tlv)


def vc_container(entries: List[bytes], tag: int = VC_TAG, indefinite_form: bool = False) -> bytes:
    body = b"".join(entries)
    if indefinite_form:
        return indefinite(tag, body)
    return tlv(tag, body)


def build_box(records: List[bytes], tail: List[bytes]) -> bytes:
    inner = indefinite(RECORDS_INNER_TAG, b"".join(records))
    return indefinite(BOX_OUTER_TAG, inner + b"".join(tail))


def build_cabinet_bytes() -> bytes:
    # BOX-A: signed only on record 2 -> OID generation for the whole box.
    box_a = build_box(
        [
            sensor_record(1, bytes.fromhex("2b0601"), b"BODY-A1-0001"),
            sensor_record(2, bytes.fromhex("2b060b"), b"BODY-A2-0002"),
        ],
        [
            vc_container([
                sig_entry(2, oid_tlv([1, 3, 6, 11])),
            ]),
        ],
    )

    # BOX-B: identical two windows, no version-control signature at all.
    box_b = build_box(
        [
            sensor_record(1, bytes.fromhex("2b0601"), b"BODY-B1-0003"),
            sensor_record(2, bytes.fromhex("2b060b"), b"BODY-B2-0004"),
        ],
        [],
    )

    # BOX-C: explicit tail VC signs both; extra visa conflicts on seq 2.
    box_c = build_box(
        [
            sensor_record(1, bytes.fromhex("2b0601"), b"BODY-C1-0010"),
            sensor_record(2, bytes.fromhex("2b060b"), b"BODY-C2-0011"),
        ],
        [
            vc_container([
                sig_entry(1, oid_tlv([1, 3, 6, 1])),
                sig_entry(2, oid_tlv([1, 3, 6, 11])),
            ], tag=VC_TAG),
            vc_container([
                sig_entry(2, oid_tlv([1, 3, 6, 99])),
            ], tag=VISA_TAG),
        ],
    )

    # BOX-D: multi-byte first OID sub-identifier (2.88.6.1), indefinite VC.
    box_d = build_box(
        [
            sensor_record(1, encode_oid_arcs([2, 88, 6, 1]), b"BODY-D1-0020"),
        ],
        [
            vc_container([
                sig_entry(1, oid_tlv([2, 88, 6, 1])),
            ], tag=VC_TAG, indefinite_form=True),
        ],
    )

    # BOX-E: ordinary numeric value 42 under the shared tag, INTEGER signed.
    box_e = build_box(
        [
            sensor_record(1, encode_integer_content(42), b"BODY-E1-0030"),
        ],
        [
            vc_container([
                sig_entry(1, integer_tlv(42)),
            ], tag=VC_TAG),
        ],
    )

    return box_a + box_b + box_c + box_d + box_e


PACKAGE_JSON: Dict[str, object] = {
    "cabinet_id": "GSB1109-PERSONAL-59430-EXAMPLE-CABINET",
    "roll_file": "cabinet.ber",
    "description": "旧传感器 BER 条目重新登记· canonical fixture（与题面各边界情形一一对应）",
    "grammar": {
        "box_tag": {"class": "private", "number": 1, "constructed": True},
        "records_tag": {"class": "context", "number": 2, "constructed": True},
        "record_tag": {"class": "universal", "number": 16, "constructed": True},
        "seq_tag": {"class": "universal", "number": 2, "constructed": False},
        "shared_tag": {"class": "context", "number": 7, "constructed": False},
        "body_tag": {"class": "universal", "number": 4, "constructed": False},
        "attestation_tags": [
            {"class": "context", "number": 12, "constructed": True,
             "role": "explicit_version_control"},
            {"class": "context", "number": 13, "constructed": True,
             "role": "extra_attestation_visa"},
        ],
        "sig_entry_tag": {"class": "universal", "number": 16, "constructed": True},
        "signed_oid_tag": {"class": "universal", "number": 6, "constructed": False},
        "signed_integer_tag": {"class": "universal", "number": 2, "constructed": False},
    },
    "board_versions": {
        "OID_IMPLICIT": {
            "label": "一代记录板：同一自有标签 [7] 下写隐式对象号（OID 内容字节）",
            "content_kind": "oid",
            "template": "sensor-oid-v1",
            "vc_value_kind": "oid",
            "spec_path": "boards/oid-implicit-board.md",
            "shared_tag": {"class": "context", "number": 7, "constructed": False},
            "notes": "标签是 OID 通用标签的隐式替换；负载即真正弧序列的 OID 内容。",
        },
        "INTEGER": {
            "label": "二代记录板：同一自有标签 [7] 下写整数（INTEGER 内容字节）",
            "content_kind": "integer",
            "template": "sensor-int-v2",
            "vc_value_kind": "integer",
            "spec_path": "boards/integer-board.md",
            "shared_tag": {"class": "context", "number": 7, "constructed": False},
            "notes": "同一标签窗口的负载按 BER INTEGER 两补码解释为旧数值对象号。",
        },
    },
    "boxes": [
        {"box_id": "BOX-A-SIGNED-SECOND", "ordinal": 1,
         "title": "尾签只核第二条 1.3.6.11",
         "allowed_versions": ["OID_IMPLICIT", "INTEGER"],
         "scenario": "前两条同标签负载 2b0601/2b060b；版控仅签 seq=2 的 OID 1.3.6.11；整箱同版，两条都采对象号版。"},
        {"box_id": "BOX-B-UNSIGNED-DUAL", "ordinal": 2,
         "title": "缺第二条签证，两解并存",
         "allowed_versions": ["OID_IMPLICIT", "INTEGER"],
         "scenario": "与 A 相同的两个标签窗口但无版控签证；两版都可读时不得按登记命中数替整箱选版，保留两种真实解释待证。"},
        {"box_id": "BOX-C-CONFLICT-VISA", "ordinal": 3,
         "title": "明确版控与追加签证冲突",
         "allowed_versions": ["OID_IMPLICIT", "INTEGER"],
         "scenario": "末尾明确版控签 seq=2=1.3.6.11；追加 [13] 签证签 seq=2=1.3.6.99；报原号、真实字节范围与冲突来源；邻箱继续可登。"},
        {"box_id": "BOX-D-MULTIBYTE-OID", "ordinal": 4,
         "title": "首两弧合成值过一字节",
         "allowed_versions": ["OID_IMPLICIT", "INTEGER"],
         "scenario": "共享负载 81 28 06 01 = OID 2.88.6.1（首两弧合成 168，多字节 base-128）；尾版控（不定长）同签。"},
        {"box_id": "BOX-E-PLAIN-INTEGER", "ordinal": 5,
         "title": "普通数值与正文保留",
         "allowed_versions": ["OID_IMPLICIT", "INTEGER"],
         "scenario": "共享负载 2a 按整数为 42（按 OID 为 1.2）；版控以 INTEGER 42 签证选定整数版；记录正文不得因早期误猜板版丢失。"},
    ],
    "registration": [
        {"template": "sensor-oid-v1", "prefix": [1, 3, 6],
         "entry_id": "REG-OID-1.3.6", "name": "OID 模板·1.3.6 上级弧族",
         "note": "较短前缀，用于验证最长有效弧前缀居先。"},
        {"template": "sensor-oid-v1", "prefix": [1, 3, 6, 1],
         "entry_id": "REG-OLD-SENSOR-1.3.6.1", "name": "一代板·旧传感器对象弧 1.3.6.1 登记项"},
        {"template": "sensor-oid-v1", "prefix": [1, 3, 6, 11],
         "entry_id": "REG-OLD-SENSOR-1.3.6.11", "name": "一代板·1.3.6.11 登记项"},
        {"template": "sensor-oid-v1", "prefix": [2, 88, 6],
         "entry_id": "REG-LONGARC-2.88.6", "name": "多字节首弧·2.88.6 族登记项"},
        {"template": "sensor-oid-v1", "prefix": [2, 88, 6, 1],
         "entry_id": "REG-LONGARC-2.88.6.1", "name": "多字节首弧·2.88.6.1 型号登记项"},
        {"template": "sensor-int-v2", "numeric_exact": 42,
         "entry_id": "REG-INT-0042", "name": "二代板·普通数值 42 登记项"},
        {"template": "sensor-int-v2", "decimal_prefix": "28195",
         "entry_id": "REG-INT-LEGACY-28195", "name": "二代板·旧整数号段 28195xx",
         "note": "2b 06 01/2b 06 0b 的整数解释分别为 2819585/2819595，落在该号段。"},
    ],
}


HANDOVER_MD = """# 交接单（canonical 示例柜 GSB1109-PERSONAL-59430-EXAMPLE-CABINET）

- 原卷：`cabinet.ber`，从头顺取一次，不重写 BER。
- 柜内共 5 箱，按原卷顺序排列；每箱外层为未知长度（indefinite）私有容器
  `[PRIVATE 1] CONSTRUCTED`（首字节 `e1 80`，箱尾 `00 00`）。
- 每箱实际板版只可能是下列两代之一，且**一箱内部同版**；开箱时不预设：
  - `OID_IMPLICIT`：一代板，共用自有/上下文标签 `[CONTEXT 7]`（`87`），
    标签负载是**隐式对象号**的 OID 内容字节（真正弧序列）。
  - `INTEGER`：二代板，同一标签 `[CONTEXT 7]`（`87`），负载是 BER **整数**
    的内容字节。
- 箱内结构：内层记录容器 `[CONTEXT 2]`（`a2 80`，自带内层 EOC），其后为
  箱尾版控记录 `[CONTEXT 12]`（`ac`，明确版控）与（仅 C 箱）追加签证
  `[CONTEXT 13]`（`ad`）；它们位于内层 EOC 之后、箱尾外层 EOC 之前。
- 版控记录只覆盖部分前面序号；每条签证为
  `SEQUENCE { seq INTEGER, signed OID | signed INTEGER }`。
- 各箱允许版本与情形见 `package.json` 的 `boxes`；板版路径、标签用途与
  已签版控条件见 `boards/oid-implicit-board.md` 与
  `boards/integer-board.md`。
- 登记前缀按记录模板生效，最长有效弧前缀居先；不得按某种解释的登记命中
  数替整箱选版。
"""


OID_BOARD_MD = """# 板版 OID_IMPLICIT（一代·隐式对象号）

- 路径：`boards/oid-implicit-board.md`（机器可读描述见 `../package.json`）。
- 私有标签用途：记录中对象字段使用上下文标签 `[7]` 原始字节 `87 <len>`，
  它是通用 OID 标签 `06` 的隐式替换；**内容字节就是 OID 值编码**，例如
  `2b 06 01` -> 弧序列 `1.3.6.1`，`2b 06 0b` -> `1.3.6.11`，
  `81 28 06 01` -> `2.88.6.1`（首两弧合成 168，跨一字节）。
- 已签版控条件：箱尾 `[12]` 版控中的签证值为通用 OID TLV（`06`）；当某条
  `(seq, signedOID)` 与该 seq 记录 `[7]` 负载的 OID 解释逐弧相等时，该箱
  判定为本版；一箱同版，结论传播到箱内全部记录。
- 登记：仅在模板 `sensor-oid-v1` 的前缀表内做最长弧前缀匹配。
"""


INTEGER_BOARD_MD = """# 板版 INTEGER（二代·整数）

- 路径：`boards/integer-board.md`（机器可读描述见 `../package.json`）。
- 私有标签用途：同一 `[7]`（`87 <len>`）下写 BER INTEGER 内容字节
  （两补码），例如 `2a` -> 42；`2b 06 01` -> 2819585，
  `2b 06 0b` -> 2819595。
- 已签版控条件：箱尾版控中的签证值为通用 INTEGER TLV（`02`）；当
  `(seq, signedInteger)` 与该 seq 记录 `[7]` 负载的整数解释相等时，该箱
  判定为本版并传播全箱。
- 登记：仅在模板 `sensor-int-v2` 的数值登记（精确值/十进制号段前缀）中
  匹配。
"""


PACKAGE_README_MD = """# sensor-cabinet 示例交接包

这是题面 `GSB1109-PERSONAL-59430` 所述旧传感器柜的 **canonical 可复现包**，
由 `sensor_registry.builder` 确定性生成，覆盖题面全部边界情形。

- `cabinet.ber`：原卷（5 箱顺序拼接；每箱 `[PRIVATE 1] CONSTRUCTED` 不定长
  外层，内含 `[CONTEXT 2]` 不定长记录容器 + 箱尾 `[CONTEXT 12]` 版控，
  C 箱另有 `[CONTEXT 13]` 冲突签证；版控位于内层 EOC 与箱尾 EOC 之间）。
- `package.json`：交接单（每箱允许板版）、板版定义（共享标签/负载语义/
  签证类型/规格路径）、BER 语法选择器、模板化最长前缀登记册。
- `HANDOVER.md`：交接单文字说明。
- `boards/oid-implicit-board.md`、`boards/integer-board.md`：两板版路径、
  私有标签用途与已签版控条件。
- `report.json` / `report.md`：对本包运行
  `python -m sensor_registry analyze examples/sensor-cabinet` 的出件。

重新生成并分析：

```bash
.venv/bin/python -m sensor_registry demo
.venv/bin/python -m pytest tests/test_sensor_registry.py -q
```

真实题包接入方式见仓库根 `SENSOR_REGISTRY.md`「接入真实交接包」。
"""


def write_example_package(out_dir: str) -> Path:
    out = Path(out_dir)
    boards = out / "boards"
    boards.mkdir(parents=True, exist_ok=True)
    (out / "cabinet.ber").write_bytes(build_cabinet_bytes())
    (out / "package.json").write_text(
        json.dumps(PACKAGE_JSON, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (out / "HANDOVER.md").write_text(HANDOVER_MD, encoding="utf-8")
    (out / "README.md").write_text(PACKAGE_README_MD, encoding="utf-8")
    (boards / "oid-implicit-board.md").write_text(OID_BOARD_MD, encoding="utf-8")
    (boards / "integer-board.md").write_text(INTEGER_BOARD_MD, encoding="utf-8")
    return out
