"""Cost-aware byte-range equality planning for read-only HDFS verification.

The planner works from signed, half-open byte intervals.  A certificate only
relates the exact bytes it covers; overlapping certificates are combined through
an exact byte-equivalence closure instead of treating an entire overlapping
range as equivalent.  The resulting plan is a minimum-cost set of HDFS read
requests under a per-request fixed charge plus the number of bytes read.
"""

from __future__ import annotations

from collections import defaultdict, namedtuple
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import posixpath
import sys


__all__ = [
    'PlanningError',
    'EvidenceConflict',
    'PlanIncomplete',
    'Source',
    'ByteRange',
    'EqualityCertificate',
    'SignedValue',
    'EqualityQuery',
    'ReadCost',
    'ReadRequest',
    'ReadPlan',
    'QueryAnalysis',
    'PositionComparison',
    'QueryVerification',
    'VerificationReport',
    'VerificationModel',
    'build_model',
    'plan_ranges',
    'plan_equality_checks',
    'execute_plan',
    'verify_plan',
    'verify_ranges',
    'snapshot_read_path',
]


STATE_LENGTH_MISMATCH = 'length_mismatch'
STATE_CERTIFIED_EQUAL = 'certified_equal'
STATE_KNOWN_EQUAL = 'known_equal'
STATE_KNOWN_UNEQUAL = 'known_unequal'
STATE_NEEDS_DATA = 'needs_data'

STATUS_CERTIFICATE = 'certificate'
STATUS_KNOWN_VALUE = 'known_value'
STATUS_READ_DATA = 'read_data'
STATUS_VERIFIED_EQUAL = 'verified_equal'
STATUS_VERIFIED_UNEQUAL = 'verified_unequal'
STATUS_LENGTH_MISMATCH = 'length_mismatch'


class PlanningError(ValueError):
    """Raised when a verification request or plan is invalid."""


class EvidenceConflict(PlanningError):
    """Raised when read data contradicts a signed equivalence or value."""


class PlanIncomplete(PlanningError):
    """Raised when a plan does not obtain enough evidence to answer a query."""


def _integer(value: Any, name: str, minimum: Optional[int] = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PlanningError('%s must be an integer, got %r.' % (name, value))
    if minimum is not None and value < minimum:
        raise PlanningError('%s must be >= %s, got %r.' % (name, minimum, value))
    return value


def _bytes_value(value: Any, name: str) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, memoryview):
        return value.tobytes()
    raise PlanningError('%s must be bytes-like, got %r.' % (name, type(value).__name__))


def snapshot_read_path(path: str, snapshot: str, snapshot_root: Optional[str] = None,
                       read_path: Optional[str] = None) -> str:
    """Return the HDFS path containing the data from a fixed snapshot."""
    if read_path:
        return read_path
    if '/.snapshot/' in path or not snapshot:
        return path
    if snapshot_root:
        root = snapshot_root.rstrip('/')
        if path == root:
            relative = ''
        elif path.startswith(root + '/'):
            relative = path[len(root) + 1:]
        elif posixpath.isabs(path):
            relative = path.lstrip('/')
        else:
            relative = path
        if relative:
            return posixpath.join(root, '.snapshot', str(snapshot), relative)
        return posixpath.join(root, '.snapshot', str(snapshot))

    parent = posixpath.dirname(path) or '/'
    name = posixpath.basename(path)
    return posixpath.join(parent, '.snapshot', str(snapshot), name)


class Source(object):
    """A registered fixed-snapshot HDFS source.

    ``snapshot`` and ``path`` identify the registered generation.  The optional
    ``snapshot_root`` is the snapshottable directory; when omitted, the snapshot
    directory is assumed to be the sibling ``.snapshot/<snapshot>`` of the
    file's parent.  ``read_path`` may be supplied for an explicit snapshot
    location.
    """

    __slots__ = ('snapshot', 'path', 'snapshot_root', 'read_path_override', 'label')

    def __init__(self, snapshot: Any, path: str, snapshot_root: Optional[str] = None,
                 read_path: Optional[str] = None, label: Optional[str] = None):
        if not isinstance(path, str) or not path:
            raise PlanningError('Source path must be a non-empty string.')
        self.snapshot = '' if snapshot is None else str(snapshot)
        self.path = path
        self.snapshot_root = snapshot_root
        self.read_path_override = read_path
        self.label = label
        if not self.snapshot and not self.read_path_override and '/.snapshot/' not in path:
            raise PlanningError(
                'Source %r must reference a registered fixed snapshot, explicit '
                'snapshot read path, or a /.snapshot/ path.' % path
            )

    @classmethod
    def coerce(cls, value: Any) -> 'Source':
        if isinstance(value, Source):
            return value
        if isinstance(value, Mapping):
            source = value.get('source')
            if isinstance(source, Source):
                return source
            return cls(
                snapshot=value.get('snapshot', value.get('snapshot_id', '')),
                path=value['path'],
                snapshot_root=value.get('snapshot_root'),
                read_path=value.get('read_path', value.get('hdfs_path')),
                label=value.get('label'),
            )
        if isinstance(value, (tuple, list)):
            if len(value) == 2:
                return cls(value[0], value[1])
            if len(value) == 3:
                return cls(value[0], value[1], value[2])
        raise PlanningError('Invalid source: %r.' % (value,))

    @property
    def key(self) -> Tuple[str, str]:
        return self.snapshot, self.path

    def read_path(self) -> str:
        return snapshot_read_path(
            self.path,
            self.snapshot,
            snapshot_root=self.snapshot_root,
            read_path=self.read_path_override,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            'snapshot': self.snapshot,
            'path': self.path,
            'snapshot_root': self.snapshot_root,
            'read_path': self.read_path(),
            'label': self.label,
        }

    def __eq__(self, other: Any) -> bool:
        return isinstance(other, Source) and self.key == other.key

    def __hash__(self) -> int:
        return hash(self.key)

    def __repr__(self) -> str:
        return 'Source(snapshot=%r, path=%r)' % (self.snapshot, self.path)


