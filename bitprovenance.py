"""Bit-level provenance tracking for Kaitai Struct streams.

This module adds an opt-in tracing layer on top of
:class:`kaitaistruct.KaitaiStream`, intended for archival verification: for
every *selected* field it records which physical bits of the original
(outermost) byte string were actually consumed, in which order, and through
which chain of substream windows and byte transforms (periodic XOR with a
published key table, per-byte rotate-left) those bits were delivered. Fields
that are not selected are not traced, and no decoded copy of the original
data is produced.

Usage:

* Model the original byte string and every derived substream as a chain of
  :class:`BitView` objects (:class:`RootView`, :class:`WindowView`,
  :class:`XorView`, :class:`RotateLeftView`). Each view maps a bit position
  in its own coordinate space back to its parent view. Whether a subwindow
  was cut before or after the parent's transform is expressed by where the
  window is attached, and can additionally be declared via the `cut`
  parameter of :class:`WindowView`.
* Read fields through :class:`TracingKaitaiStream` (a drop-in
  :class:`KaitaiStream` replacement) inside ``recorder.field(name)``
  blocks. A single field may accumulate bits from several independent
  streams/windows this way.
* Inspect the resulting :class:`FieldProvenance` objects: they carry the
  stream position, bit width, bit order and alignment state of every read,
  plus the ordered list of :class:`BitOrigin` (physical byte/bit in the
  original data and the transform chain applied), so a reviewer can
  recompute the value from the original bits and the transform description.

Only transforms explicitly modeled by this module are traced. If a field is
read through a view built on an unrecognized transform (:class:`UnknownView`),
:class:`UnknownTransformError` is raised instead of guessing original bit
positions.

Bit index convention: within a byte, bit 0 is the most significant bit
(0x80) and bit 7 is the least significant bit (0x01), matching the order in
which big-endian bit fields are consumed.
"""

from collections import deque
from contextlib import contextmanager
from io import BytesIO

from kaitaistruct import KaitaiStream

__all__ = [
    "BitOrigin",
    "BitView",
    "FieldProvenance",
    "ProvenanceRecorder",
    "ReadSegment",
    "RootView",
    "RotateLeftView",
    "TracingKaitaiStream",
    "UnknownTransformError",
    "UnknownView",
    "WindowView",
    "XorView",
    "flip_bit",
]


class UnknownTransformError(Exception):
    """Raised when a bit cannot be traced through an unrecognized transform."""


def flip_bit(buf, byte, bit):
    """Flip bit `bit` (0 = MSB) of byte `byte` in bytearray `buf`, in place."""
    if not 0 <= bit < 8:
        msg = f"bit index {bit} out of range 0..7"
        raise ValueError(msg)
    buf[byte] ^= 1 << (7 - bit)
    return buf


# region Transform chain steps


class TraceStep:
    """One layer of the transform chain applied to a single traced bit."""

    def apply(self, bit):
        """Transform a bit value (0/1) traveling from parent to this view."""
        return bit

    def describe(self):
        raise NotImplementedError


class WindowStep(TraceStep):
    """A plain subwindow cut out of the parent view (no value transform)."""

    def __init__(self, view_name, offset, size, cut):
        self.view_name = view_name
        self.offset = offset
        self.size = size
        self.cut = cut

    def describe(self):
        decl = f", declared cut {self.cut}" if self.cut else ""
        return (
            f"window {self.view_name!r}: parent bytes "
            f"{self.offset}..{self.offset + self.size - 1}{decl}"
        )


class XorStep(TraceStep):
    """A periodic-XOR layer: which key byte was applied to this byte."""

    def __init__(self, view_name, key_index, key_byte, bit_idx):
        self.view_name = view_name
        self.key_index = key_index
        self.key_byte = key_byte
        self.bit_idx = bit_idx

    def apply(self, bit):
        return bit ^ ((self.key_byte >> (7 - self.bit_idx)) & 1)

    def describe(self):
        return f"xor {self.view_name!r}: key[{self.key_index}] = 0x{self.key_byte:02x}"


class RotateLeftStep(TraceStep):
    """A per-byte rotate-left layer: pure bit permutation, no value change."""

    def __init__(self, view_name, amount, in_bit, out_bit):
        self.view_name = view_name
        self.amount = amount
        self.in_bit = in_bit
        self.out_bit = out_bit

    def describe(self):
        return (
            f"rotate-left {self.view_name!r}: amount {self.amount}, "
            f"bit {self.out_bit} comes from bit {self.in_bit}"
        )


# endregion


