"""Path-selective MessagePack decoding with byte-preserving passthrough.

The normal :mod:`srsly` MessagePack API runs every registered decoder for every
map in a document.  That is convenient, but it means a map that merely *looks
like* a decoder payload can be rewritten even when it is ordinary business data
or belongs to a plugin that this hop does not understand yet.

This module adds an opt-in channel for those samples:

* The caller lists the map paths and the decoder names approved for this hop.
* Approved decoders run only for maps at those paths.
* Other branches are decoded without object hooks and keep their exact
  MessagePack bytes.  They are written back from those bytes, so changing a
  field in an outer sample cannot disturb an opaque device block.

Paths are tuples of map keys, for example ``(b"raw", b"signature")``.  Lists do
not normally add a component to a map path, so a rule for
``("samples", "label")`` applies to every sample in a ``samples`` list.  Rules
may also include integer indexes or ``"*"`` wildcards when an exact position is
needed.  String path components match both string and binary map keys.

Example::

    result = msgpack_loads_selective(
        data,
        {
            ("raw", "signature"): "complex",
            ("features", b"values"): "numpy",
        },
    )
    sample = result.value
    assert result.audit_map[("raw", "signature")].explained
    out_bytes = result.dumps()

The regular :func:`srsly.msgpack_loads` and :func:`srsly.msgpack_dumps`
functions are unchanged when this mode is not enabled.
"""

import msgpack

from ._msgpack_api import msgpack_decoders, msgpack_encoders, _without_gc


class SelectiveDecodeError(ValueError):
    """Raised when a selective decode cannot honour the caller's rules."""


def _decoder_registry():
    # Use the same ordered registry as the normal API.  The normal ``_run``
    # method is intentionally left alone: existing hook order must not change.
    return msgpack_decoders._ext


def _normalize_path(path):
    if isinstance(path, str):
        return tuple(path.split(".")) if path else ()
    if isinstance(path, bytes):
        return (path,)
    if path is None:
        return ()
    try:
        return tuple(path)
    except TypeError:
        raise TypeError("A map path must be a tuple, list, str or bytes")


def _normalize_decoder_names(names):
    if names is None:
        return None
    if isinstance(names, (str, bytes, type)):
        names = [names]
    else:
        try:
            names = list(names)
        except TypeError:
            raise TypeError("Approved decoders must be a name or a list of names")
    result = []
    for name in names:
        if name is None:
            return None
        if isinstance(name, bytes):
            name = name.decode("utf-8")
        elif isinstance(name, type):
            name = _type_decoder_name(name)
        if not isinstance(name, str):
            raise TypeError("Decoder names must be strings")
        if name not in result:
            result.append(name)
    if not result:
        raise ValueError("At least one decoder must be approved for a selected path")
    return tuple(result)


def _type_decoder_name(cls):
    """Map a Python type to the bundled decoder name when possible."""
    name = getattr(cls, "__name__", "").lower()
    if name in ("complex", "complex64", "complex128"):
        return "complex"
    if name in (
        "ndarray",
        "generic",
        "number",
        "bool_",
        "bool",
        "float16",
        "float32",
        "float64",
        "int8",
        "int16",
        "int32",
        "int64",
        "uint8",
        "uint16",
        "uint32",
        "uint64",
        "dtype",
    ):
        return "numpy"
    return getattr(cls, "__name__", str(cls))


def _normalize_rules(rules):
    """Normalize ``{path: name}`` / ``{path: [name, ...]}`` rules.

    A list of ``(path, names)`` pairs is accepted as well, which is useful when
    a caller wants to preserve declaration order explicitly.
    """
    if rules is None:
        return {}
    if isinstance(rules, dict):
        items = rules.items()
    else:
        try:
            items = list(rules)
        except TypeError:
            raise TypeError("rules must be a mapping or a sequence of pairs")
    registry = _decoder_registry()
    normalized = {}
    for item in items:
        try:
            raw_path, names = item
        except (TypeError, ValueError):
            raise ValueError(
                "rules must contain (path, approved decoders) pairs"
            ) from None
        path = _normalize_path(raw_path)
        names = _normalize_decoder_names(names)
        if names is not None:
            known = tuple(name for name in names if name in registry)
            # Unknown names/types are not errors.  They describe a type this
            # hop cannot yet explain (for example an unregistered device model)
            # and therefore become an opaque boundary.  This prevents a nested
            # NumPy/complex-shaped value from being rewritten prematurely.
            names = known or None
        normalized[path] = names
    return normalized


