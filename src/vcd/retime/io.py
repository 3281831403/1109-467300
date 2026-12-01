"""Read the original 1 ns VCD and write the re-timed 10 ns roll.

The original waveform is only ever opened in binary read mode; it is never
rewritten. Parsing goes through :func:`vcd.reader.tokenize`, and the same
tokenizer re-reads the finished roll to verify the header timescale and
every actual value change against the planned placements.
"""

from __future__ import annotations

import io
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from vcd.common import VarType
from vcd.reader import TokenKind, tokenize
from vcd.writer import VCDWriter

from .model import (
    GRID_NS,
    Constraint,
    Edge,
    EdgeId,
    Relation,
    Roll,
    Ticket,
    WorkOrder,
)


class ParsedWaveform:
    """Original edges plus the initial values each signal dumped at time 0."""

    def __init__(
        self,
        order: WorkOrder,
        initial_values: dict[str, object],
        signal_order: list[str],
        signal_meta: dict[str, dict[str, Any]],
    ) -> None:
        self.order = order
        self.initial_values = initial_values
        self.signal_order = signal_order
        self.signal_meta = signal_meta


def parse_waveform(path: str | Path) -> ParsedWaveform:
    """Tokenize a 1 ns VCD and turn its changes into an (empty) work order.

    Every change becomes an :class:`Edge` carrying its original signal,
    timestamp, same-time ordinal, value, and declaration metadata. Tickets
    and signatures are attached afterwards by the caller. Values inside the
    ``$dumpvars`` section seed the initial register state instead of becoming
    edges.
    """

    var_meta: dict[str, dict[str, Any]] = {}
    id_to_signal: dict[str, str] = {}
    scope_stack: list[str] = []
    initial_values: dict[str, object] = {}
    signal_order: list[str] = []

    edges: list[Edge] = []
    ordinal_seen: dict[tuple[str, int], int] = {}
    current_time = 0
    in_dumpvars = False
    timescale = (1, "ns")

    with open(path, "rb") as stream:
        for token in tokenize(stream):
            kind = token.kind
            if kind is TokenKind.TIMESCALE:
                decl = token.timescale
                timescale = (decl.magnitude, decl.unit.value)
            elif kind is TokenKind.SCOPE:
                scope_stack.append(token.scope.ident)
            elif kind is TokenKind.UPSCOPE:
                scope_stack.pop()
            elif kind is TokenKind.VAR:
                decl = token.var
                signal = decl.ref_str
                id_to_signal[decl.id_code] = signal
                var_meta[signal] = {
                    "var_type": decl.type_.value,
                    "size": decl.size,
                    "scope": tuple(scope_stack),
                    "bit_index": decl.bit_index,
                }
                if signal not in signal_order:
                    signal_order.append(signal)
            elif kind is TokenKind.DUMPVARS:
                in_dumpvars = True
            elif kind is TokenKind.END and in_dumpvars:
                in_dumpvars = False
            elif kind is TokenKind.CHANGE_TIME:
                current_time = token.time_change
            elif kind in (
                TokenKind.CHANGE_SCALAR,
                TokenKind.CHANGE_VECTOR,
                TokenKind.CHANGE_REAL,
                TokenKind.CHANGE_STRING,
            ):
                change = token.data
                signal = id_to_signal[change.id_code]
                value = change.value
                if in_dumpvars:
                    initial_values[signal] = value
                    continue
                key = (signal, current_time)
                ordinal = ordinal_seen.get(key, 0)
                ordinal_seen[key] = ordinal + 1
                meta = var_meta[signal]
                edges.append(
                    Edge(
                        edge_id=EdgeId(signal, current_time, ordinal),
                        ticket=Ticket(current_time, current_time),
                        value=value,
                        var_type=meta["var_type"],
                        size=meta["size"],
                        scope=meta["scope"],
                        bit_index=meta["bit_index"],
                    )
                )

    order = WorkOrder(timescale=(GRID_NS, timescale[1]))
    for edge in edges:
        order.add_edge(edge)
    return ParsedWaveform(order, initial_values, signal_order, var_meta)


def apply_json_work_order(
    parsed: ParsedWaveform,
    spec: dict[str, Any],
) -> WorkOrder:
    """Attach tickets and signatures from a JSON work-order document."""

    order = parsed.order
    for entry in spec.get("tickets", []):
        edge_id = _resolve_edge_id(entry)
        index = order.edge_index(edge_id)
        ticket = Ticket(int(entry["lo"]), int(entry["hi"]))
        order.edges[index] = Edge(
            edge_id=order.edges[index].edge_id,
            ticket=ticket,
            value=order.edges[index].value,
            var_type=order.edges[index].var_type,
            size=order.edges[index].size,
            scope=order.edges[index].scope,
            bit_index=order.edges[index].bit_index,
        )

    for entry in spec.get("constraints", []):
        order.constraints.append(
            Constraint(
                relation=Relation(entry["relation"]),
                a=_resolve_edge_id(entry["a"]),
                b=_resolve_edge_id(entry["b"]),
            )
        )
    return order


def _resolve_edge_id(entry: Any) -> EdgeId:
    if isinstance(entry, str):
        return parse_edge_id(entry)
    return EdgeId(
        signal=str(entry["signal"]),
        original_ns=int(entry["original_ns"]),
        ordinal=int(entry.get("ordinal", 0)),
    )


