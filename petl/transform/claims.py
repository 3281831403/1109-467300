"""Whole-round claiming support for the join transforms.

The standard join behaviour matches left and right rows on an equality key
and emits the cartesian product of every matching pair.  The claiming mode
activated by ``roundclaim`` instead treats the left table as a stream of
gateway readings and the right table as a supplier catalogue, and decides
which single device each reading may be booked against within one
station/round.

A reading either carries an explicit device id (its last column by default)
or a legacy serial number (the join key).  Exact device ids are claimed first
and occupy that device's slot for the station/round; remaining readings may
only fall back to devices reachable through a legacy serial number.  A
fallback reading is only booked when it is assigned to the same device in
every maximum-cardinality legal arrangement of the whole station/round,
otherwise it is held for manual review with a recorded reason.

Only the claiming state for one station/round is held at a time, so catalogue
details for other rounds never need to stay in memory.
"""

from __future__ import absolute_import, division, print_function

import itertools
from decimal import Decimal, InvalidOperation

from petl.comparison import Comparable
from petl.compat import text_type
from petl.errors import ArgumentError
from petl.util.base import Table, asindices, rowgetter


# reasons recorded against readings
CLAIMED = 'claimed'
"""The reading was claimed, either by an exact device id or via a legacy
serial number."""

REASON_EXPLICIT_NONE = 'explicit none'
"""The reading explicitly carries ``None`` as its device id."""

REASON_NO_CANDIDATE = 'no candidate'
"""No catalogue device is available for the reading."""

REASON_AMBIGUOUS = 'ambiguous'
"""Catalogue devices exist but no device is forced in every maximum
arrangement."""

REASON_DEVICE_TAKEN = 'device taken'
"""The explicitly named device is already occupied within the round."""

ALL_REASONS = (CLAIMED, REASON_EXPLICIT_NONE, REASON_NO_CANDIDATE,
               REASON_AMBIGUOUS, REASON_DEVICE_TAKEN)


def round_claim_kwargs(kwargs):
    """Extract the round-claiming keyword arguments from a join call."""
    return dict(
        roundkey=kwargs.get('roundkey'),
        lroundkey=kwargs.get('lroundkey'),
        rroundkey=kwargs.get('rroundkey'),
        ldevice=kwargs.get('ldevice'),
        rdevice=kwargs.get('rdevice'),
        reason_field=kwargs.get('reason_field', 'claim_reason'),
    )


def _is_blank(value):
    """A catalogue device id or serial number that cannot be a candidate."""
    return value is None or value == ''


def _as_decimal(value):
    try:
        return Decimal(text_type(value))
    except (InvalidOperation, ValueError):
        return None


