"""Edit-point planning for switching subtitle render options.

A cutter only gets approval to cut inside a fixed frame range. This module
decides which whole frames inside that range can actually be switched to a
different subtitle "render option" (预案), and which captions remain on
screen on each such frame.

The geometry deliberately reuses pycaption's own DFXP machinery, so an
option's effective boxes go through the same path the writers use:

* region inheritance and style resolution from :class:`DFXPReader`;
* pixel-to-percentage conversion via
  :meth:`Layout.as_percentage_of`;
* edge clamping via :meth:`Layout.fit_to_screen`.

Frame semantics
---------------
All timing is half-open. A caption with timing ``[start, end)`` is visible on
frame ``f`` exactly when ``start <= f < end``. A frame is editable only when
one render option per scene can be chosen so that, for every caption lit on
that frame:

1. the box actually rendered (the option box, or the original box when the
   option does not render the caption) has no positive-area overlap with the
   station logo;
2. if the caption is registered as immovable ("locked") and the option
   renders it, the option box is exactly its original effective box.

A locked caption therefore blocks every frame on which it is visible unless
the chosen option keeps its original box. The exact frame where a caption
starts or ends is not a frame on which it crosses a cut point; other
captions lit at the same time are still checked for logo overlap.

Long films are handled by event segmentation (caption starts/ends) and
memoized route search, never by iterating over every frame.
"""

import math

from dataclasses import dataclass, field
from functools import cache

from .base import Caption, CaptionNode
from .dfxp import DFXPReader
from .exceptions import RelativizationError


_EPS = 1e-9
_MICROSECONDS_PER_SECOND = 1_000_000


@dataclass(frozen=True)
class Box:
    """An axis-aligned rectangle in percent of the video (0..100 per axis).

    Overlap requires a strictly positive intersection on both axes,
    mirroring the half-open frame intervals.
    """

    x0: float
    y0: float
    x1: float
    y1: float

    @classmethod
    def from_pixels(cls, x0, y0, x1, y1, video_width, video_height):
        """Build a percent box from pixel coordinates."""
        return cls(
            x0 * 100.0 / video_width,
            y0 * 100.0 / video_height,
            x1 * 100.0 / video_width,
            y1 * 100.0 / video_height,
        )

    def overlaps(self, other):
        """True when the two boxes share positive area on both axes."""
        overlap_x = min(self.x1, other.x1) - max(self.x0, other.x0)
        overlap_y = min(self.y1, other.y1) - max(self.y0, other.y0)
        return overlap_x > _EPS and overlap_y > _EPS

    def __eq__(self, other):
        if not isinstance(other, Box):
            return NotImplemented
        return (
            math.isclose(self.x0, other.x0, abs_tol=_EPS)
            and math.isclose(self.y0, other.y0, abs_tol=_EPS)
            and math.isclose(self.x1, other.x1, abs_tol=_EPS)
            and math.isclose(self.y1, other.y1, abs_tol=_EPS)
        )

    def __hash__(self):
        return hash(tuple(round(v, 6) for v in (self.x0, self.y0, self.x1, self.y1)))


@dataclass(frozen=True)
class RenderOption:
    """One way a scene may be rendered.

    :param option_id: Hand-off identifier of this option.
    :param caption_boxes: Effective percent box per caption id this option
        produces. Caption ids absent from the mapping are not rendered by it.
    :param source: Free-form provenance (e.g. DFXP file name).
    """

    option_id: str
    caption_boxes: dict
    source: str = ""

    @property
    def caption_ids(self):
        return frozenset(self.caption_boxes)

    def box_for(self, caption_id):
        return self.caption_boxes.get(caption_id)


@dataclass
class Scene:
    """A scene with its candidate render options.

    :param size_index: Groups scenes that share one video size / option set;
        a full-film route must pick a single size group that works end to end.
    :param locked_ids: Caption ids whose box may not move while visible.
    :param captions: Original captions keyed by id, for timing and original
        effective boxes.
    :param box_overrides: Original boxes given directly in a hand-off.
    """

    scene_id: str
    options: list
    start: int = 0
    end: int = 0
    size_index: object = None
    locked_ids: set = field(default_factory=set)
    captions: dict = field(default_factory=dict)
    box_overrides: dict = field(default_factory=dict)


