# unlzw3

[![ci](https://github.com/scivision/unlzw3/actions/workflows/ci.yml/badge.svg)](https://github.com/scivision/unlzw3/actions/workflows/ci.yml)
[![PyPi Download stats](http://pepy.tech/badge/unlzw3)](http://pepy.tech/project/unlzw3)

Pure Python decompression module for .Z files compressed using Unix compress utility.
Unlike the faster but Linux-specific
[unlzw](https://pypi.org/project/unlzw/)
using Python CFFI, `unlzw3` is slower but works on any platform that runs Python including Windows.

This is a purely Python adaptation of Mark Adler's
['unlzw' C function](http://mathematica.stackexchange.com/questions/60531/how-can-i-read-compressed-z-file-automatically-by-mathematica/60879#60879)
on Stackoverflow.
Python can be much slower than using any compiled utility for the same purpose.

## Usage

`unlzw3.unlzw(data)` takes LZW .Z compressed data as any type which can be converted to a bytearray (generally a string).
It returns a UTF-8 decoded string containing the decompressed data.

```python
import unlzw3
from pathlib import Path

uncompressed_data = unlzw3.unlzw(Path('file.Z').read_bytes())

# or

uncompressed_data = unlzw3.unlzw(Path('file.Z'))
```

## Pre-shipment header-width audit

Old `.Z` volumes often declare the maximum code width as 16 in the header
flag byte, while a new receiver only accepts a smaller approved list.  The
archive disk may rewrite only that 5-bit width field: the block-mode flag
(`0x80`) and every compressed body byte stay unchanged.

`unlzw3.audit` checks every approved header width against the untouched body
without writing per-candidate decompressed files.  Each candidate is classified
exactly as the original `unlzw3.unlzw` entry would treat the re-headed bytes:

* `match` -- the patched stream decodes to the original body;
* `diverged` -- the entry decodes it, but the bytes differ (one side ending
  early also counts);
* `rejected` -- the original entry raises while decoding the patched bytes;
* `invalid_header` -- the requested width is outside 9..16.

On failure the report gives the first differing output byte, the code/bit
position and the full reader state on both sides (code index, code value,
bits per symbol, bit offsets, byte cursor, mask/table end, previous code).

```python
from unlzw3 import audit_file

report = audit_file("volume.Z", approved_widths=(9, 10, 11, 12))
print(report.format_text())
print(report.minimal_width)  # smallest approved width that matches
report.to_dict()             # JSON-serializable detail

# Write one actual re-headed copy using the smallest legal width; the source
# file is opened read-only and the emitted body is verified byte-identical.
report = audit_file(
    "volume.Z", approved_widths=(9, 10, 11, 12), emit_minimal=True
)
```

Command line:

```sh
python -m unlzw3.audit volume.Z --approved 9,10,11,12
python -m unlzw3.audit volume.Z --all-widths --emit-minimal --emit-path volume.w12.Z
python -m unlzw3.audit volume.Z --approved 9,10,11 --json
```

The CLI exits `0` when at least one approved candidate matches and `1` when
none does.  The legacy header value `9` keeps its historical interpretation
(decoder ceiling 10 bits), so width `9` is always evaluated as a candidate even
when the body contains genuine 10-bit codes.

## Contributions

* reference C code: Mark Adler
* pure Python implemetation: [Brandon Owen](https://github.com/umeat/unlzw)
* modernization, test / CI and PyPi: Michael Hirsch