def _key_matches(rule_part, actual_key):
    if rule_part == "*" or rule_part == b"*":
        return True
    if rule_part is None:
        return True
    if rule_part == actual_key:
        return True
    # A workflow may describe a binary-keyed plugin structure with a text path
    # while the wire uses bytes (or vice versa).  Treat the UTF-8 spelling as
    # the same path component, but leave the audit path as the actual key.
    if isinstance(rule_part, str) and isinstance(actual_key, bytes):
        try:
            return actual_key.decode("utf-8") == rule_part
        except UnicodeDecodeError:
            return False
    if isinstance(rule_part, bytes) and isinstance(actual_key, str):
        try:
            return rule_part.decode("utf-8") == actual_key
        except UnicodeDecodeError:
            return False
    return False


def _prefix_matches(rule_path, actual_path):
    if len(rule_path) > len(actual_path):
        return False
    return all(
        _key_matches(rule, actual)
        for rule, actual in zip(rule_path, actual_path)
    )


def _candidate_paths(actual_path, map_path):
    # ``actual_path`` includes list indexes; ``map_path`` contains only map
    # keys.  Rules may address either form.
    if actual_path == map_path:
        return (actual_path,)
    return (actual_path, map_path)


def _rule_relation(rule_path, actual_path, map_path):
    """Return ``"exact"``, ``"descendant"`` or ``None`` for one rule."""
    relation = None
    for candidate in _candidate_paths(actual_path, map_path):
        if len(rule_path) == len(candidate) and _prefix_matches(rule_path, candidate):
            return "exact"
        if len(candidate) < len(rule_path) and _prefix_matches(candidate, rule_path):
            relation = "descendant"
    return relation


def _path_rules(actual_path, map_path, rules):
    """Return whether a rule exists at or below this exact map path."""
    has_descendant = False
    for rule_path in rules:
        relation = _rule_relation(rule_path, actual_path, map_path)
        if relation == "descendant":
            has_descendant = True
            break
    return has_descendant


def _decoders_for(actual_path, map_path, rules):
    """Return approved decoder names for an exact rule match, or ``None``."""
    best = 0
    selected = None
    has_match = False
    for rule_path, names in rules.items():
        if _rule_relation(rule_path, actual_path, map_path) != "exact":
            continue
        has_match = True
        if len(rule_path) > best:
            best = len(rule_path)
            selected = [] if names is None else list(names)
        elif len(rule_path) == best:
            if names is None:
                selected = []
            elif selected is not None:
                for name in names:
                    if name not in selected:
                        selected.append(name)
    if not has_match:
        return None
    if not selected:
        return ()
    # The normal API runs hooks in registry insertion order.  Preserve that
    # ordering for approved hooks instead of dictionary declaration order.
    registry_order = list(_decoder_registry())
    return tuple(name for name in registry_order if name in selected)


def _opaque_ancestor(actual_path, map_path, rules):
    """Return the path of a strict ancestor marked as an opaque boundary."""
    boundary = None
    for rule_path, names in rules.items():
        if names is not None or len(rule_path) == 0:
            continue
        for candidate in _candidate_paths(actual_path, map_path):
            if len(rule_path) < len(candidate) and _prefix_matches(
                rule_path, candidate
            ):
                if boundary is None or len(rule_path) > len(boundary):
                    boundary = rule_path
    return boundary


def _run_decoders(obj, names):
    registry = _decoder_registry()
    for name in names:
        out = registry[name](obj)
        if out is not obj:
            return out, name
    return obj, None