class ByteRange(object):
    """A half-open byte interval ``[start, end)`` on a fixed source."""

    __slots__ = ('source', 'start', 'end', 'label')

    def __init__(self, source: Any, start: int, end: int, label: Optional[str] = None):
        self.source = Source.coerce(source)
        self.start = _integer(start, 'start', minimum=0)
        self.end = _integer(end, 'end', minimum=self.start)
        self.label = label

    @classmethod
    def coerce(cls, value: Any) -> 'ByteRange':
        if isinstance(value, ByteRange):
            return value
        if isinstance(value, Mapping):
            source = value.get('source')
            if source is None:
                source = Source.coerce({
                    'snapshot': value.get('snapshot', value.get('snapshot_id', '')),
                    'path': value.get('path'),
                    'snapshot_root': value.get('snapshot_root'),
                    'read_path': value.get('read_path', value.get('hdfs_path')),
                })
            start = value.get('start', value.get('offset'))
            if start is None:
                raise PlanningError('Byte range requires start/offset.')
            end = value.get('end')
            if end is None:
                length = value.get('length')
                if length is None:
                    raise PlanningError('Byte range requires end or length.')
                end = start + _integer(length, 'length', minimum=0)
            return cls(source, start, end, value.get('label'))
        if isinstance(value, (tuple, list)):
            if len(value) == 3:
                return cls(value[0], value[1], value[2])
            if len(value) == 4:
                return cls(Source(value[0], value[1]), value[2], value[3])
        raise PlanningError('Invalid byte range: %r.' % (value,))

    @property
    def length(self) -> int:
        return self.end - self.start

    def contains(self, offset: int) -> bool:
        return self.start <= offset < self.end

    def to_dict(self) -> Dict[str, Any]:
        return {
            'source': self.source.to_dict(),
            'start': self.start,
            'end': self.end,
            'length': self.length,
            'label': self.label,
        }

    def __repr__(self) -> str:
        return 'ByteRange(%r, %d, %d)' % (self.source, self.start, self.end)


class EqualityCertificate(object):
    """A signed exact equality between two equal-length half-open ranges."""

    __slots__ = ('left', 'right', 'certificate_id', 'signature')

    def __init__(self, left: Any, right: Any, certificate_id: Optional[str] = None,
                 signature: Optional[str] = None):
        self.left = ByteRange.coerce(left)
        self.right = ByteRange.coerce(right)
        if self.left.length != self.right.length:
            raise PlanningError(
                'Certificate ranges must have equal length: %d != %d.'
                % (self.left.length, self.right.length)
            )
        self.certificate_id = certificate_id
        self.signature = signature

    @classmethod
    def coerce(cls, value: Any) -> 'EqualityCertificate':
        if isinstance(value, EqualityCertificate):
            return value
        if isinstance(value, Mapping):
            left = value.get('left') or value.get('a') or value.get('source_left')
            right = value.get('right') or value.get('b') or value.get('source_right')
            if left is None or right is None:
                raise PlanningError('Invalid equality certificate: %r.' % (value,))
            return cls(left, right, value.get('certificate_id', value.get('id')),
                       value.get('signature'))
        if isinstance(value, (tuple, list)) and len(value) == 2:
            return cls(value[0], value[1])
        raise PlanningError('Invalid equality certificate: %r.' % (value,))

    def to_dict(self) -> Dict[str, Any]:
        return {
            'left': self.left.to_dict(),
            'right': self.right.to_dict(),
            'certificate_id': self.certificate_id,
            'signature': self.signature,
        }


class SignedValue(object):
    """An interval whose exact bytes have already been read and signed."""

    __slots__ = ('range', 'data', 'signature')

    def __init__(self, range: Any, data: bytes, signature: Optional[str] = None):
        self.range = ByteRange.coerce(range)
        self.data = _bytes_value(data, 'data')
        if len(self.data) != self.range.length:
            raise PlanningError(
                'Signed value length %d does not match range length %d.'
                % (len(self.data), self.range.length)
            )
        self.signature = signature

    @classmethod
    def coerce(cls, value: Any) -> 'SignedValue':
        if isinstance(value, SignedValue):
            return value
        if isinstance(value, Mapping):
            range_value = value.get('range') or value.get('interval')
            data = value.get('data', value.get('value'))
            if range_value is None or data is None:
                raise PlanningError('Invalid signed value: %r.' % (value,))
            return cls(range_value, data, value.get('signature'))
        if isinstance(value, (tuple, list)) and len(value) == 2:
            return cls(value[0], value[1])
        raise PlanningError('Invalid signed value: %r.' % (value,))