@dataclass(frozen=True)
class VisibleCaption:
    """A caption actually on screen during a frame segment."""

    caption_id: str
    text: str
    box: object
    locked: bool
    option_id: object
    blocked_by_logo: bool


@dataclass(frozen=True)
class FrameSegment:
    """A run of frames with the same lit captions and option assignment.

    :param start_frame: First frame of the run, inclusive.
    :param end_frame: One past the last frame, half-open.
    :param assignment: Scene id to chosen option id.
    :param visible: Captions on screen in display order.
    :param editable: True when the whole run can be switched.
    """

    start_frame: int
    end_frame: int
    assignment: dict
    visible: tuple
    editable: bool


@dataclass(frozen=True)
class CutPlanResult:
    """The answer for one approved cut range."""

    cut_start: int
    cut_end: int
    segments: tuple

    @property
    def editable_ranges(self):
        """Adjacent editable runs merged into ``(start_frame, end_frame)``."""
        ranges = []
        for segment in self.segments:
            if not segment.editable:
                continue
            if ranges and ranges[-1][1] == segment.start_frame:
                ranges[-1] = (ranges[-1][0], segment.end_frame)
            else:
                ranges.append((segment.start_frame, segment.end_frame))
        return ranges


def effective_box(layout, video_width=None, video_height=None):
    """Return the effective percent box of a layout, or None if unplaceable.

    Follows the writer pipeline: pixel (or other absolute) units are first
    converted to percentages of the video, then the box is clamped to the
    screen by :meth:`Layout.fit_to_screen`.
    """
    if not layout or not layout.origin:
        return None

    if not layout.is_relative():
        if video_width is None and video_height is None:
            raise RelativizationError(
                "video_width or video_height is required to relativize a layout"
            )
        layout = layout.as_percentage_of(video_width, video_height)

    layout = layout.fit_to_screen()
    if not layout.origin or not layout.extent:
        return None

    origin = layout.origin
    extent = layout.extent
    return Box(
        origin.x.value,
        origin.y.value,
        origin.x.value + extent.horizontal.value,
        origin.y.value + extent.vertical.value,
    )


def dfxp_caption_ids(markup):
    """Return the caption id for each ``<p>`` a DFXPReader turns into a caption.

    Ids come from ``xml:id`` (or ``id``); entries are None when a paragraph
    has no id. The traversal mirrors :meth:`DFXPReader.read` for a
    single-language document.
    """
    from bs4 import BeautifulSoup

    document = BeautifulSoup(markup, "html.parser")
    ids = []
    for div in document.find_all("div"):
        for p_tag in div.find_all("p", recursive=False):
            if not p_tag.get_text().strip():
                continue
            ids.append(p_tag.get("xml:id") or p_tag.get("id"))
    return ids


def dfxp_render_option(option_id, markup, video_width, video_height, lang=None):
    """Parse a DFXP option document into a :class:`RenderOption`.

    Boxes use the document's region inheritance and pycaption's pixel
    conversion and screen clamping. Paragraphs without an id are addressed
    by their zero-based position (``"0"``, ``"1"``, ...).
    """
    caption_set = DFXPReader().read(markup)
    language = lang or caption_set.get_languages()[0]
    captions = caption_set.get_captions(language)
    raw_ids = dfxp_caption_ids(markup)

    caption_boxes = {}
    for index, caption in enumerate(captions):
        raw_id = raw_ids[index] if index < len(raw_ids) else None
        caption_id = raw_id or str(index)
        box = effective_box(caption.layout_info, video_width, video_height)
        if box is not None:
            caption_boxes[caption_id] = box

    return RenderOption(
        option_id=option_id, caption_boxes=caption_boxes, source=option_id
    )


