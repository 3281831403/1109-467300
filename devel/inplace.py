"""
In-place application of BSDIFF4 patches with a bounded scratch budget.

The regular appliers (bsdiff4.core.patch and devel/patch.py) build a whole
new destination buffer.  This module answers a different question: given a
single rewritable volume that initially holds the source bytes, can the
patch be applied in place when only a few scratch bytes are available?

Scratch bytes only ever hold source bytes that are about to be overwritten
but still have to be read later.  The patch itself and its index (the
control block) can be re-read freely and are never counted against the
scratch budget.

Scope, matching the work order under test:
  * source and destination have the same length (one volume, same size);
  * destination ranges of the control tuples do not overlap (guaranteed by
    the BSDIFF4 stream layout), so each destination byte is written once;
  * byte-sized orders may be scheduled according to their read needs,
    including reordering across control tuples (the patch and its index can
    be re-read to fetch any tuple's diff/extra window);
  * a diff read outside the source range contributes zero, exactly as in
    core.c mod_patch(), and never leaves a fake "old byte" behind.

Scheduling model
----------------
Each byte order either writes payload only (extra, or an out-of-range diff)
or reads one old source byte r to compute (payload + old[r]) & 0xFF at
destination w.  The edges w -> r form a functional graph: every position
has at most one writer and at most one outgoing read edge.  Connected
components are handled one at a time, so scratch slots are never held
across components:

  * tree edges are drained leaf-first with no scratch (a position nobody
    still reads can be overwritten freely; its own source is still intact);
  * a cycle of length >= 2 needs exactly one scratch byte: save one old
    byte, rotate the cycle, release the slot;
  * a self-loop (w == r) needs no scratch because the old byte is added in
    before the single store.

A plan is produced in a dry run before any byte is written, so an
infeasible budget fails up front instead of halfway through the volume.
Every step is recorded in a ledger that traces each source read back to
the control tuple that requested it.
"""
from dataclasses import dataclass, field
from io import BytesIO
from typing import Dict, List, Optional, Set

from bsdiff4.format import read_patch, unpack_control_block


@dataclass
class Order:
    """One byte-sized unit of work, derived from a control tuple."""

    tuple_index: int       # index of the originating control tuple
    kind: str              # 'diff' or 'extra'
    dst: int               # destination position on the volume
    src: Optional[int]     # in-range source position, else None
    in_range: bool         # whether a diff read lies inside the source
    payload: int           # raw diff byte or extra byte
    stream_seq: int        # order in the original patch stream


@dataclass
class Step:
    """One planned or executed action."""

    step_no: int
    action: str            # 'hold' | 'write' | 'release'
    tuple_index: Optional[int]
    kind: Optional[str]
    dst: Optional[int]
    src: Optional[int]     # volume position read, or None
    source_kind: Optional[str]  # 'volume' | 'hold' | 'zero' | 'none'
    hold_slot: Optional[int]
    component: Optional[int]
    old_value: Optional[int] = None
    new_value: Optional[int] = None


@dataclass
class Plan:
    orders: List[Order]
    steps: List[Step]
    hold_required: int
    hold_capacity: int
    stream_hold_required: int
    ledger: List[Step] = field(default_factory=list)


class InfeasibleError(ValueError):
    """Raised when the scratch budget cannot cover the required holds."""

    def __init__(self, capacity: int, required: int):
        super().__init__(
            "scratch budget %d byte(s) is insufficient; minimum required is "
            "%d byte(s)" % (capacity, required))
        self.capacity = capacity
        self.required = required


def expand_orders(patch_bytes: bytes, volume_len: int) -> List[Order]:
    """Expand a BSDIFF4 patch into byte-sized work orders."""
    control_block, diff_block, extra_block = read_patch(BytesIO(patch_bytes))
    dst_len = len(diff_block) + len(extra_block)
    if dst_len != volume_len:
        raise ValueError(
            "source length %d and destination length %d differ; in-place "
            "application on one volume requires equal lengths"
            % (volume_len, dst_len))

    orders: List[Order] = []
    src_pos = dst_pos = diff_pos = extra_pos = 0
    for tuple_index, (x, y, z) in enumerate(
            unpack_control_block(control_block)):
        for j in range(x):
            src_index = src_pos + j
            in_range = 0 <= src_index < volume_len
            orders.append(Order(
                tuple_index=tuple_index,
                kind='diff',
                dst=dst_pos + j,
                src=src_index if in_range else None,
                in_range=in_range,
                payload=diff_block[diff_pos + j],
                stream_seq=dst_pos + j,
            ))
        for j in range(y):
            orders.append(Order(
                tuple_index=tuple_index,
                kind='extra',
                dst=dst_pos + x + j,
                src=None,
                in_range=False,
                payload=extra_block[extra_pos + j],
                stream_seq=dst_pos + x + j,
            ))
        dst_pos += x + y
        diff_pos += x
        extra_pos += y
        src_pos += x + z

    if sorted(order.dst for order in orders) != list(range(volume_len)):
        raise ValueError("control tuples do not cover each volume byte once")
    return orders