class EqualityQuery(object):
    """One batch question asking whether two equal-length ranges are equal."""

    __slots__ = ('query_id', 'left', 'right')

    def __init__(self, query_id: str, left: Any, right: Any):
        if query_id is None:
            raise PlanningError('Query id is required.')
        self.query_id = str(query_id)
        self.left = ByteRange.coerce(left)
        self.right = ByteRange.coerce(right)

    @classmethod
    def coerce(cls, value: Any) -> 'EqualityQuery':
        if isinstance(value, EqualityQuery):
            return value
        if isinstance(value, Mapping):
            query_id = value.get('query_id', value.get('id', 'query'))
            left = value.get('left') or value.get('a') or value.get('range_left')
            right = value.get('right') or value.get('b') or value.get('range_right')
            if left is None or right is None:
                raise PlanningError('Invalid equality query: %r.' % (value,))
            return cls(query_id, left, right)
        if isinstance(value, (tuple, list)):
            if len(value) == 3:
                return cls(value[0], value[1], value[2])
            if len(value) == 2:
                return cls('query-%d' % (id(value),), value[0], value[1])
        raise PlanningError('Invalid equality query: %r.' % (value,))

    def to_dict(self) -> Dict[str, Any]:
        return {
            'query_id': self.query_id,
            'left': self.left.to_dict(),
            'right': self.right.to_dict(),
        }


class ReadCost(object):
    """Cost of one request: fixed overhead plus charged bytes."""

    __slots__ = ('fixed_overhead', 'byte_cost')

    def __init__(self, fixed_overhead: int = 1, byte_cost: int = 1):
        self.fixed_overhead = _integer(fixed_overhead, 'fixed_overhead', minimum=0)
        self.byte_cost = _integer(byte_cost, 'byte_cost', minimum=0)

    def request_cost(self, length: int) -> int:
        return self.fixed_overhead + self.byte_cost * _integer(length, 'length', minimum=0)

    def to_dict(self) -> Dict[str, int]:
        return {'fixed_overhead': self.fixed_overhead, 'byte_cost': self.byte_cost}


class ReadRequest(object):
    """A single contiguous byte read against one registered snapshot source."""

    __slots__ = ('request_id', 'source', 'offset', 'length', 'cost', 'basis')

    def __init__(self, source: Source, offset: int, length: int, cost: int,
                 request_id: Optional[str] = None, basis: Sequence[str] = ()):
        self.request_id = request_id
        self.source = source
        self.offset = _integer(offset, 'offset', minimum=0)
        self.length = _integer(length, 'length', minimum=1)
        self.cost = _integer(cost, 'cost', minimum=0)
        self.basis = tuple(basis)

    @property
    def end(self) -> int:
        return self.offset + self.length

    def to_dict(self) -> Dict[str, Any]:
        return {
            'request_id': self.request_id,
            'source': self.source.to_dict(),
            'offset': self.offset,
            'end': self.end,
            'length': self.length,
            'cost': self.cost,
            'basis': list(self.basis),
        }

    def __repr__(self) -> str:
        return 'ReadRequest(%r, offset=%d, length=%d, cost=%d)' % (
            self.source, self.offset, self.length, self.cost
        )


class ReadPlan(object):
    """Minimum-cost collection of read requests needed by a verification batch."""

    def __init__(self, model: 'VerificationModel', requests: Sequence[ReadRequest],
                 total_cost: int, cost_model: ReadCost):
        self.model = model
        self.requests = tuple(requests)
        self.total_cost = total_cost
        self.cost_model = cost_model

    @property
    def query_ids(self) -> Tuple[str, ...]:
        return tuple(analysis.query.query_id for analysis in self.model.queries)

    def request_for(self, request_id: str) -> ReadRequest:
        for request in self.requests:
            if request.request_id == request_id:
                return request
        raise PlanningError('Unknown read request %r.' % (request_id,))

    def to_dict(self) -> Dict[str, Any]:
        return {
            'total_cost': self.total_cost,
            'cost_model': self.cost_model.to_dict(),
            'requests': [request.to_dict() for request in self.requests],
            'queries': [analysis.to_dict() for analysis in self.model.queries],
        }

    def describe(self) -> str:
        lines = ['Read plan cost %d:' % self.total_cost]
        for request in self.requests:
            lines.append(
                '  %s %s[%d:%d] (%d bytes, cost %d; queries %s)'
                % (
                    request.request_id or 'request',
                    request.source.read_path(),
                    request.offset,
                    request.end,
                    request.length,
                    request.cost,
                    ','.join(request.basis) or '-',
                )
            )
        if not self.requests:
            lines.append('  no reads required; signed evidence already answers every query.')
        return '\n'.join(lines)


class QueryAnalysis(object):
    """Planning-time state for one equality query."""

    __slots__ = ('query', 'state', 'equal', 'mismatches', 'required_roots')

    def __init__(self, query: EqualityQuery, state: str, equal: Optional[bool] = None,
                 mismatches: Sequence[Dict[str, Any]] = (),
                 required_roots: Sequence[int] = ()):
        self.query = query
        self.state = state
        self.equal = equal
        self.mismatches = tuple(mismatches)
        self.required_roots = tuple(required_roots)

    def to_dict(self) -> Dict[str, Any]:
        return {
            'query_id': self.query.query_id,
            'state': self.state,
            'equal': self.equal,
            'left': self.query.left.to_dict(),
            'right': self.query.right.to_dict(),
            'mismatches': list(self.mismatches),
        }