def parse_edge_id(text: str) -> EdgeId:
    """Parse the ``signal@11ns#0`` identity spelling."""
    ordinal = 0
    if "#" in text:
        text, ordinal_text = text.rsplit("#", 1)
        ordinal = int(ordinal_text)
    signal, stamped = text.split("@", 1)
    original_ns = int(stamped.removesuffix("ns"))
    return EdgeId(signal=signal, original_ns=original_ns, ordinal=ordinal)


def write_roll(
    path: str | Path,
    parsed: ParsedWaveform,
    roll: Roll,
) -> None:
    """Write the roll on the 10 ns grid using :class:`VCDWriter`.

    Changes at one output tick keep their original submission order, so edges
    that were approved onto the same tick still read in the known sequence.
    """

    meta = parsed.signal_meta
    variables: dict[str, Any] = {}
    with open(path, "w", encoding="ascii") as stream:
        writer = VCDWriter(
            stream,
            timescale=(GRID_NS, "ns"),
            date="",
            comment="re-timed from 1 ns VCD; original waveform unmodified",
            version="pyvcd retime",
        )
        for signal in parsed.signal_order:
            info = meta[signal]
            init = parsed.initial_values.get(signal)
            variables[signal] = writer.register_var(
                scope=info["scope"] or "top",
                name=signal,
                var_type=VarType(info["var_type"]),
                size=info["size"],
                init=init,
                bit_index=info["bit_index"],
            )

        # Submission index is the original file order, so edges approved onto
        # one tick still read in the known sequence even at equal timestamps.
        index_by_id = {
            placement.edge.edge_id: index
            for index, placement in enumerate(roll.placements)
        }
        for placement in sorted(
            roll.placements,
            key=lambda item: (
                item.actual_ns,
                index_by_id[item.edge.edge_id],
            ),
        ):
            writer.change(
                variables[placement.edge.edge_id.signal],
                placement.actual_ns // GRID_NS,
                placement.edge.value,
            )
        writer.close()


def verify_roll(path: str | Path, roll: Roll) -> list[tuple[int, str, object]]:
    """Re-tokenize the finished VCD and check header and actual changes.

    Returns the observed ``(tick, signal, value)`` change sequence and raises
    :class:`AssertionError` if the timescale is wrong or any change deviates
    from the planned placement or its original order.
    """

    submission_index = {
        placement.edge.edge_id: index for index, placement in enumerate(roll.placements)
    }
    expected = [
        (
            placement.actual_ns // GRID_NS,
            placement.edge.edge_id.signal,
            placement.edge.value,
        )
        for placement in sorted(
            roll.placements,
            key=lambda item: (
                item.actual_ns,
                submission_index[item.edge.edge_id],
            ),
        )
    ]

    observed: list[tuple[int, str, object]] = []
    id_to_signal: dict[str, str] = {}
    current_tick = 0
    timescale_ok = False
    in_dumpvars = False
    with open(path, "rb") as stream:
        for token in tokenize(stream):
            if token.kind is TokenKind.TIMESCALE:
                decl = token.timescale
                timescale_ok = decl.magnitude == GRID_NS and decl.unit.value == "ns"
            elif token.kind is TokenKind.VAR:
                id_to_signal[token.var.id_code] = token.var.ref_str
            elif token.kind is TokenKind.DUMPVARS:
                in_dumpvars = True
            elif token.kind is TokenKind.END and in_dumpvars:
                in_dumpvars = False
            elif token.kind is TokenKind.CHANGE_TIME:
                current_tick = token.time_change
            elif token.kind in (
                TokenKind.CHANGE_SCALAR,
                TokenKind.CHANGE_VECTOR,
                TokenKind.CHANGE_REAL,
                TokenKind.CHANGE_STRING,
            ):
                if in_dumpvars:
                    continue
                observed.append(
                    (current_tick, id_to_signal[token.data.id_code], token.data.value)
                )

    assert timescale_ok, "output VCD must declare a 10 ns timescale"
    assert observed == expected, "actual changes differ from planned placements"
    return observed


def manifest(roll: Roll) -> dict[str, Any]:
    """Build the per-edge report: original time, actual tick, chosen ticket."""
    return {
        "total_movement_ns": roll.total_movement_ns,
        "grid_ns": GRID_NS,
        "placements": [
            {
                "signal": placement.edge.edge_id.signal,
                "original_ns": placement.original_ns,
                "ordinal": placement.edge.edge_id.ordinal,
                "value": placement.edge.value,
                "actual_ns": placement.actual_ns,
                "ticket": [
                    placement.ticket.lo_ns,
                    placement.ticket.hi_ns,
                ],
                "movement_ns": placement.movement_ns,
            }
            for placement in roll.placements
        ],
    }


def render_manifest(roll: Roll) -> str:
    """Human-readable rendering of :func:`manifest`."""

    buffer = io.StringIO()
    buffer.write("signal                 original  actual  ticket        move\n")
    for placement in roll.placements:
        edge_id = placement.edge.edge_id
        buffer.write(
            f"{str(edge_id):<22} {placement.original_ns:>6} ns "
            f"{placement.actual_ns:>6} ns "
            f"[{placement.ticket.lo_ns:>3},{placement.ticket.hi_ns:>3}] "
            f"{placement.movement_ns:>4} ns\n"
        )
    buffer.write(f"total absolute movement: {roll.total_movement_ns} ns\n")
    return buffer.getvalue()


def load_json(path: str | Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as stream:
        return json.load(stream)


def save_json(path: str | Path, payload: dict[str, Any] | Sequence[Any]) -> None:
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(payload, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
