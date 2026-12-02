#!/usr/bin/env python

import json
import os

from .items import PropBytes, PropStrings, PropWords, Property


HEADER_SOURCE = 'header'
TREE_SOURCE = 'tree'

DISABLED_STATUSES = ('disabled', 'fail', 'fail-sss')


MAX_CELLS = 2


def _prop_words(prop):
    if prop is None:
        return None
    if isinstance(prop, PropWords):
        return list(prop.data)
    if isinstance(prop, PropBytes):
        data = bytearray(prop.data)
        if len(data) % 4:
            return None
        words = []
        for index in range(0, len(data), 4):
            words.append(int.from_bytes(data[index:index + 4], 'big'))
        return words
    return None


def _prop_int(prop):
    words = _prop_words(prop)
    if not words:
        return None
    return words[0]


def _prop_string(prop):
    if isinstance(prop, PropStrings):
        return prop.value
    return None


def _is_empty_property(prop):
    if prop is None:
        return False
    if isinstance(prop, Property) and not isinstance(prop, (PropBytes, PropWords, PropStrings)):
        return True
    data = getattr(prop, 'data', None)
    return data is not None and len(data) == 0


def _cells_to_int(cells):
    value = 0
    for cell in cells:
        value = (value << 32) | (int(cell) & 0xFFFFFFFF)
    return value


def _node_path(path, node):
    if node.name == '/':
        return '/'
    return '{}/{}'.format(path.rstrip('/'), node.name)


def _iter_nodes(node, path='/'):
    yield node, _node_path(path, node)
    for child in node.nodes:
        yield from _iter_nodes(child, _node_path(path, node))


class Reservation:
    """A single declared reservation range and its original evidence."""

    def __init__(self, source, start, size, entry_index=None, node_path=None,
                 reg_index=None, reg_count=None, name=None, flags=(),
                 status=None, compatible=None, accepted=True, reason=None,
                 address_cells=None, size_cells=None):
        self.source = source
        self.start = int(start)
        self.size = int(size)
        self.entry_index = entry_index
        self.node_path = node_path
        self.reg_index = reg_index
        self.reg_count = reg_count
        self.name = name
        self.flags = tuple(sorted(flags))
        self.status = status
        self.compatible = compatible
        self.accepted = bool(accepted)
        self.reason = reason
        self.address_cells = address_cells
        self.size_cells = size_cells

    @property
    def end(self):
        return self.start + self.size

    @property
    def disabled(self):
        return self.status in DISABLED_STATUSES

    @property
    def evidence_only(self):
        return self.disabled

    @property
    def active(self):
        return self.accepted and not self.disabled and self.size > 0

    @property
    def uid(self):
        if self.source == HEADER_SOURCE:
            return 'header[{}]'.format(self.entry_index)
        return 'tree:{}:reg[{}]'.format(self.node_path, self.reg_index)

    @property
    def ordinal(self):
        """One-based occurrence number within its source."""
        if self.source == HEADER_SOURCE:
            return self.entry_index + 1
        return self.reg_index + 1

    @property
    def label(self):
        if self.source == HEADER_SOURCE:
            return 'memreserve[{}]'.format(self.ordinal)
        return '{} reg[{}]'.format(self.node_path, self.ordinal)

    def covers(self, address):
        return self.start <= address < self.end

    def intersects(self, start, end):
        return self.start < end and start < self.end

    def to_dict(self):
        result = {
            'uid': self.uid,
            'ordinal': self.ordinal,
            'source': self.source,
            'label': self.label,
            'start': self.start,
            'end': self.end,
            'size': self.size,
            'active': self.active,
            'evidence_only': self.evidence_only,
            'accepted': self.accepted,
            'flags': list(self.flags),
            'status': self.status,
        }
        if self.source == HEADER_SOURCE:
            result['entry_index'] = self.entry_index
        else:
            result.update({
                'node': self.node_path,
                'reg_index': self.reg_index,
                'reg_count': self.reg_count,
                'name': self.name,
                'compatible': self.compatible,
                'address_cells': self.address_cells,
                'size_cells': self.size_cells,
            })
        if self.reason:
            result['reason'] = self.reason
        return result