class PositionComparison(object):
    """One aligned byte position, expressed using the original query offsets."""

    __slots__ = ('index', 'left_offset', 'right_offset', 'left_value', 'right_value',
                 'equal', 'basis')

    def __init__(self, index: int, left_offset: int, right_offset: int,
                 left_value: Optional[int], right_value: Optional[int], equal: bool,
                 basis: str):
        self.index = index
        self.left_offset = left_offset
        self.right_offset = right_offset
        self.left_value = left_value
        self.right_value = right_value
        self.equal = equal
        self.basis = basis

    def to_dict(self) -> Dict[str, Any]:
        return {
            'index': self.index,
            'left_offset': self.left_offset,
            'right_offset': self.right_offset,
            'left_value': None if self.left_value is None else '%02x' % self.left_value,
            'right_value': None if self.right_value is None else '%02x' % self.right_value,
            'equal': self.equal,
            'basis': self.basis,
        }


class QueryVerification(object):
    """Final answer for one query after obtained data has been applied."""

    __slots__ = ('query_id', 'equal', 'status', 'comparisons', 'mismatches', 'query')

    def __init__(self, query: EqualityQuery, equal: bool, status: str,
                 comparisons: Sequence[PositionComparison] = (),
                 mismatches: Sequence[Dict[str, Any]] = ()):
        self.query = query
        self.query_id = query.query_id
        self.equal = equal
        self.status = status
        self.comparisons = tuple(comparisons)
        self.mismatches = tuple(mismatches)

    def to_dict(self) -> Dict[str, Any]:
        return {
            'query_id': self.query_id,
            'equal': self.equal,
            'status': self.status,
            'left': self.query.left.to_dict(),
            'right': self.query.right.to_dict(),
            'comparisons': [item.to_dict() for item in self.comparisons],
            'mismatches': list(self.mismatches),
        }


class VerificationReport(object):
    """Answers for all queries plus the evidence used to obtain them."""

    def __init__(self, results: Sequence[QueryVerification], plan: ReadPlan,
                 class_values: Mapping[int, int], fetched: Mapping[str, bytes],
                 checksums: Mapping[Tuple[str, str], Any]):
        self.results = tuple(results)
        self.plan = plan
        self.class_values = dict(class_values)
        self.fetched = dict(fetched)
        self.checksums = dict(checksums)

    @property
    def answers(self) -> Dict[str, bool]:
        return {result.query_id: result.equal for result in self.results}

    def result_for(self, query_id: str) -> QueryVerification:
        for result in self.results:
            if result.query_id == query_id:
                return result
        raise PlanningError('Unknown query %r.' % (query_id,))

    def to_dict(self) -> Dict[str, Any]:
        return {
            'answers': self.answers,
            'results': [result.to_dict() for result in self.results],
            'plan': self.plan.to_dict(),
            'checksums': {('%s|%s' % key): value for key, value in self.checksums.items()},
        }


class _DSU(object):
    __slots__ = ('parent', 'size')

    def __init__(self) -> None:
        self.parent: List[int] = []
        self.size: List[int] = []

    def add(self) -> int:
        node = len(self.parent)
        self.parent.append(node)
        self.size.append(1)
        return node

    def find(self, node: int) -> int:
        root = node
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[node] != node:
            parent = self.parent[node]
            self.parent[node] = root
            node = parent
        return root

    def union(self, left: int, right: int) -> int:
        left_root = self.find(left)
        right_root = self.find(right)
        if left_root == right_root:
            return left_root
        if self.size[left_root] < self.size[right_root]:
            left_root, right_root = right_root, left_root
        self.parent[right_root] = left_root
        self.size[left_root] += self.size[right_root]
        return left_root


