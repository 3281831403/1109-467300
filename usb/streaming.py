r"""usb.streaming - frame oriented reads on top of the PyUSB read API.

This module wraps the raw :meth:`usb.core.Device.read` calls with a small
framing layer.  A :class:`StreamReader` owns one fixed size receive buffer for
the whole process and reassembles complete application records out of the byte
chunks handed over by the backend.  Each endpoint is described by an
:class:`EndpointSpec` giving the fixed header length, the location of the
length field and the maximum acceptable body length.  Bytes received in the
shared buffer are copied into per endpoint state as soon as a read returns, so
the same inbox can be reused for the next endpoint or the next round.

Endpoint state is fully independent: a timeout, a malformed frame or a reset on
one endpoint never clears or advances the bytes buffered for another endpoint,
even when both endpoints belong to the same device.

Delivered :class:`Record` objects own their bytes, copied out of the reusable
receive buffer.  They may be released as soon as they are consumed or retained
across further read rounds; rewriting the underlying buffer never mutates a
record that was already handed to the caller.
"""

__all__ = [
    'EndpointSpec',
    'Record',
    'StreamReader',
    'FrameError',
    'FrameTooLongError',
    'MalformedFrameError',
    'StreamSyncError',
]

__author__ = 'PyUSB contributors'

import array
import logging
import threading

import usb.util as util
import usb.core as core

_logger = logging.getLogger('usb.streaming')


class FrameError(Exception):
    r"""Base class for framing errors reported by the streaming layer."""


class MalformedFrameError(FrameError):
    r"""A header could not be interpreted according to the endpoint spec."""

    def __init__(self, endpoint, message, header=None):
        self.endpoint = endpoint
        self.header = header
        super().__init__('endpoint %#x: %s' % (endpoint, message))


class FrameTooLongError(FrameError):
    r"""A length field declares more body bytes than the endpoint allows.

    The offending endpoint is parked in a failed state until it is explicitly
    reset; other endpoints keep being serviced.
    """

    def __init__(self, endpoint, declared_length, maximum_body_length, header):
        self.endpoint = endpoint
        self.declared_length = declared_length
        self.maximum_body_length = maximum_body_length
        self.header = header
        super().__init__(
            'endpoint %#x declares %d body byte(s), maximum is %d'
            % (endpoint, declared_length, maximum_body_length))


class StreamSyncError(FrameError):
    r"""Raised when an endpoint is used while parked in a failed state.

    The caller must either :meth:`StreamReader.reset` the endpoint or, if the
    frame boundary is known to be lost, :meth:`StreamReader.discard_pending`.
    """

    def __init__(self, endpoint, cause):
        self.endpoint = endpoint
        self.cause = cause
        super().__init__(
            'endpoint %#x is out of sync: %s' % (endpoint, cause))


class EndpointSpec(object):
    r"""Framing description of one IN endpoint.

    The length field is located at ``length_offset`` in the fixed header and is
    ``length_width`` bytes wide, interpreted according to ``byteorder``
    (``'little'`` or ``'big'``).  By default it counts the body bytes that
    follow the header; when ``payload_includes_header`` is true it counts the
    whole frame and the header length is subtracted.
    """

    def __init__(self, endpoint, header_length, length_field,
            max_body_length, byteorder='little',
            payload_includes_header=False):
        if hasattr(endpoint, 'bEndpointAddress'):
            endpoint = endpoint.bEndpointAddress

        if not isinstance(header_length, int) or header_length < 1:
            raise ValueError('header_length must be a positive integer')
        if not isinstance(max_body_length, int) or max_body_length < 0:
            raise ValueError('max_body_length must be a non negative integer')
        if byteorder not in ('little', 'big'):
            raise ValueError("byteorder must be 'little' or 'big'")

        if isinstance(length_field, int):
            length_offset = length_field
            length_width = 1
        else:
            length_offset, length_width = length_field

        if not isinstance(length_offset, int) or length_offset < 0:
            raise ValueError('length offset must be a non negative integer')
        if not isinstance(length_width, int) or length_width < 1:
            raise ValueError('length width must be a positive integer')
        if length_offset + length_width > header_length:
            raise ValueError('length field does not fit inside the header')

        self.endpoint = endpoint
        self.header_length = header_length
        self.length_offset = length_offset
        self.length_width = length_width
        self.max_body_length = max_body_length
        self.byteorder = byteorder
        self.payload_includes_header = payload_includes_header

    def extract_body_length(self, header):
        r"""Return the declared body length for a complete header."""
        declared = int.from_bytes(
            header[self.length_offset:self.length_offset + self.length_width],
            self.byteorder)

        if self.payload_includes_header:
            if declared < self.header_length:
                raise MalformedFrameError(
                    self.endpoint,
                    'length field %d is smaller than the %d byte header'
                    % (declared, self.header_length),
                    header)
            return declared - self.header_length

        return declared