class RawMap(dict):
    """A map that was not explained and must be written from its original wire.

    It subclasses :class:`dict` so inspection code can read it normally.  The
    ``wire`` attribute is the complete original MessagePack representation of
    the map, including its header.  ``reason`` is ``"not-selected"``,
    ``"no-match"`` or ``"shadowed"``.
    """

    def __init__(self, value, wire, path, reason):
        super().__init__(value)
        self.wire = wire
        self.path = path
        self.reason = reason

    def unpack(self):
        """Return a plain Python copy of this branch."""
        return msgpack.loads(self.wire, raw=False)

    def __repr__(self):
        return "RawMap(wire={!r}, path={!r}, reason={!r})".format(
            self.wire, self.path, self.reason
        )


class RawList(list):
    """A list whose contents were not explained (kept as one wire span)."""

    def __init__(self, value, wire, path, reason):
        super().__init__(value)
        self.wire = wire
        self.path = path
        self.reason = reason

    def unpack(self):
        return msgpack.loads(self.wire, raw=False)

    def __repr__(self):
        return "RawList(wire={!r}, path={!r}, reason={!r})".format(
            self.wire, self.path, self.reason
        )


class AuditEntry:
    """One map encountered while selectively decoding.

    ``path`` is the actual path in the original sample, including list indexes
    when the map lives inside an array.  ``map_path`` omits list indexes.
    ``status`` is one of:

    - ``"decoded"``: an approved decoder explained this map.
    - ``"passthrough"``: the map was not selected, or no approved decoder
      recognised it.  Its original bytes are used on write.
    - ``"shadowed"``: the map is inside a passthrough branch and was not
      offered to any decoder.
    - ``"container"``: a structural map traversed only to reach selected
      children; it is written as an ordinary map.
    - ``"value"``: an ordinary scalar traversed by a structural or decoded
      parent; it is written normally.
    """

    __slots__ = ("path", "map_path", "status", "decoder", "wire", "reason")

    def __init__(
        self, path, status, decoder=None, wire=None, reason=None, map_path=None
    ):
        self.path = path
        self.map_path = path if map_path is None else map_path
        self.status = status
        self.decoder = decoder
        self.wire = wire
        self.reason = reason

    @property
    def explained(self):
        return self.status == "decoded"

    @property
    def passthrough(self):
        return self.status in ("passthrough", "shadowed")

    @property
    def written_from_wire(self):
        return self.passthrough

    def as_dict(self):
        return {
            "path": self.path,
            "map_path": self.map_path,
            "status": self.status,
            "decoder": self.decoder,
            "reason": self.reason,
            "wire": self.wire,
        }

    def __getitem__(self, key):
        return self.as_dict()[key]

    def __repr__(self):
        return (
            "AuditEntry(path={!r}, status={!r}, decoder={!r}, reason={!r})".format(
                self.path, self.status, self.decoder, self.reason
            )
        )

    def __eq__(self, other):
        if isinstance(other, AuditEntry):
            return self.as_dict() == other.as_dict()
        if isinstance(other, dict):
            return self.as_dict() == other
        return NotImplemented