class VerificationModel(object):
    """Exact byte-equivalence model and planning obligations for a batch."""

    def __init__(self) -> None:
        self.sources: List[Source] = []
        self.source_index: Dict[Tuple[str, str], int] = {}
        self.cells_by_source: List[Dict[int, int]] = []
        self.cell_location: List[Tuple[int, int]] = []
        self.dsu = _DSU()
        self.known_root_values: Dict[int, int] = {}
        self.queries: List[QueryAnalysis] = []
        self.required_roots: set = set()
        self.root_queries: Dict[int, set] = defaultdict(set)
        self.certificates: List[EqualityCertificate] = []
        self.signed_values: List[SignedValue] = []

    def source_id(self, source: Source) -> int:
        key = source.key
        if key not in self.source_index:
            self.source_index[key] = len(self.sources)
            self.sources.append(source)
            self.cells_by_source.append({})
        return self.source_index[key]

    def add_range(self, range_value: ByteRange) -> None:
        source_id = self.source_id(range_value.source)
        cells = self.cells_by_source[source_id]
        for offset in range(range_value.start, range_value.end):
            if offset not in cells:
                cell_id = self.dsu.add()
                cells[offset] = cell_id
                self.cell_location.append((source_id, offset))

    def cell_id(self, range_value: ByteRange, offset: int) -> int:
        source_id = self.source_index[range_value.source.key]
        cells = self.cells_by_source[source_id]
        try:
            return cells[offset]
        except KeyError:
            raise PlanningError(
                'Offset %d in %s was not registered in the verification model.'
                % (offset, range_value.source)
            ) from None

    def add_certificate(self, certificate: EqualityCertificate) -> None:
        self.certificates.append(certificate)
        self.add_range(certificate.left)
        self.add_range(certificate.right)
        left_cells = self.cells_by_source[self.source_index[certificate.left.source.key]]
        right_cells = self.cells_by_source[self.source_index[certificate.right.source.key]]
        delta = certificate.right.start - certificate.left.start
        for index in range(certificate.left.length):
            left_offset = certificate.left.start + index
            right_offset = left_offset + delta
            self.dsu.union(left_cells[left_offset], right_cells[right_offset])

    def add_signed_value(self, signed: SignedValue) -> None:
        self.signed_values.append(signed)
        self.add_range(signed.range)
        source_id = self.source_index[signed.range.source.key]
        cells = self.cells_by_source[source_id]
        for index, value in enumerate(signed.data):
            cell_id = cells[signed.range.start + index]
            root = self.dsu.find(cell_id)
            previous = self.known_root_values.get(root)
            if previous is not None and previous != value:
                raise EvidenceConflict(
                    'Signed values conflict for byte equivalence root %d.' % root
                )
            self.known_root_values[root] = value

    def add_query(self, query: EqualityQuery) -> QueryAnalysis:
        self.add_range(query.left)
        self.add_range(query.right)
        if query.left.length != query.right.length:
            analysis = QueryAnalysis(
                query,
                STATE_LENGTH_MISMATCH,
                equal=False,
                mismatches=[{
                    'index': None,
                    'left_offset': None,
                    'right_offset': None,
                    'reason': 'range_length_mismatch',
                    'left_length': query.left.length,
                    'right_length': query.right.length,
                }],
            )
            self.queries.append(analysis)
            return analysis

        local_required: set = set()
        mismatches: List[Dict[str, Any]] = []
        known_equal_positions = 0
        certificate_positions = 0

        for index in range(query.left.length):
            left_offset = query.left.start + index
            right_offset = query.right.start + index
            left_root = self.dsu.find(self.cell_id(query.left, left_offset))
            right_root = self.dsu.find(self.cell_id(query.right, right_offset))

            if left_root == right_root:
                certificate_positions += 1
                continue

            left_known = left_root in self.known_root_values
            right_known = right_root in self.known_root_values
            if left_known and right_known:
                left_value = self.known_root_values[left_root]
                right_value = self.known_root_values[right_root]
                if left_value != right_value:
                    mismatches.append({
                        'index': index,
                        'left_offset': left_offset,
                        'right_offset': right_offset,
                        'left_value': '%02x' % left_value,
                        'right_value': '%02x' % right_value,
                        'basis': STATUS_KNOWN_VALUE,
                    })
                else:
                    known_equal_positions += 1
                continue

            if not left_known:
                local_required.add(left_root)
            if not right_known:
                local_required.add(right_root)

        if mismatches:
            analysis = QueryAnalysis(
                query, STATE_KNOWN_UNEQUAL, equal=False, mismatches=mismatches,
            )
        elif local_required:
            for root in local_required:
                self.required_roots.add(root)
                self.root_queries[root].add(query.query_id)
            analysis = QueryAnalysis(
                query, STATE_NEEDS_DATA, equal=None, required_roots=tuple(sorted(local_required)),
            )
        elif certificate_positions == query.left.length:
            analysis = QueryAnalysis(query, STATE_CERTIFIED_EQUAL, equal=True)
        else:
            analysis = QueryAnalysis(query, STATE_KNOWN_EQUAL, equal=True)

        self.queries.append(analysis)
        return analysis

    def root_bits(self) -> Dict[int, int]:
        return {root: 1 << index for index, root in enumerate(sorted(self.required_roots))}


def build_model(queries: Iterable[Any], certificates: Iterable[Any] = (),
                known_values: Iterable[Any] = ()) -> VerificationModel:
    """Build the exact equivalence and obligation model for a verification batch."""
    if isinstance(queries, EqualityQuery):
        queries = (queries,)
    if isinstance(certificates, EqualityCertificate):
        certificates = (certificates,)
    if isinstance(known_values, SignedValue):
        known_values = (known_values,)

    model = VerificationModel()
    certificate_objects = [EqualityCertificate.coerce(item) for item in certificates]
    signed_objects = [SignedValue.coerce(item) for item in known_values]
    query_objects = [EqualityQuery.coerce(item) for item in queries]

    for certificate in certificate_objects:
        model.add_certificate(certificate)
    for signed in signed_objects:
        model.add_signed_value(signed)
    for query in query_objects:
        model.add_query(query)
    return model


_Candidate = namedtuple(
    '_Candidate',
    ('mask', 'cost', 'request', 'source_index', 'start', 'end', 'sort_key'),
)

_PlanningContext = namedtuple(
    '_PlanningContext',
    ('root_bits', 'bit_roots', 'members_by_root', 'root_sources',
     'source_roots', 'points_by_source', 'root_at_point'),
)


