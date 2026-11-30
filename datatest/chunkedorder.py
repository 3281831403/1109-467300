"""Order validation for long sequences divided into small volumes.

A chunked sequence is a sequence whose values are stored in many small,
separately readable volumes. Values are read only when
:class:`difflib.SequenceMatcher` asks for them---they are not copied
into a list first. Because the matcher is given the *whole* sequence,
the ``Missing`` and ``Extra`` differences and their indexes are the
same as those produced by :meth:`validate.order` on the complete
sequence (including its global "popular item" rules).

A signed manifest (a :class:`Manifest`) lists the volumes in their
fixed order and gives each volume's length. Volume keys must be text
or integers. A reader/open function is called as
``reader(volume_key, position)`` and must return the value stored at
that original position.
"""

__all__ = [
    'Manifest',
    'Volume',
    'ChunkedSequence',
    'ChunkedOrderResult',
    'ChunkLocation',
    'order_chunks',
    'order_volumes',
    'order_segments',
    'order_pages',
    'validate_order',
]

import inspect
import numbers

from ._compatibility.collections.abc import Iterable
from ._compatibility.collections.abc import Mapping
from ._compatibility.collections.abc import Sequence
from .differences import Extra
from .differences import Missing
from ._utils import string_types


def _is_integer(value):
    return isinstance(value, numbers.Integral) and not isinstance(value, bool)


def _is_key(value):
    """Volume keys are limited to text or integer values."""
    return isinstance(value, string_types) or _is_integer(value)


def _get_named(entry, names, default=None):
    for name in names:
        if hasattr(entry, name):
            return getattr(entry, name)
    return default


def _get_loader_arity(loader):
    """Return the number of positional arguments accepted by *loader*.

    A return value of 2 means ``loader(key, position)``; 1 means
    ``loader(position)``. Values greater than 2 are treated as
    ``loader(key, position, volume)``.
    """
    try:
        signature = inspect.signature(loader)
    except (AttributeError, TypeError, ValueError):
        return 2

    parameters = list(signature.parameters.values())
    for parameter in parameters:
        if parameter.kind == parameter.VAR_POSITIONAL:
            return 2

    count = 0
    for parameter in parameters:
        if parameter.kind in (parameter.POSITIONAL_ONLY,
                              parameter.POSITIONAL_OR_KEYWORD):
            count += 1
    return count


class Volume(object):
    """Describes one volume in a :class:`Manifest`.

    *key* is the original volume number (text or integer). *length* is
    the number of values in the volume. *offset* is assigned by the
    manifest. *accessor* is an optional callable that accepts a
    position within the volume. *keys* optionally holds the original
    element identifiers for each position. *signature* is optional
    metadata (a checksum or signature) that is carried through but does
    not affect order validation.
    """
    __slots__ = ('key', 'length', 'offset', 'accessor', 'keys', 'signature')

    def __init__(self, key, length, offset=0, accessor=None, keys=None,
                 signature=None):
        self.key = key
        self.length = length
        self.offset = offset
        self.accessor = accessor
        self.keys = tuple(keys) if keys is not None else None
        self.signature = signature

    def __len__(self):
        return self.length

    def __iter__(self):
        return iter((self.key, self.length))

    def __getitem__(self, index):
        return (self.key, self.length)[index]

    def __repr__(self):
        cls_name = self.__class__.__name__
        return '{0}({1!r}, {2!r})'.format(cls_name, self.key, self.length)


