import json
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

ASCII_SPACE = " "
ENTITY_BACKSLASH = "&#92;"
ENTITY_VERTICAL_BAR = "&#124;"
ENTITY_AMPERSAND = "&amp;"


class CellKind(str, Enum):
    NORMAL = "normal"
    CODE = "code"


class CorrectionStatus(str, Enum):
    APPLIED = "applied"
    ROLLED_BACK = "rolled_back"
    LOCKED = "locked"


class ReviewReason(str, Enum):
    VISA_LOCKED = "visa_locked"
    BYTE_CAPACITY = "byte_capacity"
    DUAL_READ_MISMATCH = "dual_read_mismatch"
    INVALID_VISA = "invalid_visa"
    OVERLAPPING_REGION = "overlapping_region"


@dataclass
class CellInstruction:
    cell_id: str
    value: str
    kind: CellKind = CellKind.NORMAL
    min_body_bytes: int = 0
    align: str = "left"

    def __post_init__(self) -> None:
        if isinstance(self.kind, str):
            self.kind = CellKind(self.kind)
        if self.kind not in (CellKind.NORMAL, CellKind.CODE):
            raise ValueError("unsupported cell kind: {}".format(self.kind))
        if self.min_body_bytes < 0:
            raise ValueError("min_body_bytes must be non-negative")
        if self.align not in ("left", "right", "center"):
            raise ValueError("unsupported alignment: {}".format(self.align))


@dataclass
class ByteRegionVisa:
    visa_id: str
    region_id: str
    start: int
    end: int
    separator_offset: Optional[int] = None
    allow_right_shift: int = 0
    scope: str = "adjacent_cells"
    cells: List[CellInstruction] = field(default_factory=list)
    signature: Optional[str] = None

    def __post_init__(self) -> None:
        if self.start < 0 or self.end < self.start:
            raise ValueError("invalid byte region: [{}, {})".format(self.start, self.end))
        if self.allow_right_shift < 0:
            raise ValueError("allow_right_shift must be non-negative")
        if self.scope not in ("adjacent_cells", "locked_cell"):
            raise ValueError("unsupported visa scope: {}".format(self.scope))
        self.cells = [
            cell if isinstance(cell, CellInstruction) else CellInstruction(**cell)
            for cell in self.cells
        ]


@dataclass
class ParsedCell:
    raw: str
    value: str


@dataclass
class SeparatorMove:
    separator_id: str
    old_offset: int
    new_offset: int
    delta: int


@dataclass
class ByteAddress:
    offset: int
    byte_hex: str
    role: str


@dataclass
class CellReadback:
    cell_id: str
    kind: str
    requested_value: str
    raw_bytes: str
    start_offset: int
    end_offset: int
    readback_jia: str
    readback_yi: str
    dual_readable: bool


@dataclass
class ReviewItem:
    visa_id: str
    region_id: str
    reason: str
    message: str
    start: int
    end: int
    separator_offset: Optional[int]
    diagnostics: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CircleCorrectionResult:
    visa_id: str
    region_id: str
    status: str
    reason: Optional[str]
    message: str
    start: int
    end: int
    original: str
    corrected: str
    separator_moves: List[SeparatorMove] = field(default_factory=list)
    addresses: List[ByteAddress] = field(default_factory=list)
    cells: List[CellReadback] = field(default_factory=list)
    review: Optional[ReviewItem] = None


@dataclass
class ByteCorrectionReport:
    source_text: str
    corrected_text: str
    results: List[CircleCorrectionResult]

    @property
    def pending_reviews(self) -> List[ReviewItem]:
        return [result.review for result in self.results if result.review is not None]

    @property
    def applied_count(self) -> int:
        return sum(1 for result in self.results if result.status == CorrectionStatus.APPLIED.value)

    @property
    def pending_count(self) -> int:
        return len(self.pending_reviews)

    @property
    def unchanged_outside_ranges(self) -> List[Tuple[int, int]]:
        intervals = sorted(
            (result.start, result.end)
            for result in self.results
            if result.status == CorrectionStatus.APPLIED.value
        )
        total_bytes = len(self.source_text.encode("utf-8"))
        ranges: List[Tuple[int, int]] = []
        cursor = 0

        for start, end in intervals:
            if cursor < start:
                ranges.append((cursor, start))
            cursor = max(cursor, end)

        if cursor < total_bytes:
            ranges.append((cursor, total_bytes))

        return ranges

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_text": self.source_text,
            "corrected_text": self.corrected_text,
            "applied_count": self.applied_count,
            "pending_count": self.pending_count,
            "unchanged_outside_ranges": self.unchanged_outside_ranges,
            "pending_reviews": [asdict(review) for review in self.pending_reviews],
            "results": [asdict(result) for result in self.results],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)


