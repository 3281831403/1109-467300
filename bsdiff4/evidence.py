"""Windowed, provenance-aware reconstruction from BSDIFF40 patch histories.

A :class:`History` describes versions, the BSDIFF40 patches that relate them,
and sparsely signed plaintext bytes for some versions.
:func:`resolve_window` reconstructs only a requested target window.  It
follows patch equations in both directions: forward from a source byte to a
destination byte, and backward from a destination byte to a source byte.

This makes it possible to recover a byte which exists only in an old, mostly
missing version by going backward from a later version whose byte is signed
or otherwise derivable.  A byte may also have several independent witnesses;
they are cross-checked and disagreements are reported locally.

The resolver never materializes a whole version.  It discovers only the
individual byte variables needed by the requested window, reads patch control
blocks eagerly (they describe ranges, not bytes), and decompresses diff and
extra bytes lazily as they are needed.  Bytes outside the declared source
range contribute nothing to a BSDIFF40 diff byte, so such target bytes are
known from the difference alone.  Bytes inside the declared source range but
absent from the evidence remain unknown; they are never treated as zero.

A conflict is confined to bytes which actually depend on disagreeing
equations.  An unrelated, independently witnessed ``extra`` run remains
known.  A requested range which extends beyond the declared target length
is reported as ``unread`` rather than silently treated as data.
"""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field, replace
from io import BytesIO
from typing import Dict, List, Mapping, Optional, Set, Tuple

import argparse
import bz2
import hashlib
import json
import os
import sys

from bsdiff4.format import check_size, unpack_header, unpack_control_block


MISSING = 'missing'
PATCH_CONFLICT = 'patch_conflict'
PLAINTEXT_CONFLICT = 'plaintext_conflict'

KNOWN = 'known'


class HistoryError(ValueError):
    "Raised when a History is inconsistent or incomplete."


class _BlockReader:
    """Decode byte ranges from one bzip2 block on demand.

    The decompressor is serial, so reaching a late offset necessarily
    decompresses its prefix.  Prefix bytes are discarded rather than kept;
    memory therefore stays bounded by ``CHUNK + KEEP`` while all versions,
    not just the requested window, remain untouched.
    """

    CHUNK = 1 << 20
    KEEP = 1 << 16

    def __init__(self, data, expected):
        self.data = memoryview(data)
        self.expected = expected
        self._reset()

    def _reset(self):
        self._dec = bz2.BZ2Decompressor()
        self._fed = False
        self._cache = b''
        self._cache_start = 0
        self._cache_end = 0
        self._eof = False

    def _extend(self, end):
        while self._cache_end < end and not self._eof:
            want = max(4096, end - self._cache_end)
            want = min(want, self.CHUNK)
            if not self._fed:
                chunk = self._dec.decompress(self.data, want)
                self._fed = True
            else:
                if self._dec.needs_input and not self._dec.eof:
                    raise bz2.OSError("truncated bzip2 stream")
                chunk = self._dec.decompress(b'', want)
            if self._dec.eof:
                self._eof = True
            if not chunk:
                if self._eof:
                    break
                raise bz2.OSError("truncated bzip2 stream")
            self._cache += chunk
            self._cache_end += len(chunk)
            # Discard old prefix bytes, retaining a small look-behind.
            keep_from = max(0, self._cache_end - self.KEEP)
            if keep_from > self._cache_start:
                drop = keep_from - self._cache_start
                self._cache = self._cache[drop:]
                self._cache_start = keep_from
        if self._cache_end < end:
            raise bz2.OSError("truncated bzip2 stream")

    def read(self, start, length):
        if length <= 0:
            return b''
        if start < 0:
            raise ValueError("negative block offset")
        if start + length > self.expected:
            raise ValueError("block offset beyond declared length")
        end = start + length
        if end > self._cache_end or start < self._cache_start:
            if start < self._cache_start:
                self._reset()
            self._extend(end)
        if start < self._cache_start or end > self._cache_end:
            raise bz2.OSError("truncated bzip2 stream")
        return self._cache[start - self._cache_start:end - self._cache_start]


@dataclass(frozen=True)
class PatchRun:
    "A mapped interval inside one patch."
    dst_start: int
    length: int
    src_start: Optional[int]
    payload_start: int

    @property
    def dst_end(self):
        return self.dst_start + self.length

    @property
    def src_end(self):
        if self.src_start is None:
            return None
        return self.src_start + self.length


