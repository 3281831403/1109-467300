# -*- coding: utf-8 -*-
"""Boundary-preserving, single-pass BER walk built on python-asn1's own reader.

The sensor roll is read once, strictly from the first byte.  This module does
not decode values into plain Python objects and lose their framing: it drives
``asn1.core.Decoder``'s original tag/length boundary routines
(``_decode_tag`` / ``_decode_length`` / ``_read_bytes``) and records the exact
original byte windows of every tag, length octets, content and EOC.

Interpretation of a shared private/context tag (OID arcs vs. integer) happens
later on the recorded content bytes; the structural walk is independent of any
board-version guess, so an early wrong template choice can never drop a body or
lose a sibling record.
"""

from __future__ import absolute_import

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import asn1
from asn1.core import (
    INDEFINITE_FORM,
    Classes,
    Decoder,
    Tag,
    Types,
)


@dataclass(frozen=True)
class ByteRange:
    """A half-open byte window ``[start, end)`` in the original roll."""

    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start

    def slice(self, data: bytes) -> bytes:
        return data[self.start:self.end]

    def to_dict(self) -> Dict[str, int]:
        return {"start": self.start, "end": self.end, "length": self.length}


@dataclass
class TLVNode:
    """One BER node with its original reading boundaries.

    ``kind`` is ``"tlv"`` for a normal TLV and ``"eoc"`` for an end-of-
    contents octet pair (``00 00``) that closes an indefinite form.
    """

    kind: str
    tag: Optional[Tag] = None
    tag_range: Optional[ByteRange] = None
    length_range: Optional[ByteRange] = None
    content_range: Optional[ByteRange] = None
    tlv_range: Optional[ByteRange] = None
    indefinite: bool = False
    eoc_range: Optional[ByteRange] = None
    content: Optional[bytes] = None
    children: List["TLVNode"] = field(default_factory=list)
    depth: int = 0

    def to_dict(self, data: Optional[bytes] = None) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "kind": self.kind,
            "tag": _tag_dict(self.tag),
            "tag_range": self.tag_range.to_dict() if self.tag_range else None,
            "length_range": self.length_range.to_dict() if self.length_range else None,
            "content_range": self.content_range.to_dict() if self.content_range else None,
            "tlv_range": self.tlv_range.to_dict() if self.tlv_range else None,
            "indefinite": self.indefinite,
            "eoc_range": self.eoc_range.to_dict() if self.eoc_range else None,
        }
        if data is not None and self.tlv_range is not None:
            result["tlv_hex"] = self.tlv_range.slice(data).hex()
        if self.content is not None:
            result["content_hex"] = self.content.hex()
        if self.children:
            result["children"] = [child.to_dict(data) for child in self.children]
        return result


def _tag_dict(tag: Optional[Tag]) -> Optional[Dict[str, Any]]:
    if tag is None:
        return None
    return {
        "number": int(tag.nr),
        "class": tag.cls.name.lower() if tag.cls is not None else None,
        "constructed": tag.typ == Types.Constructed if tag.typ is not None else None,
    }


def tag_matches(tag: Optional[Tag], selector: Optional[Dict[str, Any]]) -> bool:
    """Match an ``asn1.Tag`` against a manifest tag selector.

    Selector keys: ``class`` (universal/application/context/private),
    ``number`` (tag number) and optional ``constructed`` (bool).
    """

    if selector is None or tag is None:
        return False
    wanted_class = selector.get("class")
    if wanted_class is not None:
        cls = getattr(Classes, str(wanted_class).capitalize(), None)
        if cls is None or tag.cls != cls:
            return False
    if "number" in selector and int(tag.nr) != int(selector["number"]):
        return False
    if "constructed" in selector and selector["constructed"] is not None:
        is_constructed = tag.typ == Types.Constructed
        if bool(selector["constructed"]) != is_constructed:
            return False
    return True


def iter_nodes(node: TLVNode):
    """Yield ``node`` and every descendant in document order."""

    yield node
    for child in node.children:
        for descendant in iter_nodes(child):
            yield descendant


def find_nodes(node: TLVNode, selector: Dict[str, Any]) -> List[TLVNode]:
    return [n for n in iter_nodes(node) if n.kind == "tlv" and tag_matches(n.tag, selector)]