class Manifest(object):
    """An ordered list of the volumes in a chunked sequence.

    A manifest can be built from:

    * a mapping of ``key`` to length (integer) or values
    * an iterable of ``(key, length)`` pairs
    * an iterable of ``(key, values)`` pairs
    * an iterable of :class:`Volume` objects or mappings with ``key``
      plus ``length`` or ``values``

    The order of the manifest is the order of the complete sequence.
    """
    def __init__(self, volumes):
        if isinstance(volumes, Manifest):
            self._volumes = list(volumes._volumes)
            self._by_key = dict(volumes._by_key)
            self._length = volumes._length
            return

        if isinstance(volumes, Mapping):
            volumes = list(volumes.items())

        self._volumes = []
        self._by_key = {}
        self._length = 0

        for index, entry in enumerate(volumes):
            volume = self._make_volume(entry, index)
            key = volume.key
            if not _is_key(key):
                msg = 'volume keys must be text or integers, got {0!r}'
                raise TypeError(msg.format(key))
            if key in self._by_key:
                msg = 'volume keys must be unique, got duplicate key {0!r}'
                raise ValueError(msg.format(key))
            volume.offset = self._length
            self._by_key[key] = len(self._volumes)
            self._volumes.append(volume)
            self._length += volume.length

    @staticmethod
    def _make_volume(entry, index):
        if isinstance(entry, Volume):
            return entry

        if isinstance(entry, Mapping):
            key = entry.get('key', entry.get('volume',
                          entry.get('volume_key', entry.get('name', index))))
            signature = entry.get('signature')
            if 'values' in entry:
                values = entry['values']
                return Volume(key, len(values),
                              accessor=lambda position: values[position],
                              keys=entry.get('keys'),
                              signature=signature)
            if 'length' in entry:
                return Volume(key, entry['length'],
                              accessor=entry.get('accessor'),
                              keys=entry.get('keys'),
                              signature=signature)
            msg = 'volume descriptor must contain "length" or "values"'
            raise TypeError(msg)

        if isinstance(entry, (tuple, list)) and len(entry) == 2:
            key, payload = entry
            if _is_integer(payload):
                return Volume(key, payload)
            if isinstance(payload, Mapping):
                accessor = payload.get('accessor')
                keys = payload.get('keys')
                signature = payload.get('signature')
                if 'values' in payload:
                    values = payload['values']
                    return Volume(key, len(values),
                                  accessor=lambda position: values[position],
                                  keys=keys, signature=signature)
                return Volume(key, payload['length'],
                              accessor=accessor, keys=keys,
                              signature=signature)
            if isinstance(payload, Volume):
                return Volume(key, payload.length,
                              accessor=payload.accessor, keys=payload.keys,
                              signature=payload.signature)
            for name in ('read', 'load', 'get'):
                method = getattr(payload, name, None)
                if callable(method):
                    return Volume(key, len(payload),
                                  accessor=lambda position, method=method: method(position))
            return Volume(key, len(payload),
                          accessor=lambda position: payload[position])

        # Objects with named attributes (custom volume handles).
        has_length = hasattr(entry, 'length') or hasattr(entry, '__len__')
        if has_length:
            key = _get_named(entry, ('key', 'volume', 'volume_key', 'name', 'page'), index)
            if hasattr(entry, 'length'):
                length = entry.length
            else:
                length = len(entry)

            keys = _get_named(entry, ('keys',))
            if callable(keys):
                keys = keys()
            if keys is not None:
                keys = tuple(keys)
                if len(keys) != length:
                    msg = 'volume {0!r}: keys and values have different lengths'
                    raise ValueError(msg.format(key))

            accessor = None
            for name in ('load', 'read', 'get'):
                method = getattr(entry, name, None)
                if callable(method):
                    accessor = lambda position, method=method: method(position)
                    break
            return Volume(key, length, accessor=accessor, keys=keys,
                          signature=_get_named(entry, ('signature',)))

        msg = 'invalid volume descriptor: {0!r}'
        raise TypeError(msg.format(entry))

    def __len__(self):
        return len(self._volumes)

    def __iter__(self):
        return iter(self._volumes)

    def __getitem__(self, index):
        return self._volumes[index]

    def __repr__(self):
        cls_name = self.__class__.__name__
        return '{0}({1!r})'.format(cls_name,
                                   [(v.key, v.length) for v in self._volumes])

    @property
    def keys(self):
        """The volume keys, in sequence order."""
        return [v.key for v in self._volumes]

    @property
    def volumes(self):
        return list(self._volumes)

    @property
    def total_length(self):
        return self._length

    def items(self):
        return [(v.key, v.length) for v in self._volumes]

    def offset(self, key):
        """Return the global offset at which volume *key* starts."""
        try:
            return self._volumes[self._by_key[key]].offset
        except KeyError:
            raise KeyError(key)

    def length(self, key):
        """Return the number of values in volume *key*."""
        try:
            return self._volumes[self._by_key[key]].length
        except KeyError:
            raise KeyError(key)

    length_of = length

    def volume(self, key):
        try:
            return self._volumes[self._by_key[key]]
        except KeyError:
            raise KeyError(key)