OrderInput = Union[ByteRegionVisa, Dict[str, Any]]


def trim_ascii_spaces(value: str) -> str:
    return value.strip(ASCII_SPACE)


def decode_entities_once(value: str) -> str:
    return (
        value.replace(ENTITY_BACKSLASH, "\\")
        .replace(ENTITY_VERTICAL_BAR, "|")
        .replace(ENTITY_AMPERSAND, "&")
    )


def encode_normal_value(value: str) -> str:
    encoded = value.replace("&", ENTITY_AMPERSAND)
    encoded = encoded.replace("\\", ENTITY_BACKSLASH)
    encoded = encoded.replace("|", ENTITY_VERTICAL_BAR)
    return encoded


def unescape_jia_backslashes(value: str) -> str:
    output: List[str] = []
    index = 0

    while index < len(value):
        if value[index] != "\\":
            output.append(value[index])
            index += 1
            continue

        run_start = index
        while index < len(value) and value[index] == "\\":
            index += 1
        run_length = index - run_start
        pair_count, has_odd_escape = divmod(run_length, 2)
        output.append("\\" * pair_count)

        if index < len(value) and value[index] == "|" and has_odd_escape:
            output.append("|")
            index += 1
        elif has_odd_escape:
            output.append("\\")

    return "".join(output)


def read_jia_cell(raw_cell: str, kind: CellKind = CellKind.NORMAL) -> str:
    if kind == CellKind.CODE:
        return raw_cell

    trimmed = trim_ascii_spaces(raw_cell)
    unescaped = unescape_jia_backslashes(trimmed)
    return decode_entities_once(unescaped)


def read_yi_cell(raw_cell: str, kind: CellKind = CellKind.NORMAL) -> str:
    if kind == CellKind.CODE:
        return raw_cell

    trimmed = trim_ascii_spaces(raw_cell)
    return decode_entities_once(trimmed)


def _jia_delimiter_indices(row: str) -> List[int]:
    delimiter_indices: List[int] = []

    for index, char in enumerate(row):
        if char != "|":
            continue

        backslash_count = 0
        cursor = index - 1
        while cursor >= 0 and row[cursor] == "\\":
            backslash_count += 1
            cursor -= 1

        if backslash_count % 2 == 0:
            delimiter_indices.append(index)

    return delimiter_indices


def split_jia_row(row: str) -> List[ParsedCell]:
    delimiter_indices = _jia_delimiter_indices(row)
    cells: List[ParsedCell] = []
    segment_start = 0

    for delimiter_index in delimiter_indices:
        raw_cell = row[segment_start:delimiter_index]
        cells.append(ParsedCell(raw=raw_cell, value=read_jia_cell(raw_cell)))
        segment_start = delimiter_index + 1

    raw_cell = row[segment_start:]
    cells.append(ParsedCell(raw=raw_cell, value=read_jia_cell(raw_cell)))
    return cells


def split_yi_row(row: str) -> List[ParsedCell]:
    segments = row.split("|")

    for segment_index in range(1, len(segments)):
        previous_segment = segments[segment_index - 1]
        if previous_segment.endswith("\\"):
            segments[segment_index - 1] = previous_segment[:-1]

    return [ParsedCell(raw=segment, value=read_yi_cell(segment)) for segment in segments]


def _coerce_order(order: OrderInput) -> ByteRegionVisa:
    if isinstance(order, ByteRegionVisa):
        return order

    if not isinstance(order, dict):
        raise TypeError("visa order must be a ByteRegionVisa or mapping")

    payload = dict(order)
    cells = payload.pop("cells", [])
    payload["cells"] = [
        cell if isinstance(cell, CellInstruction) else CellInstruction(**cell) for cell in cells
    ]
    allowed_fields = {
        "visa_id",
        "region_id",
        "start",
        "end",
        "separator_offset",
        "allow_right_shift",
        "scope",
        "cells",
        "signature",
    }
    unknown_fields = set(payload) - allowed_fields
    if unknown_fields:
        raise ValueError("unknown visa fields: {}".format(sorted(unknown_fields)))

    return ByteRegionVisa(**payload)