class SceneBuilder:
    """Accumulates the captions and render options of one scene."""

    def __init__(self, scene_id, start=0, end=0, size_index=None, locked_ids=None):
        self.scene_id = scene_id
        self.start = start
        self.end = end
        self.size_index = size_index
        self.locked_ids = set(locked_ids or ())
        self.options = []
        self.captions = {}
        self.box_overrides = {}

    def add_caption(self, caption, caption_id):
        """Register an original caption (timing and original layout)."""
        self.captions[caption_id] = caption
        return self

    def add_caption_timing(
        self, caption_id, start_frame, end_frame, framerate, original_box=None, text=""
    ):
        """Register frame-based timing for a caption given in the hand-off."""
        caption = Caption(
            start_frame / framerate * _MICROSECONDS_PER_SECOND,
            end_frame / framerate * _MICROSECONDS_PER_SECOND,
            [CaptionNode.create_text(text or caption_id)],
        )
        self.captions[caption_id] = caption
        if original_box is not None:
            self.box_overrides[caption_id] = original_box
        return self

    def add_option(self, option):
        """Add a :class:`RenderOption`."""
        self.options.append(option)
        return self

    def build(self):
        if not self.options:
            raise ValueError(f"scene {self.scene_id!r} has no render options")
        return Scene(
            scene_id=self.scene_id,
            options=list(self.options),
            start=self.start,
            end=self.end,
            size_index=self.size_index,
            locked_ids=set(self.locked_ids),
            captions=dict(self.captions),
            box_overrides=dict(self.box_overrides),
        )


def _frame_of(microseconds, framerate):
    """Smallest frame whose time is not earlier than the given microseconds."""
    seconds = microseconds / _MICROSECONDS_PER_SECOND
    return int(math.ceil(seconds * framerate - _EPS))