def _build_graph(orders: List[Order], volume_len: int):
    """Return read edges, reader sets, writer-by-destination, components."""
    writer: Dict[int, Order] = {}
    read_of: Dict[int, int] = {}
    readers: Dict[int, Set[int]] = {p: set() for p in range(volume_len)}
    for order in orders:
        if order.dst in writer:
            raise ValueError("destination byte %d written twice"
                             % order.dst)
        writer[order.dst] = order
        if order.src is not None:
            read_of[order.dst] = order.src
            readers[order.src].add(order.dst)

    # Undirected connected components over the w -> r edges.
    neighbors: Dict[int, Set[int]] = {p: set() for p in range(volume_len)}
    for w, r in read_of.items():
        neighbors[w].add(r)
        neighbors[r].add(w)
    component_of: Dict[int, int] = {}
    components: List[List[int]] = []
    for start in range(volume_len):
        if start in component_of:
            continue
        comp_id = len(components)
        stack = [start]
        members = []
        component_of[start] = comp_id
        while stack:
            node = stack.pop()
            members.append(node)
            for nxt in neighbors[node]:
                if nxt not in component_of:
                    component_of[nxt] = comp_id
                    stack.append(nxt)
        components.append(members)
    return writer, read_of, readers, component_of, components


def _cycle_nodes(read_of: Dict[int, int], members: Set[int]) -> Set[int]:
    """Find the cycle inside one functional-graph component."""
    seen: Set[int] = set()
    cycles: Set[int] = set()
    for node in members:
        if node in seen:
            continue
        path: List[int] = []
        index: Dict[int, int] = {}
        cur = node
        while cur in members and cur not in seen:
            if cur in index:
                cycles.update(path[index[cur]:])
                break
            index[cur] = len(path)
            path.append(cur)
            cur = read_of.get(cur, -1)
        seen.update(path)
    return cycles


def _source_kind(order: Order) -> str:
    if order.kind == 'extra':
        return 'none'
    if order.src is None:
        return 'zero'
    return 'volume'


def _schedule(orders: List[Order], volume_len: int,
              hold_capacity: int) -> Plan:
    writer, read_of, readers, component_of, components = _build_graph(
        orders, volume_len)

    steps: List[Step] = []
    step_no = 0
    live_slots: List[int] = []
    free_slots: List[int] = []
    peak = 0

    def add_step(action, order, dst, src, source_kind, slot, comp):
        nonlocal step_no
        steps.append(Step(
            step_no=step_no, action=action,
            tuple_index=None if order is None else order.tuple_index,
            kind=None if order is None else order.kind,
            dst=dst, src=src, source_kind=source_kind,
            hold_slot=slot, component=comp))
        step_no += 1

    for comp_id, members in enumerate(components):
        member_set = set(members)
        cycle = _cycle_nodes(read_of, member_set)
        nontrivial_cycle = {node for node in cycle
                            if read_of.get(node) != node}

        remaining = set(members)
        remaining_readers = {p: set(readers[p]) for p in members}

        # Drain tree nodes (and edge-free orders) leaf-first.
        leaves = [p for p in members if p not in nontrivial_cycle
                  and not remaining_readers[p]]
        while leaves:
            w = leaves.pop()
            if w not in remaining:
                continue
            order = writer[w]
            add_step('write', order, w, order.src, _source_kind(order),
                     None, comp_id)
            remaining.remove(w)
            r = read_of.get(w)
            if r is not None and r in remaining_readers:
                remaining_readers[r].discard(w)
                if (r not in nontrivial_cycle and r in remaining
                        and not remaining_readers[r]):
                    leaves.append(r)

        # Rotate the remaining cycle with one scratch byte.
        if nontrivial_cycle:
            if not free_slots:
                slot = peak
                peak += 1
            else:
                slot = free_slots.pop()
            if slot >= hold_capacity:
                raise InfeasibleError(hold_capacity, -1)
            live_slots.append(slot)
            start = sorted(nontrivial_cycle)[0]
            add_step('hold', None, start, None, None, slot, comp_id)
            cur = start
            while True:
                r = read_of[cur]
                order = writer[cur]
                if r == start:
                    add_step('write', order, cur, r, 'hold', slot, comp_id)
                    add_step('release', None, None, start, None, slot,
                             comp_id)
                    live_slots.remove(slot)
                    free_slots.append(slot)
                    remaining.remove(cur)
                    break
                add_step('write', order, cur, r, 'volume', None, comp_id)
                remaining.remove(cur)
                cur = r

        # Self-loops and any cycle-free leftovers read before storing.
        for w in sorted(remaining):
            order = writer[w]
            add_step('write', order, w, order.src, _source_kind(order),
                     None, comp_id)
            remaining.remove(w)

        if remaining:
            raise AssertionError("scheduler left positions unwritten")

    write_steps = [step for step in steps if step.action == 'write']
    if sorted(step.dst for step in write_steps) != list(range(volume_len)):
        raise AssertionError("not every volume byte was written exactly once")

    stream_peak = _stream_order_peak(orders, readers)
    return Plan(orders=orders, steps=steps, hold_required=peak,
                hold_capacity=hold_capacity,
                stream_hold_required=stream_peak)