class SelectiveResult:
    """Decoded value plus the wire/audit information for a selective decode.

    The object proxies the root mapping or sequence, so it can usually be used
    exactly like the value returned by :func:`msgpack_loads`.  ``value`` gives
    the plain Python tree directly.
    """

    __slots__ = ("value", "audit", "wire", "rules")

    def __init__(self, value, audit, wire, rules=None):
        self.value = value
        self.audit = audit
        self.wire = wire
        self.rules = rules or {}

    def __getitem__(self, key):
        return self.value[key]

    def __setitem__(self, key, value):
        self.value[key] = value

    def __delitem__(self, key):
        del self.value[key]

    def __iter__(self):
        return iter(self.value)

    def __len__(self):
        return len(self.value)

    def __contains__(self, key):
        return key in self.value

    def __getattr__(self, name):
        # Be forgiving for callers that expect the result to be the root value.
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self.value, name)

    def __eq__(self, other):
        if isinstance(other, SelectiveResult):
            other = other.value
        return self.value == other

    def __repr__(self):
        return "SelectiveResult(value={!r}, audit={!r})".format(
            self.value, self.audit
        )

    @property
    def audit_map(self):
        """Map actual paths to audit entries."""
        return {entry.path: entry for entry in self.audit}

    @property
    def by_path(self):
        return self.audit_map

    @property
    def report(self):
        return [entry.as_dict() for entry in self.audit]

    @property
    def raw_paths(self):
        """Map passthrough paths to their original wire bytes."""
        return {entry.path: entry.wire for entry in self.audit if entry.passthrough}

    def explained(self):
        return [entry for entry in self.audit if entry.explained]

    def passthrough(self):
        return [entry for entry in self.audit if entry.passthrough]

    def verify(self, output):
        """Check a serialized output against the passthrough audit.

        Returns a list of problems.  An empty list means every passthrough
        branch at an audited path is still present with its original bytes.
        This is intended for reconciliation jobs that modify outer fields (for
        example a legal batch number) and need to prove that no device block
        was disturbed.
        """
        expected = {
            entry.path: entry.wire
            for entry in self.audit
            if entry.passthrough and entry.wire is not None
        }
        # Report the outer boundary of each opaque region rather than every
        # nested map inside it.
        boundaries = {
            path
            for path in expected
            if not any(
                other != path
                and len(other) < len(path)
                and path[: len(other)] == other
                for other in expected
            )
        }
        reparsed = msgpack_loads_selective(output, self.rules)
        actual = reparsed.raw_paths
        problems = []
        for path in sorted(boundaries, key=len):
            if path not in actual:
                problems.append({"path": path, "reason": "passthrough missing"})
            elif actual[path] != expected[path]:
                problems.append({"path": path, "reason": "wire changed"})
        return problems

    def audit_entries(self, entry_path=None, map_path=None, status=None):
        """Filter audit entries by actual path, map path, or status."""
        result = []
        for entry in self.audit:
            if entry_path is not None and entry.path != entry_path:
                continue
            if map_path is not None and entry.map_path != map_path:
                continue
            if status is not None and entry.status != status:
                continue
            result.append(entry)
        return result

    def dumps(self, transform=None):
        """Serialize, emitting passthrough branches from their original bytes."""
        root = self.value
        if transform is not None:
            replacement = transform(root)
            if replacement is not None:
                root = replacement
        return _pack_preserving(root, use_list=True)


class _RawMap(dict):
    """Parser-internal map node retaining its byte span."""

    __slots__ = ("wire",)


class _RawArray(list):
    """Parser-internal array node retaining its byte span."""

    __slots__ = ("wire",)


def _need(data, offset, count):
    if offset + count > len(data):
        raise ValueError("Incomplete MessagePack data")


def _read_uint(data, offset, size):
    _need(data, offset, size)
    return int.from_bytes(data[offset : offset + size], "big")


