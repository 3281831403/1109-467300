# Copyright (c) 2026 PyUSB contributors
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are
# met:
#
# 1. Redistributions of source code must retain the above copyright
# notice, this list of conditions and the following disclaimer.
#
# 2. Redistributions in binary form must reproduce the above copyright
# notice, this list of conditions and the following disclaimer in the
# documentation and/or other materials provided with the distribution.
#
# 3. Neither the name of the copyright holder nor the names of its
# contributors may be used to endorse or promote products derived from
# this software without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS
# "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT
# LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR
# A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT
# HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL,
# SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT
# LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE,
# DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY
# THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
# (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

# Unit tests for the usb.streaming framing layer.  They run without any USB
# backend or hardware by injecting a scripted reader.

import array
import unittest

import utils
import usb.core
import usb.util
import usb.streaming as streaming
from usb.streaming import (
    EndpointSpec,
    FrameTooLongError,
    MalformedFrameError,
    StreamSyncError,
    StreamReader,
)

EP_A = 0x81
EP_B = 0x82
BUFFER_SIZE = 12


def make_header(body_length, header_length=8, offset=6, width=2,
        byteorder='little'):
    header = bytearray([0xA0 + i for i in range(header_length)])
    encoded = body_length.to_bytes(width, byteorder)
    header[offset:offset + width] = encoded
    return array.array('B', header)


def make_frame(header, body):
    frame = array.array('B')
    frame.extend(header)
    frame.extend(body)
    return frame


class TimeoutAction(Exception):
    r"""Script marker: the underlying read times out with nothing confirmed."""


class Unconfirmed(object):
    r"""Script marker: bytes land in the buffer but the count is not trusted."""

    def __init__(self, data):
        self.data = data


class PartialChunk(object):
    r"""Fill the whole buffer but report only part of it as transferred.

    This reproduces backends that leave stale bytes past the transfer count in
    a reused array.
    """

    def __init__(self, data, transferred):
        self.data = data
        self.transferred = transferred


class ScriptedReader(object):
    r"""Reusable buffer reader driven by per endpoint scripts.

    Every call writes into the very same array object handed by the
    StreamReader, mirroring the PyUSB buffer reuse, and records the requested
    size so tests can assert the inbox capacity is never exceeded.
    """

    def __init__(self, scripts):
        self.scripts = scripts
        self.request_sizes = []
        self.buffers = []
        self.calls = []

    def __call__(self, device, endpoint, buffer, timeout):
        self.request_sizes.append(len(buffer))
        self.buffers.append(buffer)
        self.calls.append((endpoint, timeout))

        action = self.scripts[endpoint].pop(0)
        if isinstance(action, TimeoutAction):
            raise usb.core.USBTimeoutError('timed out')

        if isinstance(action, Unconfirmed):
            data = array.array('B', action.data)
            buffer[:len(data)] = data
            return len(data), False

        if isinstance(action, PartialChunk):
            data = array.array('B', action.data)
            buffer[:len(data)] = data
            return action.transferred, True

        data = array.array('B', action)
        buffer[:len(data)] = data
        return len(data), True


class ScriptedDevice(object):
    r"""Minimal device exercising the default Device.read adapter."""

    def __init__(self, scripts):
        self.scripts = scripts
        self.calls = []

    def read(self, endpoint, buffer, timeout=None):
        self.calls.append((endpoint, len(buffer), timeout))
        data = array.array('B', self.scripts[endpoint].pop(0))
        if len(data) > len(buffer):
            raise AssertionError('scripted chunk exceeds the inbox')
        buffer[:len(data)] = data
        return len(data)


class EndpointSpecTest(unittest.TestCase):

    def test_length_field_validation(self):
        spec = EndpointSpec(EP_A, 8, (6, 2), 64)
        self.assertEqual((spec.length_offset, spec.length_width), (6, 2))
        self.assertRaises(ValueError, EndpointSpec, EP_A, 4, (3, 2), 64)
        self.assertRaises(ValueError, EndpointSpec, EP_A, 0, 0, 64)
        self.assertRaises(ValueError, EndpointSpec, EP_A, 4, 0, -1)

    def test_extract_body_length_endianness(self):
        spec = EndpointSpec(EP_A, 8, (6, 2), 64, byteorder='big')
        header = make_header(0x0102, byteorder='big')
        self.assertEqual(spec.extract_body_length(header), 0x0102)

    def test_length_includes_whole_frame(self):
        spec = EndpointSpec(EP_B, 2, (0, 1), 16,
                            payload_includes_header=True)
        header = array.array('B', [3, 0xCC])
        self.assertEqual(spec.extract_body_length(header), 1)

        bad = array.array('B', [1, 0xCC])
        self.assertRaises(MalformedFrameError,
                          spec.extract_body_length, bad)

    def test_accepts_endpoint_object(self):
        class FakeEndpoint(object):
            bEndpointAddress = EP_A

        spec = EndpointSpec(FakeEndpoint(), 8, 6, 64)
        self.assertEqual(spec.endpoint, EP_A)