class EvidenceSegment:
    """A maximal interval whose covering declaration set is unchanged."""

    def __init__(self, start, end, evidence):
        self.start = start
        self.end = end
        self.evidence = tuple(evidence)
        tree_evidence = [item for item in self.evidence if item.source == TREE_SOURCE]
        self.has_no_map = any('no-map' in item.flags for item in tree_evidence)
        self.has_reusable = any('reusable' in item.flags for item in tree_evidence)
        self.pending_review = self.has_no_map and self.has_reusable

    @property
    def size(self):
        return self.end - self.start

    @property
    def uids(self):
        return [item.uid for item in self.evidence]

    @property
    def sources(self):
        return sorted({item.source for item in self.evidence})

    @property
    def origin(self):
        sources = set(self.sources)
        if sources == {HEADER_SOURCE, TREE_SOURCE}:
            return 'both'
        if sources == {HEADER_SOURCE}:
            return HEADER_SOURCE
        if sources == {TREE_SOURCE}:
            return TREE_SOURCE
        return 'none'

    def to_dict(self):
        return {
            'start': self.start,
            'end': self.end,
            'size': self.size,
            'origin': self.origin,
            'evidence': self.uids,
            'sources': self.sources,
            'flags': sorted({flag for item in self.evidence for flag in item.flags}),
            'pending_review': self.pending_review,
        }


def _union_size(declarations):
    ranges = sorted((item.start, item.end) for item in declarations if item.active)
    if not ranges:
        return 0
    total = 0
    current_start, current_end = ranges[0]
    for start, end in ranges[1:]:
        if start > current_end:
            total += current_end - current_start
            current_start, current_end = start, end
        elif end > current_end:
            current_end = end
    total += current_end - current_start
    return total