def _stream_order_peak(orders: List[Order],
                       readers: Dict[int, Set[int]]) -> int:
    """Peak scratch if tuples are honored in strict stream order.

    A position is saved when its writer executes while a later stream order
    still reads it, and released once the last such reader has executed.
    This frames the case where an extra segment is allowed to overwrite a
    source byte that a later control tuple still has to read.
    """
    writer_seq = {order.dst: order.stream_seq for order in orders}
    pending = {p: set(readers[p]) for p in readers}
    held: Set[int] = set()
    peak = 0
    for order in orders:
        later = {w for w in pending.get(order.dst, ())
                 if writer_seq[w] > order.stream_seq}
        if later:
            held.add(order.dst)
            peak = max(peak, len(held))
        if order.src is not None:
            pending[order.src].discard(order.dst)
            if not pending[order.src]:
                held.discard(order.src)
    return peak


def minimum_hold(orders: List[Order]) -> int:
    """Smallest scratch budget that makes the patch feasible."""
    return _schedule(orders, len(orders), len(orders) + 1).hold_required


def plan_inplace(patch_bytes: bytes, volume_len: int,
                 hold_capacity: int) -> Plan:
    """Produce a full execution plan, failing before any write is planned."""
    if hold_capacity < 0:
        raise ValueError("negative scratch budget")
    orders = expand_orders(patch_bytes, volume_len)
    try:
        return _schedule(orders, volume_len, hold_capacity)
    except InfeasibleError:
        required = minimum_hold(orders)
        raise InfeasibleError(hold_capacity, required)


def apply_inplace(volume: bytearray, patch_bytes: bytes,
                  hold_capacity: int) -> Plan:
    """Apply a patch to a volume in place, returning the audited plan."""
    plan = plan_inplace(patch_bytes, len(volume), hold_capacity)
    holds: Dict[int, int] = {}
    order_by_dst = {order.dst: order for order in plan.orders}
    written: Set[int] = set()

    for step in plan.steps:
        if step.action == 'hold':
            assert step.dst is not None
            holds[step.hold_slot] = volume[step.dst]
            step.old_value = holds[step.hold_slot]
        elif step.action == 'release':
            del holds[step.hold_slot]
        else:
            order = order_by_dst[step.dst]
            if order.dst in written:
                raise AssertionError("destination byte %d written twice"
                                     % order.dst)
            written.add(order.dst)
            step.old_value = volume[order.dst]
            if step.source_kind == 'none':
                new_value = order.payload
            elif step.source_kind == 'zero':
                new_value = order.payload
            elif step.source_kind == 'hold':
                new_value = (order.payload +
                             holds[step.hold_slot]) & 0xFF
            else:
                new_value = (order.payload +
                             volume[order.src]) & 0xFF
            step.new_value = new_value
            volume[order.dst] = new_value

    plan.ledger = plan.steps
    if len(written) != len(volume):
        raise AssertionError("incomplete in-place application")
    if len(volume) != len(plan.orders):
        raise AssertionError("volume size boundary changed")
    return plan


# ------------------------------- tests -----------------------------------

import unittest
from bsdiff4.format import write_patch, pack_control_block
from bsdiff4 import patch as core_patch


