# Copyright (c) 2019 - 2026, Ilan Schnell; All Rights Reserved
# bitarray is published under the PSF license.
#
# Author: Ilan Schnell
"""
Useful utilities for working with bitarrays.
"""
import os
import sys
import math
import random
import operator
import itertools
import struct
from collections import OrderedDict

from bitarray import bitarray, frozenbitarray, bits2bytes

from bitarray._util import (
    zeros, ones, count_n, parity, xor_indices,
    count_and, count_or, count_xor, any_and, subset,
    correspond_all, byteswap,
    serialize, deserialize,
    ba2hex, hex2ba,
    ba2base, base2ba,
    sc_encode, sc_decode,
    rl_encode, rl_decode,
    vl_encode, vl_decode,
    canonical_decode,
)
import bitarray._util as _util

__all__ = [
    'zeros', 'ones', 'urandom', 'random_k', 'random_p', 'gen_primes',
    'pprint', 'strip', 'count_n',
    'parity', 'sum_indices', 'xor_indices',
    'count_and', 'count_or', 'count_xor', 'any_and', 'subset',
    'correspond_all', 'byteswap', 'intervals',
    'ba2hex', 'hex2ba',
    'ba2base', 'base2ba',
    'ba2int', 'int2ba',
    'serialize', 'deserialize',
    'sc_encode', 'sc_decode', 'sc_stat',
    'sc_read', 'sc_blocks', 'sc_directory', 'sc_volume', 'sc_reader',
    'SCBlock', 'SCDirectory', 'SCVolume', 'SCReader', 'SCWindow',
    'SCTruncatedError',
    'rl_encode', 'rl_decode',
    'vl_encode', 'vl_decode',
    'huffman_code', 'canonical_huffman', 'canonical_decode',
]


def urandom(__n, endian=None):
    """urandom(n, /, endian=None) -> bitarray

Return random bitarray of length `n` (uses `os.urandom()`).
"""
    a = bitarray(os.urandom(bits2bytes(__n)), endian)
    del a[__n:]
    return a


def random_k(__n, k, endian=None):
    """random_k(n, /, k, endian=None) -> bitarray

Return (pseudo-) random bitarray of length `n` with `k` elements
set to one.  Mathematically equivalent to setting (in a bitarray of
length `n`) all bits at indices `random.sample(range(n), k)` to one.
The random bitarrays are reproducible when calling Python's `random.seed()`
with a specific seed value.
"""
    r = _Random(__n, endian)
    k = operator.index(k)
    return r.random_k(k)


def random_p(__n, p=0.5, endian=None):
    """random_p(n, /, p=0.5, endian=None) -> bitarray

Return (pseudo-) random bitarray of length `n`, where each bit has
probability `p` of being one (independent of any other bits).  Mathematically
equivalent to `bitarray((random() < p for _ in range(n)), endian)`, but much
faster for large `n`.  The random bitarrays are reproducible when calling
Python's `random.seed()` with a specific seed value.

This function requires Python 3.12 or higher, as it depends on the standard
library function `random.binomialvariate()`.  Raises `NotImplementedError`
when Python version is too low.
"""
    if sys.version_info[:2] < (3, 12):
        raise NotImplementedError("bitarray.util.random_p() requires "
                                  "Python 3.12 or higher")
    r = _Random(__n, endian)
    return r.random_p(p)


class _Random:

    # To better understand how the algorithm works, see ./doc/random_p.rst
    # See also, Internal_Tests and VerificationTests in devel/test_random.py

    # maximal number of calls to .random_half() in .combine_half()
    M = 8

    # number of resulting probability intervals
    K = 1 << M

    # limit for setting individual bits randomly
    SMALL_P = 0.01

    def __init__(self, n=0, endian=None):
        self.n = n
        self.nbytes = bits2bytes(n)
        self.endian = endian

    def random_half(self):
        """
        Return bitarray with each bit having probability p = 1/2 of being 1.
        """
        nbytes = self.nbytes
        # Use random module function for reproducibility (not urandom()).
        # random.randbytes() can be used once Python 3.9 is the minimum
        # supported version.
        b = random.getrandbits(8 * nbytes).to_bytes(nbytes, 'little')
        a = bitarray(b, self.endian)
        del a[self.n:]
        return a

    def op_seq(self, i):
        """
        Return bitarray containing operator sequence.
        Each item represents a bitwise operation:   0: AND   1: OR
        After applying the sequence (see .combine_half()), we
        obtain a bitarray with probability  q = i / K
        """
        if not 0 < i < self.K:
            raise ValueError("0 < i < %d, got i = %d" % (self.K, i))

        # sequence of &, | operations - least significant operations first
        a = bitarray(i.to_bytes(2, byteorder="little"), "little")
        return a[a.index(1) + 1 : self.M]

    def combine_half(self, seq):
        """
        Combine random bitarrays with probability 1/2
        according to given operator sequence.
        """
        a = self.random_half()
        for k in seq:
            if k:
                a |= self.random_half()
            else:
                a &= self.random_half()
        return a

    def adjust_count(self, a, increase):
        """
        Adjust the number of set bits in bitarray `a` by `increase`.
        The length of `a` must equal `self.n`, and `increase` must be in the
        range `-a.count() <= increase <= self.n - a.count()`.  The bitarray
        is modified in-place at positions selected uniformly at random.
        """
        randrange = random.randrange
        n = self.n

        if increase > 0:  # not enough 1 bits - increase count
            for _ in range(increase):
                i = randrange(n)
                while a[i]:
                    i = randrange(n)
                a[i] = 1
        elif increase < 0:  # too many 1 bits - decrease count
            for _ in range(-increase):
                i = randrange(n)
                while not a[i]:
                    i = randrange(n)
                a[i] = 0

    def random_k(self, k):
        n = self.n
        # error check inputs and handle edge cases
        if k <= 0 or k >= n:
            if k == 0:
                return zeros(n, self.endian)
            if k == n:
                return ones(n, self.endian)
            raise ValueError("k must be in range 0 <= k <= n, got %s" % k)

        # exploit symmetry to establish: k <= n // 2
        if k > n // 2:
            a = self.random_k(n - k)
            a.invert()  # use in-place to avoid copying
            return a

        # decide on sequence, see VerificationTests devel/test_random.py
        if k < 16 or k * self.K < 3 * n:
            i = 0
        else:
            p = k / n  # p <= 0.5
            p -= (0.2 - 0.4 * p) / math.sqrt(n)
            i = int(p * (self.K + 1))

        # combine random bitarrays using bitwise AND and OR operations
        if i < 3:
            a = zeros(n, self.endian)
            self.adjust_count(a, k)
        else:
            a = self.combine_half(self.op_seq(i))
            self.adjust_count(a, k - a.count())

        return a

    def random_p(self, p):
        n = self.n
        endian = self.endian
        # error check inputs and handle edge cases
        if p <= 0.0 or p == 0.5 or p >= 1.0 or not math.isfinite(p):
            if p == 0.0:
                return zeros(n, endian)
            if p == 0.5:
                return self.random_half()
            if p == 1.0:
                return ones(n, endian)
            raise ValueError("p must be in range 0.0 <= p <= 1.0, got %s" % p)

        # for small n, use literal definition
        if n < 16:
            return bitarray((random.random() < p for _ in range(n)), endian)

        # exploit symmetry to establish: p < 0.5
        if p > 0.5:
            a = self.random_p(1.0 - p)
            a.invert()  # use in-place to avoid copying
            return a

        # for small p, set randomly individual bits
        if p < self.SMALL_P:
            a = zeros(n, endian)
            self.adjust_count(a, random.binomialvariate(n, p))
            return a

        # calculate operator sequence
        i = int(p * self.K)
        if p * (self.K + 1) > i + 1:  # see devel/test_random.py
            i += 1
        seq = self.op_seq(i)
        q = i / self.K

        # when n is small compared to number of operations, also use literal
        if n < 100 and self.nbytes <= len(seq) + 3 * (q != p):
            return bitarray((random.random() < p for _ in range(n)), endian)

        # combine random bitarrays using bitwise AND and OR operations
        a = self.combine_half(seq)
        if q < p:
            x = (p - q) / (1.0 - q)
            a |= self.random_p(x)
        elif q > p:
            x = p / q
            a &= self.random_p(x)

        return a