def _pad_field(value_bytes: bytes, capacity: int, alignment: str) -> bytes:
    padding_length = capacity - len(value_bytes)
    if padding_length <= 0:
        return value_bytes

    padding = ASCII_SPACE.encode("utf-8") * padding_length
    if alignment == "right":
        return padding + value_bytes
    if alignment == "center":
        left_padding = padding_length // 2
        return (
            ASCII_SPACE.encode("utf-8") * left_padding
            + value_bytes
            + ASCII_SPACE.encode("utf-8") * (padding_length - left_padding)
        )
    return value_bytes + padding


def _build_normal_field(cell: CellInstruction, capacity: int) -> Optional[bytes]:
    encoded = encode_normal_value(trim_ascii_spaces(cell.value))
    encoded_bytes = encoded.encode("utf-8")
    if len(encoded_bytes) > capacity:
        return None
    return _pad_field(encoded_bytes, capacity, cell.align)


def _build_code_field(cell: CellInstruction, capacity: int) -> Optional[bytes]:
    value_bytes = cell.value.encode("utf-8")
    if len(value_bytes) != capacity:
        return None
    return value_bytes


def _verify_candidate(
    candidate: str, cells: Sequence[CellInstruction]
) -> Tuple[bool, List[CellReadback], Dict[str, Any]]:
    jia_cells = split_jia_row(candidate)
    yi_cells = split_yi_row(candidate)
    readbacks: List[CellReadback] = []
    diagnostics: Dict[str, Any] = {
        "jia_cell_count": len(jia_cells),
        "yi_cell_count": len(yi_cells),
    }

    if len(jia_cells) != len(cells) or len(yi_cells) != len(cells):
        return False, readbacks, diagnostics

    candidate_bytes = candidate.encode("utf-8")
    separator_positions = [index for index, byte in enumerate(candidate_bytes) if byte == ord("|")]
    expected_separator_count = len(cells) - 1
    diagnostics["raw_pipe_byte_count"] = len(separator_positions)
    if len(separator_positions) != expected_separator_count:
        return False, readbacks, diagnostics

    cursor = 0
    for index, cell in enumerate(cells):
        if index == len(cells) - 1:
            start_offset = cursor
            end_offset = len(candidate_bytes)
            field_bytes = candidate_bytes[start_offset:end_offset]
        else:
            pipe_offset = separator_positions[index]
            start_offset = cursor
            end_offset = pipe_offset
            field_bytes = candidate_bytes[start_offset:end_offset]
            cursor = pipe_offset + 1

        field_text = field_bytes.decode("utf-8")
        jia_raw = jia_cells[index].raw
        yi_raw = yi_cells[index].raw
        jia_value = read_jia_cell(jia_raw, cell.kind)
        yi_value = read_yi_cell(yi_raw, cell.kind)

        if cell.kind == CellKind.NORMAL:
            expected_value = trim_ascii_spaces(cell.value)
            compatible = jia_value == expected_value and yi_value == expected_value
            requested_for_report = expected_value
        else:
            compatible = field_text == cell.value and jia_raw == cell.value and yi_raw == cell.value
            requested_for_report = cell.value

        readbacks.append(
            CellReadback(
                cell_id=cell.cell_id,
                kind=cell.kind.value,
                requested_value=requested_for_report,
                raw_bytes=field_text,
                start_offset=start_offset,
                end_offset=end_offset,
                readback_jia=jia_value,
                readback_yi=yi_value,
                dual_readable=compatible,
            )
        )
        if not compatible:
            return False, readbacks, diagnostics

    return True, readbacks, diagnostics


def _make_review(
    order: ByteRegionVisa,
    reason: ReviewReason,
    message: str,
    diagnostics: Optional[Dict[str, Any]] = None,
) -> ReviewItem:
    return ReviewItem(
        visa_id=order.visa_id,
        region_id=order.region_id,
        reason=reason.value,
        message=message,
        start=order.start,
        end=order.end,
        separator_offset=order.separator_offset,
        diagnostics=diagnostics or {},
    )


def _addresses_for_circle(
    circle_bytes: bytes, start: int, roles: Sequence[str]
) -> List[ByteAddress]:
    addresses: List[ByteAddress] = []
    for local_offset, byte_value in enumerate(circle_bytes):
        role = roles[local_offset] if local_offset < len(roles) else "circle"
        addresses.append(
            ByteAddress(
                offset=start + local_offset,
                byte_hex="{:02x}".format(byte_value),
                role=role,
            )
        )
    return addresses