class Patch:
    """One original BSDIFF40 patch, with its raw bytes and provenance.

    The declared destination length is validated against the control tuples
    at construction.  Diff and extra payloads stay compressed until a specific
    byte is requested.
    """

    def __init__(self, src: str, dst: str, data: bytes,
                 name: Optional[str] = None, path: Optional[str] = None):
        self.src = src
        self.dst = dst
        self.name = name or '%s->%s' % (src, dst)
        self.path = path
        self.raw = bytes(data)
        self.digest = hashlib.sha256(self.raw).hexdigest()
        if len(self.raw) < 32:
            raise HistoryError("truncated bsdiff4 patch %r" % self.name)
        self.control_len, self.diff_len, self.dst_len = \
            unpack_header(self.raw[:32])
        for n in (self.control_len, self.diff_len, self.dst_len):
            check_size(n)
        if 32 + self.control_len + self.diff_len > len(self.raw):
            raise HistoryError("truncated bsdiff4 patch %r" % self.name)
        start = self.raw[32:32 + self.control_len]
        try:
            self.control_block = bz2.decompress(start)
        except OSError as exc:
            raise HistoryError("invalid control block in %r: %s" %
                               (self.name, exc)) from None
        if len(self.control_block) % 24:
            raise HistoryError("invalid control block in %r" % self.name)
        self.controls = list(unpack_control_block(self.control_block))
        total_x = sum(x for x, _, _ in self.controls)
        total_y = sum(y for _, y, _ in self.controls)
        self.diff_file_offset = 32 + self.control_len
        self.extra_file_offset = self.diff_file_offset + self.diff_len
        self._diff = _BlockReader(
            self.raw[self.diff_file_offset:self.extra_file_offset],
            total_x)
        self._extra = _BlockReader(
            self.raw[self.extra_file_offset:], total_y)
        self._build_runs()

    @classmethod
    def from_file(cls, src, dst, path, name=None):
        with open(path, 'rb') as fi:
            data = fi.read()
        return cls(src, dst, data, name or os.path.basename(path), path)

    @classmethod
    def from_parts(cls, src, dst, control_block, diff_block, extra_block,
                   name=None):
        from bsdiff4.format import write_patch
        fo = BytesIO()
        write_patch(fo, control_block, diff_block, extra_block)
        return cls(src, dst, fo.getvalue(), name)

    def _build_runs(self):
        dst_pos = diff_pos = extra_pos = src_pos = 0
        self.diff_runs: List[PatchRun] = []
        self.extra_runs: List[PatchRun] = []
        for x, y, z in self.controls:
            if x:
                self.diff_runs.append(
                    PatchRun(dst_pos, x, src_pos, diff_pos))
            src_pos += x
            dst_pos += x
            diff_pos += x
            if y:
                self.extra_runs.append(
                    PatchRun(dst_pos, y, None, extra_pos))
            dst_pos += y
            extra_pos += y
            src_pos += z
        self.dst_runs = sorted(self.diff_runs + self.extra_runs,
                               key=lambda r: r.dst_start)
        self._dst_starts = [r.dst_start for r in self.dst_runs]
        self._src_starts = [r.src_start for r in self.diff_runs]
        self._src_max_end = []
        high = -1
        for run in self.diff_runs:
            high = max(high, run.src_end)
            self._src_max_end.append(high)

    def dst_run_at(self, dst_pos):
        "Return the run which emits the destination byte at dst_pos."
        if not 0 <= dst_pos < self.dst_len:
            raise ValueError("destination offset out of range")
        i = bisect_right(self._dst_starts, dst_pos) - 1
        run = self.dst_runs[i]
        if not run.dst_start <= dst_pos < run.dst_end:
            raise HistoryError("unmapped destination in %r" % self.name)
        return run

    def diff_byte(self, offset):
        return self._diff.read(offset, 1)[0]

    def extra_byte(self, offset):
        return self._extra.read(offset, 1)[0]

    def __repr__(self):
        return 'Patch(%r, %r, name=%r)' % (self.src, self.dst, self.name)


@dataclass(frozen=True)
class SignedByte:
    "One signed plaintext byte at a known offset of a version."
    version: str
    offset: int
    value: int
    label: str = ''

    def __post_init__(self):
        if not 0 <= self.value <= 255:
            raise HistoryError("signed byte value out of range")


@dataclass(frozen=True)
class Readback:
    """Where a contiguous known run of target bytes can be read back.

    ``kind`` is ``"patch"`` for a literal or out-of-range diff run in one
    original patch, ``"signed"`` for contiguous signed plaintext, and
    ``"target"`` when only the resolved window itself witnesses the bytes.
    For patch runs, ``block_file_offset`` points at the compressed bzip2
    block inside the original patch file and ``payload_offset`` is the
    uncompressed offset within that block where the run's first byte lives.
    """
    target_start: int
    length: int
    kind: str
    version: str
    payload_offset: int
    patch: Optional[str] = None
    block_file_offset: Optional[int] = None
    payload_kind: Optional[str] = None
    label: str = ''
    output_offset: Optional[int] = None

    def as_dict(self):
        result = {'target_start': self.target_start, 'length': self.length,
                  'kind': self.kind, 'version': self.version,
                  'payload_offset': self.payload_offset}
        if self.output_offset is not None:
            result['output_offset'] = self.output_offset
        if self.patch is not None:
            result['patch'] = self.patch
        if self.block_file_offset is not None:
            result['block_file_offset'] = self.block_file_offset
        if self.payload_kind is not None:
            result['payload_kind'] = self.payload_kind
        if self.label:
            result['label'] = self.label
        return result