def gen_primes(__n, endian=None, odd=False):
    """gen_primes(n, /, endian=None, odd=False) -> bitarray

Generate a bitarray of length `n` in which active indices are prime numbers.
By default (`odd=False`), active indices correspond to prime numbers directly.
When `odd=True`, only odd prime numbers are represented in the resulting
bitarray `a`, and `a[i]` corresponds to `2*i+1` being prime or not.
"""
    n = operator.index(__n)
    if n < 0:
        raise ValueError("bitarray length must be >= 0")

    if odd:
        a = ones(105, endian)  # 105 = 3 * 5 * 7
        a[1::3] = 0
        a[2::5] = 0
        a[3::7] = 0
        f = "01110110"
    else:
        a = ones(210, endian)  # 210 = 2 * 3 * 5 * 7
        for i in 2, 3, 5, 7:
            a[::i] = 0
        f = "00110101"

    # repeating the array many times is faster than setting the multiples
    # of the low primes to 0
    a *= (n + len(a) - 1) // len(a)
    a[:8] = bitarray(f, endian)
    del a[n:]
    # perform sieve starting at 11
    if odd:
        for i in a.search(1, 5, int(math.sqrt(n // 2) + 1.0)):  # 11//2 = 5
            j = 2 * i + 1
            a[(j * j) // 2 :: j] = 0
    else:
        # i*i is always odd, and even bits are already set to 0: use step 2*i
        for i in a.search(1, 11, int(math.sqrt(n) + 1.0)):
            a[i * i :: 2 * i] = 0
    return a


def sum_indices(__a, mode=1):
    """sum_indices(a, /, mode=1) -> int

Return sum of indices of all active bits in bitarray `a`.
Equivalent to `sum(i for i, v in enumerate(a) if v)`.
`mode=2` sums square of indices.
"""
    # For details see: devel/test_sum_indices.py
    n = 1 << 19  # block size  512 Kbits
    if len(__a) <= n:  # shortcut for single block
        return _util.ssqi(__a, mode)

    if not isinstance(__a, bitarray):
        raise TypeError("bitarray expected, got '%s'" % type(__a).__name__)
    mode = operator.index(mode)
    if mode not in (1, 2):
        raise ValueError("unexpected mode %r" % mode)

    # Constants
    m = n // 8  # block size in bytes
    o1 = n * (n - 1) // 2
    o2 = o1 * (2 * n - 1) // 3

    nblocks = (len(__a) + n - 1) // n
    padbits = __a.padbits
    sm = 0
    for i in range(nblocks):
        # use memoryview to avoid copying memory
        v = memoryview(__a)[i * m : (i + 1) * m]
        block = bitarray(None, __a.endian, buffer=v)
        if padbits and i == nblocks - 1:
            if block.readonly:
                block = bitarray(block)
            block[-padbits:] = 0

        k = block.count()
        if k:
            y = n * i
            z1 = o1 if k == n else _util.ssqi(block)
            if mode == 1:
                sm += k * y + z1
            else:
                z2 = o2 if k == n else _util.ssqi(block, 2)
                sm += (k * y + 2 * z1) * y + z2

    return sm


def pprint(__a, stream=None, group=8, indent=4, width=80):
    """pprint(bitarray, /, stream=None, group=8, indent=4, width=80)

Pretty-print bitarray object to `stream`, defaults to `sys.stdout`.
By default, bits are grouped in bytes (8 bits), and 64 bits per line.
Non-bitarray objects are printed using `pprint.pprint()`.
"""
    if stream is None:
        stream = sys.stdout

    if not isinstance(__a, bitarray):
        import pprint as _pprint
        _pprint.pprint(__a, stream=stream, indent=indent, width=width)
        return

    group = operator.index(group)
    if group < 1:
        raise ValueError('group must be >= 1')
    indent = operator.index(indent)
    if indent < 0:
        raise ValueError('indent must be >= 0')
    width = operator.index(width)
    if width <= indent:
        raise ValueError('width must be > %d (indent)' % indent)

    gpl = (width - indent) // (group + 1)  # groups per line
    epl = group * gpl                      # elements per line
    if epl == 0:
        epl = max(1, width - indent - 2)
    type_name = type(__a).__name__
    n = len(__a)
    multiline = n > 0 and (  # here 4 is len("('')")
        len(type_name) + 4 + n + (n - 1) // group >= width
    )
    quotes = "'''" if multiline else ("'" if __a else "")

    stream.write("%s(%s" % (type_name, quotes))
    for i, b in enumerate(__a):
        if multiline and i % epl == 0:
            stream.write('\n%s' % (indent * ' '))
        if i % group == 0 and i % epl != 0:
            stream.write(' ')
        stream.write(str(b))

    if multiline:
        stream.write('\n')

    stream.write("%s)\n" % quotes)
    stream.flush()


def strip(__a, mode='right'):
    """strip(bitarray, /, mode='right') -> bitarray

Return a new bitarray with zeros stripped from left, right or both ends.
Allowed values for mode are the strings: `left`, `right`, `both`
"""
    if not isinstance(mode, str):
        raise TypeError("str expected for mode, got '%s'" %
                        type(mode).__name__)
    if mode not in ('left', 'right', 'both'):
        raise ValueError("mode must be 'left', 'right' or 'both', got %r" %
                         mode)

    start = None if mode == 'right' else __a.find(1)
    if start == -1:
        return __a[:0]
    stop = None if mode == 'left' else __a.find(1, right=1) + 1
    return __a[start:stop]


def intervals(__a):
    """intervals(bitarray, /) -> iterator

Compute all uninterrupted intervals of 1s and 0s, and return an
iterator over tuples `(value, start, stop)`.  The intervals are guaranteed
to be in order, and their size is always non-zero (`stop - start > 0`).
"""
    n = len(__a)
    if n == 0:
        return

    value = __a[0]  # value of current interval
    start = 0
    while start < n:
        stop = __a.find(not value, start)
        if stop < 0:
            stop = n
        yield int(value), start, stop
        start = stop
        value = not value  # next interval has opposite value


def ba2int(__a, signed=False):
    """ba2int(bitarray, /, signed=False) -> int

Convert the given bitarray to an integer.
The bit-endianness of the bitarray is respected.
`signed` indicates whether two's complement is used to represent the integer.
"""
    if not isinstance(__a, bitarray):
        raise TypeError("bitarray expected, got '%s'" % type(__a).__name__)

    length = len(__a)
    if length == 0:
        raise ValueError("non-empty bitarray expected")

    res = int.from_bytes(__a.tobytes(), byteorder=__a.endian)

    # Big-endian pad bits are on the right and must be shifted away.
    if __a.endian == 'big':
        res >>= __a.padbits

    if signed and res & (1 << (length - 1)):
        res -= 1 << length

    return res


def int2ba(__i, length=None, endian=None, signed=False):
    """int2ba(int, /, length=None, endian=None, signed=False) -> bitarray

Convert the given integer to a bitarray (with given bit-endianness,
and no leading (big-endian) / trailing (little-endian) zeros), unless
the `length` of the bitarray is provided.  An `OverflowError` is raised
if the integer is not representable with the given number of bits.
`signed` determines whether two's complement is used to represent the integer,
and requires `length` to be provided.
"""
    i = operator.index(__i)
    if length is not None:
        length = operator.index(length)
        if length <= 0:
            raise ValueError("length must be > 0")

    if signed:
        if length is None:
            raise TypeError("signed requires argument 'length'")
        m = 1 << (length - 1)
        if not (-m <= i < m):
            raise OverflowError("signed integer not in range(%d, %d), "
                                "got %d" % (-m, m, i))
        if i < 0:
            i += 1 << length
    elif length and i >> length:
        raise OverflowError("unsigned integer not in range(0, %d), "
                            "got %d" % (1 << length, i))

    if length is None:
        length = max(1, i.bit_length())

    a = bitarray(0, endian)
    a.frombytes(i.to_bytes(bits2bytes(length), byteorder=a.endian))

    if a.endian == 'little':
        del a[length:]
    else:
        del a[:-length]
    return a


def sc_stat(stream):
    """sc_stat(stream) -> dict

Scan a stream produced by `sc_encode()` and return a dictionary containing
its bit-endianness (`endian`), length (`nbits`), and the number of blocks
of each type (`blocks`).  `blocks` is a list such that `blocks[i]` is the
number of blocks of type `i`.

Like `sc_decode()`, it consumes one encoded bitarray and leaves remaining
input untouched.
"""
    def decode_header(stream):
        head = next(stream)
        if head & 0xe0:
            raise ValueError("invalid header: 0x%02x" % head)
        endian = 'big' if head & 0x10 else 'little'
        length = head & 0x0f  # number of bytes representing nbits
        nbits = 0
        for j in range(length):
            nbits |= next(stream) << 8 * j
        return dict(endian=endian, nbits=nbits)

    def scan_block(stream, blocks):
        head = next(stream)

        if head < 0xa0:                  # type 0 - 0x00 -- 0x9f
            if head == 0:  # stop byte
                return False
            n = 0
            k = head if head <= 32 else 32 * (head - 31)
        elif head < 0xc0:                # type 1 - 0xa0 .. 0xbf
            n = 1
            k = head - 0xa0
        elif 0xc2 <= head <= 0xc4:       # type 2 .. 4 - 0xc2 .. 0xc4
            n = head - 0xc0
            k = next(stream)             # index count byte
        else:
            raise ValueError("invalid block head: 0x%02x" % head)

        blocks[n] += 1

        nc = max(1, n) * k   # size of block data to consume
        next(itertools.islice(stream, nc, nc), None)
        return True

    stream = iter(stream)
    stats = decode_header(stream)

    blocks = 5 * [0]
    while scan_block(stream, blocks):
        pass

    stats['blocks'] = blocks
    return stats


# ------------------------ sparse random access -----------------------------
#
# The functions above encode and decode an entire sparse compressed (SC)
# stream.  For a large bitarray we sometimes only need a few bits, e.g. a
# handful of device numbers in one page of a status volume.  The classes
# below scan the block headers of an SC stream once and then decode only
# the blocks (and, within a block, only the bits) that intersect a window.

# decoded buffer size (in bytes) for a sparse block of type n
_SC_BSI = {1: 32, 2: 8192, 3: 1 << 21, 4: 1 << 29}


def _sc_as_buffer(stream):
    "Return a read-only bytes-like view of `stream`."
    if isinstance(stream, memoryview):
        return stream if stream.format == 'B' else stream.cast('B')
    if isinstance(stream, (bytes, bytearray)):
        return memoryview(stream)
    if isinstance(stream, (str, os.PathLike)):
        with open(stream, 'rb') as f:
            return memoryview(f.read())
    if hasattr(stream, 'read'):
        data = stream.read()
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("read() returned '%s', bytes expected" %
                            type(data).__name__)
        return memoryview(data)
    try:
        return memoryview(bytes(stream))
    except (TypeError, ValueError) as exc:
        raise TypeError("SC stream expected, got '%s'" %
                        type(stream).__name__) from exc


def _sc_bounds(length, start, stop):
    "Adjust window `start` and `stop` like a slice of length `length`."
    if start is None:
        start = 0
    if stop is None:
        stop = length
    start = operator.index(start)
    stop = operator.index(stop)
    if start < 0:
        start += length
        if start < 0:
            start = 0
    if stop < 0:
        stop += length
        if stop < 0:
            stop = 0
    if start > length:
        start = length
    if stop > length:
        stop = length
    if stop < start:
        stop = start
    return start, stop


class SCBlockList(tuple):
    "Tuple of `SCBlock` objects which also compares equal to a list."
    __slots__ = ()

    def __eq__(self, other):
        if isinstance(other, (list, tuple)):
            return list(self) == list(other)
        if isinstance(other, (set, frozenset)):
            return set(self) == other
        return tuple.__eq__(self, other)

    def __ne__(self, other):
        res = self.__eq__(other)
        return res if res is NotImplemented else not res

    __hash__ = tuple.__hash__

    @property
    def indices(self):
        "Block numbers as a tuple."
        return SCIndexList(block.index for block in self)

    @property
    def offsets(self):
        "Block header byte offsets as a tuple."
        return SCIndexList(block.offset for block in self)


class SCIndexList(tuple):
    "Tuple of integers which also compares equal to a list or set."
    __slots__ = ()

    def __eq__(self, other):
        if isinstance(other, (list, tuple)):
            return list(self) == list(other)
        if isinstance(other, (set, frozenset)):
            return set(self) == other
        return tuple.__eq__(self, other)

    def __ne__(self, other):
        res = self.__eq__(other)
        return res if res is NotImplemented else not res

    __hash__ = tuple.__hash__


class SCBlock:
    """SCBlock(index, type, start, stop, offset, data_offset, data_size, \
count, page, ...)

Metadata for one block in a sparse compressed stream.

The attributes are:

  index        block number within the page (starting at zero)
  type         block type, 0 through 4 (see sparse_compression.rst)
  start        first logical bit covered by the block
  stop         one past the last logical bit covered by the block
  offset       byte offset of the block header in the stream
  data_offset  byte offset of the block payload
  data_size    number of payload bytes in the encoded block
  count        raw byte count (type 0) or index count (types 1 - 4)
  page         byte offset of the page containing the block
  truncated    true when the payload is incomplete
  available    payload bytes actually present in the stream

A block compares equal to its integer index, so both of the following work::

    window.blocks == (0, 2)
    [b.index for b in window.blocks] == [0, 2]
"""
    __slots__ = ('index', 'type', 'start', 'stop', 'offset', 'data_offset',
                 'data_size', 'count', 'page', 'truncated',
                 'available', 'raw_overflow', '_fields')

    _field_names = ('index', 'type', 'start', 'stop', 'offset',
                    'data_offset', 'data_size', 'count', 'page',
                    'truncated', 'available', 'raw_overflow')

    def __init__(self, index, type, start, stop, offset, data_offset,
                 data_size, count, page, truncated=False,
                 available=None, raw_overflow=False):
        self.index = index
        self.type = type
        self.start = start
        self.stop = stop
        self.offset = offset
        self.data_offset = data_offset
        self.data_size = data_size
        self.count = count
        self.page = page
        self.truncated = truncated
        self.available = data_size if available is None else available
        self.raw_overflow = raw_overflow
        self._fields = tuple(getattr(self, name) for name in self._field_names)

    @property
    def nbits(self):
        "Number of logical bits covered by the block."
        return self.stop - self.start

    @property
    def bit_start(self):
        "First logical bit covered by the block (alias for `start`)."
        return self.start

    @property
    def bit_stop(self):
        "One past the last logical bit covered by the block."
        return self.stop

    @property
    def encoded_size(self):
        "Size of the whole encoded block, including its header."
        return self.data_offset - self.offset + self.data_size

    @property
    def header_size(self):
        "Number of header bytes (1 or 2)."
        return self.data_offset - self.offset

    @property
    def end(self):
        "One past the last payload byte of the block."
        return self.data_offset + self.data_size

    @property
    def head_offset(self):
        "Alias for `offset`."
        return self.offset

    @property
    def index_count(self):
        "Alias for `count`."
        return self.count

    @property
    def is_sparse(self):
        "True for block types 1 through 4."
        return self.type != 0

    @property
    def span(self):
        "The pair (start, stop)."
        return self.start, self.stop

    def overlaps(self, start, stop):
        "Return True when the block covers a bit in [start, stop)."
        return self.start < stop and self.stop > start

    def asdict(self):
        "Return the block metadata as a dictionary."
        return dict((name, getattr(self, name)) for name in self._field_names)

    def __iter__(self):
        return iter(self._fields)

    def __len__(self):
        return len(self._fields)

    def __getitem__(self, key):
        if isinstance(key, str):
            return getattr(self, key)
        return self._fields[key]

    def __int__(self):
        return self.index

    def __index__(self):
        return self.index

    def __eq__(self, other):
        if isinstance(other, SCBlock):
            return self._fields == other._fields
        if isinstance(other, int):
            return self.index == other
        if isinstance(other, dict):
            return all(getattr(self, key, KeyError) == value
                       for key, value in other.items())
        if isinstance(other, (tuple, list)):
            if len(other) == 1 and isinstance(other[0], int):
                return self.index == other[0]
            return self._fields == tuple(other)
        return NotImplemented

    def __ne__(self, other):
        res = self.__eq__(other)
        return res if res is NotImplemented else not res

    def __hash__(self):
        return hash(self.index)

    def __repr__(self):
        return ("SCBlock(index=%r, type=%r, start=%r, stop=%r, "
                "offset=%r, count=%r, page=%r)" %
                (self.index, self.type, self.start, self.stop,
                 self.offset, self.count, self.page))


class SCTruncatedError(ValueError):
    """SCTruncatedError(message, block=None, ...)

Raised when a sparse compressed block is incomplete.

The exception provides the original block metadata (`block`), the byte
range of the block (`offset` and `data_offset`), the number of payload
bytes expected (`expected`), the number of bytes actually available
(`available`), and the compressed bytes that could be recovered (`blob`).
"""

    def __init__(self, message, block=None, expected=None, available=None,
                 blob=None):
        ValueError.__init__(self, message)
        self.block = block
        self.offset = None if block is None else block.offset
        self.data_offset = None if block is None else block.data_offset
        self.expected = expected
        self.available = available
        self.blob = blob

    @property
    def block_index(self):
        "Index of the truncated block, or None."
        return None if self.block is None else self.block.index

    def recover(self):
        "Return the compressed bytes of the block that were found."
        return self.blob


class SCWindow(bitarray):
    """SCWindow(bits=0, blocks=None, start=0, stop=None, directory=None)

A bitarray returned by `sc_read()`.  In addition to all bitarray behavior,
it records where the bits came from:

  blocks        tuple of `SCBlock` objects that cover the window
  block_indices tuple of the corresponding block numbers
  start         logical bit offset of the window in the page
  stop          one past the last logical bit of the window
  directory     the `SCDirectory` used to read the window

Because `SCWindow` is a `bitarray` subclass, it compares equal to the
corresponding slice returned by `sc_decode()`.
"""
    def __new__(cls, bits=0, blocks=(), start=0, stop=None, directory=None):
        return bitarray.__new__(cls, bits)

    def __init__(self, bits=0, blocks=(), start=0, stop=None,
                 directory=None):
        self._sc_blocks = SCBlockList(blocks)
        self._sc_start = start
        self._sc_stop = len(self) if stop is None else stop
        self._sc_directory = directory

    @property
    def blocks(self):
        "Tuple of `SCBlock` objects covering this window."
        return getattr(self, '_sc_blocks', SCBlockList())

    @property
    def block_indices(self):
        "Tuple of block numbers covering this window."
        return SCIndexList(block.index for block in self.blocks)

    @property
    def sources(self):
        "Alias for `blocks`."
        return self.blocks

    @property
    def provenance(self):
        "Alias for `blocks`."
        return self.blocks

    @property
    def start(self):
        "Logical bit offset of the window."
        return getattr(self, '_sc_start', 0)

    @property
    def stop(self):
        "One past the last logical bit of the window."
        return getattr(self, '_sc_stop', len(self))

    @property
    def directory(self):
        "The `SCDirectory` this window was read from."
        return getattr(self, '_sc_directory', None)

    def as_tuple(self):
        "Return (bitarray(self), self.blocks)."
        return bitarray(self), self.blocks

    def copy(self):
        "Return a copy which keeps the source block information."
        return SCWindow(self, self.blocks, self.start, self.stop,
                        self._sc_directory)

    def __copy__(self):
        return self.copy()

    def __deepcopy__(self, memo):
        return SCWindow(self, self.blocks, self.start, self.stop, None)

    def __getitem__(self, key):
        res = bitarray.__getitem__(self, key)
        if not isinstance(key, slice):
            return res
        step = 1 if key.step is None else key.step
        if step == 1:
            i, j, _ = key.indices(len(self))
            start = self._sc_start + i
            stop = self._sc_start + j
        else:
            # A stepped slice does not correspond to one contiguous logical
            # interval; keep the full source span so no source block is lost.
            start = self._sc_start
            stop = self._sc_stop
        blocks = SCBlockList(block for block in self._sc_blocks
                             if block.overlaps(start, stop))
        return SCWindow(res, blocks, start, stop, self._sc_directory)

    def __repr__(self):
        if not self._sc_blocks:
            return "SCWindow(%s)" % bitarray.__repr__(self)
        return "SCWindow(%s, blocks=%r)" % (
            bitarray.__repr__(self), self.block_indices)


class SCDirectory:
    """SCDirectory(stream, start=0, end=None)

Scan one sparse compressed (SC) page and record its block directory.

`stream` may be a bytes-like object, a file object, or an iterable of
byte values.  `start` is the byte offset of the page header, and `end`
optionally gives the byte offset at which the page ends (the start of the
next page in a volume).  Supplying `end` prevents a truncated or corrupt
block from reading into the following page.

The directory scan reads block headers and, for sparse blocks, the index
bytes.  It does not build a decoded bitarray, so memory use is independent
of the number of logical bits in the page.  `read()` then decodes only the
bits requested by a window.
"""
    _CACHE_SIZE = 8

    def __init__(self, stream, start=0, end=None):
        self._data = _sc_as_buffer(stream)
        self.start = operator.index(start)
        self.limit = None if end is None else operator.index(end)
        if self.start < 0 or self.start > len(self._data):
            raise ValueError("start out of range: %d" % self.start)
        if self.limit is not None:
            if self.limit < self.start or self.limit > len(self._data):
                raise ValueError("end out of range: %d" % self.limit)
        self._cache = OrderedDict()
        self.blocks = ()
        self.endian = None
        self.nbits = 0
        self.header_size = 0
        self.complete = False
        self.truncated = False
        self.stop_offset = None
        self._scan()

    def _byte(self, pos):
        if pos >= len(self._data) or (self.limit is not None and
                                      pos >= self.limit):
            raise StopIteration("unexpected end of stream")
        return self._data[pos]

    def _need(self, pos, size):
        "Return True when `size` bytes are available at `pos`."
        stop = len(self._data)
        if self.limit is not None:
            stop = min(stop, self.limit)
        return pos + size <= stop

    def _scan(self):
        self._blocks = []
        self._first_truncated = None
        self._decode_offset = 0      # decoded byte offset
        self._bits_found = 0         # decoded logical bits before the error
        data = self._data
        pos = self.start
        head = self._byte(pos)
        if head & 0xe0:
            raise ValueError("invalid header: 0x%02x" % head)
        ptrsize = struct.calcsize("P")
        length = head & 0x0f
        if length > ptrsize:
            raise OverflowError(
                "sizeof(Py_ssize_t) = %d: cannot read %d bytes" %
                (ptrsize, length))
        self.endian = 'big' if head & 0x10 else 'little'
        if not self._need(pos + 1, length):
            raise StopIteration("unexpected end of stream")
        nbits = int.from_bytes(bytes(data[pos + 1:pos + 1 + length]),
                               'little')
        if nbits < 0:
            raise ValueError("read %d bytes got negative value: %d" %
                             (length, nbits))
        self.nbits = nbits
        self.header_size = 1 + length
        pos += self.header_size

        while True:
            if not self._need(pos, 1):
                # no stop byte; keep the blocks found so far
                self.truncated = True
                break
            head = data[pos]
            head_off = pos
            pos += 1
            if head == 0x00:                     # stop byte
                self.complete = True
                self.stop_offset = pos
                break
            if head < 0xa0:                      # type 0 - raw bytes
                n = 0
                k = head if head <= 32 else 32 * (head - 31)
                decoded = k
                nsparse = 0
            elif head < 0xc0:                    # type 1
                n = 1
                k = head - 0xa0
                decoded = _SC_BSI[1]
                nsparse = n
            elif 0xc2 <= head <= 0xc4:           # type 2 .. 4
                n = head - 0xc0
                if not self._need(pos, 1):
                    self.truncated = True
                    break
                k = data[pos]
                pos += 1
                decoded = _SC_BSI[n]
                nsparse = n
            else:
                raise ValueError("invalid block head: 0x%02x" % head)

            payload = nsparse * k if nsparse else k
            data_off = pos
            available = payload
            if not self._need(data_off, payload):
                stop = len(data)
                if self.limit is not None:
                    stop = min(stop, self.limit)
                available = max(0, stop - data_off)
                available -= available % nsparse if nsparse else 0
                bit_start = 8 * self._decode_offset
                bit_stop = min(self.nbits, bit_start + 8 * decoded)
                block = SCBlock(len(self._blocks), n, bit_start, bit_stop,
                                head_off, data_off, payload, k, self.start,
                                True, available, False)
                self._blocks.append(block)
                self.truncated = True
                self._first_truncated = block
                break

            bit_start = 8 * self._decode_offset
            bit_stop = min(self.nbits, bit_start + 8 * decoded)
            raw_overflow = (n == 0 and (self._decode_offset + k >
                                        (self.nbits + 7) // 8))
            block = SCBlock(len(self._blocks), n, bit_start, bit_stop,
                            head_off, data_off, payload, k, self.start,
                            False, available, raw_overflow)
            self._blocks.append(block)
            pos = data_off + payload
            self._decode_offset += decoded
            self._bits_found = min(self.nbits, 8 * self._decode_offset)

        self.blocks = SCBlockList(self._blocks)
        self.end = self.stop_offset
        if self.end is None and self.limit is not None:
            self.end = self.limit

    def _clip(self, start, stop):
        return _sc_bounds(self.nbits, start, stop)

    def blocks_in(self, start=0, stop=None):
        "Return the blocks that may contain bits in [start, stop)."
        start, stop = self._clip(start, stop)
        if start == stop:
            return SCBlockList()
        return SCBlockList(block for block in self.blocks
                           if block.overlaps(start, stop))

    def _truncated_error(self, block, available=None):
        data = self._data
        if available is None:
            available = block.available
        end = min(len(data), block.data_offset + available)
        if self.limit is not None:
            end = min(end, self.limit)
        blob = bytes(data[block.offset:end])
        msg = ("truncated sc block (page 0x%x, block %d, type %d at "
               "offset 0x%x): expected %d payload bytes, have %d" %
               (self.start, block.index, block.type, block.offset,
                block.data_size, available))
        return SCTruncatedError(msg, block, block.data_size,
                                available, blob)

    def _now_available(self, block):
        "Payload bytes currently present (the stream may have shrunk)."
        stop = len(self._data)
        if self.limit is not None:
            stop = min(stop, self.limit)
        available = max(0, stop - block.data_offset)
        if block.type:
            available -= available % block.type
        return min(available, block.data_size)

    def _check_truncated(self, start, stop, candidates):
        if self.truncated and stop > self._bits_found:
            # The page stopped before this window could be produced.
            first = self._first_truncated
            if first is not None:
                raise self._truncated_error(first)
            raise SCTruncatedError(
                "truncated sc page at offset 0x%x: stop byte not found" %
                self.start)
        for block in candidates:
            now = self._now_available(block)
            if now < block.data_size:
                raise self._truncated_error(block, now)

    def read(self, start=0, stop=None, with_blocks=False):
        """read(start=0, stop=None, with_blocks=False) -> SCWindow

Return the logical bits in [start, stop) of this page.  Only blocks that
overlap the window are decoded.  The returned `SCWindow` identifies those
blocks through its `blocks` attribute."""
        start, stop = self._clip(start, stop)
        key = (start, stop)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            win = cached
        elif start == stop:
            win = SCWindow(bitarray(0, self.endian), (), start, stop, self)
            self._remember(key, win)
        else:
            win = self._read_window(start, stop)
            self._remember(key, win)
        if with_blocks:
            return bitarray(win), win.blocks
        return SCWindow(win, win.blocks, win.start, win.stop, self)

    def _read_window(self, start, stop):
        candidates = self.blocks_in(start, stop)
        self._check_truncated(start, stop, candidates)

        res = bitarray(stop - start, self.endian)
        res.setall(0)
        used = []
        for block in candidates:
            if block.truncated:
                raise self._truncated_error(block)
            if block.raw_overflow:
                raise ValueError("decode error (raw): %d + %d > %d" %
                                 (block.start // 8, block.count,
                                  (self.nbits + 7) // 8))
            lo = max(start, block.start) - block.start
            hi = min(stop, block.stop) - block.start
            if block.type == 0:
                if hi > lo:
                    raw = bitarray(
                        buffer=memoryview(self._data)[
                            block.data_offset:block.data_offset +
                            block.data_size],
                        endian=self.endian)
                    dst = max(start, block.start) - start
                    res[dst:dst + hi - lo] = raw[lo:hi]
            else:
                n = block.type
                count = block.count
                data_off = block.data_offset
                view = self._data

                def entry(i, _n=n, _off=data_off, _view=view):
                    p = _off + i * _n
                    return int.from_bytes(bytes(_view[p:p + _n]), 'little')

                # Entries are ascending, so binary search for the first
                # entry at or after the window start.  The part of the
                # block before the window is never expanded.
                target = start - block.start
                lo_i, hi_i = 0, count
                while lo_i < hi_i:
                    mid = (lo_i + hi_i) // 2
                    if entry(mid) < target:
                        lo_i = mid + 1
                    else:
                        hi_i = mid
                for i in range(lo_i, count):
                    idx = entry(i)
                    bit = block.start + idx
                    if bit < 0 or bit >= self.nbits:
                        raise ValueError(
                            "decode error (n=%d): %d >= %d" %
                            (n, bit, self.nbits))
                    if bit >= stop:
                        break
                    if bit >= start:
                        res[bit - start] = 1
            used.append(block)
        return SCWindow(res, SCBlockList(used), start, stop, self)

    def _remember(self, key, win):
        if key not in self._cache:
            self._cache[key] = SCWindow(win, win.blocks, win.start, win.stop,
                                        self)
            if len(self._cache) > self._CACHE_SIZE:
                self._cache.popitem(last=False)
        else:
            self._cache.move_to_end(key)

    def clear_cache(self):
        "Discard cached windows.  The block directory is kept."
        self._cache.clear()

    def __getitem__(self, key):
        if isinstance(key, int):
            return self.blocks[key]
        if isinstance(key, slice):
            return self.read(key.start, key.stop)
        raise TypeError("SCDirectory indices must be integers or slices")

    def __len__(self):
        return len(self.blocks)

    def __repr__(self):
        return ("SCDirectory(nbits=%r, endian=%r, blocks=%d, complete=%r)" %
                (self.nbits, self.endian, len(self.blocks), self.complete))


class SCVolume:
    """SCVolume(stream, page_starts=None)

A collection of adjacent SC pages in one stream.

Without `page_starts`, pages are discovered in order: page 0 starts at
byte 0, and each following page starts immediately after the stop byte of
the previous page.  When the volume index is already known (for example
from an earlier, complete scan), pass `page_starts` explicitly.  This
keeps every page addressable even if an earlier page later becomes
truncated.

`read(page, start, stop)` reads a window from one page.  A failure in one
page never removes already-read windows or directories of other pages.
"""
    def __init__(self, stream, page_starts=None):
        self._data = _sc_as_buffer(stream)
        if page_starts is None:
            self._page_starts = None
        else:
            self._page_starts = [operator.index(p) for p in page_starts]
            if any(p < 0 for p in self._page_starts):
                raise ValueError("page start out of range")
            if any(a >= b for a, b in itertools.pairwise(self._page_starts)):
                raise ValueError("page starts must be strictly increasing")
        self._pages = {}
        self.cached_windows = OrderedDict()
        self._scanned = False

    @property
    def page_starts(self):
        "Known page start byte offsets, or None when pages are auto-scanned."
        if self._page_starts is None:
            return None
        return tuple(self._page_starts)

    def _next_start(self, page):
        if self._page_starts is not None:
            if page >= len(self._page_starts):
                raise IndexError("page index out of range")
            return self._page_starts[page]
        if page == 0:
            return 0
        prev = self.directory(page - 1)
        if not prev.complete or prev.end is None:
            raise ValueError("cannot locate page %d after truncated page %d" %
                             (page, page - 1))
        return prev.end

    def directory(self, page=0):
        "Return (and cache) the `SCDirectory` for `page`."
        page = operator.index(page)
        if page < 0:
            raise IndexError("page index must be non-negative")
        if page in self._pages:
            return self._pages[page]
        start = self._next_start(page)
        if self._page_starts is not None and page + 1 < len(self._page_starts):
            end = self._page_starts[page + 1]
        else:
            end = None
        if end is not None:
            # The stream may have shrunk since the page starts were known.
            end = min(end, len(self._data))
        if start > len(self._data):
            raise SCTruncatedError(
                "page %d starts at 0x%x, beyond stream end 0x%x" %
                (page, start, len(self._data)))
        d = SCDirectory(self._data, start, end)
        self._pages[page] = d
        return d

    def scan(self):
        """Scan all adjacent pages and return their start offsets.

Pages are discovered by following the stop byte of each page.  A page
that cannot be scanned ends the walk; directories already built remain
valid and are not discarded."""
        if self._page_starts is not None:
            return self.page_starts
        starts = []
        pos = 0
        while pos < len(self._data):
            try:
                d = SCDirectory(self._data, pos)
            except (StopIteration, ValueError):
                break
            self._pages[len(starts)] = d
            starts.append(pos)
            if not d.complete or d.end is None or d.end <= pos:
                break
            pos = d.end
        self._page_starts = starts
        self._scanned = True
        return tuple(starts)

    def begin_page(self, start, end=None):
        "Add a page at byte offset `start`, optionally bounded by `end`."
        start = operator.index(start)
        end = None if end is None else operator.index(end)
        if self._page_starts is None:
            self.scan()
        if self._page_starts and start < self._page_starts[-1]:
            raise ValueError("page starts must be increasing")
        index = len(self._page_starts)
        d = SCDirectory(self._data, start, end)
        self._page_starts.append(start)
        self._pages[index] = d
        return d

    def read(self, page, start=0, stop=None, with_blocks=False):
        "read(page, start=0, stop=None, with_blocks=False) -> SCWindow"
        page = operator.index(page)
        key = (page,
               None if start is None else operator.index(start),
               None if stop is None else operator.index(stop))
        win = self.cached_windows.get(key)
        if win is not None:
            self.cached_windows.move_to_end(key)
            win = SCWindow(win, win.blocks, win.start, win.stop,
                           win.directory)
        else:
            win = self.directory(page).read(start, stop)
            self.cached_windows[key] = SCWindow(win, win.blocks, win.start,
                                                win.stop, win.directory)
            if len(self.cached_windows) > 32:
                self.cached_windows.popitem(last=False)
        if with_blocks:
            return bitarray(win), win.blocks
        return win

    def __getitem__(self, page):
        return self.directory(page)

    def __len__(self):
        if self._page_starts is None:
            self.scan()
        return len(self._page_starts)


class SCReader:
    """SCReader(stream, start=0, end=None, page_starts=None)

A convenient reader for one page or for a volume of adjacent pages.

With a single page, use `reader.read(start, stop)`.  With a volume,
use `reader.read(page, start, stop)`.  In both cases the returned
`SCWindow` is a bitarray with block provenance.
"""
    def __init__(self, stream, start=0, end=None, page_starts=None):
        if page_starts is None:
            self._volume = None
            self._directory = SCDirectory(stream, start, end)
        else:
            self._volume = SCVolume(stream, page_starts)
            self._directory = None

    @property
    def is_volume(self):
        "True when this reader covers several pages."
        return self._volume is not None

    @property
    def directory(self):
        "The single-page directory, or None for a volume."
        return self._directory

    @property
    def volume(self):
        "The volume, or None for a single page."
        return self._volume

    def read(self, *args, **kwargs):
        with_blocks = kwargs.pop('with_blocks', False)
        if kwargs:
            raise TypeError("unexpected keyword argument: %r" %
                            next(iter(kwargs)))
        if len(args) == 1 and isinstance(args[0], slice):
            args = (args[0].start, args[0].stop)
        elif len(args) == 2 and isinstance(args[0], int) and \
                isinstance(args[1], slice):
            args = (args[0], args[1].start, args[1].stop)
        if self._volume is None:
            if len(args) > 2:
                raise TypeError("read() takes at most 2 arguments")
            win = self._directory.read(*args)
        else:
            if len(args) == 0 or len(args) > 3:
                raise TypeError("read() takes 1 to 3 arguments")
            win = self._volume.read(*args)
        if with_blocks:
            return bitarray(win), win.blocks
        return win

    def blocks(self, *args):
        "Return the blocks covering a window (same arguments as read)."
        if len(args) == 1 and isinstance(args[0], slice):
            args = (args[0].start, args[0].stop)
        elif len(args) == 2 and isinstance(args[0], int) and \
                isinstance(args[1], slice):
            args = (args[0], args[1].start, args[1].stop)
        if self._volume is None:
            return self._directory.blocks_in(*args)
        return self._volume.directory(args[0]).blocks_in(*args[1:])

    def clear_cache(self):
        "Discard cached windows without discarding directories."
        if self._volume is None:
            self._directory.clear_cache()
        else:
            self._volume.cached_windows.clear()

    def __getitem__(self, key):
        if self._volume is not None:
            return self._volume[key]
        if isinstance(key, slice):
            return self._directory.read(key.start, key.stop)
        return self._directory.blocks[key]

    def __len__(self):
        if self._volume is not None:
            return len(self._volume)
        return len(self._directory)

    def __repr__(self):
        if self._volume is not None:
            return "SCReader(%r)" % (self._volume,)
        return "SCReader(%r)" % (self._directory,)


# The classes above are the building blocks.  The functions below are the
# small public read interface.

def sc_read(stream, start=0, stop=None, with_blocks=False, page=0,
            directory=None):
    """sc_read(stream, start=0, stop=None, with_blocks=False, page=0, \
directory=None) -> SCWindow

Read the logical bits in [start, stop) from a sparse compressed (SC)
stream without decoding the whole bitarray.

`stream` may be an SC blob, an `SCDirectory`, or an `SCVolume`.  When a
volume is given, `page` selects the page.  The returned `SCWindow` is a
`bitarray` containing exactly the requested bits and also identifies the
source blocks through its `blocks` attribute.  When `with_blocks` is true,
return the pair ``(bits, blocks)`` instead.

Out-of-range window ends are clipped like a bitarray slice; padding bits
of a little- or big-endian page are never included.
"""
    if directory is not None:
        d = directory
    elif isinstance(stream, SCDirectory):
        d = stream
    elif isinstance(stream, SCVolume):
        d = stream.directory(page)
    else:
        d = SCDirectory(stream)
    win = d.read(start, stop)
    if with_blocks:
        return bitarray(win), win.blocks
    return win


def sc_blocks(stream, start=0, stop=None, page=0, directory=None):
    """sc_blocks(stream, start=0, stop=None, page=0, directory=None) -> tuple

Return the `SCBlock` records that may contain bits in [start, stop).
The arguments have the same meaning as for `sc_read()`.
"""
    if directory is not None:
        d = directory
    elif isinstance(stream, SCDirectory):
        d = stream
    elif isinstance(stream, SCVolume):
        d = stream.directory(page)
    else:
        d = SCDirectory(stream)
    return d.blocks_in(start, stop)


def sc_directory(stream, start=0, end=None, page_starts=None):
    """sc_directory(stream, start=0, end=None, page_starts=None) \
-> SCDirectory or SCVolume

Build a block directory for one SC page, or for a volume when
`page_starts` is supplied.
"""
    if page_starts is not None:
        return SCVolume(stream, page_starts)
    return SCDirectory(stream, start, end)


def sc_volume(stream, page_starts=None):
    """sc_volume(stream, page_starts=None) -> SCVolume

Return a `SCVolume` for adjacent SC pages in `stream`.
"""
    return SCVolume(stream, page_starts)


def sc_reader(stream, start=0, end=None, page_starts=None):
    """sc_reader(stream, start=0, end=None, page_starts=None) -> SCReader

Return an `SCReader` for one page (the default) or for a volume when
`page_starts` is supplied.
"""
    return SCReader(stream, start, end, page_starts)


# Convenient aliases for the read interface.
sc_extract = sc_read
sc_block_info = sc_blocks

# ------------------------------ Huffman coding -----------------------------

def _huffman_tree(__freq_map):
    """_huffman_tree(dict, /) -> Node

Given a dict mapping symbols to their frequency, construct a Huffman tree
and return its root node.
"""
    from heapq import heappush, heappop

    class Node:
        """
        There are two types of Node instances (both have 'freq' attribute):
          * leaf node: has 'symbol' attribute
          * parent node: has 'child' attribute (tuple with both children)
        """
        def __lt__(self, other):
            # heapq needs to be able to compare the nodes
            return self.freq < other.freq

    minheap = []
    # create all leaf nodes and push them onto the queue
    for sym, f in __freq_map.items():
        leaf = Node()
        leaf.symbol = sym
        leaf.freq = f
        heappush(minheap, leaf)

    # repeat the process until only one node remains
    while len(minheap) > 1:
        # take the two nodes with lowest frequencies from the queue
        # to construct a new parent node and push it onto the queue
        parent = Node()
        parent.child = heappop(minheap), heappop(minheap)
        parent.freq = parent.child[0].freq + parent.child[1].freq
        heappush(minheap, parent)

    # the single remaining node is the root of the Huffman tree
    return minheap[0]


def _check_anydict(d):
    types = dict if sys.version_info[:2] < (3, 15) else (dict, frozendict)
    if not isinstance(d, types):
        raise TypeError("dict expected, got '%s'" % type(d).__name__)
    if not d:
        raise ValueError("cannot create Huffman code with no symbols")


def huffman_code(__freq_map, endian=None):
    """huffman_code(dict, /, endian=None) -> dict

Given a frequency map, a dictionary mapping symbols to their frequency,
calculate the Huffman code, i.e. a dict mapping those symbols to
frozenbitarrays (with given bit-endianness).  Note that the symbols are not
limited to being strings.  Symbols may be any hashable object.
"""
    _check_anydict(__freq_map)

    if len(__freq_map) == 1:
        # With one symbol, Huffman coding would normally assign it an empty
        # code.  Here the code must be nonempty, so that .encode() represents
        # each occurrence and .decode() can recover their number.  We use 0,
        # leaving 1 unassigned; therefore the prefix code is incomplete.
        sym = next(iter(__freq_map))
        return {sym: frozenbitarray('0', endian)}

    result = {}

    def traverse(nd, prefix):
        try:                    # leaf
            result[nd.symbol] = prefix
        except AttributeError:  # parent, so traverse each child
            traverse(nd.child[0], prefix + '0')
            traverse(nd.child[1], prefix + '1')

    traverse(_huffman_tree(__freq_map), frozenbitarray(0, endian))
    return result


def canonical_huffman(__freq_map):
    """canonical_huffman(dict, /) -> tuple

Given a frequency map, a dictionary mapping symbols to their frequency,
calculate the canonical Huffman code.  Returns a tuple containing:

0. the canonical Huffman code as a dict mapping symbols to frozenbitarrays
1. a list containing the number of symbols of each code length
2. a list of symbols in canonical order

Note: the two lists may be used as input for `canonical_decode()`.
"""
    _check_anydict(__freq_map)

    if len(__freq_map) == 1:
        # Only one symbol: see note above in huffman_code()
        sym = next(iter(__freq_map))
        return {sym: frozenbitarray('0', 'big')}, [0, 1], [sym]

    code_length = {}  # map symbols to their code length

    def traverse(nd, length):
        # traverse the Huffman tree, but (unlike in huffman_code() above) we
        # simply record the length for reaching each symbol
        try:                    # leaf
            code_length[nd.symbol] = length
        except AttributeError:  # parent, so traverse each child
            traverse(nd.child[0], length + 1)
            traverse(nd.child[1], length + 1)

    traverse(_huffman_tree(__freq_map), 0)

    # We now have a mapping of symbols to their code length, which is all we
    # need to construct a list of tuples (symbol, code length) sorted by
    # code length:
    table = sorted(code_length.items(), key=lambda item: item[1])

    maxbits = table[-1][1]
    codedict = {}
    count = (maxbits + 1) * [0]

    code = 0
    for i, (sym, length) in enumerate(table):
        codedict[sym] = frozenbitarray(int2ba(code, length, 'big'))
        count[length] += 1
        if i + 1 < len(table):
            code += 1
            code <<= table[i + 1][1] - length

    return codedict, count, [item[0] for item in table]
