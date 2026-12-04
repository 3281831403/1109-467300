"""带指针短二进制记录的重建入口。

公开 API：
- RebuildSpec / SignedField / PointerTarget / PointerField / FillGrant /
  InlineField / ChecksumSpec / ByteRange
- plan_layout: 物理布局规划（含共享判定、回溯、证据留存）
- materialize: 按规划写字节（校验和字节留给 Construct 的 Checksum 计算）
- rebuild_record: Construct 读取/写入/校验全入口
- evidence_report: 验收台审阅用证据报告
- encode_int: 按批准大小端编码签字整数
- LayoutConflictError / PendingFieldError / RebuildError
"""

from .errors import LayoutConflictError, PendingFieldError, RebuildError
from .model import (
    ByteRange,
    FillGrant,
    Placement,
    Plan,
    PointerField,
    PointerTarget,
    SignedField,
)
from .planner import (
    ChecksumSpec,
    InlineField,
    RebuildSpec,
    encode_int,
    materialize,
    plan_layout,
)
from .facade import RebuildResult, rebuild_record
from .evidence import evidence_report

__all__ = [
    "ByteRange",
    "FillGrant",
    "InlineField",
    "PendingFieldError",
    "Plan",
    "Placement",
    "PointerField",
    "PointerTarget",
    "SignedField",
    "ChecksumSpec",
    "RebuildSpec",
    "encode_int",
    "plan_layout",
    "materialize",
    "rebuild_record",
    "RebuildResult",
    "evidence_report",
    "LayoutConflictError",
    "RebuildError",
]
