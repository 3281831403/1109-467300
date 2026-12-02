"""Outbound frame planning for COBS and COBS/R encoded serial frames.

A frame body is a sequence of literal bytes and repeated byte patterns.  A
frame template maps a device state to one body; every frame in a round uses
the same state.  Lengths are computed from the same block structure as the
frozen :mod:`cobs.cobs` and :mod:`cobs.cobsr` encoders, so repeated sections do
not have to be materialised.

Frame lengths include one trailing zero delimiter.  The body measurement
separates:

* source body bytes, including any zero bytes inside the body;
* the initial length code;
* one length code per body zero (and one for each closed zero-delimited part);
* extension codes for full 254-byte non-zero blocks;
* the delimiter zero; and
* the one byte COBS/R may omit at the end.

A round's minimum and maximum are taken over the rulebook's allowed states.
Frames controlled by the same state are summed per state; they are never each
priced at their individual worst case and then added.
"""

from dataclasses import dataclass
from typing import Hashable, Mapping, Tuple

from ._length import EncodingLength

COBS = 'cobs'
COBSR = 'cobsr'

VARIANTS = (COBS, COBSR)


@dataclass(frozen=True)
class RepeatedBytes:
    """A byte pattern and the number of times it is repeated."""

    data: bytes
    count: int = 1

    def __post_init__(self):
        try:
            data = bytes(self.data)
        except TypeError:
            raise TypeError('repeated data must be bytes-like') from None
        count = int(self.count)
        if count < 0:
            raise ValueError('repeat count must not be negative: %r' % (count,))
        object.__setattr__(self, 'data', data)
        object.__setattr__(self, 'count', count)


def repeat(data, count=1):
    """Build a :class:`RepeatedBytes` segment."""
    return RepeatedBytes(data, count)


_BYTES_TYPES = (bytes, bytearray, memoryview)


def _as_segments(body):
    if isinstance(body, RepeatedBytes):
        return [(body.data, body.count)]
    if isinstance(body, _BYTES_TYPES):
        return [(bytes(body), 1)]
    if isinstance(body, (list, tuple)):
        segments = []
        for item in body:
            if isinstance(item, RepeatedBytes):
                segments.append((item.data, item.count))
            elif isinstance(item, _BYTES_TYPES):
                segments.append((bytes(item), 1))
            elif (
                isinstance(item, (list, tuple))
                and len(item) == 2
                and isinstance(item[0], _BYTES_TYPES)
                and isinstance(item[1], int)
                and not isinstance(item[1], bool)
            ):
                count = item[1]
                if count < 0:
                    raise ValueError('repeat count must not be negative: %r' % (count,))
                segments.append((bytes(item[0]), count))
            else:
                raise TypeError(
                    'body segment must be bytes, RepeatedBytes, or (bytes, count)'
                )
        return segments
    raise TypeError('body must be bytes-like or a sequence of segments')


def _check_variant(variant):
    if variant not in VARIANTS:
        raise ValueError('variant must be %r or %r' % VARIANTS)


@dataclass(frozen=True)
class BodyMeasurement:
    """Exact encoded size and its byte-by-byte decomposition.

    ``encoded_bytes`` is::

        non_zero_data_bytes
        + base_code_bytes
        + zero_code_bytes
        + extension_code_bytes
        - saved_bytes

    ``zero_code_bytes`` equals ``body_zeros``: a body zero is replaced by its
    length code and is not sent as a data byte, so those two terms cancel in
    the total.  ``frame_bytes`` adds the framing delimiter.
    """

    variant: str
    body_bytes: int
    body_zeros: int
    base_code_bytes: int
    zero_code_bytes: int
    extension_code_bytes: int
    saved_bytes: int
    encoded_bytes: int
    frame_bytes: int

    @property
    def non_zero_data_bytes(self):
        return self.body_bytes - self.body_zeros

    @property
    def code_bytes(self):
        return self.base_code_bytes + self.zero_code_bytes + self.extension_code_bytes

    @property
    def delimiter_bytes(self):
        return 1

    @property
    def total_overhead_bytes(self):
        return self.frame_bytes - self.body_bytes

    def as_dict(self):
        return {
            'variant': self.variant,
            'body_bytes': self.body_bytes,
            'body_zeros': self.body_zeros,
            'non_zero_data_bytes': self.non_zero_data_bytes,
            'base_code_bytes': self.base_code_bytes,
            'zero_code_bytes': self.zero_code_bytes,
            'extension_code_bytes': self.extension_code_bytes,
            'code_bytes': self.code_bytes,
            'saved_bytes': self.saved_bytes,
            'delimiter_bytes': self.delimiter_bytes,
            'encoded_bytes': self.encoded_bytes,
            'frame_bytes': self.frame_bytes,
            'total_overhead_bytes': self.total_overhead_bytes,
        }