SRC = bytes([10, 20, 30, 40])
DST_SWAP = bytes([33, 45, 10, 20])


def patch_backjump():
    # lead-in seek (0,0,2); backjump (2,0,-4); zero-diff copy (2,0,0)
    fo = BytesIO()
    write_patch(fo, pack_control_block((0, 0, 2), (2, 0, -4), (2, 0, 0)),
                bytes([3, 5, 0, 0]), b'')
    return fo.getvalue()


def patch_out_of_range(extra_byte):
    # seek to src_pos -1; OOR diff, real read, extra; equal/zero-diff copy
    fo = BytesIO()
    write_patch(fo,
                pack_control_block((0, 0, -1), (2, 1, 1), (1, 0, 0)),
                bytes([7, 5, 0]), bytes([extra_byte]))
    return fo.getvalue()


class TestInPlace(unittest.TestCase):

    def check_against_reference(self, patch_bytes, expected, budget):
        volume = bytearray(SRC)
        plan = apply_inplace(volume, patch_bytes, budget)
        self.assertEqual(len(volume), len(SRC))  # size boundary preserved
        self.assertEqual(bytes(volume), expected)
        self.assertEqual(core_patch(SRC, patch_bytes), expected)
        return plan

    def test_backjump_needs_one_byte(self):
        patch_bytes = patch_backjump()
        orders = expand_orders(patch_bytes, len(SRC))
        self.assertEqual(minimum_hold(orders), 1)
        with self.assertRaises(InfeasibleError) as caught:
            plan_inplace(patch_bytes, len(SRC), 0)
        self.assertEqual(caught.exception.required, 1)

    def test_infeasible_budget_leaves_volume_untouched(self):
        volume = bytearray(SRC)
        with self.assertRaises(InfeasibleError):
            apply_inplace(volume, patch_backjump(), 0)
        self.assertEqual(bytes(volume), SRC)

    def test_backjump_succeeds_with_one_byte(self):
        plan = self.check_against_reference(
            patch_backjump(), DST_SWAP, 1)
        self.assertEqual(plan.hold_required, 1)
        # Two disjoint two-cycles share one scratch byte, never two.
        self.assertTrue(all(step.hold_slot in (None, 0)
                            for step in plan.steps))
        writes = [step for step in plan.steps
                  if step.action == 'write']
        self.assertEqual(sorted(step.dst for step in writes),
                         list(range(4)))
        # The first cycle is completed before the second hold is taken.
        holds = [step for step in plan.steps if step.action == 'hold']
        releases = [step for step in plan.steps
                    if step.action == 'release']
        self.assertEqual(len(holds), 2)
        self.assertEqual(len(releases), 2)
        self.assertLess(holds[1].step_no, releases[1].step_no)
        self.assertLess(releases[0].step_no, holds[1].step_no)

    def test_stream_order_needs_two_bytes_for_two_cycles(self):
        plan = plan_inplace(patch_backjump(), len(SRC), 2)
        self.assertEqual(plan.stream_hold_required, 2)

    def test_out_of_range_zero_contribution(self):
        patch_bytes = patch_out_of_range(99)
        plan = self.check_against_reference(
            patch_bytes, bytes([7, 15, 99, 30]), 0)
        zero_step = next(step for step in plan.steps
                         if step.action == 'write' and step.dst == 0)
        self.assertEqual(zero_step.source_kind, 'zero')
        self.assertIsNone(zero_step.src)
        self.assertIsNone(zero_step.hold_slot)

    def test_extra_first_stream_order_requires_hold(self):
        patch_bytes = patch_out_of_range(99)
        plan = plan_inplace(patch_bytes, len(SRC), 0)
        self.assertEqual(plan.hold_required, 0)
        # Honoring stream order, the extra overwrites old byte 2 before the
        # final tuple reads it: one hold is then mandatory.
        self.assertEqual(plan.stream_hold_required, 1)

    def test_coincidental_equal_extra_still_reads_source(self):
        # The extra byte equals the old byte it overwrites (30 == 30); the
        # structural source read remains, so stream order still needs a hold
        # and the result still matches the reference applier.
        equal = patch_out_of_range(30)
        differing = patch_out_of_range(99)
        orders_equal = expand_orders(equal, len(SRC))
        orders_differ = expand_orders(differing, len(SRC))
        self.assertEqual(minimum_hold(orders_equal),
                         minimum_hold(orders_differ))
        plan = plan_inplace(equal, len(SRC), 0)
        self.assertEqual(plan.stream_hold_required, 1)
        self.check_against_reference(equal, bytes([7, 15, 30, 30]), 0)

    def test_pure_extra_reference_patch_needs_no_scratch(self):
        from bsdiff4 import diff
        patch_bytes = diff(SRC, DST_SWAP)  # canonical (0, 4, 0) patch
        plan = self.check_against_reference(patch_bytes, DST_SWAP, 0)
        self.assertEqual(plan.hold_required, 0)

    def test_self_loop_zero_diff_needs_no_scratch(self):
        fo = BytesIO()
        write_patch(fo, pack_control_block((4, 0, 0)), bytes(4), b'')
        patch_bytes = fo.getvalue()
        self.check_against_reference(patch_bytes, SRC, 0)

    def test_ledger_traces_each_source_to_tuple(self):
        plan = self.check_against_reference(
            patch_backjump(), DST_SWAP, 1)
        by_dst = {step.dst: step for step in plan.steps
                  if step.action == 'write'}
        self.assertEqual(by_dst[0].tuple_index, 1)
        self.assertEqual(by_dst[2].tuple_index, 2)
        self.assertEqual(by_dst[1].tuple_index, 1)
        self.assertEqual(by_dst[3].tuple_index, 2)
        # Hold/release pairs name the protected source position.
        self.assertEqual([step.src for step in plan.steps
                          if step.action == 'hold'], [None, None])
        self.assertEqual([step.dst for step in plan.steps
                          if step.action == 'hold'], [0, 1])

    def test_random_crafted_mappings(self):
        # Random per-byte mappings, including out-of-range reads and extra
        # writes, encoded as single-byte control tuples; outputs must match
        # the C core under the computed minimum budget.
        import random
        rng = random.Random(59352)
        for n in (1, 2, 3, 4, 6, 9):
            for _ in range(60):
                src = bytes(rng.randrange(256) for _ in range(n))
                controls = []
                diff_bytes = bytearray()
                extra_bytes = bytearray()
                src_pos = 0
                for i in range(n):
                    choice = rng.randrange(3)
                    if choice == 0:  # extra
                        controls.append((0, 1, 0))
                        extra_bytes.append(rng.randrange(256))
                    else:
                        if choice == 1:  # in-range source
                            target = rng.randrange(n)
                        else:            # out-of-range source
                            target = rng.choice([-2, -1, n, n + 1])
                        z = target - src_pos - 1
                        controls.append((1, 0, z))
                        diff_bytes.append(rng.randrange(256))
                        src_pos = target + 1
                fo = BytesIO()
                write_patch(fo, pack_control_block(*controls),
                            bytes(diff_bytes), bytes(extra_bytes))
                patch_bytes = fo.getvalue()
                expected = core_patch(src, patch_bytes)
                orders = expand_orders(patch_bytes, n)
                required = minimum_hold(orders)
                if required:
                    with self.assertRaises(InfeasibleError):
                        plan_inplace(patch_bytes, n, required - 1)
                volume = bytearray(src)
                plan = apply_inplace(volume, patch_bytes, required)
                self.assertEqual(len(volume), n)
                self.assertEqual(bytes(volume), expected)

    def test_random_real_patches(self):
        import random
        from bsdiff4 import diff
        rng = random.Random(59351)
        for n in (1, 2, 3, 4, 5, 8, 16, 33):
            for _ in range(40):
                src = bytes(rng.randrange(256) for _ in range(n))
                dst = bytes(rng.randrange(256) for _ in range(n))
                patch_bytes = diff(src, dst)
                orders = expand_orders(patch_bytes, n)
                required = minimum_hold(orders)
                if required:
                    with self.assertRaises(InfeasibleError):
                        plan_inplace(patch_bytes, n, required - 1)
                volume = bytearray(src)
                plan = apply_inplace(volume, patch_bytes, required)
                self.assertEqual(len(volume), n)
                self.assertEqual(bytes(volume),
                                 core_patch(src, patch_bytes))
                self.assertEqual(bytes(volume), dst)
                # Scratch never exceeds the granted budget; every held slot
                # is released and every destination is written once.
                live = 0
                for step in plan.steps:
                    if step.action == 'hold':
                        live += 1
                    elif step.action == 'release':
                        live -= 1
                    self.assertLessEqual(live, required)
                self.assertEqual(live, 0)
                self.assertEqual(
                    sorted(step.dst for step in plan.steps
                           if step.action == 'write'),
                    list(range(n)))


if __name__ == '__main__':
    unittest.main()