def _correct_adjacent_order(
    source_text: str, source_bytes: bytes, order: ByteRegionVisa
) -> CircleCorrectionResult:
    original_bytes = source_bytes[order.start : order.end]
    original = original_bytes.decode("utf-8")
    region_length = len(original_bytes)
    base_result = CircleCorrectionResult(
        visa_id=order.visa_id,
        region_id=order.region_id,
        status=CorrectionStatus.ROLLED_BACK.value,
        reason=None,
        message="circle was not changed",
        start=order.start,
        end=order.end,
        original=original,
        corrected=original,
    )

    if order.separator_offset is None:
        review = _make_review(
            order,
            ReviewReason.INVALID_VISA,
            "adjacent-cell visa must name the separator offset",
        )
        base_result.reason = review.reason
        base_result.message = review.message
        base_result.review = review
        return base_result

    separator_absolute = order.separator_offset
    if not (order.start <= separator_absolute < order.end):
        review = _make_review(
            order,
            ReviewReason.INVALID_VISA,
            "separator offset {} is outside circle [{}, {})".format(
                separator_absolute, order.start, order.end
            ),
        )
        base_result.reason = review.reason
        base_result.message = review.message
        base_result.review = review
        return base_result

    if source_bytes[separator_absolute] != ord("|"):
        review = _make_review(
            order,
            ReviewReason.INVALID_VISA,
            "named separator at {} is not a vertical bar".format(separator_absolute),
        )
        base_result.reason = review.reason
        base_result.message = review.message
        base_result.review = review
        return base_result

    if len(order.cells) != 2:
        review = _make_review(
            order,
            ReviewReason.INVALID_VISA,
            "adjacent-cell visa must contain exactly two cells",
        )
        base_result.reason = review.reason
        base_result.message = review.message
        base_result.review = review
        return base_result

    old_local_separator = separator_absolute - order.start
    best_candidate: Optional[Dict[str, Any]] = None
    saw_dual_failure = False
    capacity_diagnostics: Dict[str, Any] = {}

    for shift in range(order.allow_right_shift + 1):
        new_local_separator = old_local_separator + shift
        if new_local_separator >= region_length:
            continue

        left_capacity = new_local_separator
        right_capacity = region_length - new_local_separator - 1
        left_cell, right_cell = order.cells

        if left_capacity < left_cell.min_body_bytes:
            capacity_diagnostics = {
                "shift": shift,
                "cell_id": left_cell.cell_id,
                "required_body_bytes": left_cell.min_body_bytes,
                "available_body_bytes": left_capacity,
            }
            continue
        if right_capacity < right_cell.min_body_bytes:
            capacity_diagnostics = {
                "shift": shift,
                "cell_id": right_cell.cell_id,
                "required_body_bytes": right_cell.min_body_bytes,
                "available_body_bytes": right_capacity,
            }
            continue

        if left_cell.kind == CellKind.CODE:
            left_field = _build_code_field(left_cell, left_capacity)
        else:
            left_field = _build_normal_field(left_cell, left_capacity)

        if right_cell.kind == CellKind.CODE:
            right_field = _build_code_field(right_cell, right_capacity)
        else:
            right_field = _build_normal_field(right_cell, right_capacity)

        if left_field is None or right_field is None:
            capacity_diagnostics = {
                "shift": shift,
                "left_capacity": left_capacity,
                "right_capacity": right_capacity,
                "reason": "encoded cell does not fit its body position",
            }
            continue

        candidate_bytes = left_field + b"|" + right_field
        if len(candidate_bytes) != region_length:
            capacity_diagnostics = {
                "shift": shift,
                "candidate_bytes": len(candidate_bytes),
                "circle_bytes": region_length,
                "reason": "code cells cannot be padded to the signed circle width",
            }
            continue

        candidate = candidate_bytes.decode("utf-8")
        compatible, readbacks, diagnostics = _verify_candidate(candidate, order.cells)
        if not compatible:
            saw_dual_failure = True
            capacity_diagnostics = {"shift": shift, "dual_read": diagnostics}
            continue

        best_candidate = {
            "shift": shift,
            "new_local_separator": new_local_separator,
            "candidate": candidate,
            "candidate_bytes": candidate_bytes,
            "readbacks": readbacks,
            "left_length": len(left_field),
            "right_length": len(right_field),
        }
        break

    if best_candidate is None:
        if order.allow_right_shift == 0:
            reason = ReviewReason.VISA_LOCKED
            message = (
                "separator is locked at offset {}; the requested circle cannot be "
                "reopened by both readers".format(separator_absolute)
            )
        elif saw_dual_failure:
            reason = ReviewReason.DUAL_READ_MISMATCH
            message = "no layout in the signed circle is readable by both Jia and Yi"
        else:
            reason = ReviewReason.BYTE_CAPACITY
            message = "requested cells do not fit the available signed byte positions"

        review = _make_review(order, reason, message, capacity_diagnostics)
        base_result.reason = reason.value
        base_result.message = message
        base_result.review = review
        return base_result

    candidate_bytes = best_candidate["candidate_bytes"]
    new_separator_offset = order.start + best_candidate["new_local_separator"]
    roles: List[str] = []
    roles.extend(["left_cell"] * best_candidate["left_length"])
    roles.append("separator")
    roles.extend(["right_cell"] * best_candidate["right_length"])

    result = CircleCorrectionResult(
        visa_id=order.visa_id,
        region_id=order.region_id,
        status=CorrectionStatus.APPLIED.value,
        reason=None,
        message="circle corrected within the signed byte region",
        start=order.start,
        end=order.end,
        original=original,
        corrected=best_candidate["candidate"],
        separator_moves=[
            SeparatorMove(
                separator_id="{}:{}".format(order.region_id, order.separator_offset),
                old_offset=separator_absolute,
                new_offset=new_separator_offset,
                delta=best_candidate["shift"],
            )
        ],
        addresses=_addresses_for_circle(candidate_bytes, order.start, roles),
        cells=best_candidate["readbacks"],
    )
    return result