def _build_planning_context(model: VerificationModel,
                            cost_model: ReadCost) -> _PlanningContext:
    root_bits = model.root_bits()
    bit_roots = {bit: root for root, bit in root_bits.items()}
    members_by_root: Dict[int, List[int]] = defaultdict(list)
    for cell_id in range(len(model.dsu.parent)):
        root = model.dsu.find(cell_id)
        if root in root_bits:
            members_by_root[root].append(cell_id)

    root_sources: Dict[int, set] = defaultdict(set)
    source_roots: Dict[int, set] = defaultdict(set)
    points_by_source: Dict[int, set] = defaultdict(set)
    root_at_point: Dict[Tuple[int, int], int] = {}
    for root, members in members_by_root.items():
        for cell_id in members:
            source_index, offset = model.cell_location[cell_id]
            root_sources[root].add(source_index)
            source_roots[source_index].add(root)
            points_by_source[source_index].add(offset)
            root_at_point[(source_index, offset)] = root

    return _PlanningContext(
        root_bits=root_bits,
        bit_roots=bit_roots,
        members_by_root=dict(members_by_root),
        root_sources=dict(root_sources),
        source_roots=dict(source_roots),
        points_by_source=dict(points_by_source),
        root_at_point=root_at_point,
    )


def _build_candidates(model: VerificationModel, context: _PlanningContext,
                      cost_model: ReadCost, source_indices: Iterable[int]) -> List[_Candidate]:
    candidates: List[_Candidate] = []
    for source_index in sorted(source_indices):
        source = model.sources[source_index]
        points = sorted(context.points_by_source[source_index])
        for left_index, start in enumerate(points):
            mask = 0
            for right_index in range(left_index, len(points)):
                end_offset = points[right_index]
                root = context.root_at_point[(source_index, end_offset)]
                mask |= context.root_bits[root]
                length = end_offset - start + 1
                cost = cost_model.request_cost(length)
                request = ReadRequest(
                    source=source,
                    offset=start,
                    length=length,
                    cost=cost,
                )
                sort_key = (source_index, start, start + length)
                candidates.append(_Candidate(
                    mask=mask,
                    cost=cost,
                    request=request,
                    source_index=source_index,
                    start=start,
                    end=start + length,
                    sort_key=sort_key,
                ))
    return candidates


def _basis_for_mask(model: VerificationModel, context: _PlanningContext,
                    mask: int) -> Tuple[str, ...]:
    query_ids = set()
    cursor = mask
    while cursor:
        low_bit = cursor & -cursor
        root = context.bit_roots[low_bit]
        query_ids.update(model.root_queries[root])
        cursor -= low_bit
    return tuple(sorted(query_ids))


def _root_source_components(context: _PlanningContext) -> List[Tuple[set, set]]:
    seen_roots = set()
    components: List[Tuple[set, set]] = []
    for root in sorted(context.root_bits):
        if root in seen_roots:
            continue
        component_roots: set = set()
        component_sources: set = set()
        stack: List[Tuple[str, int]] = [('root', root)]
        while stack:
            kind, node = stack.pop()
            if kind == 'root':
                if node in component_roots:
                    continue
                component_roots.add(node)
                for source_index in context.root_sources.get(node, ()):
                    stack.append(('source', source_index))
            else:
                if node in component_sources:
                    continue
                component_sources.add(node)
                for related_root in context.source_roots.get(node, ()):
                    if related_root in context.root_bits:
                        stack.append(('root', related_root))
        seen_roots.update(component_roots)
        components.append((component_roots, component_sources))
    return components


def _solve_single_occurrence_line(
        model: VerificationModel,
        context: _PlanningContext,
        cost_model: ReadCost,
        component_roots: set,
        source_index: int) -> Tuple[int, List[ReadRequest]]:
    points = sorted(
        offset for offset in context.points_by_source[source_index]
        if context.root_at_point[(source_index, offset)] in component_roots
    )
    point_count = len(points)
    infinity = 10 ** 18
    dp = [infinity] * (point_count + 1)
    choice = [-1] * (point_count + 1)
    dp[0] = 0

    best_adjusted = dp[0] - cost_model.byte_cost * points[0]
    best_split = 0
    for right in range(1, point_count + 1):
        end_offset = points[right - 1]
        dp[right] = (
            cost_model.fixed_overhead
            + cost_model.byte_cost * (end_offset + 1)
            + best_adjusted
        )
        choice[right] = best_split
        if right < point_count:
            adjusted = dp[right] - cost_model.byte_cost * points[right]
            if adjusted < best_adjusted:
                best_adjusted = adjusted
                best_split = right

    requests: List[ReadRequest] = []
    right = point_count
    while right > 0:
        left = choice[right]
        start_offset = points[left]
        end_offset = points[right - 1]
        length = end_offset - start_offset + 1
        mask = 0
        for offset in points[left:right]:
            root = context.root_at_point[(source_index, offset)]
            mask |= context.root_bits[root]
        request = ReadRequest(
            source=model.sources[source_index],
            offset=start_offset,
            length=length,
            cost=cost_model.request_cost(length),
            basis=_basis_for_mask(model, context, mask),
        )
        requests.append(request)
        right = left

    requests.reverse()
    return dp[point_count], requests


