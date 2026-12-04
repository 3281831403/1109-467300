# Audit scenario fixtures

Files used by `../test_audit.py`.

## Upstream decompression fixtures

- `hello.Z` — `He110\n`, block mode, header width 16 (`1f 9d 90`).
- `lipsum.com.Z` — lipsum text, 100172 bytes decompressed, block mode, width 16.

## Real `compress` short volumes (widths 9 and 10)

`short_source.txt` is a deterministic 4621-byte repetitive text.  The two
short volumes were produced with the system Unix `compress`:

```sh
compress -f -b 9  short_source.txt   # -> short_source.txt.Z, copied to short9.Z  (header 1f 9d 89)
compress -f -b 10 short_source.txt   # -> short_source.txt.Z, copied to short10.Z (header 1f 9d 8a)
```

Both decode to `short_source.txt` with `unlzw3.unlzw`.  The `-b 9` artifact
genuinely contains 10-bit codes, which is why the reader's legacy
declared-9 -> 10-bit ceiling special case must be preserved.

`short10.w9.Z` is the smallest legal re-headed copy of `short10.Z`: only the
flag byte changes from `0x8a` to `0x89` (block flag kept), the body is
byte-identical.

## Hand-built bit-exact scenario streams

`trap11.AB.Z` and `clear_grow16.CD.Z` are generated deterministically by
`../lzw_builder.py` (the tests assert the committed bytes match the builder
output):

```sh
python - <<'PY'
import sys
sys.path.insert(0, "src/unlzw3/tests")
from lzw_builder import trap11_stream, clear_grow_stream
from pathlib import Path
fx = Path("src/unlzw3/tests/fixtures")
(fx / "trap11.AB.Z").write_bytes(trap11_stream())
(fx / "clear_grow16.CD.Z").write_bytes(clear_grow_stream())
PY
```

- `trap11.AB.Z` (`1f 9d 0b`, non-block): 769 literal front codes drive the
  stream to 11 bits; the final 11-bit group is codes 65, 66 -> `AB`.
  Re-heading to width 10 makes the second group byte decode as 132 (`0x84`).
- `clear_grow16.CD.Z` (`1f 9d 90`, block): a clear code (256) is used early
  after 120 literals; code width only grows again in the late segment
  (9 -> 10 -> 11 -> 12), ending with the 12-bit group 67, 68 -> `CD`.
  Approved widths 9/10 are rejected by the entry, 11 diverges at the last
  byte (68 vs 136), and 12 is the smallest exact candidate.
- `clear_grow16.w12.Z` (`1f 9d 8c`) is the smallest legal re-headed copy of
  `clear_grow16.CD.Z`; its body is untouched and it is reopened by the system
  `uncompress` in the tests when available.
