# Copyright (c) 2013, Mahmoud Hashemi
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are
# met:
#
#    * Redistributions of source code must retain the above copyright
#      notice, this list of conditions and the following disclaimer.
#
#    * Redistributions in binary form must reproduce the above
#      copyright notice, this list of conditions and the following
#      disclaimer in the documentation and/or other materials provided
#      with the distribution.
#
#    * The names of the contributors may not be used to endorse or
#      promote products derived from this software without specific
#      prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
# "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
# LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
# A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
# OWNER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
# SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
# LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
# DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
# THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
# (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

"""Python's built-in :mod:`functools` module builds several useful
utilities on top of Python's first-class function support.
``typeutils`` attempts to do the same for metaprogramming with types
and instances.
"""
import sys
import uuid
from collections import deque

_issubclass = issubclass


def make_sentinel(name='_MISSING', var_name=None, registry=None):
    """Creates and returns a new **instance** of a new class, suitable for
    usage as a "sentinel", a kind of singleton often used to indicate
    a value is missing when ``None`` is a valid input.

    Args:
        name (str): Name of the Sentinel
        var_name (str): Set this name to the name of the variable in
            its respective module enable pickleability. Note:
            pickleable sentinels should be global constants at the top
            level of their module.
        registry (SentinelRegistry): Optional handoff registry. When
            given, the registry is consulted (and populated) so that all
            calls with the same *name* on the same registry return the
            identical object, even when one call happens while restoring
            a handoff checkpoint and a later one happens in a plugin.
            Cannot be combined with *var_name*: registry-managed
            sentinels are resolved by registry name, never by Python
            module path.

    >>> make_sentinel(var_name='_MISSING')
    _MISSING

    The most common use cases here in boltons are as default values
    for optional function arguments, partly because of its
    less-confusing appearance in automatically generated
    documentation. Sentinels also function well as placeholders in queues
    and linked lists.

    .. note::

      By design, additional calls to ``make_sentinel`` with the same
      values will not produce equivalent objects.

      >>> make_sentinel('TEST') == make_sentinel('TEST')
      False
      >>> type(make_sentinel('TEST')) == type(make_sentinel('TEST'))
      False

      Registered sentinels are the exception: they are shared through
      their :class:`SentinelRegistry`.

      >>> reg = SentinelRegistry('handoff')
      >>> make_sentinel('TEST', registry=reg) is make_sentinel('TEST', registry=reg)
      True

    """
    if registry is not None:
        if var_name is not None:
            raise ValueError('registry-managed sentinels cannot also use var_name;'
                             ' handoff sentinels are resolved by registry name,'
                             ' not by module path')
        return registry.get(name)
    class Sentinel:
        def __init__(self):
            self.name = name
            self.var_name = var_name

        def __repr__(self):
            if self.var_name:
                return self.var_name
            return f'{self.__class__.__name__}({self.name!r})'

        if var_name:
            def __reduce__(self):
                return self.var_name

        def __bool__(self):
            return False

        def __copy__(self):
            return self

        def __deepcopy__(self, _memo):
            return self

    if var_name:
        frame = sys._getframe(1)
        module = frame.f_globals.get('__name__')
        if not module or module not in sys.modules:
            raise ValueError('Pickleable sentinel objects (with var_name) can only'
                             ' be created from top-level module scopes')
        Sentinel.__module__ = module

    return Sentinel()


class SentinelRegistry:
    """A named registry of shared handoff sentinels.

    Sentinels retrieved from a registry are stable singletons: the first
    :meth:`get` (or ``make_sentinel(name, registry=registry)``) for a
    given name creates the sentinel, and every later call returns the
    identical object. This lets a process restore working copies from
    handoff checkpoints *before* loading a plugin, and still have the
    restored values compare with ``is`` against the sentinels the plugin
    declares afterwards, as long as both go through the same registry.

    >>> reg = SentinelRegistry('corrections')
    >>> reg.get('KEEP') is reg.get('KEEP')
    True
    """

    def __init__(self, name):
        self.name = name
        self._sentinels = {}

    def get(self, name):
        """Return the sentinel registered under *name*, creating it on
        first use."""
        try:
            return self._sentinels[name]
        except KeyError:
            sentinel = make_sentinel(name)
            self._sentinels[name] = sentinel
            return sentinel

    def name_of(self, sentinel):
        """Return the registry name of a registered sentinel.

        Raises :exc:`KeyError` if the value is not one of this
        registry's sentinels.
        """
        for reg_name, candidate in self._sentinels.items():
            if candidate is sentinel:
                return reg_name
        raise KeyError(f'{sentinel!r} is not registered in {self!r}')

    def is_registered(self, value):
        """Check whether *value* is one of this registry's sentinels."""
        return any(value is sentinel for sentinel in self._sentinels.values())

    def __contains__(self, name):
        return name in self._sentinels

    def __repr__(self):
        return f'{self.__class__.__name__}({self.name!r})'


