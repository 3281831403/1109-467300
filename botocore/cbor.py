"""CBOR value helpers shared by response parsers and stream consumers.

CBOR has two distinct "empty" simple values.  A null (major type 7,
additional information 22) is a real value that means "clear this
value".  Undefined (additional information 23) is not a value at all; it
means "this item was not present/read on the wire".

Botocore historically collapsed both values to ``None`` and dropped map
entries whose value was ``None``.  That is the right behaviour for
ordinary protocol payloads, but it loses information for event payloads
where null and undefined have different meanings.  Parsers can opt in to
preserving the distinction; in that mode null stays ``None`` and
undefined is represented by :data:`CBOR_UNDEFINED`.
"""


class _CBORUndefined:
    __slots__ = ()

    def __repr__(self):
        return 'CBOR_UNDEFINED'

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self

    def __reduce__(self):
        return _get_undefined, ()


def _get_undefined():
    return CBOR_UNDEFINED


#: Sentinel for the CBOR ``undefined`` simple value.
CBOR_UNDEFINED = _CBORUndefined()

#: Short alias for :data:`CBOR_UNDEFINED`.
UNDEFINED = CBOR_UNDEFINED


def is_undefined(value):
    """Return ``True`` if *value* is the CBOR undefined sentinel."""
    return value is CBOR_UNDEFINED