class _WireParser:
    """Parse MessagePack into marker containers that remember byte spans.

    Scalars are decoded by ``msgpack.loads`` on their exact slice, which keeps
    all of msgpack-python's type/timestamp/ext semantics while the parser only
    has to understand the wire framing.  Containers recurse so each map knows
    where it starts and ends.
    """

    def __init__(self, data, use_list):
        self.data = data
        self.use_list = use_list

    def parse(self):
        value, offset = self._parse(0)
        if offset != len(self.data):
            raise ValueError("Extra data after MessagePack value")
        return value

    def _scalar(self, start, end):
        return msgpack.loads(self.data[start:end], raw=False, use_list=self.use_list)

    def _parse(self, offset):
        data = self.data
        _need(data, offset, 1)
        byte = data[offset]

        if byte <= 0x7F:
            return byte, offset + 1
        if byte >= 0xE0:
            return byte - 0x100, offset + 1
        if 0x80 <= byte <= 0x8F:
            return self._parse_map(offset, byte & 0x0F, 1)
        if 0x90 <= byte <= 0x9F:
            return self._parse_array(offset, byte & 0x0F, 1)
        if 0xA0 <= byte <= 0xBF:
            end = offset + 1 + (byte & 0x1F)
            _need(data, offset + 1, byte & 0x1F)
            return self._scalar(offset, end), end

        # Nil / booleans.
        if byte in (0xC0, 0xC2, 0xC3):
            return self._scalar(offset, offset + 1), offset + 1

        # Binary.
        if byte == 0xC4:
            size = _read_uint(data, offset + 1, 1)
            end = offset + 2 + size
            _need(data, offset + 2, size)
            return self._scalar(offset, end), end
        if byte == 0xC5:
            size = _read_uint(data, offset + 1, 2)
            end = offset + 3 + size
            _need(data, offset + 3, size)
            return self._scalar(offset, end), end
        if byte == 0xC6:
            size = _read_uint(data, offset + 1, 4)
            end = offset + 5 + size
            _need(data, offset + 5, size)
            return self._scalar(offset, end), end

        # Ext: ext8/ext16/ext32.
        if byte in (0xC7, 0xC8, 0xC9):
            size_len = {0xC7: 1, 0xC8: 2, 0xC9: 4}[byte]
            size = _read_uint(data, offset + 1, size_len)
            payload_start = offset + 1 + size_len + 1  # length + type byte
            end = payload_start + size
            _need(data, payload_start, size)
            return self._scalar(offset, end), end

        # Float, integer, signed-integer and fixed-ext scalars.
        scalar_lengths = {
            0xCA: 5,
            0xCB: 9,
            0xCC: 2,
            0xCD: 3,
            0xCE: 5,
            0xCF: 9,
            0xD0: 2,
            0xD1: 3,
            0xD2: 5,
            0xD3: 9,
            0xD4: 3,
            0xD5: 4,
            0xD6: 6,
            0xD7: 10,
            0xD8: 18,
        }
        if byte in scalar_lengths:
            end = offset + scalar_lengths[byte]
            _need(data, offset, scalar_lengths[byte])
            return self._scalar(offset, end), end

        # String.
        if byte == 0xD9:
            size = _read_uint(data, offset + 1, 1)
            end = offset + 2 + size
            _need(data, offset + 2, size)
            return self._scalar(offset, end), end
        if byte == 0xDA:
            size = _read_uint(data, offset + 1, 2)
            end = offset + 3 + size
            _need(data, offset + 3, size)
            return self._scalar(offset, end), end
        if byte == 0xDB:
            size = _read_uint(data, offset + 1, 4)
            end = offset + 5 + size
            _need(data, offset + 5, size)
            return self._scalar(offset, end), end

        # Array/map with 16/32-bit lengths.
        if byte == 0xDC:
            return self._parse_array(offset, _read_uint(data, offset + 1, 2), 3)
        if byte == 0xDD:
            return self._parse_array(offset, _read_uint(data, offset + 1, 4), 5)
        if byte == 0xDE:
            return self._parse_map(offset, _read_uint(data, offset + 1, 2), 3)
        if byte == 0xDF:
            return self._parse_map(offset, _read_uint(data, offset + 1, 4), 5)

        raise ValueError("Unsupported MessagePack byte 0x{:02x}".format(byte))

    def _parse_array(self, start, length, header):
        result = _RawArray()
        offset = start + header
        for _ in range(length):
            value, offset = self._parse(offset)
            result.append(value)
        result.wire = self.data[start:offset]
        return result, offset

    def _parse_map(self, start, length, header):
        result = _RawMap()
        offset = start + header
        for _ in range(length):
            key, offset = self._parse(offset)
            value, offset = self._parse(offset)
            result[key] = value
        result.wire = self.data[start:offset]
        return result, offset


def _record_shadowed(
    raw_value, path, map_path, audit, rules, use_list, include_self=True
):
    """Record maps inside a branch that is passed through as one wire span."""
    if isinstance(raw_value, _RawMap):
        if include_self:
            audit.append(
                AuditEntry(
                    path,
                    "shadowed",
                    wire=raw_value.wire,
                    reason="shadowed",
                    map_path=map_path,
                )
            )
        for key, child in raw_value.items():
            _record_shadowed(
                child,
                path + (key,),
                map_path + (key,),
                audit,
                rules,
                use_list,
            )
    elif isinstance(raw_value, _RawArray):
        for index, child in enumerate(raw_value):
            _record_shadowed(
                child,
                path + (index,),
                map_path,
                audit,
                rules,
                use_list,
            )