class ReservationAudit:
    """Cross-check of memreserve entries and reserved-memory child nodes."""

    def __init__(self, fdt_obj):
        self.fdt = fdt_obj
        self.declarations = []
        self.skipped = []
        self.issues = []
        self._read_header_entries()
        self._read_tree_entries()
        self.segments = self._build_segments()
        self.total_bytes = _union_size(self.declarations)
        self.header_bytes = _union_size(
            [item for item in self.declarations if item.source == HEADER_SOURCE])
        self.tree_bytes = _union_size(
            [item for item in self.declarations if item.source == TREE_SOURCE])
        self.longest_segment = max(self.segments, key=lambda item: item.size) \
            if self.segments else None

    def _read_header_entries(self):
        for index, entry in enumerate(getattr(self.fdt, 'entries', [])):
            self.declarations.append(Reservation(
                HEADER_SOURCE,
                entry['address'],
                entry['size'],
                entry_index=index))

    def _read_tree_entries(self):
        for node, path in _iter_nodes(self.fdt.root):
            if node.name.split('@')[0] != 'reserved-memory':
                continue
            self._read_reserved_memory_node(node, path)

    def _cell_count(self, node, name, default):
        prop = node.get_property(name)
        if prop is not None:
            value = _prop_int(prop)
            if value is not None and 1 <= value <= MAX_CELLS:
                return value
            self.issues.append('{} has unsupported {}={}'.format(node.name, name, value))
        prop = self.fdt.root.get_property(name)
        if prop is not None:
            value = _prop_int(prop)
            if value is not None and 1 <= value <= MAX_CELLS:
                return value
            self.issues.append('root has unsupported {}={}'.format(name, value))
        self.issues.append('{} missing {}, using {}'.format(node.name, name, default))
        return default

    def _read_reserved_memory_node(self, node, path):
        address_cells = self._cell_count(node, '#address-cells', 2)
        size_cells = self._cell_count(node, '#size-cells', 1)
        ranges = node.get_property('ranges')
        if ranges is None:
            self.issues.append('{} has no ranges property'.format(path))
            return
        if not _is_empty_property(ranges):
            self.issues.append('{} ranges is not an explicit empty value'.format(path))
            return

        for child in node.nodes:
            child_path = _node_path(path, child)
            self._read_tree_child(child, child_path, address_cells, size_cells)

    def _read_tree_child(self, node, path, address_cells, size_cells):
        status = _prop_string(node.get_property('status'))
        flags = []
        if node.get_property('no-map') is not None:
            flags.append('no-map')
        if node.get_property('reusable') is not None:
            flags.append('reusable')
        compatible = _prop_string(node.get_property('compatible'))

        reg = node.get_property('reg')
        if reg is None:
            self.skipped.append({
                'node': path,
                'reason': 'no reg property; direct physical address only',
            })
            return

        words = _prop_words(reg)
        cell_count = address_cells + size_cells
        if not words or len(words) % cell_count:
            self.skipped.append({
                'node': path,
                'reason': 'reg width does not match {}+{} cells'.format(
                    address_cells, size_cells),
            })
            return

        reg_count = len(words) // cell_count
        for reg_index in range(reg_count):
            offset = reg_index * cell_count
            start = _cells_to_int(words[offset:offset + address_cells])
            size = _cells_to_int(words[offset + address_cells:offset + cell_count])
            self.declarations.append(Reservation(
                TREE_SOURCE,
                start,
                size,
                node_path=path,
                reg_index=reg_index,
                reg_count=reg_count,
                name=node.name,
                flags=flags,
                status=status,
                compatible=compatible,
                address_cells=address_cells,
                size_cells=size_cells))

    def _build_segments(self):
        active = [item for item in self.declarations if item.active]
        if not active:
            return []
        points = sorted({item.start for item in active} | {item.end for item in active})
        segments = []
        for index in range(len(points) - 1):
            start = points[index]
            end = points[index + 1]
            if start == end:
                continue
            covering = [item for item in active if item.start <= start and end <= item.end]
            if not covering:
                continue
            covering.sort(key=lambda item: (item.start, item.uid))
            evidence = list(covering)
            if segments and segments[-1].end == start \
                    and segments[-1].uids == [item.uid for item in evidence]:
                segments[-1].end = end
            else:
                segments.append(EvidenceSegment(start, end, evidence))
        return segments

    def lookup(self, address):
        """Return every declaration covering address, one row per declaration."""
        address = int(address)
        result = [item for item in self.declarations
                  if item.accepted and item.covers(address)]
        result.sort(key=lambda item: (item.start, item.source, item.uid))
        return result

    def lookup_origin(self, address):
        """Return 'header', 'tree', 'both' or 'none' for an address."""
        sources = {item.source for item in self.lookup(address)}
        if sources == {HEADER_SOURCE, TREE_SOURCE}:
            return 'both'
        if sources == {HEADER_SOURCE}:
            return HEADER_SOURCE
        if sources == {TREE_SOURCE}:
            return TREE_SOURCE
        return 'none'

    def check_address(self, address):
        """Alias for lookup(address)."""
        return self.lookup(address)

    def lookup_range(self, start, size=None, end=None):
        """Return every declaration intersecting a half-open query range."""
        start = int(start)
        if size is not None:
            end = start + int(size)
        elif end is None:
            end = start + 1
        else:
            end = int(end)
        if end <= start:
            return []
        result = [item for item in self.declarations
                  if item.accepted and item.intersects(start, end)]
        result.sort(key=lambda item: (item.start, item.source, item.uid))
        return result

    def lookup_exact(self, start, size):
        """Return declarations with exactly the same start and size."""
        return [item for item in self.declarations
                if item.accepted and item.start == int(start) and item.size == int(size)]

    def segment_at(self, address):
        address = int(address)
        for segment in self.segments:
            if segment.start <= address < segment.end:
                return segment
        return None

    @property
    def pending_review(self):
        return [segment for segment in self.segments if segment.pending_review]

    def to_dict(self, addresses=None):
        result = {
            'declarations': [item.to_dict() for item in self.declarations],
            'skipped': list(self.skipped),
            'issues': list(self.issues),
            'segments': [item.to_dict() for item in self.segments],
            'pending_review': [item.to_dict() for item in self.pending_review],
            'totals': {
                'total_bytes': self.total_bytes,
                'header_bytes': self.header_bytes,
                'tree_bytes': self.tree_bytes,
            },
            'longest_segment': self.longest_segment.to_dict()
                if self.longest_segment is not None else None,
        }
        if addresses is not None:
            result['lookups'] = []
            for address in addresses:
                matches = self.lookup(address)
                result['lookups'].append({
                    'address': int(address),
                    'origin': self.lookup_origin(address),
                    'declarations': [item.to_dict() for item in matches],
                })
        return result

    def to_json(self, addresses=None, indent=2):
        return json.dumps(self.to_dict(addresses), indent=indent, sort_keys=True)

    def to_text(self, addresses=None):
        lines = ['Reservation cross-check report']
        lines.append('Declarations:')
        if not self.declarations:
            lines.append('  (none)')
        for item in self.declarations:
            state = 'active'
            if item.evidence_only:
                state = 'evidence-only'
            elif not item.active:
                state = 'zero-length'
            flags = ','.join(item.flags) if item.flags else '-'
            lines.append('  {:<18} [{:#x}, {:#x}) size={:#x} flags={} status={} {}'.format(
                item.uid, item.start, item.end, item.size, flags,
                item.status if item.status else '-', state))
        if self.skipped:
            lines.append('Skipped tree declarations:')
            for item in self.skipped:
                lines.append('  {}: {}'.format(item['node'], item['reason']))
        if self.issues:
            lines.append('Issues:')
            for item in self.issues:
                lines.append('  {}'.format(item))
        lines.append('Evidence segments between change points:')
        if not self.segments:
            lines.append('  (none)')
        for segment in self.segments:
            lines.append('  [{:#x}, {:#x}) size={} origin={} evidence={}{}'.format(
                segment.start, segment.end, segment.size, segment.origin,
                ','.join(segment.uids) if segment.uids else '-',
                ' pending-review' if segment.pending_review else ''))
        lines.append('Pending review (no-map vs reusable):')
        if not self.pending_review:
            lines.append('  (none)')
        for segment in self.pending_review:
            lines.append('  [{:#x}, {:#x}) size={} evidence={}'.format(
                segment.start, segment.end, segment.size, ','.join(segment.uids)))
        lines.append('Totals:')
        lines.append('  unique active bytes: {} ({:#x})'.format(
            self.total_bytes, self.total_bytes))
        lines.append('  header unique bytes: {} ({:#x})'.format(
            self.header_bytes, self.header_bytes))
        lines.append('  tree unique bytes: {} ({:#x})'.format(
            self.tree_bytes, self.tree_bytes))
        lines.append('Longest same-evidence segment:')
        if self.longest_segment is None:
            lines.append('  (none)')
        else:
            segment = self.longest_segment
            lines.append('  [{:#x}, {:#x}) size={} origin={} evidence={}'.format(
                segment.start, segment.end, segment.size, segment.origin,
                ','.join(segment.uids) if segment.uids else '-'))
        if addresses is not None:
            lines.append('Address lookups:')
            for address in addresses:
                lines.append('  address {:#x}: {}'.format(
                    int(address), self.lookup_origin(address)))
                matches = self.lookup(address)
                if not matches:
                    lines.append('    (none)')
                for item in matches:
                    lines.append('    {} {:<5} [{:#x}, {:#x}) flags={} status={}'.format(
                        item.uid, item.source, item.start, item.end,
                        ','.join(item.flags) if item.flags else '-',
                        item.status if item.status else '-'))
        return '\n'.join(lines) + '\n'

    def write(self, path, addresses=None, as_json=False):
        mode = 'w'
        content = self.to_json(addresses) + '\n' if as_json else self.to_text(addresses)
        with open(path, mode) as stream:
            stream.write(content)
        return path