class CutPlanner:
    """Plans which frames inside an approved cut range can be switched.

    :param scenes: Scene objects in document order.
    :param cut_start: First approved frame, inclusive.
    :param cut_end: One past the last approved frame, half-open.
    :param logo_box: Station logo box in percent of the video.
    :param framerate: Frames per second used to map caption times to frames.
    :param video_width: Reference width for original (locked) pixel layouts.
    :param video_height: Reference height for original (locked) pixel layouts.
    """

    def __init__(
        self,
        scenes,
        cut_start,
        cut_end,
        logo_box,
        framerate=30,
        video_width=None,
        video_height=None,
    ):
        if cut_end <= cut_start:
            raise ValueError("cut_end must be greater than cut_start")
        self.scenes = list(scenes)
        self.cut_start = cut_start
        self.cut_end = cut_end
        self.logo_box = logo_box
        self.framerate = framerate
        self.video_width = video_width
        self.video_height = video_height
        self._registry = self._build_registry()
        self._check_known_captions()
        self._relevant = self._find_relevant_captions()
        self._segment_domains = None
        self._segment_active = ()

    def _check_known_captions(self):
        """Reject option captions without registered timing.

        A box can only be checked against the logo on frames where its
        caption is lit, so every caption an option renders must also exist as
        a timed caption in the hand-off.
        """
        unknown = sorted(
            caption_id
            for caption_id, caption in self._registry.items()
            if caption is None
        )
        if unknown:
            raise ValueError(
                "render options reference captions without timing: "
                + ", ".join(unknown)
            )

    def _build_registry(self):
        registry = {}
        for scene in self.scenes:
            for caption_id, caption in scene.captions.items():
                registry.setdefault(caption_id, caption)
            for option in scene.options:
                for caption_id in option.caption_ids:
                    registry.setdefault(caption_id, None)
        return registry

    def _find_relevant_captions(self):
        """Captions lit on at least one frame of the approved cut window."""
        window_start = self.cut_start / self.framerate * _MICROSECONDS_PER_SECOND
        window_end = self.cut_end / self.framerate * _MICROSECONDS_PER_SECOND
        relevant = set()
        for caption_id, caption in self._registry.items():
            if (
                caption is not None
                and caption.start < window_end
                and caption.end > window_start
            ):
                relevant.add(caption_id)
        return relevant

    def _active_ids(self, frame):
        timepoint = frame / self.framerate * _MICROSECONDS_PER_SECOND
        active = set()
        for caption_id in self._relevant:
            caption = self._registry[caption_id]
            if caption.start <= timepoint < caption.end:
                active.add(caption_id)
        return active

    def _event_frames(self):
        """Cut-window boundaries plus every in-window caption start/end."""
        frames = {self.cut_start, self.cut_end}
        for caption_id in self._relevant:
            caption = self._registry[caption_id]
            start_frame = _frame_of(caption.start, self.framerate)
            end_frame = _frame_of(caption.end, self.framerate)
            if self.cut_start < start_frame < self.cut_end:
                frames.add(start_frame)
            if self.cut_start < end_frame < self.cut_end:
                frames.add(end_frame)
        return sorted(frames)

    def _original_box(self, caption_id):
        for scene in self.scenes:
            if caption_id in scene.box_overrides:
                return scene.box_overrides[caption_id]
            caption = scene.captions.get(caption_id)
            if caption is not None:
                return effective_box(
                    caption.layout_info, self.video_width, self.video_height
                )
        return None

    def _is_locked(self, caption_id):
        return any(caption_id in scene.locked_ids for scene in self.scenes)

    def _option_feasible(self, scene, option, active_ids):
        """Logo clearance and immovable-box rule for one option on one run."""
        for caption_id in active_ids & option.caption_ids:
            box = option.box_for(caption_id)
            if box is None:
                continue
            if box.overlaps(self.logo_box):
                return False
            if caption_id in scene.locked_ids:
                original = self._original_box(caption_id)
                if original is not None and box != original:
                    return False
        return True

    def _feasible_options(self, scene, active_ids):
        return tuple(
            index
            for index, option in enumerate(scene.options)
            if self._option_feasible(scene, option, active_ids)
        )

    def _solve(self, domains, required_ids):
        """Pick one option per scene so every required caption is rendered.

        ``required_ids`` are active captions whose original box overlaps the
        logo; the chosen options' rendered union must cover all of them,
        because leaving any one on its original box would block the frame.
        """
        scene_count = len(self.scenes)

        @cache
        def search(index, remaining):
            if index == scene_count:
                return () if not remaining else None
            for option_index in domains[index]:
                option = self.scenes[index].options[option_index]
                tail = search(index + 1, frozenset(remaining - option.caption_ids))
                if tail is not None:
                    return (option_index,) + tail
            return None

        return search(0, frozenset(required_ids))

    def _blocked_originals(self, active_ids):
        required = set()
        for caption_id in active_ids:
            box = self._original_box(caption_id)
            if box is not None and box.overlaps(self.logo_box):
                required.add(caption_id)
        return required

    def plan(self):
        """Compute the editable frame runs and the captions left on screen."""
        events = self._event_frames()
        segments = []
        segment_domains = []
        segment_active = []

        for run_index, start_frame in enumerate(events[:-1]):
            end_frame = events[run_index + 1]
            active_ids = self._active_ids(start_frame)
            segment_active.append(active_ids)
            domains = tuple(
                self._feasible_options(scene, active_ids) for scene in self.scenes
            )
            segment_domains.append(domains)
            required = self._blocked_originals(active_ids)
            route = self._solve(domains, required)
            assignment = self._assignment_for(route)
            visible = self._visible_captions(active_ids, assignment)
            editable = route is not None and not any(
                item.blocked_by_logo for item in visible
            )
            segments.append(
                FrameSegment(
                    start_frame=start_frame,
                    end_frame=end_frame,
                    assignment=assignment,
                    visible=tuple(visible),
                    editable=editable,
                )
            )

        self._segment_domains = tuple(segment_domains)
        self._segment_active = tuple(segment_active)
        return CutPlanResult(self.cut_start, self.cut_end, tuple(segments))

    def _assignment_for(self, route):
        if route is None:
            return {}
        return {
            scene.scene_id: scene.options[option_index].option_id
            for scene, option_index in zip(self.scenes, route)
        }

    def _visible_captions(self, active_ids, assignment):
        visible = []
        for caption_id in self._sorted_active(active_ids):
            caption = self._registry[caption_id]
            box, option_id, blocked = self._resolve_visibility(caption_id, assignment)
            visible.append(
                VisibleCaption(
                    caption_id=caption_id,
                    text=caption.get_text() if caption is not None else "",
                    box=box,
                    locked=self._is_locked(caption_id),
                    option_id=option_id,
                    blocked_by_logo=blocked,
                )
            )
        return visible

    def _resolve_visibility(self, caption_id, assignment):
        for scene in self.scenes:
            option = self._chosen_option(scene, assignment)
            if option is None or caption_id not in option.caption_ids:
                continue
            box = option.box_for(caption_id)
            blocked = box is not None and box.overlaps(self.logo_box)
            return box, option.option_id, blocked

        box = self._original_box(caption_id)
        blocked = box is not None and box.overlaps(self.logo_box)
        return box, None, blocked

    def _chosen_option(self, scene, assignment):
        option_id = assignment.get(scene.scene_id)
        if option_id is None:
            return None
        for option in scene.options:
            if option.option_id == option_id:
                return option
        return None

    def _sorted_active(self, active_ids):
        def order_key(caption_id):
            caption = self._registry[caption_id]
            start = caption.start if caption is not None else 0
            return start, caption_id

        return sorted(active_ids, key=order_key)

    def full_film_route(self):
        """Pick a size group whose one option per scene spans the whole film.

        A valid route fixes a single option for each scene and keeps every
        segment of the cut window editable (logo clearance, the immovable-box
        rule, and the original-caption fallback all hold). Returns
        ``(size_index, {scene_id: option_id})`` for the first size group with
        a complete route, or None. Scenes without a size index form one shared
        group. Search is over scenes and event segments, never frames.
        """
        if self._segment_domains is None:
            self.plan()

        size_groups = {scene.size_index for scene in self.scenes}
        ordered = sorted(size_groups, key=lambda value: (value is None, value))
        for size_index in ordered:
            positions = [
                position
                for position, scene in enumerate(self.scenes)
                if scene.size_index == size_index
            ]
            route = self._constant_route(positions)
            if route is not None:
                return size_index, route
        return None

    def _constant_route(self, positions):
        """Find one fixed option per scene that works on every segment.

        The search carries the blocked-original captions still waiting to be
        rendered; an option may cover a caption owned by another scene, so the
        remaining set is memoized as part of the state rather than enforced
        per scene.
        """
        scene_count = len(self.scenes)
        position_set = set(positions)
        required = set()
        for active_ids in self._segment_active:
            required.update(self._blocked_originals(active_ids))

        @cache
        def search(scene_position, remaining):
            if scene_position == scene_count:
                return () if not remaining else None
            if scene_position not in position_set:
                return search(scene_position + 1, remaining)

            scene = self.scenes[scene_position]
            for option_index in self._candidate_indices(scene_position):
                option = scene.options[option_index]
                tail = search(
                    scene_position + 1, frozenset(remaining - option.caption_ids)
                )
                if tail is not None:
                    return ((scene.scene_id, option.option_id),) + tail
            return None

        route = search(0, frozenset(required))
        return dict(route) if route is not None else None

    def _candidate_indices(self, scene_position):
        """Options feasible for this scene on every segment.

        The per-segment domains already encode logo clearance for rendered
        boxes and the immovable-box rule for active locked captions; a fixed
        option must therefore belong to every segment's domain.
        """
        candidates = None
        for domains in self._segment_domains:
            feasible = set(domains[scene_position])
            candidates = feasible if candidates is None else candidates & feasible
        return tuple(sorted(candidates or ()))