def _plain_wire_value(raw_value, use_list):
    if isinstance(raw_value, _RawMap):
        return {
            key: _plain_wire_value(child, use_list)
            for key, child in raw_value.items()
        }
    if isinstance(raw_value, _RawArray):
        values = [_plain_wire_value(child, use_list) for child in raw_value]
        return values if use_list else tuple(values)
    return raw_value


def _raw_node(raw_value, path, reason, use_list):
    value = _plain_wire_value(raw_value, use_list)
    if isinstance(raw_value, _RawMap):
        return RawMap(value, raw_value.wire, path, reason)
    return RawList(value, raw_value.wire, path, reason)


def _walk(raw_value, path, map_path, rules, audit, use_list):
    if isinstance(raw_value, _RawMap):
        has_descendant = _path_rules(path, map_path, rules)
        names = _decoders_for(path, map_path, rules)

        if names is not None and not names:
            # Explicit opaque boundary (``{path: None}``).  Do not let any
            # deeper rule reach inside this branch.
            audit.append(
                AuditEntry(
                    path,
                    "passthrough",
                    wire=raw_value.wire,
                    reason="opaque",
                    map_path=map_path,
                )
            )
            for key, child in raw_value.items():
                _record_shadowed(
                    child,
                    path + (key,),
                    map_path + (key,),
                    audit,
                    rules,
                    use_list,
                )
            return _raw_node(raw_value, path, "opaque", use_list)

        if names:
            # Nested approved branches run first, matching msgpack object_hook
            # order (inner maps before outer maps).  If no decoder recognizes
            # this map, the branch is opaque, so discard the child audit trail:
            # those values are not actually exposed to the caller.
            child_audit = []
            child_value = {}
            for key, child in raw_value.items():
                child_value[key] = _walk(
                    child,
                    path + (key,),
                    map_path + (key,),
                    rules,
                    child_audit,
                    use_list,
                )
            decoded, name = _run_decoders(child_value, names)
            if name is not None:
                audit.extend(child_audit)
                audit.append(
                    AuditEntry(
                        path,
                        "decoded",
                        decoder=name,
                        wire=raw_value.wire,
                        map_path=map_path,
                    )
                )
                return decoded
            # Selected, but this hop does not understand it.  Treat the whole
            # branch as opaque rather than letting an inner look-alike decode.
            audit.append(
                AuditEntry(
                    path,
                    "passthrough",
                    wire=raw_value.wire,
                    reason="no-match",
                    map_path=map_path,
                )
            )
            for key, child in raw_value.items():
                _record_shadowed(
                    child,
                    path + (key,),
                    map_path + (key,),
                    audit,
                    rules,
                    use_list,
                )
            return _raw_node(raw_value, path, "no-match", use_list)

        if _opaque_ancestor(path, map_path, rules) is not None:
            # A deeper rule exists, but it is inside an explicitly opaque
            # branch.  This is normally handled at the boundary itself; this
            # guard also covers a rule whose boundary is a list ancestor.
            audit.append(
                AuditEntry(
                    path,
                    "shadowed",
                    wire=raw_value.wire,
                    reason="opaque",
                    map_path=map_path,
                )
            )
            for key, child in raw_value.items():
                _record_shadowed(
                    child,
                    path + (key,),
                    map_path + (key,),
                    audit,
                    rules,
                    use_list,
                )
            return _raw_node(raw_value, path, "shadowed", use_list)

        if has_descendant:
            # Structural container: traverse it so selected children can be
            # reached, but do not run any decoder on this map.
            audit.append(
                AuditEntry(
                    path,
                    "container",
                    wire=raw_value.wire,
                    map_path=map_path,
                )
            )
            result = {}
            for key, child in raw_value.items():
                result[key] = _walk(
                    child,
                    path + (key,),
                    map_path + (key,),
                    rules,
                    audit,
                    use_list,
                )
            return result

        # No rule at or below this map: hand the entire branch through.  The
        # root is the exception: it is the sample envelope, so keep it as an
        # editable dict unless the caller explicitly made the root opaque with
        # ``(): None``.  Its children still pass through as opaque spans.
        if path == () and names is None:
            audit.append(
                AuditEntry(path, "container", wire=raw_value.wire, map_path=map_path)
            )
            result = {}
            for key, child in raw_value.items():
                result[key] = _walk(
                    child,
                    path + (key,),
                    map_path + (key,),
                    rules,
                    audit,
                    use_list,
                )
            return result

        audit.append(
            AuditEntry(
                path,
                "passthrough",
                wire=raw_value.wire,
                reason="not-selected",
                map_path=map_path,
            )
        )
        for key, child in raw_value.items():
            _record_shadowed(
                child,
                path + (key,),
                map_path + (key,),
                audit,
                rules,
                use_list,
            )
        return _raw_node(raw_value, path, "not-selected", use_list)

    if isinstance(raw_value, _RawArray):
        values = [
            _walk(
                child,
                path + (index,),
                map_path,
                rules,
                audit,
                use_list,
            )
            for index, child in enumerate(raw_value)
        ]
        return values if use_list else tuple(values)

    # Do not recurse into arbitrary tuple subclasses here: msgpack ExtType is
    # a tuple subclass and must remain a scalar.
    audit.append(AuditEntry(path, "value", map_path=map_path))
    return raw_value


