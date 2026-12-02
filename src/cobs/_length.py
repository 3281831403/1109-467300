"""Exact encoded-length bookkeeping for COBS and COBS/R.

The encoders in this package emit one length code for every block of at most
254 non-zero bytes and for every zero-terminated part of the source.  This
class follows that block structure directly, so it can price a source made of
literal bytes and repeated byte patterns without materialising the repeat.

Lengths here exclude the application framing byte.  Add one byte per frame for
a trailing zero separator.
"""


class EncodingLength:
    """Incremental COBS/COBS/R length state.

    ``raw_len`` is the number of source bytes represented so far, and
    ``zeros`` is the number of those bytes whose value is zero.  The remaining
    fields describe the current encoder block: ``open_nonzeros`` is the number
    of non-zero bytes since the last code byte, and ``closed_extra`` counts
    length-code overhead that is already fixed by completed blocks.
    """

    __slots__ = ('raw_len', 'zeros', 'closed_extra', 'open_nonzeros', 'last_byte')

    def __init__(self):
        self.raw_len = 0
        self.zeros = 0
        self.closed_extra = 0
        self.open_nonzeros = 0
        self.last_byte = 0

    @classmethod
    def from_bytes(cls, data):
        result = cls()
        result.append_bytes(data)
        return result

    def append_byte(self, value):
        value = int(value)
        if value < 0 or value > 0xFF:
            raise ValueError('byte value out of range: %r' % (value,))
        self.raw_len += 1
        self.last_byte = value
        if value == 0:
            self.zeros += 1
            self.closed_extra += self.open_nonzeros // 254
            self.open_nonzeros = 0
        else:
            self.open_nonzeros += 1

    def append_bytes(self, data):
        for value in bytes(data):
            self.append_byte(value)

    def append_repeat(self, data, count):
        """Append ``data`` repeated ``count`` times without expanding it."""
        count = int(count)
        if count < 0:
            raise ValueError('repeat count must not be negative: %r' % (count,))
        if count == 0:
            return

        data = bytes(data)
        length = len(data)
        if length == 0:
            return

        self.raw_len += length * count
        self.last_byte = data[-1]

        runs = []
        index = 0
        while index < length:
            if data[index] == 0:
                index += 1
                continue
            end = index
            while end < length and data[end] != 0:
                end += 1
            runs.append((index, end))
            index = end

        starts_nonzero = data[0] != 0
        ends_nonzero = data[-1] != 0
        zero_count = data.count(0)
        self.zeros += zero_count * count

        if zero_count == 0:
            self.open_nonzeros += length * count
            return

        if not runs:
            self.closed_extra += self.open_nonzeros // 254
            self.open_nonzeros = 0
            return

        lead = runs[0][1] - runs[0][0] if starts_nonzero else 0
        trail = runs[-1][1] - runs[-1][0] if ends_nonzero else 0

        block_cost = sum((end - start) // 254 for start, end in runs)
        self.closed_extra += block_cost * count

        if starts_nonzero:
            self.closed_extra += (
                (self.open_nonzeros + lead) // 254 - lead // 254
            )
        else:
            self.closed_extra += self.open_nonzeros // 254
        self.open_nonzeros = 0

        if starts_nonzero and ends_nonzero:
            self.closed_extra += (count - 1) * (
                (trail + lead) // 254 - trail // 254 - lead // 254
            )

        if ends_nonzero:
            self.closed_extra -= trail // 254
            self.open_nonzeros = trail

    def extra_length_codes(self):
        result = self.closed_extra
        if self.open_nonzeros:
            result += (self.open_nonzeros - 1) // 254
        return result

    def cobs_length(self):
        """Exact length of ``cobs.encode`` output, excluding framing."""
        return self.raw_len + 1 + self.extra_length_codes()

    def cobsr_saved(self):
        """One when the frozen COBS/R encoder omits its final data byte."""
        if self.raw_len == 0 or self.open_nonzeros == 0:
            return 0
        remainder = self.open_nonzeros % 254
        final_code = 255 if remainder == 0 else remainder + 1
        return 1 if self.last_byte >= final_code else 0

    def cobsr_length(self):
        """Exact length of ``cobsr.encode`` output, excluding framing."""
        return self.cobs_length() - self.cobsr_saved()

    def length_code_count(self):
        """Number of actual COBS length-code bytes in the encoded output."""
        return 1 + self.zeros + self.extra_length_codes()