class Record(object):
    r"""A complete frame delivered by a :class:`StreamReader`.

    ``header`` and ``body`` are independent byte arrays; retaining the record
    across further read rounds is safe because the reader never hands out a
    view into its reusable buffer.  ``retained`` is true when the frame had to
    be held across at least one read round before it became complete.
    """

    __slots__ = ('endpoint', 'header', 'body', 'retained')

    def __init__(self, endpoint, header, body, retained=False):
        self.endpoint = endpoint
        self.header = header
        self.body = body
        self.retained = retained

    @property
    def data(self):
        r"""Return the whole frame (header followed by body) as a byte array."""
        frame = array.array('B')
        frame.extend(self.header)
        frame.extend(self.body)
        return frame

    def __len__(self):
        return len(self.header) + len(self.body)

    def __bytes__(self):
        return bytes(self.data)

    def __eq__(self, other):
        if not isinstance(other, Record):
            return NotImplemented
        return self.endpoint == other.endpoint \
            and self.header == other.header \
            and self.body == other.body

    def __ne__(self, other):
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    def __repr__(self):
        return 'Record(endpoint=%#x, header=%r, body=%r, retained=%r)' % (
            self.endpoint,
            bytes(self.header),
            bytes(self.body),
            self.retained)


class _EndpointState(object):

    def __init__(self, spec):
        self.spec = spec
        self.pending = array.array('B')
        self.record = None
        self.needed = 0
        self.failed = False
        self.error = None
        self.last_transferred = 0
        self.last_confirmed = True

    def mark_failed(self, error):
        self.failed = True
        self.error = error


class _DeviceReader(object):
    r"""Adapter calling usb.core.Device.read with a reusable buffer."""

    def __call__(self, device, endpoint, buffer, timeout):
        transferred = device.read(endpoint, buffer, timeout)
        return transferred, True