@dataclass(frozen=True)
class Gap:
    "An unresolved contiguous target range, with its cause."
    start: int
    length: int
    kind: str
    detail: str

    def as_dict(self):
        return {'target_start': self.start, 'length': self.length,
                'kind': self.kind, 'detail': self.detail}


@dataclass(frozen=True)
class Conflict:
    """A contiguous target range supported by disagreeing evidence.

    ``patches`` names every original patch whose equations participate in
    the disagreement; ``signed`` lists the signed plaintext bytes involved.
    This allows each conflict to be traced back to its credentials.
    """
    start: int
    length: int
    kind: str
    patches: Tuple[str, ...] = ()
    signed: Tuple[Tuple[str, int, int], ...] = ()
    detail: str = ''
    witnesses: Tuple[Tuple[int, Tuple[str, ...]], ...] = ()

    @property
    def patch(self):
        "The first participating patch, for convenience."
        return self.patches[0] if self.patches else ''

    @property
    def other(self):
        "The remaining participating patches."
        return ', '.join(self.patches[1:])

    def as_dict(self):
        return {'target_start': self.start, 'length': self.length,
                'kind': self.kind, 'patches': list(self.patches),
                'signed': [list(s) for s in self.signed],
                'witnesses': [{'value': v, 'patches': list(p)}
                              for v, p in self.witnesses],
                'detail': self.detail}


@dataclass
class Window:
    """The resolved portion of one target window.

    ``verdicts`` maps every in-window target offset to
    ``(kind, value, cause)``.  Known bytes carry their value; unresolved
    bytes carry one of the three gap kinds.  ``readbacks`` locate contiguous
    known runs in the original patch files; ``gaps`` and ``conflicts``
    describe the remainder.
    """
    target: str
    start: int
    length: int
    verdicts: Dict[int, Tuple[str, Optional[int], Optional[str]]]
    signed: Dict[int, int]
    readbacks: List[Readback] = field(default_factory=list)
    gaps: List[Gap] = field(default_factory=list)
    conflicts: List[Conflict] = field(default_factory=list)
    confidence: Dict[str, str] = field(default_factory=dict)
    sources: Dict[int, List[dict]] = field(default_factory=dict)
    stats: Dict[str, int] = field(default_factory=dict)

    @property
    def end(self):
        "Exclusive end of the requested window, independent of file length."
        return self.start + self.length

    def byte(self, offset):
        "Return the resolved byte at target offset, or None."
        verdict = self.verdicts.get(offset)
        if verdict is None or verdict[0] != KNOWN:
            return None
        return verdict[1]

    def bytes(self):
        "Return the window as a list of bytes, with None for gaps."
        return [self.byte(i) for i in range(self.start, self.end)]

    def known_runs(self):
        "Return contiguous known runs as (target_start, bytes)."
        runs = []
        start = None
        buf = bytearray()
        for i in range(self.start, self.end):
            value = self.byte(i)
            if value is None:
                if start is not None:
                    runs.append((start, bytes(buf)))
                    start = None
                    buf = bytearray()
            else:
                if start is None:
                    start = i
                buf.append(value)
        if start is not None:
            runs.append((start, bytes(buf)))
        return runs

    def state_at(self, offset):
        "Return the verdict tuple for an offset, or None if out of window."
        return self.verdicts.get(offset)

    def readback_for(self, offset):
        "Return the readback covering a target offset, if any."
        for entry in self.readbacks:
            if entry.target_start <= offset < entry.target_start + entry.length:
                return entry
        return None

    def as_dict(self):
        return {
            'target': self.target,
            'start': self.start,
            'length': self.length,
            'confidence': dict(self.confidence),
            'readbacks': [r.as_dict() for r in self.readbacks],
            'gaps': [g.as_dict() for g in self.gaps],
            'conflicts': [c.as_dict() for c in self.conflicts],
            'sources': {str(k): v for k, v in sorted(self.sources.items())},
            'stats': dict(self.stats),
        }

    def to_json(self, indent=None):
        return json.dumps(self.as_dict(), indent=indent, sort_keys=True)