class BitOrigin:
    """Final location of one consumed bit plus its transform chain.

    `byte`/`bit` are the physical position in the original (root) data;
    `steps` lists the transform layers from the root outwards to the view
    the bit was consumed from.
    """

    __slots__ = ("root", "byte", "bit", "steps")

    def __init__(self, root, byte, bit):
        self.root = root
        self.byte = byte
        self.bit = bit
        self.steps = []

    @property
    def position(self):
        return (self.byte, self.bit)

    def resolve_bit(self):
        """Recompute the consumed bit value (0/1) from the original data."""
        value = (self.root.data[self.byte] >> (7 - self.bit)) & 1
        for step in self.steps:
            value = step.apply(value)
        return value

    def describe(self):
        lines = [f"root byte {self.byte}, bit {self.bit} (0 = MSB)"]
        lines.extend(f"  {step.describe()}" for step in self.steps)
        return lines


# region Bit views


class BitView:
    """A byte-string view that can map its bit positions back to a parent."""

    def __init__(self, name=None):
        self.name = name if name is not None else type(self).__name__
        self.parent = None
        self.offset_in_parent = 0

    @property
    def size(self):
        raise NotImplementedError

    def decode(self):
        """Materialize this view's bytes (as a Kaitai substream would see them)."""
        raise NotImplementedError

    def locate_bit(self, byte_off, bit_idx):
        """Trace bit `bit_idx` (0 = MSB) of byte `byte_off` back to the root."""
        raise NotImplementedError

    def path(self):
        """Names of the view chain from the root to this view."""
        chain = []
        view = self
        while view is not None:
            chain.append(view.name)
            view = view.parent
        chain.reverse()
        return chain

    @staticmethod
    def _check_bit(byte_off, bit_idx, size):
        if not 0 <= byte_off < size:
            msg = f"byte offset {byte_off} out of range (view size {size})"
            raise ValueError(msg)
        if not 0 <= bit_idx < 8:
            msg = f"bit index {bit_idx} out of range 0..7"
            raise ValueError(msg)


class RootView(BitView):
    """The original, outermost byte string (physical positions live here)."""

    def __init__(self, data, name="root"):
        super().__init__(name)
        self.data = bytes(data)

    @property
    def size(self):
        return len(self.data)

    def decode(self):
        return self.data

    def locate_bit(self, byte_off, bit_idx):
        self._check_bit(byte_off, bit_idx, len(self.data))
        return BitOrigin(self, byte_off, bit_idx)


class _DerivedView(BitView):
    """A view that is a window `[offset, offset + size)` into a parent view."""

    def __init__(self, parent, offset, size, name=None):
        super().__init__(name)
        if offset < 0 or size < 0 or offset + size > parent.size:
            msg = (
                f"window [{offset}, {offset + size}) does not fit "
                f"in parent view of size {parent.size}"
            )
            raise ValueError(msg)
        self.parent = parent
        self.offset_in_parent = offset
        self._size = size

    @property
    def size(self):
        return self._size

    def _parent_bytes(self):
        start = self.offset_in_parent
        return self.parent.decode()[start : start + self._size]

    def _locate_in_parent(self, byte_off, bit_idx):
        self._check_bit(byte_off, bit_idx, self._size)
        return self.parent.locate_bit(self.offset_in_parent + byte_off, bit_idx)


class WindowView(_DerivedView):
    """A plain subwindow of the parent view, without any value transform.

    `cut` is an optional caller declaration ("pre-transform" or
    "post-transform") recording whether the window was cut before or after
    the parent's transform; it is carried into the provenance report.
    """

    def __init__(self, parent, offset, size, name=None, cut=None):
        super().__init__(parent, offset, size, name)
        self.cut = cut

    def decode(self):
        return self._parent_bytes()

    def locate_bit(self, byte_off, bit_idx):
        origin = self._locate_in_parent(byte_off, bit_idx)
        origin.steps.append(
            WindowStep(self.name, self.offset_in_parent, self._size, self.cut)
        )
        return origin