def _correct_order(
    source_text: str, source_bytes: bytes, order: ByteRegionVisa
) -> CircleCorrectionResult:
    if order.scope == "locked_cell":
        original = source_bytes[order.start : order.end].decode("utf-8")
        review = _make_review(
            order,
            ReviewReason.VISA_LOCKED,
            "single-cell visa locks the original bytes at [{}, {})".format(order.start, order.end),
        )
        return CircleCorrectionResult(
            visa_id=order.visa_id,
            region_id=order.region_id,
            status=CorrectionStatus.LOCKED.value,
            reason=review.reason,
            message=review.message,
            start=order.start,
            end=order.end,
            original=original,
            corrected=original,
            review=review,
        )

    return _correct_adjacent_order(source_text, source_bytes, order)


def correct_markdown_byte_regions(
    source_text: str, orders: Iterable[OrderInput]
) -> ByteCorrectionReport:
    source_bytes = source_text.encode("utf-8")
    normalized_orders = [_coerce_order(order) for order in orders]
    results: List[CircleCorrectionResult] = []
    replacements: List[Tuple[int, int, bytes]] = []
    occupied_intervals: List[Tuple[int, int]] = []

    for order in normalized_orders:
        result = _correct_order(source_text, source_bytes, order)
        results.append(result)

        if result.status != CorrectionStatus.APPLIED.value:
            continue

        interval = (order.start, order.end)
        for occupied_start, occupied_end in occupied_intervals:
            if order.start < occupied_end and occupied_start < order.end:
                review = ReviewItem(
                    visa_id=order.visa_id,
                    region_id=order.region_id,
                    reason=ReviewReason.OVERLAPPING_REGION.value,
                    message="signed circle overlaps another signed circle",
                    start=order.start,
                    end=order.end,
                    separator_offset=order.separator_offset,
                    diagnostics={
                        "overlaps": [occupied_start, occupied_end],
                    },
                )
                result.status = CorrectionStatus.ROLLED_BACK.value
                result.reason = review.reason
                result.message = review.message
                result.review = review
                result.corrected = result.original
                result.separator_moves = []
                result.addresses = []
                result.cells = []
                break
        else:
            occupied_intervals.append(interval)
            replacements.append((order.start, order.end, result.corrected.encode("utf-8")))

    corrected_bytes = bytearray(source_bytes)
    for start, end, replacement in sorted(replacements, key=lambda item: item[0], reverse=True):
        corrected_bytes[start:end] = replacement

    return ByteCorrectionReport(
        source_text=source_text,
        corrected_text=corrected_bytes.decode("utf-8"),
        results=results,
    )
