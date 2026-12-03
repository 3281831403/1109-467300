# -*- coding: utf-8 -*-
"""Receipt QC box coordinate audit.

Quality-inspection boxes are originally marked on the scanner-stored raster
(“original pixels”).  Old receipt images are instead shown after EXIF
orientation is applied.  This module maps one original box onto the two
already-oriented display ports -- the main receipt image and its thumbnail --
and traces every mapped range back to the original raster edges and area.

Conventions
-----------
* ``Box(x0, x1, y0, y1)`` is the half-open width-first range
  ``[x0, x1) x [y0, y1)`` over zero-based pixel-cell indices of a stored
  raster whose width is ``x`` and height is ``y``.
* Paired coordinates are cell indices interpreted through pixel centers:
  cell ``(x, y)`` occupies ``[x, x+1) x [y, y+1)`` and its center is
  ``(x + 1/2, y + 1/2)``.
* A range endpoint equal to the display width/height is legal because the
  interval is half-open; a point cell index must stay strictly inside the
  frame (``0 <= x < width``).
* EXIF orientation follows the same pixel mapping as Pillow's
  ``ImageOps.exif_transpose`` (orientation 6 is a clockwise 90-degree
  display rotation).
* A thumbnail link is an independent transform chain in the thumbnail's own
  frame: main-original crop region -> integer scale -> thumbnail stored grid
  -> the thumbnail's own EXIF orientation.  The thumbnail never inherits the
  main image's orientation.

The geometry and candidate logic are pure Python (exact ``Fraction``
arithmetic where scaling is involved).  EXIF reading goes through ``piexif``
and ordinary JPEG pixel decoding through Pillow, imported lazily in
:func:`inspect_jpeg_evidence` and :func:`write_exif_jpeg`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Dict, FrozenSet, Iterator, List, Optional, Sequence, Tuple, Union

Number = Union[int, Fraction]
Point = Tuple[int, int]

ORIENTATION_LABELS: Dict[int, str] = {
    1: "normal (no transform)",
    2: "horizontal mirror",
    3: "rotate 180",
    4: "vertical mirror",
    5: "transpose across the main diagonal",
    6: "rotate 90 degrees clockwise",
    7: "transverse across the anti-diagonal",
    8: "rotate 270 degrees clockwise",
}

SWAP_AXIS_ORIENTATIONS = frozenset({5, 6, 7, 8})
MIRROR_ORIENTATIONS = frozenset({2, 4, 5, 7})

SCALE_IDENTITY = "identity"
SCALE_ENLARGE = "enlarge"
SCALE_SHRINK = "shrink"

STATUS_DELIVERED = "delivered"
STATUS_NO_THUMBNAIL = "no_thumbnail"
STATUS_UNRESOLVED_ORIENTATION = "unresolved_orientation"
STATUS_EMPTY_COVERAGE = "empty_coverage"

DECISION_UNIQUE = "unique_candidate"
DECISION_AMBIGUOUS = "multiple_candidates_joint_range_only"
DECISION_NONE = "no_legal_candidate"


class CoordinateError(ValueError):
    """Raised when coordinate data violates the half-open lattice rules."""


def format_number(value: Number) -> str:
    if isinstance(value, Fraction):
        if value.denominator == 1:
            return str(value.numerator)
        return "{0}/{1}".format(value.numerator, value.denominator)
    return str(value)


def format_interval(x0: Number, x1: Number, y0: Number, y1: Number) -> str:
    return "[{0},{1})×[{2},{3})".format(
        format_number(x0), format_number(x1), format_number(y0), format_number(y1)
    )


def parse_box(text: str) -> "Box":
    """Parse the spec notation ``[1,3)×[1,3)`` (separators ``x``, ``*``)."""
    cleaned = text.strip().replace("×", "x").replace("*", "x")
    parts = cleaned.split("x")
    if len(parts) != 2:
        raise CoordinateError("expected '[a,b)x[c,d)', got {0!r}".format(text))
    intervals = []
    for part in parts:
        part = part.strip()
        if not (part.startswith("[") and part.endswith(")")):
            raise CoordinateError("interval must be half-open '[a,b)', got {0!r}".format(part))
        numbers = part[1:-1].split(",")
        if len(numbers) != 2:
            raise CoordinateError("interval must have two edges, got {0!r}".format(part))
        intervals.append((int(numbers[0].strip()), int(numbers[1].strip())))
    (x0, x1), (y0, y1) = intervals
    return Box(x0=x0, x1=x1, y0=y0, y1=y1)


@dataclass(frozen=True)
class Box:
    """Half-open integer cell range ``[x0, x1) × [y0, y1)``, width-first."""

    x0: int
    x1: int
    y0: int
    y1: int

    def __post_init__(self) -> None:
        for name in ("x0", "x1", "y0", "y1"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise CoordinateError("{0} must be an integer edge".format(name))
        if self.x1 < self.x0 or self.y1 < self.y0:
            raise CoordinateError("box edges must be ordered: {0}".format(self))

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    @property
    def area(self) -> int:
        """Number of original pixel cells in the range."""
        return self.width * self.height

    def __str__(self) -> str:
        return format_interval(self.x0, self.x1, self.y0, self.y1)

    def cells(self) -> Iterator[Point]:
        for y in range(self.y0, self.y1):
            for x in range(self.x0, self.x1):
                yield (x, y)

    def intersect(self, other: "Box") -> Optional["Box"]:
        x0 = max(self.x0, other.x0)
        x1 = min(self.x1, other.x1)
        y0 = max(self.y0, other.y0)
        y1 = min(self.y1, other.y1)
        if x1 <= x0 or y1 <= y0:
            return None
        return Box(x0=x0, x1=x1, y0=y0, y1=y1)

    def contains_cell(self, point: Point) -> bool:
        x, y = point
        return self.x0 <= x < self.x1 and self.y0 <= y < self.y1

    def subtract(self, cover: "Box") -> Tuple["Box", ...]:
        """Return the disjoint axis-aligned pieces of ``self`` outside ``cover``."""
        overlap = self.intersect(cover)
        if overlap is None:
            return (self,)
        pieces: List[Box] = []
        if self.x0 < overlap.x0:
            pieces.append(Box(self.x0, overlap.x0, self.y0, self.y1))
        if overlap.x1 < self.x1:
            pieces.append(Box(overlap.x1, self.x1, self.y0, self.y1))
        if self.y0 < overlap.y0:
            pieces.append(Box(overlap.x0, overlap.x1, self.y0, overlap.y0))
        if overlap.y1 < self.y1:
            pieces.append(Box(overlap.x0, overlap.x1, overlap.y1, self.y1))
        return tuple(pieces)


@dataclass(frozen=True)
class MappedRange:
    """A half-open range expressed in a display frame (edges may be rational)."""

    x0: Number
    x1: Number
    y0: Number
    y1: Number
    frame_width: int
    frame_height: int
    orientation: int

    @property
    def width(self) -> Number:
        return self.x1 - self.x0

    @property
    def height(self) -> Number:
        return self.y1 - self.y0

    def __str__(self) -> str:
        return format_interval(self.x0, self.x1, self.y0, self.y1)

    def is_inside_frame(self) -> bool:
        return (
            self.x0 >= 0
            and self.y0 >= 0
            and self.x1 <= self.frame_width
            and self.y1 <= self.frame_height
        )

    def as_integer_box(self) -> Optional[Box]:
        values = (self.x0, self.x1, self.y0, self.y1)
        if not all(isinstance(value, int) for value in values):
            converted = []
            for value in values:
                fraction = value if isinstance(value, Fraction) else Fraction(value)
                if fraction.denominator != 1:
                    return None
                converted.append(fraction.numerator)
            x0, x1, y0, y1 = converted
        else:
            x0, x1, y0, y1 = values
        if x1 < x0 or y1 < y0:
            return None
        return Box(x0=x0, x1=x1, y0=y0, y1=y1)


def display_dimensions(orientation: int, width: int, height: int) -> Point:
    """Display raster size after applying the EXIF orientation."""
    if orientation in SWAP_AXIS_ORIENTATIONS:
        return (height, width)
    return (width, height)


def map_edges(orientation: int, x: Number, y: Number, width: int, height: int) -> Point:
    """Map one stored-grid edge coordinate to the oriented display frame."""
    if orientation == 1:
        return (x, y)
    if orientation == 2:
        return (width - x, y)
    if orientation == 3:
        return (width - x, height - y)
    if orientation == 4:
        return (x, height - y)
    if orientation == 5:
        return (y, x)
    if orientation == 6:
        return (height - y, x)
    if orientation == 7:
        return (height - y, width - x)
    if orientation == 8:
        return (y, width - x)
    raise CoordinateError("unsupported EXIF orientation: {0!r}".format(orientation))


def map_edges_back(
    orientation: int, x_display: Number, y_display: Number, width: int, height: int
) -> Point:
    """Inverse of :func:`map_edges`; ``width/height`` are the stored raster dims."""
    if orientation == 1:
        return (x_display, y_display)
    if orientation == 2:
        return (width - x_display, y_display)
    if orientation == 3:
        return (width - x_display, height - y_display)
    if orientation == 4:
        return (x_display, height - y_display)
    if orientation == 5:
        return (y_display, x_display)
    if orientation == 6:
        return (y_display, height - x_display)
    if orientation == 7:
        return (width - y_display, height - x_display)
    if orientation == 8:
        return (width - y_display, x_display)
    raise CoordinateError("unsupported EXIF orientation: {0!r}".format(orientation))


def map_cell(orientation: int, x: int, y: int, width: int, height: int) -> Point:
    """Map a stored pixel-cell index to its display cell index (center convention).

    The formulas are the integer-lattice form of the center-preserving edge
    maps and agree pixel-for-pixel with Pillow's EXIF transpose table.
    """
    if orientation == 1:
        return (x, y)
    if orientation == 2:
        return (width - 1 - x, y)
    if orientation == 3:
        return (width - 1 - x, height - 1 - y)
    if orientation == 4:
        return (x, height - 1 - y)
    if orientation == 5:
        return (y, x)
    if orientation == 6:
        return (height - 1 - y, x)
    if orientation == 7:
        return (height - 1 - y, width - 1 - x)
    if orientation == 8:
        return (y, width - 1 - x)
    raise CoordinateError("unsupported EXIF orientation: {0!r}".format(orientation))


def point_inside_frame(point: Point, frame_width: int, frame_height: int) -> bool:
    """Strict point legality: the pixel center must lie inside the display."""
    x, y = point
    return 0 <= x < frame_width and 0 <= y < frame_height


def map_range(
    orientation: int,
    x0: Number,
    x1: Number,
    y0: Number,
    y1: Number,
    width: int,
    height: int,
) -> MappedRange:
    """Map a half-open edge range through an orientation and normalize edges."""
    corners = (
        map_edges(orientation, x0, y0, width, height),
        map_edges(orientation, x1, y0, width, height),
        map_edges(orientation, x0, y1, width, height),
        map_edges(orientation, x1, y1, width, height),
    )
    mapped_x = [corner[0] for corner in corners]
    mapped_y = [corner[1] for corner in corners]
    frame_width, frame_height = display_dimensions(orientation, width, height)
    return MappedRange(
        x0=min(mapped_x),
        x1=max(mapped_x),
        y0=min(mapped_y),
        y1=max(mapped_y),
        frame_width=frame_width,
        frame_height=frame_height,
        orientation=orientation,
    )


def map_box(orientation: int, box: Box, width: int, height: int) -> MappedRange:
    return map_range(
        orientation, box.x0, box.x1, box.y0, box.y1, width, height
    )


def trace_range_back(
    mapped: MappedRange, width: int, height: int
) -> Box:
    """Invert an orientation-only mapping and recover the stored integer box."""
    corners = (
        map_edges_back(mapped.orientation, mapped.x0, mapped.y0, width, height),
        map_edges_back(mapped.orientation, mapped.x1, mapped.y0, width, height),
        map_edges_back(mapped.orientation, mapped.x0, mapped.y1, width, height),
        map_edges_back(mapped.orientation, mapped.x1, mapped.y1, width, height),
    )
    x_values = [corner[0] for corner in corners]
    y_values = [corner[1] for corner in corners]
    x0, x1 = min(x_values), max(x_values)
    y0, y1 = min(y_values), max(y_values)
    converted = []
    for value in (x0, x1, y0, y1):
        fraction = value if isinstance(value, Fraction) else Fraction(value)
        if fraction.denominator != 1:
            raise CoordinateError("trace-back did not recover integer edges: {0}".format(value))
        converted.append(fraction.numerator)
    return Box(x0=converted[0], x1=converted[1], y0=converted[2], y1=converted[3])


@dataclass(frozen=True)
class IntegerScale:
    """Integer folding relation from crop cells to thumbnail stored cells.

    ``ratio`` is thumbnail edge units per source-crop edge unit:
    ``u = (X - crop_x0) * ratio``.  ``enlarge(k)`` makes one source cell map
    to a ``k x k`` group of thumbnail cell centers; ``shrink(k)`` makes a
    ``k x k`` group of source pixel centers share one thumbnail cell.
    """

    k: int = 1
    kind: str = SCALE_IDENTITY

    @staticmethod
    def identity() -> "IntegerScale":
        return IntegerScale(k=1, kind=SCALE_IDENTITY)

    @staticmethod
    def enlarge(k: int) -> "IntegerScale":
        if not isinstance(k, int) or isinstance(k, bool) or k < 1:
            raise CoordinateError("enlarge factor must be a positive integer")
        return IntegerScale(k=k, kind=SCALE_ENLARGE)

    @staticmethod
    def shrink(k: int) -> "IntegerScale":
        if not isinstance(k, int) or isinstance(k, bool) or k < 1:
            raise CoordinateError("shrink factor must be a positive integer")
        return IntegerScale(k=k, kind=SCALE_SHRINK)

    @property
    def ratio(self) -> Fraction:
        if self.kind == SCALE_ENLARGE:
            return Fraction(self.k, 1)
        if self.kind == SCALE_SHRINK:
            return Fraction(1, self.k)
        return Fraction(1, 1)

    def describe(self) -> str:
        if self.kind == SCALE_ENLARGE:
            return "integer enlargement x{0} (one source cell -> {0}x{0} thumb cells)".format(self.k)
        if self.kind == SCALE_SHRINK:
            return "integer reduction /{0} ({0}x{0} source centers share one thumb cell)".format(self.k)
        return "no scaling (1:1)"

    def dimension_mismatches(
        self, crop_width: int, crop_height: int, thumb_width: int, thumb_height: int
    ) -> Tuple[str, ...]:
        expected_w = crop_width * self.ratio
        expected_h = crop_height * self.ratio
        problems = []
        if expected_w != thumb_width:
            problems.append(
                "width: crop {0} x ratio {1} expects thumb width {2}, got {3}".format(
                    crop_width, self.ratio, format_number(expected_w), thumb_width
                )
            )
        if expected_h != thumb_height:
            problems.append(
                "height: crop {0} x ratio {1} expects thumb height {2}, got {3}".format(
                    crop_height, self.ratio, format_number(expected_h), thumb_height
                )
            )
        return tuple(problems)

    def source_cell_to_stored_cells(self, relative_x: int, relative_y: int) -> FrozenSet[Point]:
        """Thumbnail stored cell indices corresponding to one source crop cell."""
        if self.kind == SCALE_IDENTITY:
            return frozenset({(relative_x, relative_y)})
        if self.kind == SCALE_ENLARGE:
            k = self.k
            return frozenset(
                (k * relative_x + offset_x, k * relative_y + offset_y)
                for offset_x in range(k)
                for offset_y in range(k)
            )
        k = self.k
        return frozenset({(relative_x // k, relative_y // k)})


@dataclass(frozen=True)
class MainOrder:
    """Trusted main raster data from the work order / ordinary decode."""

    label: str
    width: int
    height: int
    orientation: int = 1
    orientation_source: str = "work_order"

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise CoordinateError("main raster dimensions must be positive")
        if self.orientation not in ORIENTATION_LABELS:
            raise CoordinateError("bad main orientation {0!r}".format(self.orientation))


@dataclass(frozen=True)
class ThumbnailOrder:
    """Trusted thumbnail link data.

    ``crop`` is the half-open region of main-original coordinates the
    thumbnail was cropped from.  ``orientation`` is the thumbnail's own EXIF
    declaration; ``default_orientation`` is used only when the orientation is
    missing/untrusted and the work order explicitly authorizes a default.
    """

    label: str
    width: int
    height: int
    crop: Box
    scale: IntegerScale = field(default_factory=IntegerScale.identity)
    orientation: Optional[int] = None
    default_orientation: Optional[int] = None

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise CoordinateError("thumbnail dimensions must be positive")
        for candidate in (self.orientation, self.default_orientation):
            if candidate is not None and candidate not in ORIENTATION_LABELS:
                raise CoordinateError("bad thumbnail orientation {0!r}".format(candidate))

    def resolve_orientation(self) -> Tuple[Optional[int], str]:
        if self.orientation is not None:
            return self.orientation, "declared_exif"
        if self.default_orientation is not None:
            return self.default_orientation, "work_order_default"
        return None, "unresolved"


@dataclass(frozen=True)
class EvidenceIssue:
    code: str
    message: str
    details: Dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class RasterEvidence:
    """Result of reading one receipt JPEG: ordinary pixels plus piexif metadata."""

    label: str
    path: Optional[str]
    width: int
    height: int
    ordinary_width: int
    ordinary_height: int
    orientation: Optional[int]
    ifd_width: Optional[int]
    ifd_height: Optional[int]
    issues: Tuple[EvidenceIssue, ...] = ()


@dataclass(frozen=True)
class PortReport:
    """Coordinates applicable to one already-oriented display port."""

    port: str
    source_label: str
    transform_chain: Tuple[str, ...]
    requested_range: Box
    source_range: Box
    source_area: int
    display_range: MappedRange
    legal: bool
    uncovered_ranges: Tuple[Box, ...]
    recovered_source: Box
    trace_chain: Tuple[str, ...]
    orientation_provenance: str = "declared_exif"
    notes: Tuple[str, ...] = ()

    @property
    def requested_area(self) -> int:
        return self.requested_range.area

    @property
    def mappable_area(self) -> int:
        return self.source_area


@dataclass(frozen=True)
class ReceiptBoxReport:
    box: Box
    main_port: PortReport
    thumbnail_port: Optional[PortReport]
    thumbnail_status: str
    issues: Tuple[EvidenceIssue, ...] = ()
    notes: Tuple[str, ...] = ()


def orientation_phrase(orientation: int) -> str:
    return "EXIF {0}（{1}）".format(orientation, ORIENTATION_LABELS[orientation])


def map_source_range_to_thumb_display(
    thumb: ThumbnailOrder, source_box: Box, orientation: int
) -> MappedRange:
    """Map a main-original source range through crop, scale and thumb orientation."""
    ratio = thumb.scale.ratio
    stored_x0 = Fraction(source_box.x0 - thumb.crop.x0) * ratio
    stored_x1 = Fraction(source_box.x1 - thumb.crop.x0) * ratio
    stored_y0 = Fraction(source_box.y0 - thumb.crop.y0) * ratio
    stored_y1 = Fraction(source_box.y1 - thumb.crop.y0) * ratio
    return map_range(
        orientation,
        stored_x0,
        stored_x1,
        stored_y0,
        stored_y1,
        thumb.width,
        thumb.height,
    )


def trace_thumb_display_to_main(
    thumb: ThumbnailOrder, mapped: MappedRange, orientation: int
) -> Box:
    """Inverse of :func:`map_source_range_to_thumb_display` to main-original edges."""
    stored_corners = (
        map_edges_back(orientation, mapped.x0, mapped.y0, thumb.width, thumb.height),
        map_edges_back(orientation, mapped.x1, mapped.y0, thumb.width, thumb.height),
        map_edges_back(orientation, mapped.x0, mapped.y1, thumb.width, thumb.height),
        map_edges_back(orientation, mapped.x1, mapped.y1, thumb.width, thumb.height),
    )
    ratio = thumb.scale.ratio

    def to_main_x(stored_x: Number) -> Number:
        return Fraction(thumb.crop.x0) + Fraction(stored_x) / ratio

    def to_main_y(stored_y: Number) -> Number:
        return Fraction(thumb.crop.y0) + Fraction(stored_y) / ratio

    main_x = [to_main_x(corner[0]) for corner in stored_corners]
    main_y = [to_main_y(corner[1]) for corner in stored_corners]
    edges = [min(main_x), max(main_x), min(main_y), max(main_y)]
    integers = []
    for value in edges:
        fraction = value if isinstance(value, Fraction) else Fraction(value)
        if fraction.denominator != 1:
            raise CoordinateError("thumbnail trace-back lost integer main edges: {0}".format(value))
        integers.append(fraction.numerator)
    return Box(x0=integers[0], x1=integers[1], y0=integers[2], y1=integers[3])


def build_main_port(main: MainOrder, box: Box) -> PortReport:
    mapped = map_box(main.orientation, box, main.width, main.height)
    legal = mapped.is_inside_frame()
    recovered = trace_range_back(mapped, main.width, main.height)
    frame_w, frame_h = display_dimensions(main.orientation, main.width, main.height)
    chain = (
        "源标签: {0}（扫描仪/存储原栅格 {1}×{2}，坐标为宽在前的像素格下标，按像素中心解释）".format(
            main.label, main.width, main.height
        ),
        "空间变换: 主图自身 {0}，存储帧 {1}×{2} -> 已转向显示口 {3}×{4}".format(
            orientation_phrase(main.orientation), main.width, main.height, frame_w, frame_h
        ),
        "映射范围: 原框 {0} -> 主图显示坐标 {1}".format(box, mapped),
    )
    trace = (
        "回查: 显示范围 {0} 经方向 {1} 逆映射回存储边，得到原栅格 {2}，原面积 {3} 像素".format(
            mapped, main.orientation, recovered, recovered.area
        ),
    )
    notes: List[str] = []
    if not legal:
        notes.append("映射范围超出主图显示帧，需核对工单尺寸或方向声明")
    main_frame_box = Box(0, main.width, 0, main.height)
    if not main_frame_box.intersect(box) == box:
        notes.append("原框本身超出主图可信栅格 {0}".format(main_frame_box))
    return PortReport(
        port="main_display",
        source_label=main.label,
        transform_chain=chain,
        requested_range=box,
        source_range=box,
        source_area=box.area,
        display_range=mapped,
        legal=legal,
        uncovered_ranges=(),
        recovered_source=recovered,
        trace_chain=trace,
        orientation_provenance=main.orientation_source,
        notes=tuple(notes),
    )


def build_thumbnail_port(
    thumb: ThumbnailOrder, box: Box, orientation: int, provenance: str
) -> PortReport:
    clip = box.intersect(thumb.crop)
    if clip is None:
        raise CoordinateError("thumbnail port requires non-empty coverage clip")
    mapped = map_source_range_to_thumb_display(thumb, clip, orientation)
    legal = mapped.is_inside_frame()
    recovered = trace_thumb_display_to_main(thumb, mapped, orientation)
    uncovered = box.subtract(thumb.crop)
    chain = (
        "源标签: {0}（缩略图存储栅格 {1}×{2}；同一次原证的主图区域）".format(
            thumb.label, thumb.width, thumb.height
        ),
        "空间变换 1/3: 主图原坐标裁片 {0}（半开区域，裁片尺寸 {1}×{2}）".format(
            thumb.crop, thumb.crop.width, thumb.crop.height
        ),
        "空间变换 2/3: {0}".format(thumb.scale.describe()),
        "空间变换 3/3: 缩略图自身 {0}，按其自己左上坐标系翻转/旋转，不继承主图方向".format(
            orientation_phrase(orientation)
        ),
        "映射范围: 请求框 {0} 与真实覆盖相交 -> 可证源范围 {1} -> 缩略显示坐标 {2}".format(
            box, clip, mapped
        ),
    )
    trace = (
        "回查: 缩略显示范围 {0} 先逆缩略方向回到缩略存储格，再逆缩放/裁片偏移，"
        "回到主图原栅格边 {1}，可映射原面积 {2} 像素".format(mapped, recovered, recovered.area),
    )
    notes: List[str] = []
    dimension_problems = thumb.scale.dimension_mismatches(
        thumb.crop.width, thumb.crop.height, thumb.width, thumb.height
    )
    if dimension_problems:
        notes.append("工单缩放关系与缩略实际尺寸不一致: " + "; ".join(dimension_problems))
    if uncovered:
        notes.append(
            "框有 {0} 个原像素格落在缩略真实覆盖外，缩略结果只对 {1} 有证；"
            "覆盖外片段: {2}".format(
                box.area - clip.area,
                clip,
                ", ".join(str(piece) for piece in uncovered),
            )
        )
    if not legal:
        notes.append("映射后的缩略显示范围超出缩略显示帧，需核对候选变换/尺寸")
    return PortReport(
        port="thumbnail_display",
        source_label=thumb.label,
        transform_chain=chain,
        requested_range=box,
        source_range=clip,
        source_area=clip.area,
        display_range=mapped,
        legal=legal,
        uncovered_ranges=uncovered,
        recovered_source=recovered,
        trace_chain=trace,
        orientation_provenance=provenance,
        notes=tuple(notes),
    )


def audit_receipt_box(order: ReceiptOrder, box: Box) -> ReceiptBoxReport:
    """Map one original QC box onto every deliverable display port."""
    main_port = build_main_port(order.main, box)
    issues = list(order.issues)
    if order.thumbnail is None:
        return ReceiptBoxReport(
            box=box,
            main_port=main_port,
            thumbnail_port=None,
            thumbnail_status=STATUS_NO_THUMBNAIL,
            issues=tuple(issues),
            notes=("工单未提供缩略图，只交付主图显示口坐标",),
        )
    thumb = order.thumbnail
    orientation, provenance = thumb.resolve_orientation()
    if orientation is None:
        return ReceiptBoxReport(
            box=box,
            main_port=main_port,
            thumbnail_port=None,
            thumbnail_status=STATUS_UNRESOLVED_ORIENTATION,
            issues=tuple(issues),
            notes=(
                "缩略方向缺失且工单没有明确授权的默认方向；按规则只交可证主图坐标，"
                "不猜缩略图层坐标",
            ),
        )
    clip = box.intersect(thumb.crop)
    if clip is None or clip.area == 0:
        return ReceiptBoxReport(
            box=box,
            main_port=main_port,
            thumbnail_port=None,
            thumbnail_status=STATUS_EMPTY_COVERAGE,
            issues=tuple(issues),
            notes=("请求框与缩略裁片覆盖 {0} 无交集，缩略口无可证范围".format(thumb.crop)),
        )
    thumb_port = build_thumbnail_port(thumb, box, orientation, provenance)
    return ReceiptBoxReport(
        box=box,
        main_port=main_port,
        thumbnail_port=thumb_port,
        thumbnail_status=STATUS_DELIVERED,
        issues=tuple(issues),
    )


@dataclass(frozen=True)
class ReceiptOrder:
    main: MainOrder
    thumbnail: Optional[ThumbnailOrder] = None
    issues: Tuple[EvidenceIssue, ...] = ()


@dataclass(frozen=True)
class VerifiedPair:
    main_point: Point
    thumb_display_point: Point


@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    crop: Box
    thumb_width: int
    thumb_height: int
    orientation: int
    scale: IntegerScale = field(default_factory=IntegerScale.identity)
    note: str = ""

    def to_thumbnail_order(self) -> ThumbnailOrder:
        return ThumbnailOrder(
            label=self.candidate_id,
            width=self.thumb_width,
            height=self.thumb_height,
            crop=self.crop,
            scale=self.scale,
            orientation=self.orientation,
        )


def main_cell_to_thumb_display_cells(
    thumb: ThumbnailOrder, main_point: Point
) -> FrozenSet[Point]:
    """All thumbnail display cell centers a verified main pixel can correspond to."""
    mx, my = main_point
    relative_x = mx - thumb.crop.x0
    relative_y = my - thumb.crop.y0
    if not (0 <= relative_x < thumb.crop.width and 0 <= relative_y < thumb.crop.height):
        return frozenset()
    stored_cells = thumb.scale.source_cell_to_stored_cells(relative_x, relative_y)
    return frozenset(
        map_cell(thumb.orientation, sx, sy, thumb.width, thumb.height)
        for sx, sy in stored_cells
    )


@dataclass(frozen=True)
class PairCheck:
    pair: VerifiedPair
    mapped_cells: FrozenSet[Point]
    matched: bool
    reason: str


@dataclass(frozen=True)
class CandidateEvaluation:
    candidate: Candidate
    pair_checks: Tuple[PairCheck, ...]
    dimension_problems: Tuple[str, ...]

    @property
    def matches_all_pairs(self) -> bool:
        return bool(self.pair_checks) and all(check.matched for check in self.pair_checks)

    @property
    def dimension_valid(self) -> bool:
        return not self.dimension_problems


@dataclass(frozen=True)
class CandidateResolution:
    evaluations: Tuple[CandidateEvaluation, ...]
    survivors: Tuple[Candidate, ...]


def evaluate_candidate(candidate: Candidate, pairs: Sequence[VerifiedPair]) -> CandidateEvaluation:
    thumb = candidate.to_thumbnail_order()
    checks: List[PairCheck] = []
    for pair in pairs:
        mapped = main_cell_to_thumb_display_cells(thumb, pair.main_point)
        if not mapped:
            reason = "主图像素 {0} 不在候选裁片 {1} 的真实覆盖内".format(
                pair.main_point, candidate.crop
            )
            matched = False
        elif pair.thumb_display_point in mapped:
            reason = "主图 {0} 的像素中心组映射到缩略显示格集合 {1}，含核实点 {2}".format(
                pair.main_point, sorted(mapped), pair.thumb_display_point
            )
            matched = True
        else:
            reason = "主图 {0} 映射到缩略显示格集合 {1}，不含人工核实点 {2}".format(
                pair.main_point, sorted(mapped), pair.thumb_display_point
            )
            matched = False
        checks.append(PairCheck(pair=pair, mapped_cells=mapped, matched=matched, reason=reason))
    problems = candidate.scale.dimension_mismatches(
        candidate.crop.width, candidate.crop.height, candidate.thumb_width, candidate.thumb_height
    )
    return CandidateEvaluation(
        candidate=candidate, pair_checks=tuple(checks), dimension_problems=tuple(problems)
    )


def resolve_candidates(
    candidates: Sequence[Candidate], pairs: Sequence[VerifiedPair]
) -> CandidateResolution:
    if not pairs:
        raise CoordinateError("candidate resolution requires at least one verified pair")
    evaluations = tuple(evaluate_candidate(candidate, pairs) for candidate in candidates)
    survivors = tuple(
        evaluation.candidate
        for evaluation in evaluations
        if evaluation.matches_all_pairs and evaluation.dimension_valid
    )
    return CandidateResolution(evaluations=evaluations, survivors=survivors)


@dataclass(frozen=True)
class CandidateBoxReport:
    candidate_id: str
    orientation: int
    source_mappable: Optional[Box]
    source_area: int
    display_range: Optional[MappedRange]
    legal: bool
    uncovered_ranges: Tuple[Box, ...]
    recovered_source: Optional[Box]
    notes: Tuple[str, ...] = ()


@dataclass(frozen=True)
class JointCandidateAudit:
    box: Box
    resolution: CandidateResolution
    reports: Tuple[CandidateBoxReport, ...]
    decision: str
    common_source: Optional[Box]
    common_source_area: int
    source_differences: Dict[str, Tuple[Box, ...]]
    joint_display_ranges: Dict[str, MappedRange]
    guessed_coordinate: None = None


def audit_box_across_candidates(
    candidates: Sequence[Candidate], pairs: Sequence[VerifiedPair], box: Box
) -> JointCandidateAudit:
    """Audit one box under every pair-consistent candidate.

    With a unique survivor the report carries that candidate's coordinates.
    With several survivors it returns only the source range every transform
    can verify plus per-candidate differences; no single guessed coordinate.
    """
    resolution = resolve_candidates(candidates, pairs)
    reports: List[CandidateBoxReport] = []
    source_boxes: List[Box] = []
    for candidate in resolution.survivors:
        thumb = candidate.to_thumbnail_order()
        clip = box.intersect(candidate.crop)
        uncovered = box.subtract(candidate.crop)
        if clip is None or clip.area == 0:
            reports.append(
                CandidateBoxReport(
                    candidate_id=candidate.candidate_id,
                    orientation=candidate.orientation,
                    source_mappable=None,
                    source_area=0,
                    display_range=None,
                    legal=False,
                    uncovered_ranges=uncovered,
                    recovered_source=None,
                    notes=("框与候选裁片 {0} 无交集".format(candidate.crop),),
                )
            )
            continue
        mapped = map_source_range_to_thumb_display(thumb, clip, candidate.orientation)
        recovered = trace_thumb_display_to_main(thumb, mapped, candidate.orientation)
        notes: List[str] = []
        if uncovered:
            notes.append(
                "框面积 {0}，实际可映射原面积 {1}；覆盖外片段 {2}".format(
                    box.area, clip.area, ", ".join(str(piece) for piece in uncovered)
                )
            )
        reports.append(
            CandidateBoxReport(
                candidate_id=candidate.candidate_id,
                orientation=candidate.orientation,
                source_mappable=clip,
                source_area=clip.area,
                display_range=mapped,
                legal=mapped.is_inside_frame(),
                uncovered_ranges=uncovered,
                recovered_source=recovered,
                notes=tuple(notes),
            )
        )
        source_boxes.append(clip)

    common_source: Optional[Box] = None
    if source_boxes:
        common_source = source_boxes[0]
        for source_box in source_boxes[1:]:
            common_source = common_source.intersect(source_box)
            if common_source is None:
                break

    source_differences: Dict[str, Tuple[Box, ...]] = {}
    joint_display_ranges: Dict[str, MappedRange] = {}
    for report in reports:
        if report.source_mappable is None:
            source_differences[report.candidate_id] = ()
            continue
        if common_source is not None:
            source_differences[report.candidate_id] = report.source_mappable.subtract(common_source)
            thumb = next(
                candidate.to_thumbnail_order()
                for candidate in resolution.survivors
                if candidate.candidate_id == report.candidate_id
            )
            joint_display_ranges[report.candidate_id] = map_source_range_to_thumb_display(
                thumb, common_source, report.orientation
            )
        else:
            source_differences[report.candidate_id] = (report.source_mappable,)

    if len(resolution.survivors) == 1:
        decision = DECISION_UNIQUE
    elif len(resolution.survivors) > 1:
        decision = DECISION_AMBIGUOUS
    else:
        decision = DECISION_NONE

    return JointCandidateAudit(
        box=box,
        resolution=resolution,
        reports=tuple(reports),
        decision=decision,
        common_source=common_source,
        common_source_area=common_source.area if common_source is not None else 0,
        source_differences=source_differences,
        joint_display_ranges=joint_display_ranges,
    )


def inspect_jpeg_evidence(
    path: str,
    label: Optional[str] = None,
    trusted_size: Optional[Point] = None,
) -> RasterEvidence:
    """Read a receipt JPEG the ordinary way for pixels and piexif for EXIF.

    The decoded raster size is the trusted original grid.  IFD width/length
    tags are cross-checked against it; a swapped or mismatched IFD claim is
    reported as :class:`EvidenceIssue` and never used to replace the trusted
    dimensions.
    """
    import os

    import piexif
    from PIL import Image

    with Image.open(path) as image:
        ordinary_width, ordinary_height = image.size
    width, height = trusted_size if trusted_size is not None else (ordinary_width, ordinary_height)

    issues: List[EvidenceIssue] = []
    orientation: Optional[int] = None
    ifd_width: Optional[int] = None
    ifd_height: Optional[int] = None
    try:
        exif = piexif.load(path)
    except Exception as exc:  # piexif raises its own InvalidImageDataError
        issues.append(
            EvidenceIssue(
                code="PIEXIF_READ_FAILED",
                message="piexif could not read EXIF from {0}: {1}".format(path, exc),
            )
        )
        exif = {}
    zeroth = exif.get("0th", {}) if isinstance(exif, dict) else {}
    if isinstance(zeroth, dict):
        orientation = zeroth.get(piexif.ImageIFD.Orientation)
        ifd_width = zeroth.get(piexif.ImageIFD.ImageWidth)
        ifd_height = zeroth.get(piexif.ImageIFD.ImageLength)

    if orientation is not None and orientation not in ORIENTATION_LABELS:
        issues.append(
            EvidenceIssue(
                code="BAD_ORIENTATION",
                message="IFD Orientation {0!r} is outside 1..8".format(orientation),
                details={"orientation": str(orientation)},
            )
        )
    if ifd_width is not None and ifd_height is not None:
        ifd_width_int, ifd_height_int = int(ifd_width), int(ifd_height)
        if (ifd_width_int, ifd_height_int) != (width, height):
            if (ifd_width_int, ifd_height_int) == (height, width):
                code = "IFD_DIMENSIONS_SWAPPED"
                message = (
                    "original IFD claims width/height {0}x{1}, swapped against the trusted "
                    "raster {2}x{3}; conflict reported, wrong IFD sizes are not applied".format(
                        ifd_width_int, ifd_height_int, width, height
                    )
                )
            else:
                code = "IFD_DIMENSION_MISMATCH"
                message = (
                    "IFD claims {0}x{1} but the trusted raster is {2}x{3}".format(
                        ifd_width_int, ifd_height_int, width, height
                    )
                )
            issues.append(
                EvidenceIssue(
                    code=code,
                    message=message,
                    details={
                        "ifd_width": str(ifd_width_int),
                        "ifd_height": str(ifd_height_int),
                        "trusted_width": str(width),
                        "trusted_height": str(height),
                    },
                )
            )
    if trusted_size is not None and (ordinary_width, ordinary_height) != trusted_size:
        issues.append(
            EvidenceIssue(
                code="WORKORDER_DECODE_SIZE_MISMATCH",
                message="work order size {0}x{1} differs from ordinary JPEG decode {2}x{3}".format(
                    trusted_size[0],
                    trusted_size[1],
                    ordinary_width,
                    ordinary_height,
                ),
            )
        )
    return RasterEvidence(
        label=label or os.path.basename(path),
        path=path,
        width=width,
        height=height,
        ordinary_width=ordinary_width,
        ordinary_height=ordinary_height,
        orientation=orientation,
        ifd_width=ifd_width if ifd_width is None else int(ifd_width),
        ifd_height=ifd_height if ifd_height is None else int(ifd_height),
        issues=tuple(issues),
    )


def write_exif_jpeg(
    path: str,
    size: Point,
    orientation: int = 1,
    ifd_size: Optional[Point] = None,
    pixels: Optional[Sequence[Sequence[Tuple[int, int, int]]]] = None,
) -> str:
    """Write a real JPEG with a piexif-built EXIF block (fixture/demo helper).

    ``ifd_size`` lets a test deliberately plant an IFD width/height claim that
    disagrees with the actual SOF raster size (the swapped-dimension sample).
    """
    import piexif
    from PIL import Image

    width, height = size
    if pixels is None:
        image = Image.new("RGB", (width, height), (180, 120, 60))
    else:
        image = Image.new("RGB", (width, height))
        pixel_access = image.load()
        for y, row in enumerate(pixels):
            for x, color in enumerate(row):
                pixel_access[x, y] = color
    image.save(path, "jpeg", quality=95)

    zeroth: Dict[int, object] = {piexif.ImageIFD.Orientation: orientation}
    declared = ifd_size if ifd_size is not None else size
    zeroth[piexif.ImageIFD.ImageWidth] = declared[0]
    zeroth[piexif.ImageIFD.ImageLength] = declared[1]
    exif_bytes = piexif.dump({"0th": zeroth, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None})
    piexif.insert(exif_bytes, path)
    return path
