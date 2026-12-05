#!/usr/bin/env python
"""Generate the sample 16-bit count regions for the specification here."""

import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "code"))

import png


def rewrite_with_chunks(path, extra):
    """Insert ancillary chunks immediately after IHDR."""
    with open(path, "rb") as f:
        original = list(png.Reader(bytes=f.read()).chunks())
    written = []
    for tag, body in original:
        written.append((tag, body))
        if tag == b"IHDR":
            written.extend(extra)
    with open(path, "wb") as f:
        png.write_chunks(f, written)


def write_count_png(path, rows, width, height, sbit=None, transparent=None):
    writer = png.Writer(width, height, greyscale=True, alpha=False, bitdepth=16)
    with open(path, "wb") as f:
        writer.write(f, rows)
    extra = []
    if sbit is not None:
        extra.append((b"sBIT", struct.pack("B" * len(sbit), *sbit)))
    if transparent is not None:
        extra.append((b"tRNS", struct.pack("!H", transparent)))
    if extra:
        rewrite_with_chunks(path, extra)


def main():
    verify_source()
    reg = os.path.join(HERE, "regions")
    os.makedirs(reg, exist_ok=True)

    write_count_png(reg + "/mixed.png",
                    [[45000, 46300, 0, 1, 64500, 65535, 30000, 40000]],
                    8, 1, transparent=64500, sbit=(16,))

    write_count_png(reg + "/band.png",
                    [[40000, 40600, 41200, 42300]],
                    4, 1, sbit=(16,))

    write_count_png(reg + "/sbit10.png",
                    [[4096, 8192, 12288, 16384]],
                    4, 1, sbit=(10,))

    palette = [(10, 10, 10, 0), (128, 128, 128), (200, 200, 200)]
    writer = png.Writer(3, 1, bitdepth=2, palette=palette)
    with open(reg + "/index-alpha.png", "wb") as f:
        writer.write_array(f, bytes([0, 1, 2]))


def verify_source():
    """Fail early if the 10-bit file's asDirect view is lossy."""
    path = os.path.join(HERE, "regions", "sbit10.png")
    if not os.path.exists(path):
        return
    _, _, raw_rows, _ = png.Reader(filename=path).read()
    _, _, direct_rows, _ = png.Reader(filename=path).asDirect()
    raw = [v for row in raw_rows for v in row]
    direct = [v for row in direct_rows for v in row]
    assert raw == [4096, 8192, 12288, 16384], raw
    assert direct == [64, 128, 192, 256], direct


if __name__ == "__main__":
    main()
