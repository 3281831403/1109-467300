"""
Machine-coordinate movement ledger for gcode logs.

The offline bed photos are annotated in *machine* coordinates, while the print
logs only contain *workpiece* coordinates after a ``G92`` origin change.
This module replays the already-parsed :class:`~gcodeparser.GcodeLine` stream
and keeps the two frames apart:

* ``start`` / ``end`` are the real machine coordinates in millimetres, i.e.
  where the tool actually moved.
* ``work_start`` / ``work_end`` are the coordinates the controller displayed
  after the per-axis ``G92`` origin offsets.

Only the commands explicitly in scope are modelled:

* ``G0`` / ``G1`` moves,
* ``G20`` (inches) / ``G21`` (millimetres) units,
* ``G90`` (absolute) / ``G91`` (relative) distance mode,
* ``G92`` setting the displayed origin (per axis; axes not named keep theirs).

Modal switches are recorded as :class:`LedgerEvent` rows so a plotter can show
where the frame/mode changed without inventing extra travel.  If the corpus
contains an unregistered device command that can move the origin (an unknown
command carrying a coordinate field, or a known frame command such as
``G10``/``G28``/``G54``/``M206``), the ledger stops at that command and its
affected field instead of guessing later absolute points.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

if __package__:
    from . import GcodeLine, parse_gcode_lines
else:  # Allow ``python gcodeparser/ledger.py`` from a checkout.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from gcodeparser import GcodeLine, parse_gcode_lines

MM_PER_INCH = 25.4

# Spatial axes whose words describe a position on the machine/bed.
SPATIAL_AXES: tuple[str, ...] = ("X", "Y", "Z", "A", "B", "C", "U", "V", "W")
# Axes whose machine position is tracked inside the ledger state.
CARTESIAN_AXES: tuple[str, ...] = ("X", "Y", "Z")

# Command keys handled by the ledger state machine.
MOVE_COMMANDS: frozenset[tuple[str, int]] = frozenset({("G", 0), ("G", 1)})
UNIT_COMMANDS: dict[tuple[str, int], str] = {
    ("G", 20): "inch",
    ("G", 21): "mm",
}
DISTANCE_COMMANDS: dict[tuple[str, int], str] = {
    ("G", 90): "absolute",
    ("G", 91): "relative",
}
ORIGIN_COMMAND: tuple[str, int] = ("G", 92)

# Coordinate-frame / origin commands that are deliberately not modelled.
# Meeting one of these means the tracked transform may no longer be valid, so
# the ledger stops rather than producing speculative absolute points.
FRAME_COMMANDS: frozenset[tuple[str, int]] = frozenset(
    {
        ("G", 10),  # G10: set coordinate offset
        ("G", 28),  # G28: home
        ("G", 30),  # G30: secondary home
        ("G", 53),  # G53: machine coordinate mode
        ("G", 54),
        ("G", 55),
        ("G", 56),
        ("G", 57),
        ("G", 58),
        ("G", 59),
        ("M", 206),  # Marlin home offsets
        ("M", 428),  # reset home offsets
    }
)

COMMAND_KEY_PATTERN = re.compile(r"^\s*([GM T])\s*(\d+)\s*$", re.IGNORECASE)


def parse_command_key(command: str) -> tuple[str, int]:
    """Parse a command label such as ``"G92"`` or ``"M206"`` into a tuple."""
    match = COMMAND_KEY_PATTERN.match(command)
    if not match:
        raise ValueError(f"Not a G/M/T command: {command!r}")
    return match.group(1).upper(), int(match.group(2))


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


@dataclass
class MovementRecord:
    """One actual ``G0``/``G1`` action with its true machine start and end."""

    seq: int
    line_number: int  # 1-based physical line number in the source record
    line_index: int  # 0-based line index used by ``GcodeLine.line_index``
    command_number: int  # 1-based ordinal of this command inside its line
    command: str  # ``"G0"`` or ``"G1"``
    start: dict[str, float]  # machine coordinates at move start, mm
    end: dict[str, float]  # machine coordinates at move end, mm
    work_start: dict[str, float]  # displayed workpiece coordinates at start
    work_end: dict[str, float]  # displayed workpiece coordinates at end
    units: str  # modal units in effect: ``"mm"`` or ``"inch"``
    distance_mode: str  # modal distance mode: ``"absolute"`` or ``"relative"``
    params: dict[str, Any]  # original parsed parameters
    axis_values: dict[str, float]  # spatial words exactly as written
    delta: dict[str, float]  # machine displacement per spatial axis, mm
    length_mm: float  # Euclidean length over X/Y/Z, mm
    comment: str = ""
    line_text: str | None = None
    has_coordinates: bool = True

    @property
    def line(self) -> int:
        """Convenience alias for :attr:`line_number`."""
        return self.line_number

    @property
    def command_index(self) -> int:
        """Convenience alias for :attr:`command_number`."""
        return self.command_number

    @property
    def start_machine(self) -> dict[str, float]:
        return self.start

    @property
    def end_machine(self) -> dict[str, float]:
        return self.end


# Backwards/naming-friendly alias.
LedgerEntry = MovementRecord


@dataclass
class LedgerEvent:
    """A non-motion command that changes modal state or the coordinate frame."""

    kind: str  # "units" | "distance_mode" | "origin" | "unhandled" | "stop"
    line_number: int
    line_index: int
    command_number: int
    command: str
    detail: dict[str, Any] = field(default_factory=dict)
    comment: str = ""
    line_text: str | None = None


@dataclass
class LedgerStop:
    """Where the ledger had to stop because the coordinate frame is unknown."""

    reason: str
    line_number: int
    line_index: int
    command_number: int
    command: str
    params: dict[str, Any]
    affected_fields: list[str]
    message: str
    line_text: str | None = None


class MovementLedger:
    """
    The result of replaying a gcode record.

    ``movements`` is the coordinate ledger (one row per ``G0``/``G1`` command,
    never deduplicated by position).  ``events`` records every modal/origin
    switch and every unregistered command that was safely ignored.  When
    :attr:`stopped` is true, :attr:`stop` pinpoints the command/field that made
    further absolute points untrustworthy.
    """

    def __init__(
        self,
        movements: list[MovementRecord],
        events: list[LedgerEvent],
        *,
        stopped: bool = False,
        stop: LedgerStop | None = None,
        initial_state: dict[str, Any] | None = None,
        final_state: dict[str, Any] | None = None,
        source: str | Path | None = None,
        precision: int = 6,
    ) -> None:
        self.movements = movements
        self.events = events
        self.stopped = stopped
        self.stop = stop
        self.initial_state = initial_state or {}
        self.final_state = final_state or {}
        self.source = str(source) if source is not None else None
        self.precision = precision

    @property
    def entries(self) -> list[MovementRecord]:
        """Alias for :attr:`movements`."""
        return self.movements

    @property
    def stopped_at(self) -> LedgerStop | None:
        """Alias for :attr:`stop`."""
        return self.stop

    def events_of(self, kind: str) -> list[LedgerEvent]:
        return [event for event in self.events if event.kind == kind]

    # ------------------------------------------------------------------ build

    @classmethod
    def from_lines(
        cls,
        lines: Iterable[GcodeLine],
        *,
        raw_lines: list[str] | None = None,
        source: str | Path | None = None,
        precision: int = 6,
        strict_unhandled: bool = False,
        stop_on_axis_words: bool = True,
        origin_commands: Iterable[tuple[str, int]] | None = None,
    ) -> "MovementLedger":
        """Build a ledger from an iterable of :class:`GcodeLine` objects."""
        extra_origin = set(origin_commands or ())
        ledger = _LedgerEngine(
            precision=precision,
            strict_unhandled=strict_unhandled,
            stop_on_axis_words=stop_on_axis_words,
            extra_origin_commands=extra_origin,
            raw_lines=raw_lines,
            source=source,
        )
        ledger.run(lines)
        return ledger.result()

    @classmethod
    def from_gcode(
        cls,
        gcode: str,
        *,
        source: str | Path | None = None,
        precision: int = 6,
        strict_unhandled: bool = False,
        stop_on_axis_words: bool = True,
        origin_commands: Iterable[tuple[str, int]] | None = None,
    ) -> "MovementLedger":
        """Parse gcode text with the regular reader and build the ledger."""
        raw_lines = gcode.splitlines()
        lines = parse_gcode_lines(gcode, include_comments=False)
        return cls.from_lines(
            lines,
            raw_lines=raw_lines,
            source=source,
            precision=precision,
            strict_unhandled=strict_unhandled,
            stop_on_axis_words=stop_on_axis_words,
            origin_commands=origin_commands,
        )

    # -------------------------------------------------------------- serialise

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "precision": self.precision,
            "stopped": self.stopped,
            "stop": asdict(self.stop) if self.stop is not None else None,
            "initial_state": self.initial_state,
            "final_state": self.final_state,
            "movements": [asdict(record) for record in self.movements],
            "events": [asdict(event) for event in self.events],
        }

    def to_json(self, *, indent: int | None = 2, ensure_ascii: bool = False) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=ensure_ascii)

    def write_json(self, path: str | Path) -> None:
        Path(path).write_text(self.to_json() + "\n", encoding="utf-8")

    def to_csv(self) -> str:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(
            [
                "seq",
                "line_number",
                "command_number",
                "command",
                "units",
                "distance_mode",
                "start_x_mm",
                "start_y_mm",
                "start_z_mm",
                "end_x_mm",
                "end_y_mm",
                "end_z_mm",
                "work_start_x",
                "work_start_y",
                "work_start_z",
                "work_end_x",
                "work_end_y",
                "work_end_z",
                "delta_x_mm",
                "delta_y_mm",
                "delta_z_mm",
                "length_mm",
                "has_coordinates",
                "axis_values",
                "params",
                "comment",
                "line_text",
            ]
        )
        for record in self.movements:
            writer.writerow(
                [
                    record.seq,
                    record.line_number,
                    record.command_number,
                    record.command,
                    record.units,
                    record.distance_mode,
                    record.start["X"],
                    record.start["Y"],
                    record.start["Z"],
                    record.end["X"],
                    record.end["Y"],
                    record.end["Z"],
                    record.work_start["X"],
                    record.work_start["Y"],
                    record.work_start["Z"],
                    record.work_end["X"],
                    record.work_end["Y"],
                    record.work_end["Z"],
                    record.delta.get("X", ""),
                    record.delta.get("Y", ""),
                    record.delta.get("Z", ""),
                    record.length_mm,
                    record.has_coordinates,
                    json.dumps(record.axis_values, ensure_ascii=False),
                    json.dumps(record.params, ensure_ascii=False, default=str),
                    record.comment,
                    record.line_text or "",
                ]
            )
        return buffer.getvalue()

    def write_csv(self, path: str | Path) -> None:
        Path(path).write_text(self.to_csv(), encoding="utf-8", newline="")

    def table(self) -> str:
        lines: list[str] = []
        source = f"  source: {self.source}" if self.source else ""
        lines.append("Movement coordinate ledger (machine coordinates, mm)")
        if source:
            lines.append(source)
        lines.append(
            f"  {'seq':>3}  {'line:cmd':>9}  {'cmd':<4}  {'modal':<12}  "
            f"{'start (X, Y, Z)':<26} -> {'end (X, Y, Z)'}"
        )
        for record in self.movements:
            modal = f"{record.distance_mode[:3]}/{record.units}"
            lines.append(
                f"  {record.seq:>3}  "
                f"{record.line_number:>4}:{record.command_number:<4}  "
                f"{record.command:<4}  {modal:<12}  "
                f"{_fmt_point(record.start):<26} -> {_fmt_point(record.end)}"
            )

        switch_events = [
            event
            for event in self.events
            if event.kind in ("units", "distance_mode", "origin", "unhandled")
        ]
        if switch_events:
            lines.append("")
            lines.append("Command timeline (mode / origin / unregistered):")
            for event in switch_events:
                lines.append(f"  line {event.line_number}:{event.command_number} {event.command} {_describe_event(event)}")

        if self.stop is not None:
            stop = self.stop
            lines.append("")
            lines.append(
                f"STOPPED at line {stop.line_number}:{stop.command_number} "
                f"{stop.command}: {stop.message}"
            )
        elif self.stopped:
            lines.append("")
            lines.append("STOPPED (coordinate frame no longer trustworthy).")

        return "\n".join(lines)


def _fmt_point(point: dict[str, float]) -> str:
    return "(" + ", ".join(f"{point[axis]:.3f}" for axis in CARTESIAN_AXES) + ")"


def _describe_event(event: LedgerEvent) -> str:
    detail = event.detail
    if event.kind == "units":
        return f"units -> {detail.get('units')}"
    if event.kind == "distance_mode":
        return f"distance mode -> {detail.get('distance_mode')}"
    if event.kind == "origin":
        offsets = detail.get("offset_after", {})
        offset_text = ", ".join(f"{axis}={offsets.get(axis, 0.0):.3f}" for axis in CARTESIAN_AXES)
        axes = ",".join(detail.get("axes", [])) or "-"
        return f"G92 origin set for [{axes}] (work = machine - offset; offset {offset_text})"
    if event.kind == "unhandled":
        return f"unregistered command ignored for coordinate tracking params={detail.get('params')!r}"
    return event.kind


class _LedgerEngine:
    """State machine replaying ``GcodeLine`` objects into a ledger."""

    def __init__(
        self,
        *,
        precision: int,
        strict_unhandled: bool,
        stop_on_axis_words: bool,
        extra_origin_commands: set[tuple[str, int]],
        raw_lines: list[str] | None,
        source: str | Path | None,
    ) -> None:
        self.precision = precision
        self.strict_unhandled = strict_unhandled
        self.stop_on_axis_words = stop_on_axis_words
        self.extra_origin_commands = extra_origin_commands
        self.raw_lines = raw_lines
        self.source = source

        self.machine: dict[str, float] = {axis: 0.0 for axis in CARTESIAN_AXES}
        self.offset: dict[str, float] = {axis: 0.0 for axis in CARTESIAN_AXES}
        self.units = "mm"
        self.unit_scale = 1.0  # millimetres per coordinate unit
        self.distance_mode = "absolute"

        self.movements: list[MovementRecord] = []
        self.events: list[LedgerEvent] = []
        self.stop: LedgerStop | None = None
        self._ordinals: dict[int, int] = {}
        self._seq = 0

    def round_value(self, value: float) -> float:
        return round(float(value), self.precision)

    def snapshot_state(self) -> dict[str, Any]:
        return {
            "machine": {axis: self.round_value(self.machine[axis]) for axis in CARTESIAN_AXES},
            "origin_offset": {axis: self.round_value(self.offset[axis]) for axis in CARTESIAN_AXES},
            "units": self.units,
            "distance_mode": self.distance_mode,
        }

    def result(self) -> MovementLedger:
        return MovementLedger(
            self.movements,
            self.events,
            stopped=self.stop is not None,
            stop=self.stop,
            initial_state=self._initial_state,
            final_state=self.snapshot_state(),
            source=self.source,
            precision=self.precision,
        )

    def run(self, lines: Iterable[GcodeLine]) -> None:
        self._initial_state = self.snapshot_state()
        for gcode_line in lines:
            if self.stop is not None:
                break
            if gcode_line.command[0] == ";":
                continue  # comment-only lines carry no command ordinal
            self._process(gcode_line)

    def _location(self, gcode_line: GcodeLine) -> tuple[int, int, str | None]:
        line_index = gcode_line.line_index
        command_number = self._ordinals.get(line_index, 0) + 1
        self._ordinals[line_index] = command_number
        line_text = None
        if self.raw_lines is not None and 0 <= line_index < len(self.raw_lines):
            line_text = self.raw_lines[line_index]
        return line_index, command_number, line_text

    def _process(self, gcode_line: GcodeLine) -> None:
        line_index, command_number, line_text = self._location(gcode_line)
        key = gcode_line.command
        command_str = gcode_line.command_str

        if key in MOVE_COMMANDS:
            self._handle_move(gcode_line, line_index, command_number, line_text, command_str)
            return

        if key in UNIT_COMMANDS:
            self.units = UNIT_COMMANDS[key]
            self.unit_scale = MM_PER_INCH if self.units == "inch" else 1.0
            self.events.append(
                LedgerEvent(
                    kind="units",
                    line_number=line_index + 1,
                    line_index=line_index,
                    command_number=command_number,
                    command=command_str,
                    detail={"units": self.units, "mm_per_unit": self.unit_scale},
                    comment=gcode_line.comment,
                    line_text=line_text,
                )
            )
            return

        if key in DISTANCE_COMMANDS:
            self.distance_mode = DISTANCE_COMMANDS[key]
            self.events.append(
                LedgerEvent(
                    kind="distance_mode",
                    line_number=line_index + 1,
                    line_index=line_index,
                    command_number=command_number,
                    command=command_str,
                    detail={"distance_mode": self.distance_mode},
                    comment=gcode_line.comment,
                    line_text=line_text,
                )
            )
            return

        if key == ORIGIN_COMMAND:
            self._handle_g92(gcode_line, line_index, command_number, line_text, command_str)
            return

        self._handle_unregistered(gcode_line, line_index, command_number, line_text, command_str)

    def _spatial_values(self, gcode_line: GcodeLine) -> dict[str, float]:
        values: dict[str, float] = {}
        for axis in SPATIAL_AXES:
            value = gcode_line.params.get(axis)
            if _is_number(value):
                values[axis] = float(value)
        return values

    def _handle_move(
        self,
        gcode_line: GcodeLine,
        line_index: int,
        command_number: int,
        line_text: str | None,
        command_str: str,
    ) -> None:
        axis_values = self._spatial_values(gcode_line)
        start = {axis: self.round_value(self.machine[axis]) for axis in CARTESIAN_AXES}
        end = dict(start)
        delta: dict[str, float] = {axis: 0.0 for axis in CARTESIAN_AXES}

        for axis, written_value in axis_values.items():
            displacement_mm = written_value * self.unit_scale
            if axis in CARTESIAN_AXES:
                if self.distance_mode == "absolute":
                    target_machine = displacement_mm + self.offset[axis]
                else:
                    target_machine = self.machine[axis] + displacement_mm
                self.machine[axis] = target_machine
                end[axis] = self.round_value(target_machine)
                delta[axis] = self.round_value(end[axis] - start[axis])
            else:
                # Non-cartesian spatial words (A/B/C/...): record conversion but
                # do not pretend to track their machine position.
                delta[axis] = self.round_value(displacement_mm)

        work_start = {
            axis: self.round_value(start[axis] - self.offset[axis]) for axis in CARTESIAN_AXES
        }
        work_end = {
            axis: self.round_value(end[axis] - self.offset[axis]) for axis in CARTESIAN_AXES
        }
        length_mm = self.round_value(
            sum(delta.get(axis, 0.0) ** 2 for axis in CARTESIAN_AXES) ** 0.5
        )

        self._seq += 1
        self.movements.append(
            MovementRecord(
                seq=self._seq,
                line_number=line_index + 1,
                line_index=line_index,
                command_number=command_number,
                command=command_str,
                start=start,
                end=end,
                work_start=work_start,
                work_end=work_end,
                units=self.units,
                distance_mode=self.distance_mode,
                params=dict(gcode_line.params),
                axis_values=axis_values,
                delta=delta,
                length_mm=length_mm,
                comment=gcode_line.comment,
                line_text=line_text,
                has_coordinates=bool(axis_values),
            )
        )

    def _handle_g92(
        self,
        gcode_line: GcodeLine,
        line_index: int,
        command_number: int,
        line_text: str | None,
        command_str: str,
    ) -> None:
        axes = [axis for axis in SPATIAL_AXES if _is_number(gcode_line.params.get(axis))]
        offset_before = {axis: self.round_value(self.offset[axis]) for axis in CARTESIAN_AXES}

        for axis in axes:
            if axis not in CARTESIAN_AXES:
                continue
            declared_work = float(gcode_line.params[axis]) * self.unit_scale
            # G92 <axis> <w> declares "the current machine position is work
            # coordinate <w>".  Per-axis: axes not named keep their old offset.
            self.offset[axis] = self.round_value(self.machine[axis] - declared_work)

        offset_after = {axis: self.round_value(self.offset[axis]) for axis in CARTESIAN_AXES}
        self.events.append(
            LedgerEvent(
                kind="origin",
                line_number=line_index + 1,
                line_index=line_index,
                command_number=command_number,
                command=command_str,
                detail={
                    "axes": axes,
                    "units": self.units,
                    "offset_before": offset_before,
                    "offset_after": offset_after,
                },
                comment=gcode_line.comment,
                line_text=line_text,
            )
        )

    def _handle_unregistered(
        self,
        gcode_line: GcodeLine,
        line_index: int,
        command_number: int,
        line_text: str | None,
        command_str: str,
    ) -> None:
        key = gcode_line.command
        affected_fields = [axis for axis in SPATIAL_AXES if axis in gcode_line.params]

        reason: str | None = None
        message = ""
        if key in self.extra_origin_commands or key in FRAME_COMMANDS:
            reason = "unregistered_origin_command"
            message = (
                f"{command_str} is a coordinate-frame/origin command not modelled by the "
                "ledger; its effect on the origin is unknown, so later absolute points "
                "cannot be computed safely."
            )
        elif key[0] == "G" and key[1] in (2, 3):
            reason = "unsupported_motion"
            message = (
                f"{command_str} arcs are outside the supported G0/G1 movement scope; "
                "the true arc endpoint cannot be derived from the axis words alone."
            )
        elif self.stop_on_axis_words and affected_fields:
            reason = "unregistered_origin_command"
            message = (
                f"Unregistered device command {command_str} carries coordinate field(s) "
                f"{affected_fields}; it may reset the origin at those fields, so the ledger "
                "stops here instead of guessing subsequent absolute points."
            )
        elif self.strict_unhandled:
            reason = "strict_unhandled"
            message = f"Strict mode: unregistered command {command_str} stops the ledger."

        if reason is None:
            self.events.append(
                LedgerEvent(
                    kind="unhandled",
                    line_number=line_index + 1,
                    line_index=line_index,
                    command_number=command_number,
                    command=command_str,
                    detail={"params": dict(gcode_line.params)},
                    comment=gcode_line.comment,
                    line_text=line_text,
                )
            )
            return

        stop = LedgerStop(
            reason=reason,
            line_number=line_index + 1,
            line_index=line_index,
            command_number=command_number,
            command=command_str,
            params=dict(gcode_line.params),
            affected_fields=affected_fields,
            message=message,
            line_text=line_text,
        )
        self.stop = stop
        self.events.append(
            LedgerEvent(
                kind="stop",
                line_number=stop.line_number,
                line_index=line_index,
                command_number=command_number,
                command=command_str,
                detail={"reason": reason, "affected_fields": affected_fields, "message": message},
                comment=gcode_line.comment,
                line_text=line_text,
            )
        )


# ------------------------------------------------------------------ facades


def build_movement_ledger(
    source: str | Path | Iterable[GcodeLine] | Any,
    *,
    precision: int = 6,
    strict_unhandled: bool = False,
    stop_on_axis_words: bool = True,
    origin_commands: Iterable[tuple[str, int] | str] | None = None,
) -> MovementLedger:
    """
    Build the movement ledger from gcode text, a file-like object, a path, or
    an iterable of :class:`GcodeLine` objects.

    Text is parsed with the standard :func:`~gcodeparser.parse_gcode_lines`
    reader, so ordinary ``GcodeLine`` behaviour is unchanged.
    """
    extra_origin: set[tuple[str, int]] = set()
    for command in origin_commands or ():
        extra_origin.add(parse_command_key(command) if isinstance(command, str) else command)

    if isinstance(source, MovementLedger):
        return source

    if isinstance(source, (list, tuple)) and all(isinstance(item, GcodeLine) for item in source):
        return MovementLedger.from_lines(
            source,
            precision=precision,
            strict_unhandled=strict_unhandled,
            stop_on_axis_words=stop_on_axis_words,
            origin_commands=extra_origin,
        )

    if hasattr(source, "read"):
        text = source.read()
        name = getattr(source, "name", None)
        return MovementLedger.from_gcode(
            text,
            source=name,
            precision=precision,
            strict_unhandled=strict_unhandled,
            stop_on_axis_words=stop_on_axis_words,
            origin_commands=extra_origin,
        )

    if isinstance(source, (str, Path)):
        path = Path(source)
        if path.exists() and path.is_file():
            return build_ledger_from_file(
                path,
                precision=precision,
                strict_unhandled=strict_unhandled,
                stop_on_axis_words=stop_on_axis_words,
                origin_commands=extra_origin,
            )
        return MovementLedger.from_gcode(
            str(source),
            precision=precision,
            strict_unhandled=strict_unhandled,
            stop_on_axis_words=stop_on_axis_words,
            origin_commands=extra_origin,
        )

    raise TypeError(
        "source must be gcode text, a path to a gcode file, a file-like object, "
        "or an iterable of GcodeLine objects"
    )


def build_ledger_from_file(
    path: str | Path,
    *,
    precision: int = 6,
    strict_unhandled: bool = False,
    stop_on_axis_words: bool = True,
    origin_commands: Iterable[tuple[str, int] | str] | None = None,
    encoding: str = "utf-8",
) -> MovementLedger:
    """Read a local gcode file and build its movement ledger."""
    file_path = Path(path)
    text = file_path.read_text(encoding=encoding)
    extra_origin: set[tuple[str, int]] = set()
    for command in origin_commands or ():
        extra_origin.add(parse_command_key(command) if isinstance(command, str) else command)
    return MovementLedger.from_gcode(
        text,
        source=file_path,
        precision=precision,
        strict_unhandled=strict_unhandled,
        stop_on_axis_words=stop_on_axis_words,
        origin_commands=extra_origin,
    )


# Descriptive aliases matching the task vocabulary.
build_coordinate_ledger = build_movement_ledger
CoordinateLedger = MovementLedger


# ----------------------------------------------------------------------- CLI


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m gcodeparser.ledger",
        description="Replay a local gcode record into a machine-coordinate movement ledger.",
    )
    parser.add_argument("input_file", help="Path to the local gcode/g-code record")
    parser.add_argument(
        "-f",
        "--format",
        choices=("table", "json", "csv"),
        default="table",
        help="Output format (default: table)",
    )
    parser.add_argument("-o", "--output", default=None, help="Write output to this file instead of stdout")
    parser.add_argument("--precision", type=int, default=6, help="Rounding precision in mm (default: 6)")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Stop at every unregistered command, not only origin-affecting ones",
    )
    parser.add_argument(
        "--origin-command",
        action="append",
        default=[],
        metavar="KEY",
        help="Treat an extra command (e.g. M900 or G10) as origin-changing; repeatable",
    )
    parser.add_argument(
        "--fail-on-stop",
        action="store_true",
        help="Exit with code 3 if the ledger had to stop at an unknown origin command",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    origin_commands = [parse_command_key(key) for key in args.origin_command]

    ledger = build_ledger_from_file(
        args.input_file,
        precision=args.precision,
        strict_unhandled=args.strict,
        origin_commands=origin_commands,
    )

    output_format = args.format
    if args.output and output_format == "table":
        suffix = Path(args.output).suffix.lower()
        if suffix == ".json":
            output_format = "json"
        elif suffix == ".csv":
            output_format = "csv"

    if args.output:
        output_path = Path(args.output)
        if output_format == "json":
            ledger.write_json(output_path)
        elif output_format == "csv":
            ledger.write_csv(output_path)
        else:
            output_path.write_text(ledger.table() + "\n", encoding="utf-8")
        print(f"Wrote {output_format} ledger with {len(ledger.movements)} movement(s) to {output_path}")
    elif output_format == "json":
        sys.stdout.write(ledger.to_json() + "\n")
    elif output_format == "csv":
        sys.stdout.write(ledger.to_csv())
    else:
        sys.stdout.write(ledger.table() + "\n")

    if args.fail_on_stop and ledger.stopped:
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