class StreamReader(object):
    r"""Reassemble framed records from one or more IN endpoints.

    ``device`` is the :class:`usb.core.Device` used for the underlying reads
    and ``specs`` is an iterable of :class:`EndpointSpec` objects.  The reader
    owns a single receive buffer of exactly ``buffer_size`` bytes, shared by
    every endpoint poll, which is the maximum amount of bytes requested in a
    single underlying read: it never asks for more than the fixed inbox can
    hold.  Received bytes are copied into the endpoint's own pending state
    before the buffer is reused.

    ``reader`` is an optional callable with the signature
    ``reader(device, endpoint, buffer, timeout)`` returning a
    ``(transferred, confirmed)`` tuple.  ``confirmed`` must be false when the
    transport cannot vouch for the transferred count (for example a timeout
    with no partial transfer accounting); such a read never advances or clears
    the pending bytes.  The default adapter relies on the regular PyUSB
    semantics, where a normal return is always confirmed and a zero byte
    timeout raises :class:`usb.core.USBTimeoutError`.
    """

    def __init__(self, device, specs, buffer_size, reader=None):
        if not isinstance(buffer_size, int) or buffer_size < 1:
            raise ValueError('buffer_size must be a positive integer')

        self.device = device
        self.buffer_size = buffer_size
        self._buffer = util.create_buffer(buffer_size)
        self._states = {}
        self._lock = threading.RLock()
        self._reader = reader if reader is not None else _DeviceReader()

        for spec in specs:
            self.register(spec)

    def register(self, spec):
        r"""Add an endpoint, replacing any previous state for its address."""
        if not isinstance(spec, EndpointSpec):
            raise TypeError('spec must be an EndpointSpec instance')
        with self._lock:
            self._states[spec.endpoint] = _EndpointState(spec)

    def unregister(self, endpoint):
        r"""Remove all state held for ``endpoint``."""
        with self._lock:
            del self._states[self._address(endpoint)]

    def endpoints(self):
        r"""Return the registered endpoint addresses in registration order."""
        with self._lock:
            return list(self._states)

    @property
    def inbox(self):
        r"""Return the single fixed size array reused by every read."""
        return self._buffer

    def state(self, endpoint):
        r"""Return the internal state object for ``endpoint``."""
        return self._states[self._address(endpoint)]

    def pending_length(self, endpoint):
        r"""Return the number of buffered bytes not yet part of a record."""
        with self._lock:
            state = self.state(endpoint)
            length = len(state.pending)
            if state.record is not None:
                length += len(state.record.header) + len(state.record.body)
            return length

    def last_transferred(self, endpoint):
        r"""Return the byte count reported by the last underlying read."""
        return self.state(endpoint).last_transferred

    def last_read_confirmed(self, endpoint):
        r"""Return whether the last read count could be trusted."""
        return self.state(endpoint).last_confirmed

    def reset(self, endpoint):
        r"""Clear every byte and the failed state for one endpoint only."""
        with self._lock:
            spec = self.state(endpoint).spec
            self._states[spec.endpoint] = _EndpointState(spec)

    def discard_pending(self, endpoint):
        r"""Drop buffered bytes and the partial frame of one endpoint.

        The endpoint leaves its failed state, but any bytes already delivered
        as records are untouched.
        """
        with self._lock:
            state = self.state(endpoint)
            state.pending = array.array('B')
            state.record = None
            state.needed = 0
            state.failed = False
            state.error = None

    def poll(self, endpoint, timeout=None):
        r"""Perform one underlying read and return the completed records.

        The returned list is usually empty or contains one record, but a read
        may return several concatenated frames.  Framing errors raise the
        matching :class:`FrameError` subclass and park the endpoint; other
        endpoints are not affected.
        """
        with self._lock:
            state = self.state(endpoint)
            if state.failed:
                raise StreamSyncError(state.spec.endpoint, str(state.error))

            try:
                transferred, confirmed = self._reader(
                    self.device,
                    state.spec.endpoint,
                    self._buffer,
                    timeout)
            except core.USBTimeoutError:
                state.last_transferred = 0
                state.last_confirmed = False
                raise

            state.last_transferred = transferred
            state.last_confirmed = confirmed

            if not confirmed:
                _logger.warning(
                    'endpoint %#x read of %d byte(s) is not confirmed; '
                    'keeping buffered bytes untouched',
                    state.spec.endpoint, transferred)
                return []

            if transferred < 0 or transferred > self.buffer_size:
                raise MalformedFrameError(
                    state.spec.endpoint,
                    'reader reported %d bytes for a %d byte buffer'
                    % (transferred, self.buffer_size))

            if transferred:
                state.pending.extend(self._buffer[:transferred])

            return self._drain(state)

    def poll_all(self, timeout=None):
        r"""Poll every registered endpoint once.

        Return a ``(records, errors)`` pair: ``records`` is a list with the
        frames completed by healthy endpoints and ``errors`` maps endpoint
        addresses to the :class:`FrameError` or :class:`usb.core.USBError`
        raised while polling that endpoint.  A failure on one endpoint never
        prevents the remaining endpoints from being read and drained.
        """
        records = []
        errors = {}

        for endpoint in self.endpoints():
            try:
                records.extend(self.poll(endpoint, timeout))
            except (FrameError, core.USBError) as exc:
                errors[endpoint] = exc

        return records, errors

    def read_record(self, endpoint, timeout=None):
        r"""Poll until one complete record is available for ``endpoint``."""
        while True:
            records = self.poll(endpoint, timeout)
            if records:
                return records[0]

    def _drain(self, state):
        records = []
        spec = state.spec
        pending = state.pending

        while True:
            if state.record is None:
                if len(pending) < spec.header_length:
                    break

                header = pending[:spec.header_length]
                try:
                    body_length = spec.extract_body_length(header)
                except MalformedFrameError as exc:
                    state.mark_failed(exc)
                    raise

                if body_length > spec.max_body_length:
                    error = FrameTooLongError(
                        spec.endpoint,
                        body_length,
                        spec.max_body_length,
                        header)
                    state.mark_failed(error)
                    raise error

                state.record = Record(
                    spec.endpoint,
                    header,
                    array.array('B'))
                state.needed = body_length
                del pending[:spec.header_length]

            if state.needed:
                take = min(state.needed, len(pending))
                if take:
                    state.record.body.extend(pending[:take])
                    del pending[:take]
                    state.needed -= take

            if state.needed:
                state.record.retained = True
                break

            records.append(state.record)
            state.record = None

        return records

    def _address(self, endpoint):
        if isinstance(endpoint, EndpointSpec):
            endpoint = endpoint.endpoint
        elif hasattr(endpoint, 'bEndpointAddress'):
            endpoint = endpoint.bEndpointAddress
        if endpoint not in self._states:
            raise KeyError('unknown endpoint %#x' % endpoint)
        return endpoint