def _numeric_identity(value):
    """Hashable numeric identity, or ``None`` when not a finite number.

    Integers and finite decimals recognise each other by exact numeric value,
    so an integer and a ``Decimal`` with the same value share an identity
    while adjacent values such as 9007199254740992 and
    ``Decimal('9007199254740993.00')`` stay apart. Booleans are excluded here
    and handled separately by the caller.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return ('n', Decimal(value))
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        return ('n', value)
    if isinstance(value, float):
        if value != value or value in (float('inf'), float('-inf')):
            return None
        decimal_value = _as_decimal(value)
        if decimal_value is None or not decimal_value.is_finite():
            return None
        return ('n', decimal_value)
    return None


def device_identity(value):
    """Identity used to recognise an exact device id on both sides."""
    numeric = _numeric_identity(value)
    if numeric is not None:
        return numeric
    if isinstance(value, bool):
        return ('b', value)
    if isinstance(value, str):
        return ('s', value)
    if isinstance(value, bytes):
        return ('bts', value)
    return ('o', value)


def serial_identity(value):
    """Identity of a legacy serial number.

    Strings match by their original text, numbers by exact numeric value;
    blank serial numbers never form a candidate.
    """
    if _is_blank(value):
        return None
    numeric = _numeric_identity(value)
    if numeric is not None:
        return numeric
    if isinstance(value, bool):
        return ('b', value)
    if isinstance(value, str):
        return ('s', value)
    if isinstance(value, bytes):
        return ('bts', value)
    return ('o', value)


class RoundClaimConfig(object):
    """Validated field layout for a whole-round claiming join."""

    def __init__(self, lhdr, rhdr, lkey, rkey, ldevice=None, rdevice=None,
                 reason_field='claim_reason'):
        self.lkey = list(asindices(lhdr, lkey))
        self.rkey = list(asindices(rhdr, rkey))
        if len(self.lkey) != 1 or len(self.rkey) != 1:
            raise ArgumentError(
                'round claiming requires a single serial number key field in '
                'each table'
            )
        self.lserial = self.lkey[0]
        self.rserial = self.rkey[0]

        self.ldevice = len(lhdr) - 1 if ldevice is None \
            else asindices(lhdr, ldevice)[0]
        self.rdevice = len(rhdr) - 1 if rdevice is None \
            else asindices(rhdr, rdevice)[0]

        if self.ldevice == self.lserial:
            raise ArgumentError(
                'the reading device id field must be distinct from the '
                'serial number field'
            )

        self.reason_field = reason_field
        # non-key catalogue fields, following the normal join convention
        self.rvind = [i for i in range(len(rhdr)) if i not in self.rkey]
        self.rgetv = rowgetter(*self.rvind)


class RoundClaimState(object):
    """Claiming bookkeeping for a single station/round."""

    def __init__(self, config):
        self.config = config
        # device identity -> every catalogue row carrying that device id
        self.device_rows = {}
        # serial identity -> {device identity: catalogue rows}
        self.serial_devices = {}
        # device identities occupied by exact claims
        self.taken = set()
        # readings that need the whole-round fallback resolution
        self.pending = []

    def add_catalogue_row(self, row):
        cfg = self.config
        device = row[cfg.rdevice] if cfg.rdevice < len(row) else None
        device_id = None if _is_blank(device) else device_identity(device)
        if device_id is not None:
            self.device_rows.setdefault(device_id, []).append(row)
        serial = row[cfg.rserial] if cfg.rserial < len(row) else None
        serial_id = serial_identity(serial)
        if serial_id is not None and device_id is not None:
            devices = self.serial_devices.setdefault(serial_id, {})
            devices.setdefault(device_id, []).append(row)

    def classify(self, reading):
        """Register one reading, deciding what can be settled immediately."""
        cfg = self.config
        row = reading['row']

        if cfg.ldevice < len(row):
            # the device id column is present on the reading
            device = row[cfg.ldevice]
            if device is None:
                reading['reason'] = REASON_EXPLICIT_NONE
                return
            device_id = device_identity(device)
            if device_id in self.device_rows:
                if device_id in self.taken:
                    reading['reason'] = REASON_DEVICE_TAKEN
                    return
                self.taken.add(device_id)
                reading['reason'] = CLAIMED
                reading['device_id'] = device_id
                reading['catalogue'] = list(self.device_rows[device_id])
                return
            # filled in but no exact match: fall back to the serial number

        serial = row[cfg.lserial] if cfg.lserial < len(row) else None
        reading['serial_id'] = serial_identity(serial)
        if reading['serial_id'] is None:
            reading['reason'] = REASON_NO_CANDIDATE
            return
        self.pending.append(reading)

    def resolve(self):
        """Resolve all fallback readings against the whole round."""
        options = {}
        eligible = []
        for reading in self.pending:
            devices = self.serial_devices.get(reading['serial_id'], {})
            available = tuple(d for d in devices if d not in self.taken)
            if not available:
                reading['reason'] = REASON_NO_CANDIDATE
                continue
            options[id(reading)] = available
            eligible.append(reading)

        if not eligible:
            return

        matching = _maximum_matching(eligible, options)
        forced = _forced_assignments(eligible, options, matching)

        for reading in eligible:
            reading_id = id(reading)
            if reading_id in forced:
                device_id = matching[reading_id]
                self.taken.add(device_id)
                reading['reason'] = CLAIMED
                reading['device_id'] = device_id
                reading['catalogue'] = list(
                    self.serial_devices[reading['serial_id']][device_id]
                )
            else:
                reading['reason'] = REASON_AMBIGUOUS


def _maximum_matching(eligible, options):
    """Maximum bipartite matching of readings to distinct devices.

    Returns a mapping of ``id(reading)`` to a device identity.  The augmenting
    search is iterative so rounds with more readings than the Python
    recursion limit still resolve.
    """
    paired_device = {}

    def augment(start):
        seen_devices = set()
        # each stack frame holds a reading and the devices left to try; the
        # parallel path records the (reading, device) edge taken to reach it
        stack = [(start, iter(options[start]))]
        path = []
        while stack:
            reading_id, choices = stack[-1]
            for device in choices:
                if device in seen_devices:
                    continue
                seen_devices.add(device)
                holder = paired_device.get(device)
                path.append((reading_id, device))
                if holder is None:
                    # augmenting path reached a free device: commit it
                    for matched_reading, matched_device in path:
                        paired_device[matched_device] = matched_reading
                    return True
                stack.append((holder, iter(options[holder])))
                break
            else:
                # every option from this reading failed: backtrack
                stack.pop()
                if path:
                    path.pop()
        return False

    for reading in eligible:
        augment(id(reading))

    return {reading_id: device
            for device, reading_id in paired_device.items()}


def _forced_assignments(eligible, options, matching):
    """Return the ids of readings pinned to one device in every maximum
    matching, using alternating-path analysis on a directed graph.

    Unmatched edges point from a reading to a device, matched edges from a
    device to a reading.  A matched edge is removable in another maximum
    matching when it lies on an alternating cycle, is reachable from an
    exposed reading, or its reading can reach an exposed device.
    """
    reading_ids = [id(reading) for reading in eligible]
    matched_readings = set(matching)

    def left_vertex(reading_id):
        return ('L', reading_id)

    def right_vertex(device):
        return ('R', device)

    graph = {}
    reverse_graph = {}

    def add_edge(source, target):
        graph.setdefault(source, set()).add(target)
        reverse_graph.setdefault(target, set()).add(source)
        graph.setdefault(target, set())
        reverse_graph.setdefault(source, set())

    for reading_id in reading_ids:
        add_edge(left_vertex(reading_id), left_vertex(reading_id))  # ensure node
        for device in options[reading_id]:
            if matching.get(reading_id) == device:
                add_edge(right_vertex(device), left_vertex(reading_id))
            else:
                add_edge(left_vertex(reading_id), right_vertex(device))

    exposed_readings = [left_vertex(reading_id)
                        for reading_id in reading_ids
                        if reading_id not in matched_readings]
    matched_devices = {matching[reading_id] for reading_id in matched_readings}
    exposed_devices = [right_vertex(device)
                       for reading_id in reading_ids
                       for device in options[reading_id]
                       if device not in matched_devices]

    reachable_from_exposed_reading = _reachable(graph, exposed_readings)
    can_reach_exposed_device = _reachable(reverse_graph, exposed_devices)
    components = _strong_components(graph)

    forced = set()
    for reading_id in matched_readings:
        device = matching[reading_id]
        left = left_vertex(reading_id)
        right = right_vertex(device)
        if components[left] == components[right]:
            continue
        if right in reachable_from_exposed_reading:
            continue
        if left in can_reach_exposed_device:
            continue
        forced.add(reading_id)
    return forced


def _reachable(graph, sources):
    seen = set()
    stack = list(sources)
    while stack:
        node = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        stack.extend(graph.get(node, ()))
    return seen


def _strong_components(graph):
    """Kosaraju's algorithm, iterative to avoid recursion depth limits."""
    visited = set()
    order = []
    for start in graph:
        if start in visited:
            continue
        stack = [(start, iter(graph[start]))]
        visited.add(start)
        while stack:
            node, neighbours = stack[-1]
            advanced = False
            for neighbour in neighbours:
                if neighbour not in visited:
                    visited.add(neighbour)
                    stack.append((neighbour, iter(graph[neighbour])))
                    advanced = True
                    break
            if not advanced:
                order.append(node)
                stack.pop()

    reverse_graph = {}
    for source, targets in graph.items():
        reverse_graph.setdefault(source, set())
        for target in targets:
            reverse_graph.setdefault(target, set()).add(source)

    components = {}
    component_id = 0
    for start in reversed(order):
        if start in components:
            continue
        stack = [start]
        components[start] = component_id
        while stack:
            node = stack.pop()
            for neighbour in reverse_graph.get(node, ()):
                if neighbour not in components:
                    components[neighbour] = component_id
                    stack.append(neighbour)
        component_id += 1
    return components


