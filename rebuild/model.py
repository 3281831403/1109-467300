"""重建规划的数据模型。

所有对象都只描述“已签材料 + 批准区间 + 许可填充”，
规划器不从原始卷读取任何缺字。
"""

from dataclasses import dataclass, field
from typing import List, Optional, Tuple


@dataclass(frozen=True)
class ByteRange:
    start: int
    length: int

    @property
    def end(self):
        return self.start + self.length

    def intersects(self, other: "ByteRange"):
        return self.start < other.end and other.start < self.end

    def intersection(self, other: "ByteRange"):
        lo = max(self.start, other.start)
        hi = min(self.end, other.end)
        if lo >= hi:
            return None
        return ByteRange(lo, hi - lo)

    def covers(self, offset):
        return self.start <= offset < self.end


@dataclass(frozen=True)
class FillGrant:
    """一段明确允许的填充区间。"""

    range: ByteRange
    fill_byte: int
    reason: str


@dataclass(frozen=True)
class SignedField:
    """已签字段：值与原物理位置均已签，原位置必须保留。

    ``encoded`` 是签字材料给出的实际编码字节；
    ``original_bytes`` 是固定位置的原字节（仅用于交叉核对，不作取材来源）。
    """

    name: str
    original_offset: int
    encoded: bytes
    endian: Optional[str]
    original_bytes: Optional[bytes] = None
    note: str = ""
    references: Tuple[str, ...] = ()

    @property
    def length(self):
        return len(self.encoded)

    @property
    def range(self):
        return ByteRange(self.original_offset, len(self.encoded))


@dataclass(frozen=True)
class PointerTarget:
    """一个可被若干指针引用的目标节点。

    targets 是按批准顺序排列的可选目标偏移；
    encoded 是该节点两字节（或定长）内容的实际编码，
    必须由签字值 + 批准的大小端直接给出，禁止从原卷暗取。
    original_offset 为已签原偏移时（如 R=16），规划器必须原地保留。
    """

    name: str
    encoded: bytes
    targets: Tuple[int, ...]
    references: Tuple[str, ...]
    endian: Optional[str] = None
    signed_value: Optional[int] = None
    original_offset: Optional[int] = None
    original_bytes: Optional[bytes] = None
    note: str = ""
    reuse_key: Optional[str] = None

    @property
    def length(self):
        return len(self.encoded)


@dataclass(frozen=True)
class PointerField:
    """头内固定槽位中的指针字段（如 P/Q/R），值为目标偏移。

    槽位偏移已签不可移动；写入值在目标节点落位后由规划器确定。
    """

    name: str
    slot_offset: int
    endian: str
    length: int = 2
    note: str = ""

    @property
    def range(self):
        return ByteRange(self.slot_offset, self.length)


@dataclass(frozen=True)
class Placement:
    """一次物理落点决策。kind: signed / pointer_target / fill / checksum / inline。"""

    kind: str
    owner: str
    range: ByteRange
    encoded: bytes
    reason: str
    shared_with: Tuple[str, ...] = field(default_factory=tuple)
    grants: Tuple[FillGrant, ...] = field(default_factory=tuple)
    references: Tuple[str, ...] = field(default_factory=tuple)


@dataclass
class Attempt:
    """单个批准目标区间的尝试证据（含失败原因）。"""

    owner: str
    target: int
    approved_rank: int
    feasible: bool
    reason: str
    conflicts: Tuple[Tuple[int, str, int, int], ...] = field(default_factory=tuple)
    shared_bytes: Tuple[Tuple[int, int, str], ...] = field(default_factory=tuple)


@dataclass
class Plan:
    record_length: int
    placements: List[Placement]
    attempts: List[Attempt]
    pointer_values: dict
    coverage: dict
    fill_grants: List[FillGrant]
    checksum_range: Optional[ByteRange]
    checksum_holder: Optional[str]
    pending: List[str]
    decisions: List[str]

    def placement_of(self, owner):
        for placement in self.placements:
            if placement.owner == owner:
                return placement
        raise KeyError(owner)

    def owners_at(self, offset):
        return [p.owner for p in self.placements if p.range.covers(offset)]