class HandoffError(ValueError):
    """Base class for errors raised by the sentinel handoff machinery."""


class UnknownFormatError(HandoffError):
    """Raised when a record is received from or exported to a format name
    that is not registered in the applicable :class:`HandoffConvention`.
    The error identifies the record and the sentinel field being
    processed."""

    def __init__(self, record_id, field, format_name):
        self.record_id = record_id
        self.field = field
        self.format_name = format_name
        location = f'record {record_id!r}'
        if field is not None:
            location += f' field {field!r}'
        super().__init__(f'{location}: unregistered handoff format {format_name!r}')


class UnknownMarkerError(HandoffError):
    """Raised when a sentinel field holds a marker that the applicable
    format or convention does not register. The error identifies the
    record and the field."""

    def __init__(self, record_id, field, marker, format_name=None):
        self.record_id = record_id
        self.field = field
        self.marker = marker
        self.format_name = format_name
        message = f'record {record_id!r} field {field!r}: unregistered sentinel marker {marker!r}'
        if format_name is not None:
            message += f' for format {format_name!r}'
        super().__init__(message)


class MergeConflictError(HandoffError):
    """Raised when two working copies both explicitly wrote the same field
    with different results since their most recent common version."""

    def __init__(self, record_id, fields):
        self.record_id = record_id
        self.fields = tuple(fields)
        joined = ', '.join(repr(field) for field in self.fields)
        super().__init__(f'record {record_id!r}: conflicting edits to field(s) {joined}')


class MergeBaseError(HandoffError):
    """Raised when two working copies have no unique most recent common
    version, so no merge base can be selected."""


class SentinelFormat:
    """The marker conventions of one interchange format for sentinel
    fields.

    Args:
        name (str): Name of the format, e.g. ``'supplier'``.
        markers (dict): Mapping of wire marker strings to registry names,
            used when reading a record in this format. Several markers
            may map to the same sentinel (e.g. ``'HOLD'`` and
            ``'LEGACY-HOLD'``).
        new_markers (dict): Mapping of registry names to the marker
            written for fields that were manually modified since
            receipt.

    Only fields designated as sentinel fields by the enclosing
    :class:`HandoffConvention` interpret these markers; all other text
    is preserved as-is.
    """

    def __init__(self, name, markers, new_markers):
        self.name = name
        self.markers = dict(markers)
        self.new_markers = dict(new_markers)

    def __repr__(self):
        return f'{self.__class__.__name__}({self.name!r})'


class HandoffConvention:
    """The application-provided conventions needed to receive, restore,
    and export handoff records.

    Args:
        registry (SentinelRegistry): The registry through which sentinel
            values are resolved, so restored values are identical
            (``is``) to plugin-declared sentinels.
        formats: Iterable of :class:`SentinelFormat` objects (or a dict
            of name to format) known to the application.
        sentinel_fields: Names of the record fields whose string values
            should be interpreted as sentinel markers. All other fields
            keep their text as-is.
    """

    def __init__(self, registry, formats, sentinel_fields):
        if not isinstance(registry, SentinelRegistry):
            raise TypeError(f'expected a SentinelRegistry, not {registry!r}')
        self.registry = registry
        if isinstance(formats, dict):
            formats = formats.values()
        self.formats = {fmt.name: fmt for fmt in formats}
        self.sentinel_fields = frozenset(sentinel_fields)

    @property
    def sentinel_names(self):
        """Registry names of all sentinels known to any registered format."""
        names = set()
        for fmt in self.formats.values():
            names.update(fmt.markers.values())
            names.update(fmt.new_markers)
        return frozenset(names)

    def get_format(self, format_name, record_id=None, field=None):
        """Look up a registered format, raising :exc:`UnknownFormatError`
        (identifying the record and field) if it is not registered."""
        try:
            return self.formats[format_name]
        except KeyError:
            raise UnknownFormatError(record_id, field, format_name) from None