class ChunkedSequence(Sequence):
    """A read-only sequence backed by the volumes described by *manifest*.

    *manifest* can be a :class:`Manifest` or any input accepted by it.
    *loader* is called as ``loader(volume_key, position)`` for every
    access. A one-argument loader is called with the position only; a
    three-argument loader also receives the :class:`Volume`. Instead of
    a callable, *loader* can be an object with a ``load()``, ``read()``
    or ``get()`` method.

    If a volume in the manifest already provides an accessor or values,
    no loader is needed for that volume. Values are never copied into
    an internal list. An optional *cache_size* enables a small bounded
    cache (disabled by default).
    """
    def __init__(self, manifest, loader=None, cache_size=0):
        self.manifest = Manifest(manifest)
        self._volumes = self.manifest.volumes
        self._starts = [v.offset for v in self._volumes]
        self._length = self.manifest.total_length
        self._by_key = dict(self.manifest._by_key)
        self._loader = loader
        self._cache_size = max(0, int(cache_size))
        self._cache = {}
        self._cache_order = []

        if loader is None:
            missing = [v.key for v in self._volumes if v.accessor is None]
            if missing:
                msg = 'a loader is required for volumes: {0!r}'
                raise TypeError(msg.format(missing))

    def __len__(self):
        return self._length

    def __repr__(self):
        cls_name = self.__class__.__name__
        return '{0}({1!r}, loader={2!r})'.format(
            cls_name, self.manifest, self._loader)

    def _volume_index(self, offset):
        if offset < 0:
            offset += self._length
        if not 0 <= offset < self._length:
            raise IndexError('chunked sequence index out of range')
        lo = 0
        hi = len(self._starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self._starts[mid] <= offset:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def _load(self, volume_index, position):
        cache_key = (volume_index, position)
        if self._cache_size and cache_key in self._cache:
            return self._cache[cache_key]

        volume = self._volumes[volume_index]
        if volume.accessor is not None:
            value = volume.accessor(position)
        else:
            value = self._call_loader(volume, position)

        if self._cache_size:
            self._cache[cache_key] = value
            self._cache_order.append(cache_key)
            if len(self._cache_order) > self._cache_size:
                oldest = self._cache_order.pop(0)
                self._cache.pop(oldest, None)
        return value

    def _call_loader(self, volume, position):
        loader = self._loader
        if loader is None:
            msg = 'no values or loader available for volume {0!r}'
            raise TypeError(msg.format(volume.key))

        if not callable(loader):
            for name in ('load', 'read', 'get'):
                method = getattr(loader, name, None)
                if callable(method):
                    loader = method
                    break
            else:
                msg = 'loader must be callable, got {0!r}'
                raise TypeError(msg.format(loader))

        arity = _get_loader_arity(loader)
        if arity >= 3:
            return loader(volume.key, position, volume)
        if arity == 1:
            return loader(position)
        return loader(volume.key, position)

    def __getitem__(self, offset):
        if isinstance(offset, slice):
            return [self[i] for i in range(*offset.indices(self._length))]
        if offset < 0:
            offset += self._length
        volume_index = self._volume_index(offset)
        position = offset - self._starts[volume_index]
        return self._load(volume_index, position)

    def __iter__(self):
        for volume_index, volume in enumerate(self._volumes):
            for position in range(volume.length):
                yield self._load(volume_index, position)

    # Metadata used to map differences back to the actual volumes.
    @property
    def keys(self):
        """The volume keys, in sequence order."""
        return self.manifest.keys

    def offset(self, key):
        """Return the global offset at which volume *key* starts."""
        return self.manifest.offset(key)

    def volume_length(self, key):
        """Return the number of values in volume *key*."""
        return self.manifest.length(key)

    def volume_at(self, offset):
        """Return the volume key that contains *offset*."""
        if offset < 0:
            offset += self._length
        if not 0 <= offset < self._length:
            raise IndexError('chunked sequence index out of range')
        return self._volumes[self._volume_index(offset)].key

    def owner_index(self, offset):
        """Return the index of the volume that owns an insertion point.

        An insertion at the start of a volume belongs to that volume
        (position 0), which keeps per-volume results consistent with
        the reported global index. An insertion at the very end belongs
        to the last volume.
        """
        if not self._volumes:
            raise IndexError('chunked sequence is empty')
        if offset >= self._length:
            return len(self._volumes) - 1
        if offset < 0:
            offset += self._length
        if offset < 0:
            raise IndexError('chunked sequence index out of range')
        return self._volume_index(offset)

    def owner_key(self, offset):
        return self._volumes[self.owner_index(offset)].key

    def is_boundary(self, offset):
        """Return True when *offset* is at a volume boundary."""
        if offset == 0 or offset == self._length:
            return True
        return offset in self._starts[1:]


class ChunkLocation(object):
    """Describes where a difference is positioned in a chunked sequence.

    For a ``Missing`` value, ``kind`` is ``'seam'`` when its insertion
    point is at the start of a volume (or at the very beginning or end
    of the sequence) and ``'interior'`` when it is inside a volume.
    ``volume`` is the volume that owns the position; at a seam,
    ``before`` and ``after`` name the volumes on either side.
    """
    __slots__ = ('_kind', '_volume', '_position', '_before', '_after')

    def __init__(self, kind, volume, position, before=None, after=None):
        self._kind = kind
        self._volume = volume
        self._position = position
        self._before = before
        self._after = after

    @property
    def kind(self):
        return self._kind

    @property
    def volume(self):
        return self._volume

    @property
    def position(self):
        return self._position

    @property
    def before(self):
        return self._before

    @property
    def after(self):
        return self._after

    @property
    def at_seam(self):
        return self._kind == 'seam'

    @property
    def interior(self):
        return self._kind == 'interior'

    def __getitem__(self, key):
        if key in ('kind', 'volume', 'position', 'before', 'after'):
            return getattr(self, key)
        raise KeyError(key)

    def __iter__(self):
        return iter((self._kind, self._volume, self._position))

    def __eq__(self, other):
        if isinstance(other, ChunkLocation):
            return self._as_tuple() == other._as_tuple()
        if isinstance(other, tuple):
            return self._tuple_or_none() == other
        return NotImplemented

    def __ne__(self, other):
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    def _as_tuple(self):
        return (self._kind, self._volume, self._position,
                self._before, self._after)

    def _tuple_or_none(self):
        if self._before is None and self._after is None:
            return (self._kind, self._volume, self._position)
        return self._as_tuple()

    def _asdict(self):
        return {
            'kind': self._kind,
            'volume': self._volume,
            'position': self._position,
            'before': self._before,
            'after': self._after,
        }

    def __repr__(self):
        return 'ChunkLocation({0!r}, {1!r}, {2!r})'.format(
            self._kind, self._volume, self._position)


class ChunkedOrderResult(list):
    """The differences produced by a chunked order validation.

    The object is a normal list of ``Missing`` and ``Extra``
    differences, so it compares equal to the list that the old
    ``validate.order`` behavior produces. It also keeps the sequence
    metadata needed to locate each difference in the actual volumes.
    """
    def __init__(self, sequence, requirement, differences):
        list.__init__(self, differences)
        self.sequence = sequence
        self.manifest = sequence.manifest
        self.requirement = requirement

    @property
    def differences(self):
        return self

    @property
    def volumes(self):
        return self.sequence.keys

    @property
    def chunks(self):
        return self.sequence.keys

    def _subset(self, differences):
        return self.__class__(self.sequence, self.requirement, differences)

    def location(self, difference):
        """Return the :class:`ChunkLocation` of *difference*."""
        index = difference.args[0][0]
        keys = self.sequence.keys
        if not keys:
            return ChunkLocation('seam', None, index)

        if index >= len(self.sequence):
            last = keys[-1]
            return ChunkLocation('seam', last,
                                 self.sequence.volume_length(last),
                                 before=last, after=None)

        if isinstance(difference, Missing):
            if index == 0:
                first = keys[0]
                return ChunkLocation('seam', first, 0,
                                     before=None, after=first)
            if self.sequence.is_boundary(index):
                owner = self.sequence.owner_index(index)
                volume = keys[owner]
                before = keys[owner - 1]
                return ChunkLocation('seam', volume, 0,
                                     before=before, after=volume)

        owner = self.sequence.owner_index(index)
        volume = keys[owner]
        position = index - self.sequence.offset(volume)
        return ChunkLocation('interior', volume, position)

    locate = location

    def is_seam(self, difference):
        """Return True if *difference* is at a volume seam."""
        return self.location(difference).at_seam

    def volume_of(self, difference):
        """Return the volume key that *difference* belongs to."""
        return self.location(difference).volume

    chunk_of = volume_of

    def volume_at(self, offset):
        """Return the volume key that contains the global *offset*."""
        return self.sequence.owner_key(offset)

    def volumes_for(self, start, stop=None):
        """Return the volume keys that intersect a global range."""
        if stop is None:
            stop = start + 1
        if start < 0:
            start += len(self.sequence)
        if stop < 0:
            stop += len(self.sequence)
        start = max(0, start)
        stop = min(len(self.sequence), stop)
        if stop <= start:
            return []
        first = self.sequence.owner_index(start)
        last = self.sequence.owner_index(max(start, stop - 1))
        return self.sequence.keys[first:last + 1]

    def for_chunk(self, key):
        """Return only the differences that belong to volume *key*.

        Every difference is assigned to exactly one volume, so the
        per-volume results partition the global result and a duplicate
        value at a volume boundary is never counted twice.
        """
        owner = self.manifest._by_key[key]
        selection = [diff for diff in self
                     if self.sequence.owner_index(diff.args[0][0]) == owner]
        return self._subset(selection)

    chunk = for_chunk
    by_chunk = for_chunk
    for_volume = for_chunk
    only = for_chunk
    differences_for = for_chunk

    def by_volume(self):
        """Return a mapping of volume key to its differences."""
        return dict((key, self.for_chunk(key)) for key in self.sequence.keys)

    def raise_for_errors(self, msg=None):
        """Raise :class:`ValidationError` when differences are present."""
        if not self:
            return
        from .validation import ValidationError
        raise ValidationError(self, msg or 'does not match required order')


def _is_volume_collection(obj):
    """Return True if *obj* looks like an iterable of volume handles."""
    if isinstance(obj, (ChunkedSequence, Manifest)):
        return True
    if isinstance(obj, Mapping) or isinstance(obj, string_types):
        return False
    if not isinstance(obj, Iterable):
        return False
    try:
        values = list(obj)
    except TypeError:
        return False
    if not values:
        return True
    for value in values:
        if isinstance(value, Volume):
            continue
        if isinstance(value, Mapping) and ('length' in value or 'values' in value):
            continue
        if isinstance(value, (tuple, list)) and len(value) == 2:
            key, payload = value
            if _is_key(key) and not isinstance(key, tuple) \
                    and (payload is None or isinstance(payload, Iterable)
                         or hasattr(payload, 'read')
                         or isinstance(payload, Volume)):
                continue
        has_length = hasattr(value, 'length') or hasattr(value, '__len__')
        has_access = any(callable(getattr(value, name, None))
                         for name in ('load', 'read', 'get'))
        if has_length and has_access:
            continue
        if has_length and isinstance(value, Sequence) \
                and not isinstance(value, string_types):
            continue  # A page of values (no separate reader).
        return False
    return True


def _as_chunked(data, loader=None, manifest=None):
    """Return a ChunkedSequence for chunked inputs else return None.

    Only explicit chunked inputs (Manifest, ChunkedSequence, manifests
    with ``length`` entries, or handles with ``key`` and a reader) are
    converted. An ordinary list of ``(key, value)`` tuples is *not*
    treated as a chunked sequence.
    """
    if isinstance(data, ChunkedSequence):
        return data

    if manifest is not None:
        if isinstance(data, Manifest):
            manifest = data
            data = None
        return _from_manifest(manifest, data, loader)

    if isinstance(data, Manifest):
        return ChunkedSequence(data, loader=loader)

    if _is_volume_collection(data):
        return ChunkedSequence(data, loader=loader)

    return None


def _from_manifest(manifest, source=None, loader=None):
    """Build a ChunkedSequence from a manifest and a source.

    *source* can be a mapping of volume key to values/handles, an
    iterable of volume handles (which are re-ordered to match the
    manifest), a callable reader, or None when *loader* is supplied.
    """
    manifest = Manifest(manifest)

    if source is None:
        return ChunkedSequence(manifest, loader=loader)

    if loader is None and callable(source):
        loader = source
        source = None

    if source is None:
        return ChunkedSequence(manifest, loader=loader)

    if loader is None:
        for name in ('load', 'read', 'get'):
            method = getattr(source, name, None)
            if callable(method) and not isinstance(source, Mapping):
                return ChunkedSequence(manifest, loader=source)

    if isinstance(source, ChunkedSequence):
        source = dict((v.key, v) for v in source.manifest.volumes)

    if isinstance(source, Mapping):
        volumes = []
        for entry in manifest:
            try:
                payload = source[entry.key]
            except KeyError:
                msg = 'manifest volume {0!r} is not present in source'
                raise KeyError(msg.format(entry.key))
            if isinstance(payload, Volume):
                volume = Volume(entry.key, payload.length,
                                accessor=payload.accessor, keys=payload.keys,
                                signature=payload.signature)
            elif isinstance(payload, Mapping) and 'values' in payload:
                values = payload['values']
                volume = Volume(entry.key, len(values),
                                accessor=lambda p, values=values: values[p],
                                keys=payload.get('keys'),
                                signature=payload.get('signature'))
            elif isinstance(payload, Mapping) and 'length' in payload:
                volume = Volume(entry.key, payload['length'],
                                accessor=payload.get('accessor'),
                                keys=payload.get('keys'),
                                signature=payload.get('signature'))
            elif callable(payload):
                volume = Volume(entry.key, entry.length,
                                accessor=lambda p, payload=payload: payload(p),
                                signature=entry.signature)
            elif hasattr(payload, 'read') or hasattr(payload, 'load') or \
                    (isinstance(payload, Sequence) and not isinstance(payload, string_types)):
                if isinstance(payload, Sequence) and not isinstance(payload, string_types):
                    volume = Volume(entry.key, entry.length,
                                    accessor=lambda p, payload=payload: payload[p],
                                    signature=entry.signature)
                else:
                    method = getattr(payload, 'load', None) or getattr(payload, 'read')
                    volume = Volume(entry.key, entry.length,
                                    accessor=lambda p, method=method: method(p),
                                    signature=entry.signature)
            else:
                volume = Volume(entry.key, entry.length)
            if volume.length != entry.length:
                msg = 'volume {0!r}: manifest length is {1!r} but source has {2!r}'
                raise ValueError(msg.format(entry.key, entry.length, volume.length))
            volumes.append(volume)
        return ChunkedSequence(volumes, loader=loader)

    # A sequence of volume handles: use the manifest as the authority
    # for the order and look up each handle by its key.
    handles = {}
    for handle in source:
        key = _get_named(handle, ('key', 'volume', 'volume_key', 'name', 'page'), None)
        if key is None:
            msg = 'volume handle does not provide a key: {0!r}'
            raise TypeError(msg.format(handle))
        if key in handles:
            msg = 'duplicate volume key in source: {0!r}'
            raise ValueError(msg.format(key))
        handles[key] = handle

    volumes = []
    for entry in manifest:
        try:
            handle = handles.pop(entry.key)
        except KeyError:
            msg = 'manifest volume {0!r} is not present in source'
            raise KeyError(msg.format(entry.key))
        if isinstance(handle, Volume):
            volumes.append(Volume(entry.key, handle.length,
                                  accessor=handle.accessor, keys=handle.keys,
                                  signature=handle.signature))
            continue
        accessor = None
        for name in ('load', 'read', 'get'):
            method = getattr(handle, name, None)
            if callable(method):
                accessor = lambda p, method=method: method(p)
                break
        else:
            if isinstance(handle, Sequence) and not isinstance(handle, string_types):
                accessor = lambda p, handle=handle: handle[p]
        volumes.append(Volume(entry.key, entry.length, accessor=accessor,
                              signature=entry.signature))

    return ChunkedSequence(volumes, loader=loader)


def order_chunks(data, requirement, loader=None, manifest=None,
                 cache_size=0):
    """Validate relative order of a chunked sequence against *requirement*.

    *data* can be a :class:`ChunkedSequence`, a :class:`Manifest`, or an
    iterable of volume descriptors. When *manifest* is given, *data*
    may be a mapping or iterable of volume handles that is re-ordered
    to match the manifest.

    The return value is a :class:`ChunkedOrderResult`, which is a list
    of ``Missing`` and ``Extra`` differences with the same type, index,
    and value as the old :meth:`validate.order` produces for the whole
    sequence. The list is empty when the sequences match.
    """
    sequence = _as_chunked(data, loader=loader, manifest=manifest)
    if sequence is None:
        msg = ('data must be a ChunkedSequence, a Manifest, or an '
               'iterable of volume descriptors')
        raise TypeError(msg)
    if cache_size:
        sequence._cache_size = max(0, int(cache_size))

    from .requirements import RequiredOrder
    requirement_object = RequiredOrder(requirement)
    result = requirement_object(sequence)
    if result is None:
        differences = []
    else:
        differences = list(result[0])
    return ChunkedOrderResult(sequence, requirement, differences)


def order_pages(pages, requirement, loader=None, page_lengths=None):
    """Validate page-by-page data without assembling a complete list.

    *pages* can be a sequence of page objects (each with a ``read()``
    method and optionally a ``key``) or a sequence of value sequences.
    Pages without a key are numbered by their position in *pages*.
    """
    if page_lengths is not None:
        if len(page_lengths) != len(pages):
            msg = 'page_lengths and pages must have the same length'
            raise ValueError(msg)

    entries = []
    for index, page in enumerate(pages):
        key = getattr(page, 'key', index)
        if page_lengths is not None and not hasattr(page, 'read'):
            entries.append((key, page_lengths[index]))
        else:
            entries.append((key, page))
    return order_chunks(entries, requirement, loader=loader)


order_volumes = order_chunks
order_segments = order_chunks
validate_order = order_chunks