def _pack_preserving(value, use_list=True):
    """Pack a tree, replacing :class:`RawMap`/:class:`RawList` with raw bytes."""
    chunks = []

    def pack_one(obj):
        packer = msgpack.Packer(
            strict_types=True, default=msgpack_encoders._run, autoreset=False
        )
        packer.pack(obj)
        return packer.bytes()

    def pack_header(kind, length):
        packer = msgpack.Packer(autoreset=False)
        if kind == "map":
            packer.pack_map_header(length)
        else:
            packer.pack_array_header(length)
        return packer.bytes()

    def write(obj):
        if isinstance(obj, (RawMap, RawList)):
            chunks.append(obj.wire)
            return
        if isinstance(obj, dict):
            chunks.append(pack_header("map", len(obj)))
            for key, child in obj.items():
                write(key)
                write(child)
            return
        if isinstance(obj, (list, tuple)):
            chunks.append(pack_header("array", len(obj)))
            for child in obj:
                write(child)
            return
        chunks.append(pack_one(obj))

    write(value)
    return b"".join(chunks)


def msgpack_loads_selective(data, rules, use_list: bool = True) -> SelectiveResult:
    """Deserialize MessagePack with decoders restricted to approved map paths.

    ``rules`` maps a path to one decoder name (or a list of names).  A path is
    a tuple of map keys, e.g. ``{(b"raw", b"signature"): "complex"}``.  String
    path components match binary keys with the same UTF-8 spelling.

    Only maps at those paths may run the approved decoder(s).  Maps below an
    unselected branch are never offered to a decoder; they are returned in a
    :class:`RawMap`/:class:`RawList` and written from their original bytes.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data must be bytes")
    data = bytes(data)
    normalized = _normalize_rules(rules)
    raw = _WireParser(data, use_list=use_list).parse()
    audit = []
    value = _walk(raw, (), (), normalized, audit, use_list)
    return SelectiveResult(value, audit, data, normalized)


def msgpack_dumps_selective(result, transform=None) -> bytes:
    """Write a selective result, preserving passthrough wire bytes."""
    if isinstance(result, SelectiveResult):
        return result.dumps(transform=transform)
    return _pack_preserving(result)


def read_msgpack_selective(path, rules, use_list: bool = True) -> SelectiveResult:
    """Read a MessagePack file with path-selective decoding."""
    from .util import force_path

    file_path = force_path(path)
    with file_path.open("rb") as f, _without_gc():
        return msgpack_loads_selective(f.read(), rules, use_list=use_list)


# Short aliases for callers that prefer symmetry with the existing API.
selective_loads = msgpack_loads_selective
selective_dumps = msgpack_dumps_selective
loads_selective = msgpack_loads_selective
dumps_selective = msgpack_dumps_selective