_ABSENT = object()


def _new_version_id():
    return uuid.uuid4().hex


class _HandoffVersion:
    __slots__ = ('vid', 'parents', 'writes')

    def __init__(self, vid, parents, writes):
        self.vid = vid
        self.parents = tuple(parents)
        self.writes = frozenset(writes)


def _ancestor_ids(history, tip):
    seen = set()
    stack = [tip]
    while stack:
        vid = stack.pop()
        if vid in seen:
            continue
        version = history.get(vid)
        if version is None:
            continue
        seen.add(vid)
        stack.extend(version.parents)
    return seen


def _writes_between(history, ancestor_ids, base_ancestor_ids):
    writes = set()
    for vid in ancestor_ids - base_ancestor_ids:
        writes.update(history[vid].writes)
    return writes


def _first_sentinel_field(convention, fields):
    for field in fields:
        if field in convention.sentinel_fields:
            return field
    return None


class HandoffRecord:
    """A versioned record (e.g. a supplier correction form) whose
    sentinel fields survive being edited on independent working copies
    and merged back together.

    Use :meth:`receive` to import a record from a wire format,
    :meth:`split` to derive working copies, item assignment (or
    :meth:`set`) to edit a copy, :meth:`merge` to combine two copies,
    :meth:`export` to render a wire format, and
    :meth:`checkpoint`/:meth:`restore` to hand copies between processes.

    Explicit empty is written as ``None``. Sentinel fields only accept
    ``None`` or sentinels registered in the convention's registry, so a
    plugin can always tell "keep the old value" apart from "await
    re-sampling" with ``is``.
    """

    def __init__(self, record_id, convention, fields, received, history, tip):
        self.record_id = record_id
        self.convention = convention
        self._fields = fields
        self._received = received
        self._history = history
        self._tip = tip

    def __repr__(self):
        return f'{self.__class__.__name__}({self.record_id!r}, tip={self._tip!r})'

    def __getitem__(self, field):
        return self._fields[field]

    def __setitem__(self, field, value):
        self.set(field, value)

    def __contains__(self, field):
        return field in self._fields

    @property
    def fields(self):
        """A snapshot of the current field values."""
        return dict(self._fields)

    @property
    def received(self):
        """The raw notation each sentinel field was received in, kept so
        unmodified fields can be exported with their original notation."""
        return dict(self._received)

    @property
    def modified_fields(self):
        """The fields explicitly written at any version leading to this
        copy. Writing a field and later changing it back still counts as
        written."""
        writes = set()
        for vid in _ancestor_ids(self._history, self._tip):
            writes.update(self._history[vid].writes)
        return frozenset(writes)

    @classmethod
    def receive(cls, record_id, data, format_name, convention):
        """Import a record from a wire-format mapping. Sentinel fields
        hold registered markers (mapped to registry sentinels) or
        ``None``; all other fields are kept as-is. Unregistered formats
        or markers raise errors identifying the record and field."""
        fmt = convention.get_format(format_name, record_id,
                                    _first_sentinel_field(convention, data))
        fields, received = {}, {}
        for field, raw in data.items():
            if field not in convention.sentinel_fields:
                fields[field] = raw
                continue
            if raw is None:
                fields[field] = None
            elif isinstance(raw, str) and raw in fmt.markers:
                fields[field] = convention.registry.get(fmt.markers[raw])
            else:
                raise UnknownMarkerError(record_id, field, raw, format_name)
            received[field] = raw
        root = _HandoffVersion(_new_version_id(), (), ())
        return cls(record_id, convention, fields, received, {root.vid: root}, root.vid)

    def export(self, format_name):
        """Render the record in a wire format. Fields never manually
        rewritten keep the notation they were received in; modified
        fields use the format's new-notation markers; explicit empty
        stays ``None``. Exporting does not modify the record."""
        convention = self.convention
        fmt = convention.get_format(format_name, self.record_id,
                                    _first_sentinel_field(convention, self._fields))
        modified = self.modified_fields
        out = {}
        for field, value in self._fields.items():
            if field not in convention.sentinel_fields:
                out[field] = value
            elif field in modified:
                if value is None:
                    out[field] = None
                else:
                    try:
                        marker = fmt.new_markers[convention.registry.name_of(value)]
                    except KeyError:
                        raise UnknownMarkerError(self.record_id, field, value,
                                                 format_name) from None
                    out[field] = marker
            else:
                out[field] = self._received[field]
        return out

    def split(self):
        """Return a new working copy of this record. The copy shares this
        record's version history and can be edited and merged
        independently."""
        return HandoffRecord(self.record_id, self.convention, dict(self._fields),
                             dict(self._received), self._history, self._tip)

    def set(self, field, value):
        """Explicitly write *field* on this copy, advancing its version.
        Any explicit write counts as a manual modification, even if the
        value is later changed back."""
        if field not in self._fields:
            raise KeyError(f'record {self.record_id!r} has no field {field!r}')
        if (field in self.convention.sentinel_fields and value is not None
                and not self.convention.registry.is_registered(value)):
            raise HandoffError(
                f'record {self.record_id!r} field {field!r}: {value!r} is not a'
                ' registered handoff sentinel; use None for explicit empty')
        version = _HandoffVersion(_new_version_id(), (self._tip,), (field,))
        self._history[version.vid] = version
        self._fields[field] = value
        self._tip = version.vid

    def merge(self, other):
        """Three-way merge of two working copies of the same record.

        Fields written on only one side since the most recent common
        version keep that side's value; fields written on both sides
        must agree or a :exc:`MergeConflictError` is raised. Edits
        already present in the common history count only once. If the
        copies have no unique most recent common version,
        :exc:`MergeBaseError` is raised. Neither input is modified, and
        the merged record can be split and merged again.
        """
        if not isinstance(other, HandoffRecord):
            raise TypeError(f'can only merge with another HandoffRecord, not {other!r}')
        history = dict(self._history)
        for vid, version in other._history.items():
            existing = history.get(vid)
            if existing is not None and (existing.parents != version.parents
                                         or existing.writes != version.writes):
                raise MergeBaseError(
                    f'records {self.record_id!r} and {other.record_id!r}:'
                    f' inconsistent history for version {vid}')
            history[vid] = version
        anc_self = _ancestor_ids(history, self._tip)
        anc_other = _ancestor_ids(history, other._tip)
        common = anc_self & anc_other
        candidates = [vid for vid in common
                      if not any(vid != other_vid
                                 and vid in _ancestor_ids(history, other_vid)
                                 for other_vid in common)]
        if len(candidates) != 1:
            raise MergeBaseError(
                f'records {self.record_id!r} and {other.record_id!r}:'
                ' no unique most recent common version; cannot select a merge base')
        base_ancestors = _ancestor_ids(history, candidates[0])
        writes_self = _writes_between(history, anc_self, base_ancestors)
        writes_other = _writes_between(history, anc_other, base_ancestors)
        merged_fields = {}
        conflicts = []
        for field in set(self._fields) | set(other._fields):
            in_self = field in writes_self
            in_other = field in writes_other
            val_self = self._fields.get(field, _ABSENT)
            val_other = other._fields.get(field, _ABSENT)
            if in_self and not in_other:
                merged_fields[field] = self._fields[field]
            elif in_other and not in_self:
                merged_fields[field] = other._fields[field]
            elif val_self is val_other or val_self == val_other:
                merged_fields[field] = val_self
            elif in_self and in_other:
                conflicts.append(field)
            else:
                raise MergeBaseError(
                    f'records {self.record_id!r} and {other.record_id!r}:'
                    f' field {field!r} differs without a recorded edit')
        if conflicts:
            raise MergeConflictError(self.record_id, sorted(conflicts))
        version = _HandoffVersion(_new_version_id(), (self._tip, other._tip), ())
        history[version.vid] = version
        received = dict(self._received)
        for field, raw in other._received.items():
            received.setdefault(field, raw)
        return HandoffRecord(self.record_id, self.convention, merged_fields,
                             received, history, version.vid)

    def checkpoint(self):
        """Serialize this copy to a JSON-able dict for handoff to another
        process. Sentinels are encoded by registry name, never by Python
        module path."""
        registry = self.convention.registry
        fields = {}
        for field, value in self._fields.items():
            if value is not None and registry.is_registered(value):
                fields[field] = {'sentinel': registry.name_of(value)}
            else:
                fields[field] = {'value': value}
        return {
            'record': self.record_id,
            'tip': self._tip,
            'fields': fields,
            'received': dict(self._received),
            'history': [
                {'version': version.vid,
                 'parents': list(version.parents),
                 'writes': sorted(version.writes)}
                for version in self._history.values()
            ],
        }

    @classmethod
    def restore(cls, data, convention):
        """Restore a checkpoint produced by :meth:`checkpoint` using the
        application-provided *convention*. Checkpoints are
        self-contained, so any number of them can be restored in any
        order. Restored sentinels are identical (``is``) to those later
        declared via ``make_sentinel(name,
        registry=convention.registry)``."""
        try:
            record_id = data['record']
            tip = data['tip']
            raw_fields = data['fields']
            received = data['received']
            raw_history = data['history']
        except (KeyError, TypeError) as exc:
            raise HandoffError(f'malformed checkpoint: missing {exc}') from None
        fields = {}
        for field, entry in raw_fields.items():
            if not isinstance(entry, dict) or ('sentinel' in entry) == ('value' in entry):
                raise HandoffError(
                    f'record {record_id!r} field {field!r}:'
                    f' malformed checkpoint entry {entry!r}')
            if 'sentinel' in entry:
                name = entry['sentinel']
                if name not in convention.sentinel_names:
                    raise UnknownMarkerError(record_id, field, name)
                fields[field] = convention.registry.get(name)
            else:
                fields[field] = entry['value']
        for field in fields:
            if field in convention.sentinel_fields and field not in received:
                raise HandoffError(
                    f'record {record_id!r} field {field!r}:'
                    ' checkpoint is missing the received notation')
        history = {}
        for entry in raw_history:
            try:
                version = _HandoffVersion(entry['version'], entry['parents'], entry['writes'])
            except (KeyError, TypeError) as exc:
                raise HandoffError(
                    f'record {record_id!r}: malformed history entry: missing {exc}') from None
            history[version.vid] = version
        for version in history.values():
            for parent in version.parents:
                if parent not in history:
                    raise HandoffError(
                        f'record {record_id!r}:'
                        f' checkpoint history is missing version {parent!r}')
        if tip not in history:
            raise HandoffError(
                f'record {record_id!r}: checkpoint tip {tip!r} is not in the history')
        return cls(record_id, convention, fields, dict(received), history, tip)