def load_handoff(data, framerate=None, video_width=None, video_height=None):
    """Build a :class:`CutPlanner` from a hand-off document.

    Expected shape::

        {
          "framerate": 30,
          "video": {"width": 1000, "height": 562},
          "logo": {"x0": 450, "x1": 550, "y0": 0, "y1": 100},
          "cut": {"start": 20, "end": 30},
          "scenes": [
            {"scene_id": "S1", "size_index": 0, "locked": ["C"],
             "captions": [
               {"id": "C", "start": 22, "end": 28,
                "box": [0, 80, 250, 120]}
             ],
             "options": [
               {"option_id": "plan1", "dfxp": "<tt>...</tt>"},
               {"option_id": "plan2",
                "boxes": {"A": [0, 0, 200, 60]}}
             ]}
          ]
        }

    Explicit boxes use pixels by default; pass ``"unit": "percent"`` on the
    option, caption entry, or logo to supply percentages directly. A scene
    may also give ``"source_dfxp"`` to take original caption timing and
    boxes from a DFXP document.
    """
    rate = framerate or data.get("framerate", 30)
    default_size = data.get("video", {})
    width = video_width or default_size.get("width")
    height = video_height or default_size.get("height")

    logo = _handoff_box(data["logo"], width, height)
    cut = data["cut"]
    scenes = [
        _load_scene(scene_data, width, height, rate) for scene_data in data["scenes"]
    ]

    return CutPlanner(
        scenes,
        cut_start=cut["start"],
        cut_end=cut["end"],
        logo_box=logo,
        framerate=rate,
        video_width=width,
        video_height=height,
    )


