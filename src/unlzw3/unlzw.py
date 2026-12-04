"""
Written by Brandon Owen, May 2016, brandon.owen@hotmail.com
Adapted from original work by Mark Adler - orginal copyright notice below
-#
Copyright (C) 2014, 2015 Mark Adler
This software is provided 'as-is', without any express or implied
warranty.  In no event will the authors be held liable for any damages
arising from the use of this software.
Permission is granted to anyone to use this software for any purpose,
including commercial applications, and to alter it and redistribute it
freely, subject to the following restrictions:
1. The origin of this software must not be misrepresented; you must not
   claim that you wrote the original software. If you use this software
   in a product, an acknowledgment in the product documentation would be
   appreciated but is not required.
2. Altered source versions must be plainly marked as such, and must not be
   misrepresented as being the original software.
3. This notice may not be removed or altered from any source distribution.
Mark Adler
madler@alumni.caltech.edu
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


HEADER_MAGIC = b"\x1f\x9d"
MIN_CODE_WIDTH = 9
MAX_CODE_WIDTH = 16

#: Old Unix compress files store 9 in the header even though the first code
#: width growth reaches 10 bits; the reference reader treats 9 as a 10-bit
#: ceiling.  The declared value 9 must therefore stay a first-class header
#: candidate when auditing volumes.
LEGACY_NINE_BIT_CEILING = 10


@dataclass(frozen=True)
class HeaderInfo:
    """Parsed .Z header fields."""

    flags: int
    block_mode: bool
    declared_width: int
    effective_max_width: int


@dataclass(frozen=True)
class DecodeEvent:
    """One decoded LZW code and the reader state at that point.

    ``bit_start``/``bit_end`` are bit offsets relative to the start of the
    compressed payload (byte 3 of the file is payload bit 0); alignment skip
    bytes inserted at width changes and clear codes are counted.
    """

    index: int
    kind: str  # "first" | "data" | "clear"
    code: int
    bits: int
    mask: int
    table_end: int
    prev_code: int
    final_byte: int
    byte_cursor: int
    leftover_bits: int
    mark_byte: int
    bit_start: int
    bit_end: int
    output: bytes


def effective_max_width(declared_width: int) -> int:
    """Return the decoder ceiling for a header width field value."""
    if declared_width == MIN_CODE_WIDTH:
        return LEGACY_NINE_BIT_CEILING
    return declared_width


def read_header(data: bytes) -> HeaderInfo:
    """Validate and parse the 3-byte .Z header."""
    if len(data) < 3:
        raise ValueError("Invalid Input: Length of input too short for processing")

    if data[0] != 0x1F or data[1] != 0x9D:
        raise ValueError("Invalid Header Flags Byte: Incorrect magic bytes")

    flags = data[2]

    if flags & 0x60:
        raise ValueError("Invalid Header Flags Byte: Flag byte contains invalid data")

    declared_width = flags & 0x1F
    if not (MIN_CODE_WIDTH <= declared_width <= MAX_CODE_WIDTH):
        raise ValueError("Invalid Header Flags Byte: Max code size bits out of range")

    return HeaderInfo(
        flags=flags,
        block_mode=bool(flags & 0x80),
        declared_width=declared_width,
        effective_max_width=effective_max_width(declared_width),
    )


def patch_header_width(data: bytes, width: int, block_mode: bool | None = None) -> bytes:
    """Return a copy of ``data`` with only the header max-width field changed.

    The magic bytes, the block-mode flag (``0x80``) and the reserved flag
    bits are preserved; every compressed body byte is untouched.
    """
    if not (MIN_CODE_WIDTH <= width <= MAX_CODE_WIDTH):
        raise ValueError("Invalid Header Flags Byte: Max code size bits out of range")

    header = read_header(data[:3] if len(data) >= 3 else data)
    patched = bytearray(data)
    keep_block = header.block_mode if block_mode is None else block_mode
    patched[2] = (0x80 if keep_block else 0) | (header.flags & 0x60) | (width & 0x1F)
    return bytes(patched)


def _coerce_bytes(inp) -> bytearray:
    if isinstance(inp, Path):
        data = inp.read_bytes()
    else:
        data = inp

    try:
        return bytearray(data)
    except ValueError:
        raise TypeError("Unable to convert input data to bytearray")


def iter_decode(inp) -> Iterator[DecodeEvent]:
    """Decode a .Z stream, yielding one :class:`DecodeEvent` per code.

    This is the exact loop behind :func:`unlzw`; consuming the events and
    concatenating their ``output`` chunks reproduces :func:`unlzw` byte for
    byte.  The generator raises the same ``ValueError`` cases as
    :func:`unlzw`.
    """
    ba_in = _coerce_bytes(inp)
    inlen = len(ba_in)
    prefix: list[int] = [0] * 65536  # index to LZW prefix string
    suffix: list[int] = [0] * 65536  # one-character LZW suffix

    header = read_header(ba_in)
    max_ = header.effective_max_width
    block = header.block_mode

    # Clear table, start at nine bits per symbol
    bits = 9
    mask = 0x1FF
    end: int = 256 if block else 255

    # Ensure stream is initially valid
    if inlen == 3:
        return  # zero-length input is permitted
    if inlen == 4:  # a partial code is not okay
        raise ValueError("Invalid Data: Stream ended in the middle of a code")

    # Set up: get the first 9-bit code, which is the first decompressed byte,
    # but don't create a table entry until the next code
    buf = ba_in[3]
    buf += ba_in[4] << 8
    final = prev = buf & mask  # code
    buf >>= bits
    left = 16 - bits
    if prev > 255:
        raise ValueError("Invalid Data: First code must be a literal")

    yield DecodeEvent(
        index=1,
        kind="first",
        code=prev,
        bits=bits,
        mask=mask,
        table_end=end,
        prev_code=prev,
        final_byte=final,
        byte_cursor=5,
        leftover_bits=left,
        mark_byte=3,
        bit_start=0,
        bit_end=bits,
        output=bytes([final]),
    )

    # Decode codes
    mark = 3  # start of compressed data
    nxt = 5  # consumed five bytes so far
    code_index = 1
    while nxt < inlen:
        # If the table will be full after this, increment the code size
        if (end >= mask) and (bits < max_):
            # Flush unused input bits and bytes to next 8*bits bit boundary
            # (this is a vestigial aspect of the compressed data format
            # derived from an implementation that made use of a special VAX
            # machine instruction!)
            rem = (nxt - mark) % bits

            if rem:
                rem = bits - rem
                if rem >= inlen - nxt:
                    break
                nxt += rem

            buf = 0
            left = 0

            # mark this new location for computing the next flush
            mark = nxt

            # increment the number of bits per symbol
            bits += 1
            mask <<= 1
            mask += 1

        code_start_bit = (nxt - 3) * 8 - left

        # Get a code of bits bits
        buf += ba_in[nxt] << left
        nxt += 1
        left += 8
        if left < bits:
            if nxt == inlen:
                raise ValueError("Invalid Data: Stream ended in the middle of a code")
            buf += ba_in[nxt] << left
            nxt += 1
            left += 8
        code = buf & mask
        buf >>= bits
        left -= bits
        code_end_bit = (nxt - 3) * 8 - left

        code_index += 1

        # process clear code (256)
        if (code == 256) and block:
            yield DecodeEvent(
                index=code_index,
                kind="clear",
                code=code,
                bits=bits,
                mask=mask,
                table_end=end,
                prev_code=prev,
                final_byte=final,
                byte_cursor=nxt,
                leftover_bits=left,
                mark_byte=mark,
                bit_start=code_start_bit,
                bit_end=code_end_bit,
                output=b"",
            )

            # Flush unused input bits and bytes to next 8*bits bit boundary
            rem = (nxt - mark) % bits
            if rem:
                rem = bits - rem
                if rem > inlen - nxt:
                    break
                nxt += rem
            buf = 0
            left = 0

            # Mark this location for computing the next flush
            mark = nxt

            # Go back to nine bits per symbol
            bits = 9  # initialize bits and mask
            mask = 0x1FF
            end = 255  # empty table
            continue  # get next code

        # Process LZW code
        temp = code  # save the current code
        stack = []  # buffer for reversed match - empty stack

        # Special code to reuse last match
        if code > end:
            # Be picky on the allowed code here, and make sure that the
            # code we drop through (prev) will be a valid index so that
            # random input does not cause an exception
            if (code != end + 1) or (prev > end):
                raise ValueError("Invalid Data: Invalid code detected")
            stack.append(final)
            code = prev

        # Walk through linked list to generate output in reverse order
        while code >= 256:
            stack.append(suffix[code])
            code = prefix[code]

        stack.append(code)
        final = code

        # Link new table entry
        if end < mask:
            end += 1
            prefix[end] = prev
            suffix[end] = final

        # Set previous code for next iteration
        prev = temp

        # Write stack to output in forward order
        chunk = bytes(stack[::-1])

        yield DecodeEvent(
            index=code_index,
            kind="data",
            code=temp,
            bits=bits,
            mask=mask,
            table_end=end,
            prev_code=prev,
            final_byte=final,
            byte_cursor=nxt,
            leftover_bits=left,
            mark_byte=mark,
            bit_start=code_start_bit,
            bit_end=code_end_bit,
            output=chunk,
        )


def unlzw(inp) -> bytes:
    """
    This function was adapted for Python from Mark Adler's C implementation
    https://github.com/umeat/unlzw

    Decompress compressed data generated by the Unix compress utility (LZW
    compression, files with .Z suffix). Input can be given as any type which
    can be 'converted' to a bytearray (e.g. string, or bytearray). Returns
    decompressed data as bytes, or raises error.

    Written by Brandon Owen, May 2016, brandon.owen@hotmail.com
    Adapted from original work by Mark Adler - orginal copyright notice below
    """
    return b"".join(event.output for event in iter_decode(inp))