class FramingTest(unittest.TestCase):

    def setUp(self):
        self.spec_a = EndpointSpec(EP_A, 8, (6, 2), 64)
        self.spec_b = EndpointSpec(EP_B, 2, (0, 1), 16)

    def test_short_record_delivered_first(self):
        long_header = make_header(1)
        long_body = array.array('B', [0x7A])
        short_header = array.array('B', [1, 0xCC])
        short_body = array.array('B', [0x33])

        reader = ScriptedReader({
            EP_A: [bytes(long_header), bytes(long_body)],
            EP_B: [bytes(short_header) + bytes(short_body)],
        })
        stream = StreamReader(object(), [self.spec_a, self.spec_b],
                              BUFFER_SIZE, reader)

        # B is polled first even though A was registered first.
        records_b = stream.poll(EP_B)
        self.assertEqual(len(records_b), 1)
        self.assertEqual(records_b[0].header, short_header)
        self.assertEqual(records_b[0].body, short_body)
        self.assertFalse(records_b[0].retained)

        # A only has its header so far: nothing to deliver yet.
        self.assertEqual(stream.poll(EP_A), [])
        self.assertEqual(stream.pending_length(EP_A), 8)

        records_a = stream.poll(EP_A)
        self.assertEqual(len(records_a), 1)
        self.assertEqual(records_a[0].data,
                         make_frame(long_header, long_body))
        self.assertTrue(records_a[0].retained)
        self.assertEqual(stream.pending_length(EP_A), 0)
        self.assertEqual(max(reader.request_sizes), BUFFER_SIZE)

    def test_retained_and_claimed_bytes_survive_buffer_reuse(self):
        long_header = make_header(1)
        short_header = array.array('B', [1, 0xCC])
        short_frame = make_frame(short_header, array.array('B', [0x33]))
        second_b = make_frame(
            array.array('B', [2, 0xDD]), array.array('B', [0x44, 0x55]))

        # The second A read reports one valid byte while the rest of the
        # reused array is overwritten with junk, as a real backend would.
        reader = ScriptedReader({
            EP_A: [bytes(long_header),
                   PartialChunk(b'\x7a' + b'\xff' * (BUFFER_SIZE - 1), 1)],
            EP_B: [bytes(short_frame), bytes(second_b)],
        })
        stream = StreamReader(object(), [self.spec_a, self.spec_b],
                              BUFFER_SIZE, reader)

        delivered_b = stream.poll(EP_B)[0]
        self.assertEqual(stream.poll(EP_A), [])

        # New rewrites of the shared arrays must not swap claimed bytes.
        record_a = stream.poll(EP_A)[0]
        second_delivered_b = stream.poll(EP_B)[0]

        self.assertEqual(bytes(delivered_b.data), bytes(short_frame))
        self.assertEqual(record_a.header, long_header)
        self.assertEqual(record_a.body, array.array('B', [0x7A]))
        self.assertEqual(second_delivered_b.data, second_b)

        # Every endpoint and every round shares the single fixed inbox.
        self.assertEqual(len(set(map(id, reader.buffers))), 1)

    def test_confirmed_partial_read_survives_timeout_round(self):
        body = array.array('B', b'ABCDE')
        header = make_header(len(body))
        frame = make_frame(header, body)

        reader = ScriptedReader({
            EP_A: [
                Unconfirmed(b''),
                Unconfirmed(b'\x00\x00'),
                bytes(frame[:4]),
                bytes(frame[4:12]),
                bytes(frame[12:]),
            ],
        })
        stream = StreamReader(object(), [self.spec_a], BUFFER_SIZE, reader)

        # Unconfirmed reads keep every buffered byte untouched.
        self.assertEqual(stream.poll(EP_A), [])
        self.assertFalse(stream.last_read_confirmed(EP_A))
        self.assertEqual(stream.pending_length(EP_A), 0)
        self.assertEqual(stream.poll(EP_A), [])
        self.assertEqual(stream.pending_length(EP_A), 0)

        # From here the partial transfer counts are confirmed.
        self.assertEqual(stream.poll(EP_A), [])
        self.assertTrue(stream.last_read_confirmed(EP_A))
        self.assertEqual(stream.pending_length(EP_A), 4)
        self.assertEqual(stream.poll(EP_A), [])
        record = stream.poll(EP_A)[0]

        self.assertEqual(record.data, frame)
        self.assertTrue(record.retained)
        self.assertEqual(stream.last_transferred(EP_A), 1)

    def test_timeout_keeps_other_endpoint_bytes_intact(self):
        header = make_header(1)
        reader = ScriptedReader({
            EP_A: [TimeoutAction(), bytes(header), b'\x7a'],
        })
        stream = StreamReader(object(), [self.spec_a], BUFFER_SIZE, reader)

        self.assertRaises(usb.core.USBTimeoutError, stream.poll, EP_A)
        self.assertEqual(stream.last_transferred(EP_A), 0)
        self.assertFalse(stream.last_read_confirmed(EP_A))
        self.assertEqual(stream.pending_length(EP_A), 0)

        record = stream.read_record(EP_A)
        self.assertEqual(bytes(record.data), bytes(make_frame(
            header, array.array('B', [0x7A]))))

    def test_endpoints_never_clear_or_advance_together(self):
        good_header = array.array('B', [1, 0xCC])
        oversized_header = bytearray(make_header(200))
        reader = ScriptedReader({
            EP_A: [bytes(oversized_header)],
            EP_B: [bytes(good_header) + b'\x11',
                   bytes(good_header) + b'\x22'],
        })
        stream = StreamReader(object(), [self.spec_a, self.spec_b],
                              BUFFER_SIZE, reader)

        with self.assertRaises(FrameTooLongError) as caught:
            stream.poll(EP_A)
        error = caught.exception
        self.assertEqual(error.endpoint, EP_A)
        self.assertEqual(error.declared_length, 200)
        self.assertEqual(error.maximum_body_length, 64)
        self.assertEqual(bytes(error.header), bytes(oversized_header))

        # B keeps delivering while A is parked.
        first_b = stream.poll(EP_B)[0]
        self.assertEqual(first_b.body, array.array('B', [0x11]))

        self.assertRaises(StreamSyncError, stream.poll, EP_A)
        second_b = stream.poll(EP_B)[0]
        self.assertEqual(second_b.body, array.array('B', [0x22]))

        # Only A is reset; B's accounting stays untouched.
        stream.reset(EP_A)
        self.assertEqual(stream.pending_length(EP_B), 0)
        self.assertRaises(KeyError, stream.pending_length, 0x83)

    def test_discard_pending_recovers_without_touching_others(self):
        oversized = make_header(200)
        reader = ScriptedReader({
            EP_A: [bytes(oversized), bytes(make_header(1)), b'\x09'],
            EP_B: [],
        })
        stream = StreamReader(object(), [self.spec_a, self.spec_b],
                              BUFFER_SIZE, reader)
        # Prime B with a partial frame without spending a scripted read.
        state_b = stream.state(EP_B)
        state_b.pending.extend(array.array('B', [7, 0xAA]))

        self.assertRaises(FrameTooLongError, stream.poll, EP_A)
        stream.discard_pending(EP_A)
        record = stream.read_record(EP_A)
        self.assertEqual(record.body, array.array('B', [0x09]))
        self.assertEqual(stream.state(EP_B).pending,
                         array.array('B', [7, 0xAA]))

    def test_poll_order_swap_keeps_original_frames(self):
        body_a = array.array('B', range(10))
        frame_a = make_frame(make_header(len(body_a)), body_a)
        header_b = array.array('B', [4, 0xCC])
        body_b = array.array('B', b'WXYZ')
        frame_b = make_frame(header_b, body_b)

        reader = ScriptedReader({
            EP_A: [bytes(frame_a[:6]), bytes(frame_a[6:13]),
                   bytes(frame_a[13:])],
            EP_B: [bytes(header_b) + bytes(body_b[:2]), bytes(body_b[2:])],
        })
        stream = StreamReader(object(), [self.spec_a, self.spec_b],
                              BUFFER_SIZE, reader)

        # Round one: A then B, both endpoints only get partial frames.
        self.assertEqual(stream.poll(EP_A), [])
        self.assertEqual(stream.poll(EP_B), [])

        # Round two swaps the waiting order: B is served first and completes.
        record_b = stream.poll(EP_B)[0]
        self.assertEqual(stream.poll(EP_A), [])
        record_a = stream.poll(EP_A)[0]

        self.assertEqual(record_b.data, frame_b)
        self.assertTrue(record_b.retained)
        self.assertEqual(record_a.data, frame_a)
        self.assertTrue(record_a.retained)

    def test_long_frame_rounds_never_exceed_inbox(self):
        body = array.array('B', range(20))
        frame = make_frame(make_header(len(body)), body)
        chunks = [bytes(frame[0:12]), bytes(frame[12:24]), bytes(frame[24:])]
        reader = ScriptedReader({EP_A: chunks})
        stream = StreamReader(object(), [self.spec_a], BUFFER_SIZE, reader)

        self.assertEqual(stream.poll(EP_A), [])
        self.assertEqual(stream.poll(EP_A), [])
        record = stream.poll(EP_A)[0]

        self.assertEqual(record.data, frame)
        self.assertTrue(record.retained)
        self.assertEqual(reader.request_sizes, [12, 12, 12])

    def test_register_and_unregister(self):
        reader = ScriptedReader({EP_A: [], EP_B: []})
        stream = StreamReader(object(), [self.spec_a], BUFFER_SIZE, reader)
        self.assertEqual(stream.endpoints(), [EP_A])

        stream.register(self.spec_b)
        self.assertEqual(stream.endpoints(), [EP_A, EP_B])
        stream.unregister(EP_A)
        self.assertEqual(stream.endpoints(), [EP_B])
        self.assertRaises(KeyError, stream.poll, EP_A)

    def test_one_inbox_is_shared_across_endpoints(self):
        reader = ScriptedReader({
            EP_A: [bytes(make_header(1)), b'\x01'],
            EP_B: [bytes(make_frame(array.array('B', [1, 0xCC]),
                                    array.array('B', [0x02])))],
        })
        stream = StreamReader(object(), [self.spec_a, self.spec_b],
                              BUFFER_SIZE, reader)
        inbox = stream.inbox
        stream.poll(EP_A)
        stream.poll(EP_B)
        stream.poll(EP_A)
        self.assertEqual(reader.buffers, [inbox, inbox, inbox])
        self.assertEqual(len(inbox), BUFFER_SIZE)

    def test_several_frames_in_one_read(self):
        header_one = array.array('B', [1, 0x11])
        header_two = array.array('B', [2, 0x22])
        chunk = bytes(header_one) + b'\xAA' + bytes(header_two) + b'\xBB\xCC'
        reader = ScriptedReader({EP_B: [chunk]})
        stream = StreamReader(object(), [self.spec_b], BUFFER_SIZE, reader)

        records = stream.poll(EP_B)
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].body, array.array('B', [0xAA]))
        self.assertEqual(records[1].body, array.array('B', [0xBB, 0xCC]))

    def test_poll_all_isolates_failures(self):
        reader = ScriptedReader({
            EP_A: [bytes(make_header(200))],
            EP_B: [bytes(make_frame(array.array('B', [1, 0xCC]),
                                    array.array('B', [0x44])))],
        })
        stream = StreamReader(object(), [self.spec_a, self.spec_b],
                              BUFFER_SIZE, reader)

        records, errors = stream.poll_all()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].endpoint, EP_B)
        self.assertIsInstance(errors[EP_A], FrameTooLongError)
        self.assertNotIn(EP_B, errors)

    def test_default_reader_uses_legacy_device_read(self):
        header = array.array('B', [1, 0xCC])
        device = ScriptedDevice({
            EP_B: [bytes(header) + b'\x66', b'\x01\x02\x03\x04'],
        })
        stream = StreamReader(device, [self.spec_b], BUFFER_SIZE)

        record = stream.poll(EP_B, timeout=250)[0]
        endpoint, size, timeout = device.calls[0]
        self.assertEqual(endpoint, EP_B)
        self.assertEqual(size, BUFFER_SIZE)
        self.assertEqual(timeout, 250)
        self.assertEqual(record.body, array.array('B', [0x66]))
        self.assertTrue(stream.last_read_confirmed(EP_B))

        # The raw array/len contract of Device.read is still in place.
        raw_buffer = usb.util.create_buffer(4)
        transferred = device.read(EP_B, raw_buffer)
        self.assertIsInstance(raw_buffer, array.array)
        self.assertIsInstance(transferred, int)
        self.assertEqual(transferred, 4)

    def test_records_are_independent_copies(self):
        header = array.array('B', [1, 0xCC])
        reader = ScriptedReader({
            EP_B: [bytes(header) + b'\x66', b'\x00' * BUFFER_SIZE],
        })
        stream = StreamReader(object(), [self.spec_b], BUFFER_SIZE, reader)

        record = stream.poll(EP_B)[0]
        stream.poll(EP_B)
        self.assertEqual(record.header, header)
        self.assertEqual(record.body, array.array('B', [0x66]))


def get_suite():
    loader = unittest.TestLoader()
    return loader.loadTestsFromModule(__import__(__name__))


if __name__ == '__main__':
    utils.run_tests(get_suite())