def issubclass(subclass, baseclass):
    """Just like the built-in :func:`issubclass`, this function checks
    whether *subclass* is inherited from *baseclass*. Unlike the
    built-in function, this ``issubclass`` will simply return
    ``False`` if either argument is not suitable (e.g., if *subclass*
    is not an instance of :class:`type`), instead of raising
    :exc:`TypeError`.

    Args:
        subclass (type): The target class to check.
        baseclass (type): The base class *subclass* will be checked against.

    >>> class MyObject(object): pass
    ...
    >>> issubclass(MyObject, object)  # always a fun fact
    True
    >>> issubclass('hi', 'friend')
    False
    """
    try:
        return _issubclass(subclass, baseclass)
    except TypeError:
        return False


def get_all_subclasses(cls):
    """Recursively finds and returns a :class:`list` of all types
    inherited from *cls*.

    >>> class A(object):
    ...     pass
    ...
    >>> class B(A):
    ...     pass
    ...
    >>> class C(B):
    ...     pass
    ...
    >>> class D(A):
    ...     pass
    ...
    >>> [t.__name__ for t in get_all_subclasses(A)]
    ['B', 'D', 'C']
    >>> [t.__name__ for t in get_all_subclasses(B)]
    ['C']

    """
    try:
        to_check = deque(type.__subclasses__(cls))
    except (AttributeError, TypeError):
        raise TypeError('expected type object, not %r' % cls)
    seen, ret = set(), []
    while to_check:
        cur = to_check.popleft()
        if cur in seen:
            continue
        ret.append(cur)
        seen.add(cur)
        to_check.extend(type.__subclasses__(cur))
    return ret


class classproperty:
    """Much like a :class:`property`, but the wrapped get function is a
    class method.  For simplicity, only read-only properties are
    implemented.
    """

    def __init__(self, fn):
        self.fn = fn

    def __get__(self, instance, cls):
        return self.fn(cls)