def _solve_component(model: VerificationModel, context: _PlanningContext,
                     cost_model: ReadCost, component_roots: set,
                     component_sources: set) -> Tuple[int, List[ReadRequest]]:
    if (len(component_sources) == 1 and
            all(len(context.members_by_root[root]) == 1 for root in component_roots)):
        source_index = next(iter(component_sources))
        return _solve_single_occurrence_line(
            model, context, cost_model, component_roots, source_index,
        )

    component_candidates = _build_candidates(
        model, context, cost_model, component_sources,
    )
    candidates = _prune_candidates(component_candidates)
    universe = 0
    for root in component_roots:
        universe |= context.root_bits[root]

    total_cost, selected_indices = _minimum_cover_indices(candidates, universe)
    requests: List[ReadRequest] = []
    for candidate_index in selected_indices:
        candidate = candidates[candidate_index]
        candidate.request.basis = _basis_for_mask(model, context, candidate.mask)
        requests.append(candidate.request)
    return total_cost, requests


def _prune_candidates(candidates: Sequence[_Candidate]) -> List[_Candidate]:
    best_for_mask: Dict[int, _Candidate] = {}
    for candidate in candidates:
        current = best_for_mask.get(candidate.mask)
        if current is None or (candidate.cost, candidate.sort_key) < (current.cost, current.sort_key):
            best_for_mask[candidate.mask] = candidate

    unique = list(best_for_mask.values())
    kept: List[_Candidate] = []
    for index, candidate in enumerate(unique):
        dominated = False
        for other_index, other in enumerate(unique):
            if index == other_index:
                continue
            if candidate.mask & ~other.mask:
                continue
            if other.cost <= candidate.cost:
                dominated = True
                break
        if not dominated:
            kept.append(candidate)
    return kept


def _minimum_cover_indices(candidates: Sequence[_Candidate], universe: int) -> Tuple[int, Tuple[int, ...]]:
    if universe == 0:
        return 0, ()

    covering: Dict[int, List[int]] = defaultdict(list)
    for candidate_index, candidate in enumerate(candidates):
        bits = candidate.mask
        while bits:
            low_bit = bits & -bits
            bit_index = low_bit.bit_length() - 1
            covering[bit_index].append(candidate_index)
            bits -= low_bit

    memo: Dict[int, Tuple[int, Tuple[int, ...]]] = {}
    sys.setrecursionlimit(max(1000, len(candidates) * 8 + 100))

    def solve(uncovered: int) -> Tuple[int, Tuple[int, ...]]:
        if uncovered == 0:
            return 0, ()
        cached = memo.get(uncovered)
        if cached is not None:
            return cached

        chosen_options: Optional[List[int]] = None
        bits = uncovered
        while bits:
            low_bit = bits & -bits
            bit_index = low_bit.bit_length() - 1
            options = covering.get(bit_index, [])
            if not options:
                raise PlanningError('No read candidate covers required byte class bit %d.' % bit_index)
            if chosen_options is None or len(options) < len(chosen_options):
                chosen_options = options
            bits -= low_bit

        best_score: Optional[Tuple[Tuple[int, int, Tuple[Tuple[Any, ...], ...]], Tuple[int, Tuple[int, ...]]]] = None
        assert chosen_options is not None
        for candidate_index in chosen_options:
            candidate = candidates[candidate_index]
            sub_cost, sub_indices = solve(uncovered & ~candidate.mask)
            indices = (candidate_index,) + sub_indices
            total_cost = candidate.cost + sub_cost
            tie_key = (len(indices), tuple(candidates[index].sort_key for index in indices))
            score = ((total_cost, len(indices), tie_key), (total_cost, indices))
            if best_score is None or score[0] < best_score[0]:
                best_score = score

        assert best_score is not None
        memo[uncovered] = best_score[1]
        return best_score[1]

    total_cost, indices = solve(universe)
    return total_cost, indices


def plan_ranges(queries: Iterable[Any], certificates: Iterable[Any] = (),
                known_values: Iterable[Any] = (), cost_model: Optional[ReadCost] = None,
                fixed_overhead: Optional[int] = None, byte_cost: Optional[int] = None) -> ReadPlan:
    """Build the minimum-cost read plan for a batch of equality queries.

    ``cost_model`` may be a :class:`ReadCost`; the keyword arguments are a
    convenience for ``ReadCost(fixed_overhead, byte_cost)``.
    """
    if cost_model is None:
        cost_model = ReadCost(
            fixed_overhead if fixed_overhead is not None else 1,
            byte_cost if byte_cost is not None else 1,
        )
    elif fixed_overhead is not None or byte_cost is not None:
        raise PlanningError('Pass either cost_model or cost keyword arguments, not both.')

    model = build_model(queries, certificates, known_values)
    if not model.required_roots:
        return ReadPlan(model, (), 0, cost_model)

    context = _build_planning_context(model, cost_model)
    components = _root_source_components(context)
    requests: List[ReadRequest] = []
    total_cost = 0
    for component_roots, component_sources in components:
        component_cost, component_requests = _solve_component(
            model, context, cost_model, component_roots, component_sources,
        )
        total_cost += component_cost
        requests.extend(component_requests)

    source_order = {source.key: index for index, source in enumerate(model.sources)}
    requests.sort(key=lambda request: (
        source_order[request.source.key], request.offset, request.length,
    ))
    for index, request in enumerate(requests, start=1):
        request.request_id = 'read-%04d' % index

    actual_cost = sum(request.cost for request in requests)
    if actual_cost != total_cost:
        raise PlanningError('Internal planning cost mismatch: %d != %d.' % (actual_cost, total_cost))
    return ReadPlan(model, requests, actual_cost, cost_model)


