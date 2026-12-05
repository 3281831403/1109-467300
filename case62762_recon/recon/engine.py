"""Deterministic discrete-event model of the two-ended serial link.

The engine replays a *timeline script* (an ordered list of control operations
on a byte-slot clock) together with the fixed write schedule from the archive.
Every byte carries its original fragment identity, so a fragment split across
round boundaries or a pause/settings gap is reconstructed byte by byte.

The model is intentionally explicit about the evidence hierarchy:

* a byte present on the simulated wire corresponds to a byte the disk serial
  record can show (physical tap resolution);
* XON/XOFF interception is a host line-discipline behaviour that changes what
  the program's ``read()`` receives but does not erase the control byte from
  the physical wire;
* registered clear rules discard queued bytes and tag them ``buffer_sunk``;
* nothing here emits an "device acknowledged" signal -- acknowledgements are
  only assigned later by the reconciler from captured peer frames.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .model import (
    XON,
    XOFF,
    PAUSE_LOCAL_TCOOFF,
    PAUSE_PEER_XOFF,
    Archive,
    ByteTag,
    ControlEvent,
    Direction,
    Settings,
    SettingsReceipt,
    WireByte,
)
from .registry import DeviceRegistry


@dataclass
class SimulationResult:
    timeline_id: str
    ops: list[dict[str, Any]]
    wire: list[WireByte] = field(default_factory=list)
    controls: list[ControlEvent] = field(default_factory=list)
    receipts: list[SettingsReceipt] = field(default_factory=list)
    write_audit: list[dict[str, Any]] = field(default_factory=list)
    tags: dict[tuple[str, int], ByteTag] = field(default_factory=dict)
    host_tx_pause_reasons: set[str] = field(default_factory=set)
    end_host_tx: list[ByteTag] = field(default_factory=list)
    end_dev_tx: list[ByteTag] = field(default_factory=list)
    end_dev_rx: list[ByteTag] = field(default_factory=list)
    end_host_rx: list[ByteTag] = field(default_factory=list)
    cleared: list[ByteTag] = field(default_factory=list)
    settings_final: Settings | None = None
    max_tick: int = 0

    def tag_list(self) -> list[ByteTag]:
        return list(self.tags.values())


class Engine:
    """Byte-slot discrete event simulator."""

    HOST_TX_CAPACITY = 512
    DEV_TX_CAPACITY = 512

    def __init__(self, archive: Archive, registry: DeviceRegistry, horizon: int = 400,
                 config_fragment_ids: set[str] | None = None):
        self.archive = archive
        self.registry = registry
        self.horizon = horizon
        self.settings = archive.settings_original
        self.config_fragment_ids = config_fragment_ids or {"SEG-CFG-A", "SEG-CFG-B"}

    # ------------------------------------------------------------------ run
    def run(self, timeline_id: str, ops: list[dict[str, Any]]) -> SimulationResult:
        # Each candidate is an independent replay from the preserved original
        # settings; a reconfigure inside one timeline must not leak into another.
        self.settings = self.archive.settings_original
        result = SimulationResult(timeline_id=timeline_id, ops=ops)
        host_tx: list[ByteTag] = []
        dev_tx: list[ByteTag] = []
        dev_rx: list[ByteTag] = []
        host_rx: list[ByteTag] = []
        pause_host_tx: set[str] = set()

        ops_by_tick: dict[int, list[dict[str, Any]]] = {}
        for op in ops:
            ops_by_tick.setdefault(int(op["tick"]), []).append(op)
        for bucket in ops_by_tick.values():
            bucket.sort(key=lambda op: int(op.get("order", 0)))

        writes_by_tick: dict[int, list[Any]] = {}
        for fragment in self.archive.fragments:
            writes_by_tick.setdefault(fragment.written_tick, []).append(fragment)

        for tick in range(self.horizon + 1):
            result.max_tick = tick
            # 1) scheduled control operations at this tick
            for op in ops_by_tick.get(tick, []):
                self._apply_op(op, tick, result, host_tx, dev_tx, dev_rx, host_rx, pause_host_tx)
            # 2) program/device write submissions (the logged write() calls)
            for fragment in writes_by_tick.get(tick, []):
                self._submit_fragment(fragment, tick, result, host_tx, dev_tx)
            # 3) physical drain: one byte per direction per byte-slot
            self._drain_h2d(tick, result, host_tx, dev_rx, pause_host_tx)
            self._drain_d2h(tick, result, dev_tx, host_rx, pause_host_tx)
            # 4) peer protocol task consumes ordinary complete frames from its
            #    RX FIFO; the config frame is held until the apply operation.
            self._device_parse(tick, dev_rx, result)

        result.end_host_tx = list(host_tx)
        result.end_dev_tx = list(dev_tx)
        result.end_dev_rx = list(dev_rx)
        result.end_host_rx = list(host_rx)
        result.host_tx_pause_reasons = set(pause_host_tx)
        result.settings_final = self.settings
        for tag in result.tags.values():
            if tag.cleared_by is not None and tag not in result.cleared:
                result.cleared.append(tag)
        return result

    # ------------------------------------------------------------- operations
    def _apply_op(
        self,
        op: dict[str, Any],
        tick: int,
        result: SimulationResult,
        host_tx: list[ByteTag],
        dev_tx: list[ByteTag],
        dev_rx: list[ByteTag],
        host_rx: list[ByteTag],
        pause_host_tx: set[str],
    ) -> None:
        kind = op["kind"]
        window = self.archive.window_at(tick)
        round_id = window.window_id if window else None

        def control(name: str, actor: str, detail: str) -> None:
            result.controls.append(
                ControlEvent(tick=tick, kind=name, actor=actor, detail=detail, round_id=round_id)
            )

        if kind == "host_tcooff":
            pause_host_tx.add(PAUSE_LOCAL_TCOOFF)
            control("tcooff", "host_program", "Serial.set_output_flow_control(False) -> tcflow(TCOOFF) 暂停本机出站")
        elif kind == "host_tcoon":
            pause_host_tx.discard(PAUSE_LOCAL_TCOOFF)
            control("tcoon", "host_program", "Serial.set_output_flow_control(True) -> tcflow(TCOON) 调用恢复（仅清本机锁存）")
        elif kind == "host_tcflush_out":
            rule = self._rule("host_reset_output_buffer")
            for tag in host_tx:
                tag.cleared_by = rule.rule_id if rule else "CLR-HOST-TCOFLUSH"
                tag.note = "reset_output_buffer/TCOFLUSH 丢弃"
                result.cleared.append(tag)
            host_tx.clear()
            control("tcflush_out", "host_termios", "reset_output_buffer() -> tcflush(TCOFLUSH) 清空主机发送队列")
        elif kind == "host_tcflush_in":
            rule = self._rule("host_reset_input_buffer")
            for tag in host_rx:
                tag.cleared_by = rule.rule_id if rule else "CLR-HOST-TCIFLUSH"
                result.cleared.append(tag)
            host_rx.clear()
            control("tcflush_in", "host_termios", "reset_input_buffer() -> tcflush(TCIFLUSH) 清空主机接收队列")
        elif kind == "host_reconfigure":
            changes = dict(op.get("changes", {}))
            before = self.settings.termios_summary()
            self.settings = self.settings.with_changes(changes)
            after = self.settings.termios_summary()
            receipt = SettingsReceipt(
                receipt_id=op.get("receipt_id", "CFG-RCPT"),
                tick=tick,
                call=op.get("call", "setting setter -> _reconfigure_port -> tcsetattr(TCSANOW)"),
                before=before,
                after=after,
                tcsetattr="TCSANOW",
                queues_flushed=False,
                result="ok",
                wall_ts=op.get("wall_ts"),
            )
            result.receipts.append(receipt)
            control(
                "reconfigure",
                "host_program",
                f"PySerial 设置修改回执 {receipt.receipt_id}: {changes}；TCSANOW 不清队列",
            )
        elif kind == "dev_xoff":
            self._enqueue_control(dev_tx, XOFF, "ctrl:peer_xoff", tick, Direction.D2H)
            control("dev_xoff", "peer_device", "称重终端发出 XOFF(0x13) 对端暂停指令")
            for rule in self.registry.rules_for("device_emit_xoff"):
                for tag in list(dev_tx):
                    if tag.fragment_id.startswith("ctrl:"):
                        continue
                    tag.cleared_by = rule.rule_id
                    tag.note = rule.effect
                    result.cleared.append(tag)
                    dev_tx.remove(tag)
        elif kind == "dev_xon":
            self._enqueue_control(dev_tx, XON, "ctrl:peer_xon", tick, Direction.D2H)
            control("dev_xon", "peer_device", "称重终端发出 XON(0x11) 恢复指令")
        elif kind == "dev_apply_cfg":
            control("dev_apply_link_config", "peer_device",
                    "WS-720 已取齐配置帧并应用新链路参数；随后执行登记的接收 FIFO 清缓规则")
            # The configuration frame bytes are the ones being applied: the
            # protocol task held them back from ordinary frame consumption.
            for tag in list(dev_rx):
                if tag.fragment_id in self.config_fragment_ids:
                    tag.consumed_tick = tick
                    tag.consumed_by = "device_config_apply"
                    dev_rx.remove(tag)
            # Registered clear rule resets the RX FIFO: every ordinary byte
            # still queued behind the config frame is discarded without ACK.
            for rule in self.registry.rules_for("device_apply_link_config"):
                for tag in list(dev_rx):
                    tag.cleared_by = rule.rule_id
                    tag.note = rule.effect
                    result.cleared.append(tag)
                    dev_rx.remove(tag)
        elif kind == "noop":
            return
        else:
            raise ValueError(f"unknown op kind: {kind}")

    def _rule(self, trigger: str):
        rules = self.registry.rules_for(trigger)
        return rules[0] if rules else None

    def _enqueue_control(self, queue: list[ByteTag], value: int, frag_id: str, tick: int, direction: Direction) -> None:
        tag = ByteTag(
            fragment_id=frag_id,
            byte_index=0,
            value=value,
            direction=direction,
            enqueue_tick=tick,
        )
        queue.append(tag)
        self._register_tag(tag)

    def _register_tag(self, tag: ByteTag) -> None:
        # Control tags share fragment ids; key by id+index+enqueue is awkward,
        # so store control tags in a side list on the engine run via caller.
        # Here we only keep fragment data tags in result.tags; control tags are
        # tracked through the wire list and queues.
        pass

    # -------------------------------------------------------------- submits
    def _submit_fragment(self, fragment, tick: int, result: SimulationResult,
                        host_tx: list[ByteTag], dev_tx: list[ByteTag]) -> None:
        accepted = fragment.write_returned if fragment.write_returned is not None else fragment.length
        result.write_audit.append({
            "fragment_id": fragment.fragment_id,
            "direction": fragment.direction.value,
            "requested": fragment.length,
            "write_returned": accepted,
            "tick": tick,
            "kind": fragment.kind,
        })
        queue = host_tx if fragment.direction is Direction.H2D else dev_tx
        for index, value in enumerate(fragment.payload):
            tag = ByteTag(
                fragment_id=fragment.fragment_id,
                byte_index=index,
                value=value,
                direction=fragment.direction,
                enqueue_tick=tick,
            )
            result.tags[(fragment.fragment_id, index)] = tag
            queue.append(tag)

    # ---------------------------------------------------------------- drains
    def _drain_h2d(self, tick, result, host_tx, dev_rx, pause_host_tx) -> None:
        if pause_host_tx:
            return
        if not host_tx:
            return
        tag = host_tx.pop(0)
        self._cross_wire(tick, tag, result)
        tag.arrived_peer_tick = tick
        dev_rx.append(tag)

    def _drain_d2h(self, tick, result, dev_tx, host_rx, pause_host_tx) -> None:
        if not dev_tx:
            return
        tag = dev_tx.pop(0)
        self._cross_wire(tick, tag, result)
        value = tag.value
        is_control = value in (XON, XOFF)
        if is_control and self.settings.xonxoff:
            # Line discipline (IXON) consumes the flow-control byte.
            wire = result.wire[-1]
            wire.lds_consumed = True
            if value == XOFF:
                pause_host_tx.add(PAUSE_PEER_XOFF)
                result.controls.append(ControlEvent(
                    tick=tick, kind="ixon_xoff_latch", actor="line_discipline",
                    detail="收到 XOFF(0x13) 且 xonxoff=True：IXON 挂起主机出站，控制字节不上送 read()",
                    round_id=wire.round_id))
            else:
                pause_host_tx.discard(PAUSE_PEER_XOFF)
                result.controls.append(ControlEvent(
                    tick=tick, kind="ixon_xon_release", actor="line_discipline",
                    detail="收到 XON(0x11) 且 xonxoff=True：IXON 解除对端暂停锁存，控制字节不上送 read()",
                    round_id=wire.round_id))
        else:
            # Ordinary data: readings, or XON/XOFF bytes in a segment where
            # xonxoff is disabled (the same bytes become plain data).
            host_rx.append(tag)
            if is_control:
                wire = result.wire[-1]
                wire.lds_consumed = False
                result.controls.append(ControlEvent(
                    tick=tick, kind="control_as_data", actor="host_read",
                    detail=f"控制字节 0x{value:02X} 在 xonxoff={self.settings.xonxoff} 段被当作普通数据上送 read()，不改变暂停状态",
                    round_id=wire.round_id))

    def _device_parse(self, tick: int, dev_rx: list[ByteTag], result: SimulationResult) -> None:
        """Consume ordinary complete CRLF frames from the device RX FIFO.

        The configuration frame (whose fragment ids are registered) is held
        for the explicit ``dev_apply_cfg`` operation; ordinary complete frames
        are removed and marked consumed.  A partial trailing frame stays
        queued and is therefore vulnerable to the registered RX clear.
        """
        retained: list[ByteTag] = []
        while dev_rx:
            lf_index = next(
                (index for index, tag in enumerate(dev_rx)
                 if tag.value == 0x0A and index > 0 and dev_rx[index - 1].value == 0x0D),
                None,
            )
            if lf_index is None:
                retained.extend(dev_rx)
                dev_rx.clear()
                break
            frame_tags = dev_rx[: lf_index + 1]
            del dev_rx[: lf_index + 1]
            if any(tag.fragment_id in self.config_fragment_ids for tag in frame_tags):
                retained.extend(frame_tags)
            else:
                for tag in frame_tags:
                    tag.consumed_tick = tick
                    tag.consumed_by = "device_protocol_frame"
        dev_rx.extend(retained)

    def _cross_wire(self, tick: int, tag: ByteTag, result: SimulationResult) -> None:
        tag.wire_tick = tick
        window = self.archive.window_at(tick)
        round_id = window.window_id if window else None
        tag.round_id = round_id
        is_control = tag.value in (XON, XOFF) and tag.fragment_id.startswith("ctrl:")
        wire = WireByte(
            tick=tick,
            direction=tag.direction,
            value=tag.value,
            fragment_id=None if tag.fragment_id.startswith("ctrl:") else tag.fragment_id,
            byte_index=None if tag.fragment_id.startswith("ctrl:") else tag.byte_index,
            is_control=is_control,
            lds_consumed=False,
            round_id=round_id,
        )
        result.wire.append(wire)