class History:
    """Versions, patches, and signed plaintext of one archival volume.

    ``versions`` maps every version name to its declared length.  A target
    version may have several incoming patches; all of them are retained as
    original credentials even when the archive says they agree.  A version's
    signed plaintext is sparse and is recorded per offset.
    """

    def __init__(self, versions: Mapping[str, int]):
        self.lengths = dict(versions)
        for name, n in self.lengths.items():
            if n < 0:
                raise HistoryError("negative version length %r" % (name,))
        self._incoming: Dict[str, List[Patch]] = defaultdict(list)
        self._outgoing: Dict[str, List[Patch]] = defaultdict(list)
        self.signed: Dict[str, Dict[int, SignedByte]] = defaultdict(dict)
        self.patches: Dict[Tuple[str, str], List[Patch]] = defaultdict(list)

    def add_patch(self, patch: Patch):
        for endpoint in (patch.src, patch.dst):
            if endpoint not in self.lengths:
                raise HistoryError("unknown version %r" % endpoint)
        if patch.dst_len != self.lengths[patch.dst]:
            raise HistoryError(
                "patch %r declares destination length %d, version %r has %d" %
                (patch.name, patch.dst_len, patch.dst,
                 self.lengths[patch.dst]))
        self.patches[(patch.src, patch.dst)].append(patch)
        self._incoming[patch.dst].append(patch)
        self._outgoing[patch.src].append(patch)
        return patch

    def add_file(self, src, dst, path, name=None):
        return self.add_patch(Patch.from_file(src, dst, path, name))

    def add_parts(self, src, dst, control_block, diff_block, extra_block,
                  name=None):
        return self.add_patch(Patch.from_parts(
            src, dst, control_block, diff_block, extra_block, name))

    def sign(self, version, offset, value, label=''):
        self.sign_many(version, [(offset, value, label)])

    def sign_bytes(self, version, offset, data, label=''):
        self.sign_many(version, [(offset + i, b, label)
                                 for i, b in enumerate(data)])

    def sign_many(self, version, items):
        if version not in self.lengths:
            raise HistoryError("unknown version %r" % version)
        total = self.lengths[version]
        table = self.signed[version]
        for item in items:
            offset, value = item[0], item[1]
            label = item[2] if len(item) > 2 else ''
            if not 0 <= offset < total:
                raise HistoryError("signed offset %d out of range in %r" %
                                   (offset, version))
            if not 0 <= value <= 255:
                raise HistoryError("signed byte value out of range")
            if offset in table and table[offset].value != value:
                raise HistoryError("contradictory signed bytes at %r[%d]" %
                                   (version, offset))
            if offset not in table:
                table[offset] = SignedByte(version, offset, value, label)

    def incoming(self, version):
        return list(self._incoming.get(version, ()))

    def outgoing(self, version):
        return list(self._outgoing.get(version, ()))


@dataclass(frozen=True)
class _Anchor:
    "A byte which is known without reading a source byte."
    node: int
    value: int
    kind: str                 # signed, extra, diff_only
    version: str
    offset: int
    patch: Optional[Patch] = None
    payload_offset: Optional[int] = None
    label: str = ''


class _Graph:
    "Per-byte constraint graph for one window."

    MAX_ORIGINS = 6
    MAX_STEPS = 16
    MAX_VALUES = 8

    def __init__(self, history, target):
        self.h = history
        self.target = target
        self.keys: List[Tuple[str, int]] = []
        self.ids: Dict[Tuple[str, int], int] = {}
        self.adj: List[List[int]] = []
        self.edges: List[Tuple[int, int, int, Patch, PatchRun, int]] = []
        self.anchors: Dict[int, List[_Anchor]] = defaultdict(list)
        self.saturated: Set[int] = set()

    def node(self, version, offset):
        key = (version, offset)
        node = self.ids.get(key)
        if node is None:
            if version not in self.h.lengths:
                raise HistoryError("unknown version %r" % version)
            if not 0 <= offset < self.h.lengths[version]:
                raise HistoryError("offset out of range: %r[%d]" %
                                   (version, offset))
            node = len(self.keys)
            self.ids[key] = node
            self.keys.append(key)
            self.adj.append([])
        return node

    def add_anchor(self, node, value, kind, version, offset, patch=None,
                   payload_offset=None, label=''):
        anchor = _Anchor(node, value, kind, version, offset, patch,
                         payload_offset, label)
        self.anchors[node].append(anchor)

    def add_edge(self, a, b, delta, patch, run, payload_offset):
        # Each edge relates only the two byte positions which causally
        # influence one another.  A run is not a graph edge: one source byte
        # can be read by many non-overlapping destination runs, and linking
        # whole runs would spuriously couple unrelated target bytes.
        eid = len(self.edges)
        self.edges.append((a, b, delta, patch, run, payload_offset))
        self.adj[a].append(eid)
        self.adj[b].append(eid)

    def close(self, start, length):
        """Discover the evidence closure relevant to the target window.

        Every patch propagates values from its source byte to its
        destination byte, so a byte can be derived only from its ancestors
        (or its own signed/literal value).  A signed byte in a *later*
        version can still witness an older target byte: it is an anchor, and
        walking its incoming sources backward reaches that older byte.  The
        closure therefore starts at the target window and at every signed
        byte, then follows incoming patch dependencies only.  Descendants
        which are neither target nor signed cannot contribute evidence and
        are never expanded, which keeps short windows cheap in large
        volumes.
        """
        total = self.h.lengths[self.target]
        lo = max(0, start)
        hi = min(total, start + length)
        pending = []
        queued = set()

        def push(version, offset):
            if (version, offset) not in queued:
                queued.add((version, offset))
                pending.append((version, offset))

        for offset in range(lo, hi):
            push(self.target, offset)
        for version, table in self.h.signed.items():
            if version == self.target:
                for offset in table:
                    if lo <= offset < hi:
                        push(version, offset)
                continue
            # A signature outside the target window is still evidence: it
            # may witness an older byte through a patch chain.  Every signed
            # byte is therefore an anchor, wherever it lives.
            for offset in table:
                push(version, offset)

        while pending:
            version, offset = pending.pop()
            node = self.node(version, offset)
            signed = self.h.signed.get(version, {}).get(offset)
            if signed is not None:
                self.add_anchor(node, signed.value, 'signed', version, offset,
                                label=signed.label)

            for patch in self.h.incoming(version):
                if not 0 <= offset < patch.dst_len:
                    continue
                run = patch.dst_run_at(offset)
                payload_offset = run.payload_start + (offset - run.dst_start)
                if run.src_start is None:
                    value = patch.extra_byte(payload_offset)
                    self.add_anchor(node, value, 'extra', version, offset,
                                    patch, payload_offset)
                    continue
                src_pos = run.src_start + (offset - run.dst_start)
                src_len = self.h.lengths[patch.src]
                if 0 <= src_pos < src_len:
                    src_node = self.node(patch.src, src_pos)
                    self.add_edge(src_node, node,
                                  patch.diff_byte(payload_offset),
                                  patch, run, payload_offset)
                    push(patch.src, src_pos)
                else:
                    # Outside the declared source range, the source
                    # contributes nothing; the byte is the diff alone.  A
                    # diff run may begin negative and cross back into the
                    # source: bytes on each side are handled individually.
                    value = patch.diff_byte(payload_offset)
                    self.add_anchor(node, value, 'diff_only', version, offset,
                                    patch, payload_offset)