def iter_round_claims(catalogue_rows, reading_rows, config,
                      rgroup_getter, lgroup_getter):
    """Merge station/round groups from two sorted row iterators.

    Both iterators must yield data rows (headers removed) ordered by their
    station/round group key.  For each reading group the matching catalogue
    group is located, claimed within the round, and one result dict per
    reading is yielded in reading order.  Only the current station/round is
    held in memory.
    """
    catalogue_groups = _groupby(catalogue_rows, rgroup_getter)
    reading_groups = _groupby(reading_rows, lgroup_getter)

    cat_key, cat_group = next(catalogue_groups, (None, None))
    read_key, read_group = next(reading_groups, (None, None))
    if read_group is None:
        return

    while read_group is not None:
        read_cmp = Comparable(read_key)
        if cat_group is None or read_cmp < Comparable(cat_key):
            # no catalogue for this station/round
            state = RoundClaimState(config)
            for item in _resolve_group(state, read_group):
                yield item
            read_key, read_group = next(reading_groups, (None, None))
        elif read_cmp > Comparable(cat_key):
            # catalogue group with no readings
            cat_key, cat_group = next(catalogue_groups, (None, None))
        else:
            state = RoundClaimState(config)
            for row in cat_group:
                state.add_catalogue_row(row)
            for item in _resolve_group(state, read_group):
                yield item
            read_key, read_group = next(reading_groups, (None, None))
            cat_key, cat_group = next(catalogue_groups, (None, None))