class XorView(_DerivedView):
    """A window whose bytes are XORed with a cycling published key table.

    `phase` is the key index applied to the first byte of the window:
    `0` ("reset") starts the table cycle at the window start, while the
    special value `"inherit"` continues the cycle of the nearest ancestor
    :class:`XorView` with the same key (i.e. inherits the parent page's
    alignment). If no such ancestor exists, :class:`UnknownTransformError`
    is raised rather than guessing the alignment.
    """

    def __init__(self, parent, offset, size, key, phase=0, name=None):
        super().__init__(parent, offset, size, name)
        key = bytes(key)
        if not key:
            msg = "XOR key must not be empty"
            raise ValueError(msg)
        if phase == "inherit":
            phase = self._inherit_phase(key)
        if not 0 <= phase < len(key):
            msg = f"XOR phase {phase} out of range for key of length {len(key)}"
            raise ValueError(msg)
        self.key = key
        self.phase = phase

    def _inherit_phase(self, key):
        acc = self.offset_in_parent
        view = self.parent
        while view is not None:
            if isinstance(view, XorView) and view.key == key:
                return (view.phase + acc) % len(key)
            acc += view.offset_in_parent
            view = view.parent
        msg = (
            f"view {self.name!r}: cannot inherit XOR phase, no ancestor XOR "
            "window with the same key; refusing to guess the alignment"
        )
        raise UnknownTransformError(msg)

    def key_index_at(self, byte_off):
        return (self.phase + byte_off) % len(self.key)

    def decode(self):
        rotated_key = self.key[self.phase :] + self.key[: self.phase]
        return KaitaiStream.process_xor_many(self._parent_bytes(), rotated_key)

    def locate_bit(self, byte_off, bit_idx):
        origin = self._locate_in_parent(byte_off, bit_idx)
        key_index = self.key_index_at(byte_off)
        origin.steps.append(
            XorStep(self.name, key_index, self.key[key_index], bit_idx)
        )
        return origin


class RotateLeftView(_DerivedView):
    """A window whose bytes are rotated left by `amount` bits, per byte."""

    def __init__(self, parent, offset, size, amount, name=None):
        super().__init__(parent, offset, size, name)
        self.amount = amount % 8

    def decode(self):
        return KaitaiStream.process_rotate_left(self._parent_bytes(), self.amount, 1)

    def locate_bit(self, byte_off, bit_idx):
        self._check_bit(byte_off, bit_idx, self.size)
        parent_bit = (bit_idx + self.amount) % 8
        origin = self.parent.locate_bit(self.offset_in_parent + byte_off, parent_bit)
        origin.steps.append(
            RotateLeftStep(self.name, self.amount, parent_bit, bit_idx)
        )
        return origin


class UnknownView(BitView):
    """Decoded bytes are available, but the transform is not recognized.

    Reading from this view works, but any attempt to trace a bit through it
    raises :class:`UnknownTransformError` instead of guessing positions.
    """

    def __init__(self, data, name=None):
        super().__init__(name)
        self._data = bytes(data)

    @property
    def size(self):
        return len(self._data)

    def decode(self):
        return self._data

    def locate_bit(self, byte_off, bit_idx):
        msg = (
            f"view {self.name!r}: transform not recognized; "
            "refusing to guess original bit positions"
        )
        raise UnknownTransformError(msg)


# endregion

# region Provenance records


class ReadSegment:
    """Provenance of one read operation within a traced field.

    Records the real stream position, bit width, bit read order and the
    alignment state (`bits_left_before`) at the time of the read, plus the
    ordered list of :class:`BitOrigin` for every consumed bit.
    """

    def __init__(self, view, pos, bit_width, order, bits_left_before, value, bits, data=None):
        self.view = view
        self.pos = pos
        self.bit_width = bit_width
        self.order = order  # "be", "le" or "bytes" (byte-aligned, MSB-first)
        self.bits_left_before = bits_left_before
        self.value = value
        self.bits = bits
        self.data = data  # raw bytes, for "bytes" order segments

    def recompute_bits(self):
        """Recompute consumed bit values (0/1, in read order) from the root."""
        return [origin.resolve_bit() for origin in self.bits]

    def recompute(self):
        """Recompute this segment's value from the original data."""
        bits = self.recompute_bits()
        if self.order == "le":
            value = 0
            for i, bit in enumerate(bits):
                value |= bit << i
            return value
        value = 0
        for bit in bits:
            value = (value << 1) | bit
        return value

    def verify(self):
        """Check that the recomputed value matches the recorded one."""
        return self.recompute() == self.value