class _Origin:
    "One anchor and the patch-equation path by which it reached a node."

    __slots__ = ('anchor', 'steps')

    def __init__(self, anchor, steps=()):
        self.anchor = anchor
        self.steps = steps

    def key(self):
        return (self.anchor.kind, self.anchor.version,
                self.anchor.offset, self.steps)

    def __hash__(self):
        return hash(self.key())

    def __eq__(self, other):
        return isinstance(other, _Origin) and self.key() == other.key()

    def __repr__(self):
        return 'Origin(%r, %r)' % (self.anchor, self.steps)


def _cross(edge, from_node):
    "The signed delta for traversing an undirected diff equation."
    a, _b, delta, _patch, _run, _payload = edge
    return delta if from_node == a else (-delta) & 0xff


def _propagate(graph):
    """Propagate known anchors through the byte graph.

    Candidate values are capped per node, and origins capped per value.
    That keeps fan-out bounded while retaining enough evidence to
    distinguish a real conflict from mere missing data.
    """
    candidates: Dict[int, Dict[int, Set[_Origin]]] = defaultdict(dict)
    queue: List[Tuple[int, int, _Origin]] = []

    for node, anchor_list in graph.anchors.items():
        for anchor in anchor_list:
            origin = _Origin(anchor)
            candidates[node].setdefault(anchor.value, set()).add(origin)
            queue.append((node, anchor.value, origin))

    while queue:
        node, value, origin = queue.pop()
        if len(origin.steps) >= graph.MAX_STEPS:
            continue
        for eid in graph.adj[node]:
            edge = graph.edges[eid]
            a, b = edge[0], edge[1]
            other = b if node == a else a
            new_value = (value + _cross(edge, node)) & 0xff
            bucket = candidates[other].setdefault(new_value, set())
            if origin in bucket:
                continue
            if len(bucket) >= graph.MAX_ORIGINS:
                continue
            if new_value not in bucket and len(candidates[other]) >= graph.MAX_VALUES:
                # Keep the node visibly ambiguous without unbounded growth.
                graph.saturated.add(other)
                continue
            bucket.add(origin)
            queue.append((other, new_value, _Origin(origin.anchor,
                                                    origin.steps + (eid,))))
    return candidates


def _anchor_kinds(values):
    return {origin.anchor.kind
            for bucket in values.values() for origin in bucket}


def _signed_ids(values):
    "Map each candidate value to the signed anchors supporting it."
    by_value: Dict[int, Set[Tuple[str, int]]] = {}
    for value, bucket in values.items():
        signed = {(origin.anchor.version, origin.anchor.offset)
                  for origin in bucket
                  if origin.anchor.kind == 'signed'}
        if signed:
            by_value[value] = signed
    return by_value