def measure_body(body, variant=COBS):
    """Measure one body, excluding its trailing frame delimiter."""
    _check_variant(variant)
    state = EncodingLength()
    for data, count in _as_segments(body):
        state.append_repeat(data, count)

    base_code = 1
    zero_codes = state.zeros
    extension_codes = state.extra_length_codes()
    saved = state.cobsr_saved() if variant == COBSR else 0
    encoded = (
        (state.raw_len - state.zeros)
        + base_code
        + zero_codes
        + extension_codes
        - saved
    )
    return BodyMeasurement(
        variant=variant,
        body_bytes=state.raw_len,
        body_zeros=state.zeros,
        base_code_bytes=base_code,
        zero_code_bytes=zero_codes,
        extension_code_bytes=extension_codes,
        saved_bytes=saved,
        encoded_bytes=encoded,
        frame_bytes=encoded + 1,
    )


def frame_bytes(body, variant=COBS):
    """Wire length of one body including its trailing zero delimiter."""
    return measure_body(body, variant).frame_bytes


@dataclass(frozen=True)
class Frame:
    name: str
    bodies: Mapping[Hashable, object]


@dataclass(frozen=True)
class FrameLength:
    name: str
    measurement: BodyMeasurement
    minimum_frame_bytes: int

    @property
    def frame_bytes(self):
        return self.measurement.frame_bytes

    @property
    def encoded_bytes(self):
        return self.measurement.encoded_bytes

    @property
    def growth(self):
        return self.frame_bytes - self.minimum_frame_bytes

    def as_dict(self):
        return {
            'name': self.name,
            'encoded_bytes': self.encoded_bytes,
            'frame_bytes': self.frame_bytes,
            'minimum_frame_bytes': self.minimum_frame_bytes,
            'growth': self.growth,
            'body': self.measurement.as_dict(),
        }


@dataclass(frozen=True)
class StatePlan:
    state: Hashable
    total_bytes: int
    frames: Tuple[FrameLength, ...]
    body_bytes: int
    body_zeros: int
    zero_code_bytes: int
    base_code_bytes: int
    extension_code_bytes: int
    delimiter_bytes: int
    saved_bytes: int

    @property
    def frame_count(self):
        return len(self.frames)

    @property
    def grown_frames(self):
        return tuple(frame for frame in self.frames if frame.growth > 0)

    def as_dict(self):
        return {
            'state': self.state,
            'total_bytes': self.total_bytes,
            'body_bytes': self.body_bytes,
            'body_zeros': self.body_zeros,
            'zero_code_bytes': self.zero_code_bytes,
            'base_code_bytes': self.base_code_bytes,
            'extension_code_bytes': self.extension_code_bytes,
            'delimiter_bytes': self.delimiter_bytes,
            'saved_bytes': self.saved_bytes,
            'frames': [frame.as_dict() for frame in self.frames],
        }


@dataclass(frozen=True)
class BudgetOverrun:
    state: Hashable
    total_bytes: int
    budget_bytes: int
    overage_bytes: int
    frames: Tuple[FrameLength, ...]

    @property
    def grown_frames(self):
        return tuple(frame for frame in self.frames if frame.growth > 0)

    def as_dict(self):
        return {
            'state': self.state,
            'total_bytes': self.total_bytes,
            'budget_bytes': self.budget_bytes,
            'overage_bytes': self.overage_bytes,
            'frames': [frame.as_dict() for frame in self.frames],
        }


@dataclass(frozen=True)
class RoundPlan:
    variant: str
    states: Tuple[Hashable, ...]
    per_state: Mapping[Hashable, StatePlan]
    min_total_bytes: int
    max_total_bytes: int
    min_state: Hashable
    max_state: Hashable
    min_states: Tuple[Hashable, ...]
    max_states: Tuple[Hashable, ...]
    budget_bytes: int = None
    overruns: Tuple[BudgetOverrun, ...] = ()

    @property
    def within_budget(self):
        return self.budget_bytes is None or not self.overruns

    def as_dict(self):
        return {
            'variant': self.variant,
            'min_total_bytes': self.min_total_bytes,
            'max_total_bytes': self.max_total_bytes,
            'min_state': self.min_state,
            'max_state': self.max_state,
            'min_states': self.min_states,
            'max_states': self.max_states,
            'budget_bytes': self.budget_bytes,
            'within_budget': self.within_budget,
            'states': {
                state: self.per_state[state].as_dict() for state in self.states
            },
            'overruns': [overrun.as_dict() for overrun in self.overruns],
        }