class FieldProvenance:
    """Provenance of one selected field: a list of :class:`ReadSegment`."""

    def __init__(self, name):
        self.name = name
        self.value = None
        self.segments = []

    @property
    def bits(self):
        """All consumed bit origins, in read order across all segments."""
        return [bit for segment in self.segments for bit in segment.bits]

    def root_positions(self):
        """Set of `(byte, bit)` physical positions in the original data."""
        return {origin.position for origin in self.bits}

    def root_byte_span(self):
        """`(min_byte, max_byte)` of the original data involved, or `None`."""
        positions = self.root_positions()
        if not positions:
            return None
        byte_offsets = [byte for byte, _bit in positions]
        return min(byte_offsets), max(byte_offsets)

    def recompute(self):
        """Recompute the field value from the original data.

        Segments are combined most-significant-first, each contributing
        `bit_width` bits recomputed per its own recorded bit order.
        """
        value = 0
        for segment in self.segments:
            value = (value << segment.bit_width) | segment.recompute()
        return value

    def verify(self):
        """Check all segments, and the assembled value if one was recorded."""
        if not all(segment.verify() for segment in self.segments):
            return False
        return self.value is None or self.recompute() == self.value

    def render(self):
        """Human-readable provenance report for a reviewer."""
        header = f"field {self.name!r}"
        if self.value is not None:
            header += f" = {self.value!r}"
        lines = [header]
        for i, segment in enumerate(self.segments):
            lines.append(
                f"  read {i}: view {'/'.join(segment.view.path())}, "
                f"pos {segment.pos}, {segment.bit_width} bits, "
                f"order {segment.order}, "
                f"bits_left_before {segment.bits_left_before}, "
                f"value {segment.value!r}"
            )
            for j, origin in enumerate(segment.bits):
                description = origin.describe()
                lines.append(f"    bit {j}: {description[0]}")
                lines.extend(f"      {line}" for line in description[1:])
        return "\n".join(lines)


class ProvenanceRecorder:
    """Collects :class:`FieldProvenance` for fields selected via `field()`."""

    def __init__(self):
        self.fields = []
        self.active = None

    @contextmanager
    def field(self, name):
        """Record all reads made inside this block as one field's provenance."""
        provenance = FieldProvenance(name)
        previous = self.active
        self.active = provenance
        try:
            yield provenance
        finally:
            self.active = previous
            self.fields.append(provenance)


# endregion


class TracingKaitaiStream(KaitaiStream):
    """A :class:`KaitaiStream` that records bit-level read provenance.

    Reads behave exactly as in the base class; additionally, while a
    ``recorder.field(name)`` block is active, every read appends a
    :class:`ReadSegment` to the current field's provenance. Buffered tail
    bits are tracked across reads, so explicit `align_to_byte()` calls and
    `seek()` (which discards buffered bits) are reflected faithfully.

    Note: `read_bytes_full()` and the `read_bytes_term*()` family bypass
    the traced read path and are therefore not recorded.
    """

    def __init__(self, view, recorder=None):
        self.view = view
        self.recorder = recorder
        # Origins of the bits currently held in the bit buffer, in
        # consumption order; kept in sync with `bits`/`bits_left`.
        self._bit_origins = deque()
        self._bit_fill = None
        super().__init__(BytesIO(view.decode()))

    def align_to_byte(self):
        super().align_to_byte()
        self._bit_origins.clear()

    def read_bits_int_be(self, n):
        pos_before = self._io.tell()
        bits_left_before = self.bits_left
        self._bit_fill = "be"
        try:
            value = super().read_bits_int_be(n)
        finally:
            self._bit_fill = None
        self._record_bit_segment(n, value, "be", pos_before, bits_left_before)
        return value

    def read_bits_int_le(self, n):
        pos_before = self._io.tell()
        bits_left_before = self.bits_left
        self._bit_fill = "le"
        try:
            value = super().read_bits_int_le(n)
        finally:
            self._bit_fill = None
        self._record_bit_segment(n, value, "le", pos_before, bits_left_before)
        return value

    def _record_bit_segment(self, n, value, order, pos, bits_left_before):
        origins = [self._bit_origins.popleft() for _ in range(n)]
        recorder = self.recorder
        if recorder is not None and recorder.active is not None:
            recorder.active.segments.append(
                ReadSegment(self.view, pos, n, order, bits_left_before, value, origins)
            )

    def _read_bytes_not_aligned(self, n):
        pos = self._io.tell()
        data = super()._read_bytes_not_aligned(n)
        fill = self._bit_fill
        if fill is not None:
            # Bytes fetched into the bit buffer: remember where every bit
            # came from, in the order the bits will be consumed.
            for byte_off in range(pos, pos + len(data)):
                bit_indices = range(8) if fill == "be" else range(7, -1, -1)
                for bit_idx in bit_indices:
                    self._bit_origins.append(self.view.locate_bit(byte_off, bit_idx))
        elif self.recorder is not None and self.recorder.active is not None and data:
            bits = [
                self.view.locate_bit(byte_off, bit_idx)
                for byte_off in range(pos, pos + len(data))
                for bit_idx in range(8)
            ]
            self.recorder.active.segments.append(
                ReadSegment(
                    self.view,
                    pos,
                    8 * len(data),
                    "bytes",
                    0,
                    int.from_bytes(data, "big"),
                    bits,
                    data=data,
                )
            )
        return data