def _load_source(source):
    from . import FDT, parse_dtb, parse_dts

    if isinstance(source, FDT):
        return source

    if isinstance(source, (bytes, bytearray)):
        return parse_dtb(bytes(source))

    if hasattr(source, 'read'):
        data = source.read()
        if isinstance(data, str):
            return parse_dts(data)
        return parse_dtb(data)

    if isinstance(source, str):
        if os.path.exists(source):
            with open(source, 'rb') as stream:
                data = stream.read()
            if source.lower().endswith('.dts'):
                return parse_dts(data.decode('utf-8'), os.path.dirname(source))
            return parse_dtb(data)
        stripped = source.lstrip()
        if stripped.startswith('/dts-v1/') or stripped.startswith('/memreserve/') \
                or stripped.startswith('/ {'):
            return parse_dts(source)
        raise ValueError('File does not exist: {}'.format(source))

    raise TypeError('Unsupported reservation audit source: {!r}'.format(type(source)))


def audit_reservations(source):
    """Build a reservation audit from an FDT, DTB bytes, DTS text or file path."""
    return ReservationAudit(_load_source(source))


def audit(source):
    return audit_reservations(source)


def reservation_report(source, addresses=None, as_json=False):
    result = audit_reservations(source)
    return result.to_json(addresses) if as_json else result.to_text(addresses)