def _normalise_frame(frame):
    if isinstance(frame, Frame):
        return frame
    if (
        isinstance(frame, (list, tuple))
        and len(frame) == 2
        and isinstance(frame[0], str)
        and isinstance(frame[1], Mapping)
    ):
        return Frame(frame[0], frame[1])
    raise TypeError('frame must be a Frame or a (name, bodies) pair')


def _normalise_budget(budget):
    if budget is None:
        return None
    if isinstance(budget, bool) or not isinstance(budget, int):
        raise TypeError('budget must be an integer byte count')
    if budget < 0:
        raise ValueError('budget must not be negative')
    return budget


def plan_round(frames, states, variant=COBS, budget=None):
    """Measure one complete outbound round for every allowed device state.

    ``frames`` is a sequence of :class:`Frame` objects or ``(name, bodies)``
    pairs.  ``states`` is the rulebook's available state list.  Each frame's
    ``bodies`` mapping must contain a template for every state in that list.
    ``budget`` is an optional wire-byte limit; every actual state whose total
    exceeds it is returned in ``overruns`` with its per-frame lengths.
    """
    _check_variant(variant)
    budget = _normalise_budget(budget)

    states = tuple(states)
    if not states:
        raise ValueError('at least one state is required')
    if len(set(states)) != len(states):
        raise ValueError('states must be unique')

    frames = tuple(_normalise_frame(frame) for frame in frames)
    names = [frame.name for frame in frames]
    if len(set(names)) != len(names):
        raise ValueError('frame names must be unique')

    per_frame = []
    for frame in frames:
        missing = [state for state in states if state not in frame.bodies]
        if missing:
            raise ValueError(
                'frame %r has no body for state(s) %r' % (frame.name, missing)
            )
        per_frame.append(tuple(
            measure_body(frame.bodies[state], variant) for state in states
        ))

    minimums = [
        min(measurement.frame_bytes for measurement in frame_measurements)
        for frame_measurements in per_frame
    ]

    per_state = {}
    for state_index, state in enumerate(states):
        lengths = tuple(
            FrameLength(
                name=frames[i].name,
                measurement=per_frame[i][state_index],
                minimum_frame_bytes=minimums[i],
            )
            for i in range(len(frames))
        )
        total = sum(length.frame_bytes for length in lengths)
        per_state[state] = StatePlan(
            state=state,
            total_bytes=total,
            frames=lengths,
            body_bytes=sum(
                per_frame[i][state_index].body_bytes for i in range(len(frames))
            ),
            body_zeros=sum(
                per_frame[i][state_index].body_zeros for i in range(len(frames))
            ),
            zero_code_bytes=sum(
                per_frame[i][state_index].zero_code_bytes for i in range(len(frames))
            ),
            base_code_bytes=sum(
                per_frame[i][state_index].base_code_bytes for i in range(len(frames))
            ),
            extension_code_bytes=sum(
                per_frame[i][state_index].extension_code_bytes
                for i in range(len(frames))
            ),
            delimiter_bytes=sum(
                per_frame[i][state_index].delimiter_bytes for i in range(len(frames))
            ),
            saved_bytes=sum(
                per_frame[i][state_index].saved_bytes for i in range(len(frames))
            ),
        )

    totals = [per_state[state].total_bytes for state in states]
    min_total = min(totals)
    max_total = max(totals)
    min_states = tuple(
        state for state in states if per_state[state].total_bytes == min_total
    )
    max_states = tuple(
        state for state in states if per_state[state].total_bytes == max_total
    )

    overruns = ()
    if budget is not None and max_total > budget:
        overruns = tuple(
            BudgetOverrun(
                state=state,
                total_bytes=per_state[state].total_bytes,
                budget_bytes=budget,
                overage_bytes=per_state[state].total_bytes - budget,
                frames=tuple(
                    sorted(
                        per_state[state].frames,
                        key=lambda item: item.frame_bytes,
                        reverse=True,
                    )
                ),
            )
            for state in states
            if per_state[state].total_bytes > budget
        )

    return RoundPlan(
        variant=variant,
        states=states,
        per_state=per_state,
        min_total_bytes=min_total,
        max_total_bytes=max_total,
        min_state=min_states[0],
        max_state=max_states[0],
        min_states=min_states,
        max_states=max_states,
        budget_bytes=budget,
        overruns=overruns,
    )


def compare_variants(frames, states, budget=None):
    """Return ``{variant: RoundPlan}`` for COBS and COBS/R."""
    return {
        variant: plan_round(frames, states, variant=variant, budget=budget)
        for variant in VARIANTS
    }