def iter_round_claims_hash(catalogue_rows, reading_rows, config,
                           rgroup_getter, lgroup_getter):
    """Claiming driver for unsorted, possibly interleaved input.

    Rows are gathered into station/round buckets (one catalogue state and one
    reading list per group), then each group is resolved independently in the
    order in which its readings first appear.
    """
    states = {}
    reading_groups = {}
    group_order = []

    for row in catalogue_rows:
        group = rgroup_getter(row)
        state = states.get(group)
        if state is None:
            state = RoundClaimState(config)
            states[group] = state
        state.add_catalogue_row(row)

    for row in reading_rows:
        group = lgroup_getter(row)
        readings = reading_groups.get(group)
        if readings is None:
            readings = []
            reading_groups[group] = readings
            group_order.append(group)
            states.setdefault(group, RoundClaimState(config))
        readings.append(row)

    for group in group_order:
        for item in _resolve_group(states[group], reading_groups[group]):
            yield item


def _groupby(rows, getter):
    """Wrap ``itertools.groupby`` materialising each group as a list."""
    for key, group in itertools.groupby(rows, key=getter):
        yield key, list(group)


def _single_group(row):
    """Group key used when no station/round fields are configured."""
    return ()


def _resolve_group(state, read_group):
    readings = []
    for row in read_group:
        reading = {'row': row, 'reason': None, 'device_id': None,
                   'catalogue': None, 'serial_id': None}
        state.classify(reading)
        readings.append(reading)
    state.resolve()
    for reading in readings:
        yield reading


