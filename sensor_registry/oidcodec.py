# -*- coding: utf-8 -*-
"""True OID arc sequences and registration-prefix matching.

The ambiguous shared tag carries either implicit OID value octets (generation
one) or a BER INTEGER's content octets (generation two).  OID arc decoding is
performed by python-asn1's own ``Decoder._decode_object_identifier`` so that
multi-byte first-arc-pair values (e.g. ``81 28`` -> arcs ``2.88``) follow the
library's real boundary/sub-identifier handling rather than a hand-rolled
guess.
"""

from __future__ import absolute_import

import io
from typing import Iterable, List, Optional, Sequence, Tuple

from asn1.core import Decoder, to_int_2c, to_bytes_2c


ArcTuple = Tuple[int, ...]


def decode_oid_arcs(content: bytes) -> ArcTuple:
    """Decode raw OID *content* octets into a true arc tuple.

    Uses python-asn1's OID decoder on an in-memory stream containing exactly
    the recorded content window; the original roll is never touched.
    """

    if not content:
        raise ValueError("empty OID content")
    decoder = Decoder(io.BytesIO(content))
    dotted = decoder._decode_object_identifier(len(content))
    return tuple(int(arc) for arc in dotted.split("."))


def oid_dotted(arcs: Sequence[int]) -> str:
    return ".".join(str(arc) for arc in arcs)


def encode_oid_arcs(arcs: Sequence[int]) -> bytes:
    """Encode an arc tuple to OID content octets (fixture builder only)."""

    arcs = tuple(arcs)
    if len(arcs) < 2:
        raise ValueError("an OID needs at least the first two arcs")
    if arcs[0] > 2 or (arcs[0] <= 1 and arcs[1] > 39):
        raise ValueError("illegal first OID arcs: %r" % (arcs,))
    combined = 40 * arcs[0] + arcs[1]
    components = [combined] + list(arcs[2:])
    encoded: List[int] = []
    for value in reversed(components):
        encoded.append(value & 0x7F)
        while value > 0x7F:
            value >>= 7
            encoded.append(0x80 | (value & 0x7F))
    encoded.reverse()
    return bytes(encoded)


def decode_integer_content(content: bytes) -> int:
    """Decode BER INTEGER content octets with python-asn1's two's-complement."""

    if not content:
        raise ValueError("empty INTEGER content")
    return to_int_2c(content)


def encode_integer_content(value: int) -> bytes:
    return to_bytes_2c(value)


def is_prefix_of(prefix: Sequence[int], arcs: Sequence[int]) -> bool:
    return len(prefix) <= len(arcs) and tuple(arcs[: len(prefix)]) == tuple(prefix)


def longest_oid_prefix(
    arcs: ArcTuple, prefixes: Iterable[Tuple[ArcTuple, object]]
) -> Optional[Tuple[ArcTuple, object]]:
    """Return the longest registered arc prefix covering ``arcs``.

    ``prefixes`` yields ``(prefix_arcs, entry)`` pairs.  Equal-length prefixes
    must be unique by manifest validation; on a tie the first wins and the
    caller should have rejected duplicates.
    """

    best: Optional[Tuple[ArcTuple, object]] = None
    for prefix, entry in prefixes:
        if is_prefix_of(prefix, arcs):
            if best is None or len(prefix) > len(best[0]):
                best = (prefix, entry)
    return best


def decimal_prefix_match(value: int, decimal_prefix: str) -> bool:
    return str(value).startswith(str(decimal_prefix))


def longest_decimal_prefix(
    value: int, prefixes: Iterable[Tuple[str, object]]
) -> Optional[Tuple[str, object]]:
    best: Optional[Tuple[str, object]] = None
    for prefix, entry in prefixes:
        if decimal_prefix_match(value, prefix):
            if best is None or len(str(prefix)) > len(str(best[0])):
                best = (prefix, entry)
    return best