plan_equality_checks = plan_ranges


def _client_read_request(client: Any) -> Callable[[ReadRequest], bytes]:
    def read_request(request: ReadRequest) -> bytes:
        with client.read(
            request.source.read_path(),
            offset=request.offset,
            length=request.length,
        ) as reader:
            return reader.read()
    return read_request


def _evaluate_query(analysis: QueryAnalysis, model: VerificationModel,
                    class_values: Mapping[int, int]) -> QueryVerification:
    query = analysis.query

    if analysis.state == STATE_LENGTH_MISMATCH:
        return QueryVerification(query, False, STATE_LENGTH_MISMATCH,
                                 mismatches=analysis.mismatches)

    if analysis.state == STATE_KNOWN_UNEQUAL:
        return QueryVerification(query, False, STATE_KNOWN_UNEQUAL,
                                 mismatches=analysis.mismatches)

    if analysis.state in (STATE_CERTIFIED_EQUAL, STATE_KNOWN_EQUAL):
        return QueryVerification(query, True, analysis.state)

    comparisons: List[PositionComparison] = []
    equal = True
    for index in range(query.left.length):
        left_offset = query.left.start + index
        right_offset = query.right.start + index
        left_root = model.dsu.find(model.cell_id(query.left, left_offset))
        right_root = model.dsu.find(model.cell_id(query.right, right_offset))

        if left_root == right_root:
            comparisons.append(PositionComparison(
                index, left_offset, right_offset, None, None, True, STATUS_CERTIFICATE,
            ))
            continue

        if left_root not in class_values or right_root not in class_values:
            raise PlanIncomplete(
                'Plan did not obtain byte value for query %r position %d.'
                % (query.query_id, index)
            )

        left_value = class_values[left_root]
        right_value = class_values[right_root]
        position_equal = left_value == right_value
        equal = equal and position_equal
        comparisons.append(PositionComparison(
            index, left_offset, right_offset, left_value, right_value,
            position_equal, STATUS_READ_DATA,
        ))

    status = STATUS_VERIFIED_EQUAL if equal else STATUS_VERIFIED_UNEQUAL
    mismatches = [
        comparison.to_dict() for comparison in comparisons if not comparison.equal
    ]
    return QueryVerification(query, equal, status, comparisons=comparisons,
                             mismatches=mismatches)


def execute_plan(plan: ReadPlan, client: Any = None,
                 reader: Optional[Callable[[ReadRequest], Any]] = None,
                 include_checksums: bool = False) -> VerificationReport:
    """Execute a plan and answer every query using the returned bytes.

    A ``reader`` callable is used for tests and custom transports.  Otherwise a
    HdfsCLI ``Client`` is used, reading each request from the source's fixed
    snapshot path.
    """
    model = plan.model
    if reader is None:
        if client is None:
            raise PlanningError('Provide either client or reader to execute a plan.')
        reader = _client_read_request(client)

    class_values: Dict[int, int] = dict(model.known_root_values)
    fetched: Dict[str, bytes] = {}

    for request in plan.requests:
        if request.request_id is None:
            raise PlanningError('Planned request has no id.')
        data = reader(request)
        data = _bytes_value(data, 'read data')
        if len(data) != request.length:
            raise PlanningError(
                'Read %s returned %d bytes, expected %d.'
                % (request.request_id, len(data), request.length)
            )
        fetched[request.request_id] = data

        source_id = model.source_index[request.source.key]
        cells = model.cells_by_source[source_id]
        for offset, value in enumerate(data):
            absolute_offset = request.offset + offset
            cell_id = cells.get(absolute_offset)
            if cell_id is None:
                # The request may span unmodeled gap bytes.  Those bytes are
                # read and billed, but do not belong to a signed equivalence
                # class and therefore cannot propagate evidence.
                continue
            root = model.dsu.find(cell_id)
            previous = class_values.get(root)
            if previous is not None and previous != value:
                raise EvidenceConflict(
                    'Read bytes contradict signed equivalence at root %d.' % root
                )
            class_values[root] = value

    results = [_evaluate_query(analysis, model, class_values) for analysis in model.queries]

    checksums: Dict[Tuple[str, str], Any] = {}
    if include_checksums and client is not None and hasattr(client, 'checksum'):
        for source in model.sources:
            checksums[source.key] = client.checksum(source.read_path())

    return VerificationReport(results, plan, class_values, fetched, checksums)


verify_plan = execute_plan


def verify_ranges(queries: Iterable[Any], certificates: Iterable[Any] = (),
                  known_values: Iterable[Any] = (), client: Any = None,
                  reader: Optional[Callable[[ReadRequest], Any]] = None,
                  cost_model: Optional[ReadCost] = None,
                  fixed_overhead: Optional[int] = None, byte_cost: Optional[int] = None,
                  include_checksums: bool = False) -> VerificationReport:
    """Plan and immediately execute a batch, returning the verification report."""
    plan = plan_ranges(
        queries,
        certificates=certificates,
        known_values=known_values,
        cost_model=cost_model,
        fixed_overhead=fixed_overhead,
        byte_cost=byte_cost,
    )
    return execute_plan(plan, client=client, reader=reader,
                        include_checksums=include_checksums)