def _classify(values):
    "Return (kind, value_or_None, cause) for one target byte."
    if not values:
        return MISSING, None, 'no chain of evidence reaches this byte'
    kinds = _anchor_kinds(values)
    if len(values) == 1:
        value = next(iter(values))
        if 'signed' in kinds and ('extra' in kinds or 'diff_only' in kinds):
            cause = 'signed plaintext and patch agree'
        elif 'signed' in kinds:
            cause = 'signed plaintext'
        elif 'extra' in kinds:
            cause = 'patch literal'
        else:
            cause = 'outside patch source range'
        return KNOWN, value, cause

    signed_by_value = _signed_ids(values)
    if signed_by_value:
        common = set.intersection(*signed_by_value.values())
        if not common:
            # Different signed credentials, or a signed credential against
            # a source-independent patch payload: the plaintext evidence
            # itself is incompatible.  If every value instead derives from
            # the same signed byte through differing patch equations, the
            # signed byte is not in dispute and that is a patch conflict.
            return (PLAINTEXT_CONFLICT, None,
                    'signed plaintext disagrees with competing evidence')
    return PATCH_CONFLICT, None, 'original patches disagree'


def _target_origins(graph, node, values):
    "Pick representative origins supporting whichever values are present."
    result = []
    for value in sorted(values):
        origins = sorted(values[value], key=lambda o: (len(o.steps),
                                                       o.anchor.kind,
                                                       o.anchor.version,
                                                       o.anchor.offset))
        result.append((value, origins[:3]))
    return result


def _readbacks(graph, verdicts, start, end):
    "Locate contiguous known runs and their original credentials."
    runs: List[Readback] = []
    i = start
    while i < end:
        verdict = verdicts.get(i)
        if verdict is None or verdict[0] != KNOWN:
            i += 1
            continue
        value = verdict[1]
        node = graph.node(graph.target, i)

        # Prefer the longest contiguous patch payload: a diff-only or
        # literal run can be read back directly from the original patch.
        best = None
        for anchor in graph.anchors.get(node, ()):
            if anchor.value != value or anchor.kind not in ('extra', 'diff_only'):
                continue
            run = anchor.patch.dst_run_at(anchor.offset)
            hi = i + 1
            while hi < min(end, run.dst_end):
                nxt = verdicts.get(hi)
                if nxt is None or nxt[0] != KNOWN:
                    break
                hi += 1
            if best is None or hi - i > best[0] - best[1]:
                best = (hi, i, anchor, run)
        if best is not None:
            hi, lo, anchor, run = best
            runs.append(Readback(
                lo, hi - lo, 'patch', graph.target, anchor.payload_offset,
                anchor.patch.name,
                (anchor.patch.extra_file_offset
                 if anchor.kind == 'extra'
                 else anchor.patch.diff_file_offset),
                anchor.kind, anchor.label))
            i = hi
            continue

        # A contiguous resolved run whose bytes match signed plaintext at
        # the same offsets can be read back from that signature, even if
        # the values themselves arrived through patch equations.
        signed = dict(graph.h.signed.get(graph.target, {}))
        hi = i
        while hi < end:
            entry = signed.get(hi)
            current = verdicts.get(hi)
            if (entry is None or current is None or
                    current[0] != KNOWN or entry.value != current[1]):
                break
            hi += 1
        if hi > i:
            runs.append(Readback(i, hi - i, 'signed', graph.target, i,
                                 None, None, None,
                                 signed[i].label))
            i = hi
            continue

        runs.append(Readback(i, 1, 'target', graph.target, i))
        i += 1
    return runs


def _group(verdicts, start, end, kind):
    "Return contiguous ranges of a given non-known verdict kind."
    ranges = []
    i = start
    while i < end:
        if verdicts[i][0] != kind:
            i += 1
            continue
        lo = i
        cause = verdicts[i][2]
        i += 1
        while (i < end and verdicts[i][0] == kind and
               verdicts[i][2] == cause):
            i += 1
        ranges.append((lo, i, cause))
    return ranges


