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

## Local ticket verification (`unlzw3.verify`)

The quality ticket records the restored body length and CRC32 of half-open body
intervals, while the keeper only holds the original `.Z` disk. The
`unlzw3.verify` entry re-checks every work-order interval in a **single
streaming decode pass** over the volume: the LZW dictionary tables are held in
memory and each code's expanded chunk is folded straight into per-interval
CRC accumulators, so the full expanded body is never materialised (no big
output buffer and no temp file). Several, possibly overlapping, intervals on
the same volume are all served by that one pass and the volume file is read
once.

The code parser mirrors the historical `unlzw.unlzw` reader rules exactly
(including the code-width-change and dictionary-clear alignment flush quirk),
but reports truncated tails instead of raising.

### Command line

Work-order mode (JSON report on stdout):

```bash
python -m unlzw3.verify workorder.json
python -m unlzw3.verify workorder.json --output report.json        # also writes the report
python -m unlzw3.verify workorder.json --trace-codes               # include every code coordinate
```

Ad-hoc interval mode (repeat `--interval` for overlapping tickets):

```bash
python -m unlzw3.verify --volume disk.Z --interval 100:200 \
    --interval 150:300 --compressed-length 12345
```

CRC composition helper (standard CRC32 combine for adjacent segments):

```bash
python -m unlzw3.verify crc-combine CRC_LEFT CRC_RIGHT LENGTH_RIGHT
```

When the package is installed the console script `unlzw3-verify` is available
with the same arguments. A runnable example order lives at
`examples/workorder.example.json` (it targets the committed
`src/unlzw3/tests/fixtures/clear10.Z`, a real 9→10 width-change stream with
two dictionary clears).

### Work-order schema

```json
{
  "volume": "disk.Z",
  "original_compressed_length": 54924,
  "trace_codes": false,
  "tickets": [
    {
      "id": "T-1",
      "start": 100,
      "end": 200,
      "expected_length": 100,
      "expected_crc32": "0x12345678"
    },
    { "id": "T-2", "start": 150, "end": 300 }
  ]
}
```

- Interval coordinates are **half-open** body byte offsets `[start, end)` of
  the restored text. `start`/`end` also accept the aliases `begin`/`offset`
  and `stop`/`end_byte`, and a ticket may be a plain `[start, end]` pair or a
  `"start:end"` string.
- `original_compressed_length` is the independent paper-slip evidence of the
  published compressed byte length. It is optional; without it a clean-looking
  tail is reported as a readable prefix with insufficient evidence.
- `expected_length` / `expected_crc32` (int or `"0x.."`/decimal string) are
  optional ticket values; the report adds an `expected_check` comparison.
- Relative `volume` paths resolve against the work-order file's directory.

### Report fields

Each ticket reports:

- `length` and `crc32` / `crc32_hex`: covered body byte count and the standard
  CRC32 of exactly `body[start:covered_end]` (identical to `zlib.crc32`).
- `coverage`: `"complete"` when `end <= body_bytes`, `"partial_prefix"` when
  the disk stops inside the requested interval, `"not_received"` when the
  interval starts past the decoded body, or `"empty"`.
- `first_code` / `last_code`: the earliest and latest compressed code whose
  expansion actually contributes bytes. Each coordinate carries
  `code_index` (1-based symbol ordinal, including the first literal and clear
  codes), `code_value`, `width_bits`, `bit_offset` (bits from the start of the
  compressed payload after the 3-byte header), `file_bit_offset`,
  `byte_offset`/`bit_in_byte` (LSB-first packing), and the code's full
  expanded body range `body_start`/`body_end`. `offset_in_code` is the cut
  position inside that code's expanded string, so an interval starting or
  ending mid-code is fully accounted for; adjacent tickets cut into the same
  code report the same boundary coordinate and cut offset.
- `unreceived`: separate `{start, end, length}` ranges the disk did not
  deliver (always `[body_bytes, end)` for a ticket that runs past the prefix).
- `expected_check`: length/CRC match against optional ticket expectations.

The `volume` block reports `compressed_bytes`, `sha256`, header parsing,
`declared_compressed_length` and `compressed_bytes_missing`, plus:

- `decode_status`: `clean_eof`, `mid_code` (residual next-code bytes present
  but insufficient to form a code under the old reader rules),
  `width_alignment_stop`, `clear_alignment_stop`, `invalid_code`, ...
- `verdict`:
  - `truncated_confirmed_by_paper` — the paper length exceeds the file size,
    proving missing compressed bytes even when decoding stops at a legal code
    boundary;
  - `truncated_mid_code_structural` — the bitstream itself ends mid-code;
  - `complete_supported_by_paper` — declared length matches and the tail is
    clean;
  - `readable_prefix_evidence_insufficient` — no independent evidence and the
    bytes allow a normal tail stop: only the readable prefix is reported and
    the tool does not attest that the disk was not trimmed.
- `tail`: machine-readable details of the terminal condition (partial-code
  available/missing bits, alignment skip, cursor positions, ...).

`splice_checks` verifies every pair of requested tickets that are exactly
adjacent (`left.end == right.start`) and fully covered: it combines their
standard CRCs with `crc32_combine(left_crc, right_crc, right_length)` and
compares the result against the CRC of the same-pass union interval. The same
composition can be applied externally to stitch adjacent segments of one
parent ticket, including segments crossing real code-width changes, dictionary
clears, or cuts inside a shared code.

### Python API

```python
from unlzw3.verify import analyze_bytes, review_workorder, crc32_combine

report = analyze_bytes(disk_bytes, [(100, 200), (150, 300)],
                       declared_compressed_length=12345, keep_code_trace=True)
report.to_dict()          # JSON-serializable mapping
print(report.to_json())   # formatted JSON

report = review_workorder("workorder.json")   # path or dict
combined = crc32_combine(crc_left, crc_right, len_right)
```

The package also exposes `unlzw3.verify_intervals`, `unlzw3.review_workorder`,
`unlzw3.crc32_combine` and `unlzw3.verify` (the dispatcher). The new tests in
`src/unlzw3/tests/test_verify.py` cover checksum parity with `unlzw`,
independent physical code-bit coordinates, width/clear crossing, mid-code
overlaps, CRC splicing, all truncation/evidence states and the CLI; run them
with `pytest`.

## Contributions

* reference C code: Mark Adler
* pure Python implemetation: [Brandon Owen](https://github.com/umeat/unlzw)
* modernization, test / CI and PyPi: Michael Hirsch