def find_direct_child(node: TLVNode, selector: Dict[str, Any]) -> Optional[TLVNode]:
    for child in node.children:
        if child.kind == "tlv" and tag_matches(child.tag, selector):
            return child
    return None


class BoundaryWalker(object):
    """Sequential BER walker recording python-asn1 reading boundaries.

    The underlying :class:`asn1.core.Decoder` is driven from offset zero to
    EOF exactly once; the walker never seeks and never rewrites the input.
    """

    def __init__(self, roll: bytes, stream=None):
        self.roll = roll
        if stream is not None:
            self.decoder = Decoder(stream)
        else:
            self.decoder = Decoder(roll)
        self.roots: List[TLVNode] = []
        self._finished = False

    # -- the single sequential pass -------------------------------------
    def walk(self) -> List[TLVNode]:
        if self._finished:
            return self.roots
        data_len = len(self.roll)
        while self.decoder._position < data_len:
            self.roots.append(self._parse(depth=0))
        self._finished = True
        return self.roots

    def _parse(self, depth: int) -> TLVNode:
        dec = self.decoder
        tag_start = dec._position
        tag = dec._decode_tag()
        tag_end = dec._position

        length_start = tag_end
        length = dec._decode_length(tag.typ)
        length_end = dec._position
        content_start = length_end

        node = TLVNode(
            kind="tlv",
            tag=tag,
            tag_range=ByteRange(tag_start, tag_end),
            length_range=ByteRange(length_start, length_end),
            depth=depth,
        )

        # End-of-contents: 00 00 inside an indefinite container.
        if (
            tag.nr == 0
            and tag.cls == Classes.Universal
            and tag.typ == Types.Primitive
            and length == 0
        ):
            node.kind = "eoc"
            node.tlv_range = ByteRange(tag_start, length_end)
            return node

        if length == INDEFINITE_FORM:
            if tag.typ != Types.Constructed:
                raise asn1.Error(
                    "ASN1 decoding error: primitive tag 0x%02x uses indefinite length"
                    % tag_start
                )
            node.indefinite = True
            eoc_node = None
            while True:
                child = self._parse(depth + 1)
                if child.kind == "eoc":
                    eoc_node = child
                    break
                node.children.append(child)
            eoc_end = eoc_node.tlv_range.end if eoc_node is not None else dec._position
            eoc_start = eoc_node.tlv_range.start if eoc_node is not None else eoc_end
            node.eoc_range = ByteRange(eoc_start, eoc_end)
            node.content_range = ByteRange(content_start, eoc_start)
            node.tlv_range = ByteRange(tag_start, eoc_end)
            return node

        content_end = content_start + length
        node.content_range = ByteRange(content_start, content_end)

        if tag.typ == Types.Constructed:
            # Definite constructed: walk children within the declared span so
            # every descendant keeps absolute roll offsets.
            while dec._position < content_end:
                node.children.append(self._parse(depth + 1))
            if dec._position != content_end:
                raise asn1.Error(
                    "ASN1 decoding error: constructed TLV boundary mismatch at %d"
                    % dec._position
                )
        else:
            node.content = dec._read_bytes(length)

        node.tlv_range = ByteRange(tag_start, content_end)
        return node


def walk_roll(roll: bytes) -> BoundaryWalker:
    """Walk a complete roll and return the walker (roots populated)."""

    walker = BoundaryWalker(roll)
    walker.walk()
    return walker


def node_window_dict(node: Optional[TLVNode], roll: bytes) -> Optional[Dict[str, Any]]:
    """Convenience: serializable original tag window for one node."""

    if node is None or node.tlv_range is None:
        return None
    window = {
        "tag": _tag_dict(node.tag),
        "tag_hex": node.tag_range.slice(roll).hex() if node.tag_range else None,
        "tag_range": node.tag_range.to_dict() if node.tag_range else None,
        "length_range": node.length_range.to_dict() if node.length_range else None,
        "content_range": node.content_range.to_dict() if node.content_range else None,
        "tlv_range": node.tlv_range.to_dict(),
        "tlv_hex": node.tlv_range.slice(roll).hex(),
        "indefinite": node.indefinite,
        "eoc_range": node.eoc_range.to_dict() if node.eoc_range else None,
    }
    if node.content is not None:
        window["content_hex"] = node.content.hex()
    return window