def resolve_window(history: History, target: str, start: int, length: int) -> Window:
    """resolve_window(history, target, start, length) -> Window

    Reconstruct only ``target[start:start+length]`` from the evidence in
    ``history``.  Bytes with a complete chain of evidence are returned; the
    rest are classified as missing old bytes, conflicting patches, or
    signed plaintext which disagrees with a patch.
    """
    if target not in history.lengths:
        raise HistoryError("unknown target version %r" % target)
    if start < 0:
        raise HistoryError("negative window start")
    if length < 0:
        raise HistoryError("negative window length")
    total = history.lengths[target]
    end = min(total, start + length)

    graph = _Graph(history, target)
    graph.close(start, end)
    candidates = _propagate(graph)

    verdicts: Dict[int, Tuple[str, Optional[int], Optional[str]]] = {}
    for offset in range(start, start + length):
        if offset >= total:
            verdicts[offset] = ('unread', None,
                                'beyond the declared target length')
            continue
        node = graph.node(target, offset)
        values = candidates.get(node, {})
        verdicts[offset] = _classify(values)

    window = Window(target=target, start=start, length=length,
                    verdicts=verdicts,
                    signed={o: b.value for o, b in
                            history.signed.get(target, {}).items()})
    window.readbacks = _readbacks(graph, verdicts, start, end)

    for lo, hi, cause in _group(verdicts, start, end, MISSING):
        window.gaps.append(Gap(lo, hi - lo, MISSING, cause))
    for lo, hi, cause in _group(verdicts, start, end, PATCH_CONFLICT):
        window.conflicts.append(Conflict(lo, hi - lo, PATCH_CONFLICT,
                                         (), (), cause))
    for lo, hi, cause in _group(verdicts, start, end, PLAINTEXT_CONFLICT):
        window.conflicts.append(Conflict(lo, hi - lo, PLAINTEXT_CONFLICT,
                                         (), (), cause))
    for lo, hi, cause in _group(verdicts, start, start + length, 'unread'):
        window.conflicts.append(Conflict(lo, hi - lo, 'unread', (), (), cause))

    _attach_peer_details(graph, candidates, window)
    _attach_sources(graph, candidates, window)
    unread = sum(1 for v in verdicts.values() if v[0] == 'unread')
    if graph.saturated:
        window.confidence['bounded'] = (
            'evidence fan-out was bounded; some derived values may be '
            'dropped')

    known = sum(1 for v in verdicts.values() if v[0] == KNOWN)
    window.stats = {
        'nodes': len(graph.keys),
        'edges': len(graph.edges),
        'known': known,
        'missing': sum(1 for v in verdicts.values() if v[0] == MISSING),
        'patch_conflict': sum(1 for v in verdicts.values()
                              if v[0] == PATCH_CONFLICT),
        'plaintext_conflict': sum(1 for v in verdicts.values()
                                  if v[0] == PLAINTEXT_CONFLICT),
        'unread': unread,
    }
    if window.stats['unread']:
        window.confidence['unread'] = (
            'requested window extends beyond the declared target length')
    if window.conflicts:
        window.confidence['conflicts'] = 'unresolved evidence disagreement'
    if window.gaps:
        window.confidence['gaps'] = 'incomplete evidence'
    if not window.conflicts and not window.gaps and not window.stats['unread']:
        window.confidence['complete'] = 'window fully resolved'
    return window


def _attach_peer_details(graph, candidates, window):
    "Fill conflict records with the exact witnesses behind each value."
    for index, conflict in enumerate(list(window.conflicts)):
        if conflict.kind == 'unread':
            continue
        patch_by_value: Dict[int, Set[str]] = defaultdict(set)
        signed_by_value: Dict[int, Set[Tuple[str, int, int]]] = defaultdict(set)
        for offset in range(conflict.start, conflict.start + conflict.length):
            node = graph.node(graph.target, offset)
            for value, origins in candidates.get(node, {}).items():
                for origin in origins:
                    anchor = origin.anchor
                    if anchor.patch is not None:
                        patch_by_value[value].add(anchor.patch.name)
                    for eid in origin.steps:
                        patch_by_value[value].add(graph.edges[eid][3].name)
                    if anchor.kind == 'signed':
                        signed_by_value[value].add(
                            (anchor.version, anchor.offset, anchor.value))
        witnesses = []
        for value in sorted(patch_by_value):
            witnesses.append((value, tuple(sorted(patch_by_value[value]))))
        names = sorted({name for _, group in witnesses for name in group})
        signed_refs = sorted({ref for group in signed_by_value.values()
                              for ref in group})
        if conflict.kind == PATCH_CONFLICT:
            detail = 'value witnesses: ' + '; '.join(
                '%d from %s' % (value, ', '.join(group))
                for value, group in witnesses)
        else:
            signed_names = ['%s[%d]=%d' % (v, o, b) for v, o, b in signed_refs]
            detail = ('signed ' + ', '.join(signed_names) +
                      ' contradicts patch values ' +
                      '; '.join('%d from %s' % (value, ', '.join(group))
                                for value, group in witnesses))
        window.conflicts[index] = Conflict(
            conflict.start, conflict.length, conflict.kind,
            tuple(names), tuple(signed_refs), detail, tuple(witnesses))


def _attach_sources(graph, candidates, window):
    "Record, per target offset, the values and evidence families."
    for offset in range(window.start, window.start + window.length):
        verdict = window.verdicts.get(offset)
        if verdict is None or verdict[0] == 'unread':
            continue
        node = graph.node(graph.target, offset)
        values = candidates.get(node, {})
        if not values:
            window.sources[offset] = [{'kind': MISSING}]
            continue
        entries = []
        for value, origins in _target_origins(graph, node, values):
            for origin in origins:
                entries.append({
                    'value': value,
                    'anchor': origin.anchor.kind,
                    'version': origin.anchor.version,
                    'offset': origin.anchor.offset,
                    'patch': origin.anchor.patch.name
                    if origin.anchor.patch else None,
                    'paths': [graph.edges[eid][3].name
                              for eid in origin.steps],
                })
        window.sources[offset] = entries