def _load_scene(scene_data, default_width, default_height, framerate):
    width = scene_data.get("width", default_width)
    height = scene_data.get("height", default_height)
    builder = SceneBuilder(
        scene_id=scene_data["scene_id"],
        start=scene_data.get("start", 0),
        end=scene_data.get("end", 0),
        size_index=scene_data.get("size_index"),
        locked_ids=scene_data.get("locked", ()),
    )

    if "source_dfxp" in scene_data:
        _load_source_captions(builder, scene_data["source_dfxp"], width, height)

    for caption_data in scene_data.get("captions", ()):
        original_box = None
        if "box" in caption_data:
            original_box = _value_box(
                caption_data["box"], caption_data.get("unit"), width, height
            )
        builder.add_caption_timing(
            caption_data["id"],
            caption_data["start"],
            caption_data["end"],
            framerate,
            original_box=original_box,
            text=caption_data.get("text", ""),
        )

    for option_data in scene_data["options"]:
        builder.add_option(_load_option(option_data, width, height))
    return builder.build()


def _load_source_captions(builder, markup, width, height):
    caption_set = DFXPReader().read(markup)
    language = caption_set.get_languages()[0]
    raw_ids = dfxp_caption_ids(markup)
    for index, caption in enumerate(caption_set.get_captions(language)):
        raw_id = raw_ids[index] if index < len(raw_ids) else None
        caption_id = raw_id or str(index)
        builder.add_caption(caption, caption_id)


def _load_option(option_data, width, height):
    option_id = option_data["option_id"]
    if "dfxp" in option_data:
        return dfxp_render_option(option_id, option_data["dfxp"], width, height)

    unit = option_data.get("unit", "px")
    boxes = {}
    for caption_id, values in option_data["boxes"].items():
        boxes[caption_id] = _value_box(values, unit, width, height)
    return RenderOption(option_id=option_id, caption_boxes=boxes, source=option_id)


def _value_box(values, unit, width, height):
    if unit == "percent":
        return Box(*values)
    return Box.from_pixels(*values, width, height)


def _handoff_box(rect, width, height):
    if rect.get("unit") == "percent":
        return Box(rect["x0"], rect["y0"], rect["x1"], rect["y1"])
    return Box.from_pixels(
        rect["x0"], rect["y0"], rect["x1"], rect["y1"], width, height
    )


def _format_box(box):
    if box is None:
        return "-"
    return f"[{box.x0:.2f}%, {box.y0:.2f}% -> {box.x1:.2f}%, {box.y1:.2f}%]"


def _print_segment(segment):
    status = "editable" if segment.editable else "blocked"
    print(f"Frames [{segment.start_frame}, {segment.end_frame}) - {status}")
    if segment.assignment:
        chosen = ", ".join(
            f"{scene_id}={option_id}"
            for scene_id, option_id in sorted(segment.assignment.items())
        )
        print(f"  options: {chosen}")
    if not segment.visible:
        print("  captions on screen: none")
    for item in segment.visible:
        flags = ["locked"] if item.locked else []
        if item.blocked_by_logo:
            flags.append("logo-blocked")
        flags.append(f"via {item.option_id}" if item.option_id else "original box")
        print(
            f"  - {item.caption_id!r} ({item.text}) {_format_box(item.box)}"
            f" [{', '.join(flags)}]"
        )
    print()


def main(argv=None):
    """Command-line entry: read a hand-off JSON and print the cut plan.

    Usage::

        python -m pycaption.cut_planning handoff.json [--route]
    """
    import argparse
    import json

    parser = argparse.ArgumentParser(
        description="Plan which frames of an approved cut can switch subtitles."
    )
    parser.add_argument("handoff", help="Path to the hand-off JSON document.")
    parser.add_argument(
        "--route",
        action="store_true",
        help="Also print a full-film option route per size group.",
    )
    args = parser.parse_args(argv)

    with open(args.handoff, encoding="utf-8") as handle:
        data = json.load(handle)

    planner = load_handoff(data)
    result = planner.plan()

    print(f"Approved cut window: [{result.cut_start}, {result.cut_end}) frames")
    if result.editable_ranges:
        ranges = ", ".join(f"[{start}, {end})" for start, end in result.editable_ranges)
    else:
        ranges = "none"
    print(f"Editable frame ranges: {ranges}")
    print()

    for segment in result.segments:
        _print_segment(segment)

    if args.route:
        route = planner.full_film_route()
        if route is None:
            print("Full-film route: none")
        else:
            size_index, assignment = route
            chosen = ", ".join(
                f"{scene_id}={option_id}"
                for scene_id, option_id in sorted(assignment.items())
            )
            print(f"Full-film route (size group {size_index}): {chosen}")


if __name__ == "__main__":
    main()