class RoundClaimJoinView(Table):
    """Shared engine behind the round-claiming variants of the four joins.

    ``outer`` selects inner (``False``) or left (``True``) semantics and
    ``use_hash`` selects the hash or external-sort execution strategy.  Both
    source tables are opened exactly once per iteration.
    """

    def __init__(self, left, right, lkey, rkey, outer, use_hash, missing=None,
                 lprefix=None, rprefix=None,
                 roundkey=None, lroundkey=None, rroundkey=None,
                 ldevice=None, rdevice=None, reason_field='claim_reason',
                 buffersize=None, tempdir=None, cache=True):
        from petl.transform.sorts import sort
        self.lkey = lkey
        self.rkey = rkey
        self.outer = outer
        self.use_hash = use_hash
        self.missing = missing
        self.lprefix = lprefix
        self.rprefix = rprefix
        if roundkey is not None:
            lroundkey = rroundkey = roundkey
        if (lroundkey is None) != (rroundkey is None):
            raise ArgumentError(
                'round claiming requires roundkey, or both lroundkey and '
                'rroundkey'
            )
        self.lroundkey = lroundkey
        self.rroundkey = rroundkey
        self.ldevice = ldevice
        self.rdevice = rdevice
        self.reason_field = reason_field
        self.buffersize = buffersize
        self.tempdir = tempdir

        # short rows must reach claiming unchanged, so the sources are not
        # squared up here; field indices are resolved during the single pass
        self.left = left
        self.right = right
        if not use_hash and lroundkey is not None:
            self.left = sort(left, lroundkey, buffersize=buffersize,
                             tempdir=tempdir, cache=cache)
            self.right = sort(right, rroundkey, buffersize=buffersize,
                              tempdir=tempdir, cache=cache)

    def __iter__(self):
        return self._iter_round_claim()

    def _iter_round_claim(self):
        import operator
        from petl.util.base import asindices
        lit = iter(self.left)
        rit = iter(self.right)
        lhdr = next(lit)
        rhdr = next(rit)

        lkind = asindices(lhdr, self.lkey)
        rkind = asindices(rhdr, self.rkey)
        if self.lroundkey is None:
            lgind = rgind = None
        else:
            lgind = asindices(lhdr, self.lroundkey)
            rgind = asindices(rhdr, self.rroundkey)
        config = RoundClaimConfig(
            lhdr, rhdr, lkind, rkind, ldevice=self.ldevice,
            rdevice=self.rdevice, reason_field=self.reason_field)

        outhdr = self._output_header(lhdr, rhdr, config)
        yield tuple(outhdr)

        if lgind is None:
            lgroup_getter = rgroup_getter = _single_group
        else:
            lgroup_getter = operator.itemgetter(*lgind)
            rgroup_getter = operator.itemgetter(*rgind)
        if self.use_hash or lgind is None:
            results = iter_round_claims_hash(
                rit, lit, config, rgroup_getter, lgroup_getter)
        else:
            results = iter_round_claims(
                rit, lit, config, rgroup_getter, lgroup_getter)

        rgetv = config.rgetv
        width_right = len(config.rvind)
        width_left = len(lhdr)
        for reading in results:
            # pad short readings only for output; classification saw the row
            # unchanged so a missing final column stays distinct from an
            # explicit None
            lrow = list(reading['row'])
            if len(lrow) < width_left:
                lrow.extend([self.missing] * (width_left - len(lrow)))
            reason = reading['reason']
            if reason == CLAIMED:
                for rrow in reading['catalogue']:
                    outrow = list(lrow)
                    outrow.extend(rgetv(rrow))
                    outrow.append(reason)
                    yield tuple(outrow)
            elif self.outer:
                outrow = list(lrow)
                outrow.extend([self.missing] * width_right)
                outrow.append(reason)
                yield tuple(outrow)

    def _output_header(self, lhdr, rhdr, config):
        if self.lprefix is None:
            outhdr = list(lhdr)
        else:
            outhdr = [text_type(self.lprefix) + text_type(f) for f in lhdr]
        right_fields = config.rgetv(rhdr)
        if self.rprefix is None:
            outhdr.extend(right_fields)
        else:
            outhdr.extend([text_type(self.rprefix) + text_type(f)
                           for f in right_fields])
        outhdr.append(config.reason_field)
        return outhdr