def load_history(spec: Mapping) -> History:
    """Build a History from a JSON-compatible description.

    Example::

        {"versions": {"A": 120, "B": 120},
         "patches": [{"src": "A", "dst": "B", "path": "A-B.bsdiff40"}],
         "signed": {"A": [[3, 65, "a"], [4, 66, "b"]]}}

    Patches may carry either ``path`` or ``data`` (raw bytes).  Signed items
    are ``[offset, value]`` or ``[offset, value, label]``.
    """
    history = History(spec['versions'])
    for item in spec.get('patches', ()):
        src, dst = item['src'], item['dst']
        if 'path' in item:
            history.add_file(src, dst, item['path'], item.get('name'))
        else:
            data = item['data']
            if isinstance(data, str):
                data = data.encode('latin1')
            history.add_patch(Patch(src, dst, data, item.get('name')))
    for version, items in spec.get('signed', {}).items():
        for item in items:
            history.sign_many(version, [tuple(item)])
    return history


def _finalize_output(window: Window):
    """Assign output-file offsets to known spans.

    The evidence file contains only resolved bytes, concatenated in target
    order; unresolved positions are not emitted at all.  Each readback span
    therefore maps a target range to an explicit output offset, and gaps and
    conflicts remain target-only records.
    """
    readbacks = []
    output_pos = 0
    expected = window.start
    for rb in window.readbacks:
        if rb.target_start < expected:
            raise HistoryError("overlapping readback spans")
        if rb.target_start > expected:
            # A gap precedes this span: bytes are not emitted for it.
            pass
        ordered = replace(rb, output_offset=output_pos)
        readbacks.append(ordered)
        output_pos += rb.length
        expected = rb.target_start + rb.length
    window.readbacks = readbacks


def build_window_files(history: History, window: Window,
                       target_path: str, evidence_path: str) -> None:
    """Write the evidence-only target window and its manifest.

    The window file contains only resolved bytes, concatenated in target
    order.  A target range with no sufficient evidence is simply absent from
    the file; it is recorded in ``gaps`` or ``conflicts`` and never
    represented by placeholder bytes.  Every known span records its
    ``output_offset`` in this file and its absolute ``target_start``.  A
    direct patch payload additionally records the original patch name, the
    diff/extra payload kind, the compressed block's file offset
    (``block_file_offset``), and the uncompressed offset within that block
    (``payload_offset``).  Derived spans of length one point back through
    ``sources``.
    """
    _finalize_output(window)
    data = bytearray()
    for rb in window.readbacks:
        for offset in range(rb.target_start, rb.target_start + rb.length):
            value = window.byte(offset)
            if value is None:
                raise HistoryError("readback span contains an unresolved byte")
            data.append(value)
    with open(target_path, 'wb') as fo:
        fo.write(data)
    manifest = window.as_dict()
    manifest['window_file'] = os.path.basename(target_path)
    manifest['window_end'] = window.end
    manifest['output_size'] = len(data)
    manifest['output_layout'] = (
        'resolved bytes concatenated in target order; unresolved target '
        'ranges are absent and appear only in gaps/conflicts')
    with open(evidence_path, 'w', encoding='utf-8') as fo:
        json.dump(manifest, fo, indent=2, sort_keys=True)
        fo.write('\n')


def main(argv=None):
    "Command-line entry point: resolve a window from a JSON history."
    parser = argparse.ArgumentParser(
        prog='bspatch4-window',
        description='Resolve a window of a version from a patch history.')
    parser.add_argument('history', help='JSON history description')
    parser.add_argument('target', help='target version name')
    parser.add_argument('start', type=int, help='window start offset')
    parser.add_argument('length', type=int, help='window length in bytes')
    parser.add_argument('-o', '--output', help='window bytes output path')
    parser.add_argument('-e', '--evidence', help='evidence manifest path')
    parser.add_argument('--json', action='store_true',
                        help='print the manifest to stdout')
    args = parser.parse_args(argv)

    with open(args.history, encoding='utf-8') as fi:
        spec = json.load(fi)
    base = os.path.dirname(os.path.abspath(args.history))
    for item in spec.get('patches', ()):
        if 'path' in item and not os.path.isabs(item['path']):
            item['path'] = os.path.join(base, item['path'])
    history = load_history(spec)
    window = resolve_window(history, args.target, args.start, args.length)
    if args.output or args.evidence:
        build_window_files(history, window,
                           args.output or args.target + '.window',
                           args.evidence or args.target + '.evidence.json')
    if args.json or not (args.output or args.evidence):
        print(window.to_json(indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
