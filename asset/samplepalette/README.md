# Shared sample palette

`code/samplepalette.py` builds **one** palette PNG that every sample region
shares, then reopens it through PyPNG and re-measures each pixel on both
acceptance backgrounds.

Run the sample:

```sh
python code/samplepalette.py \
  asset/samplepalette/sampler-spec.json \
  --out asset/samplepalette/expected --check
pytest -q asset/samplepalette/test_samplepalette.py
```

## Input

The JSON specification declares the business facts once:

- `conversion` — `kind` (`linear` or `gamma`), `count_max`, `linear_max`.
  Raw counts are converted from the stored 16-bit samples.
- `backgrounds` — linear-light values for `white` and `dark`.
- `labels` — per class `alpha` (0..1), optional `transparent`, `default`,
  `count`/`linear`/`range` target, and `tolerance` per background.
- `regions` — the PNG file, `format` (`count16` or `index`), label rules
  by count/index, `trns_label`, and `default_label`.

For each pixel the tool derives the admissible interval for
`u = A * M`, where `A` is the quantised palette alpha and `M` the
grey code's linear light.  The interval is the intersection of the
white and dark composite tolerances.  A label can therefore be
representable on white but not on dark.  `count` is the original
count, never a value back-filled from an 8-bit preview.

## Output

- `shared-palette.png` — colour type 3, one `PLTE`; one `tRNS` if any
  alpha is below 255.  All regions share it.
- `pixels.jsonl` — one record per pixel: source, linear target,
  palette code, both measured composites, and accounting bucket.
- `report.json` — minimum entry count, palette codes per alpha class,
  conflict certificates, per-region accounting, the `asDirect`
  `sBIT` witness, and reopen verification.

## Minimum and conflicts

Targets are grouped by the palette alpha they must carry.  Within a
group a shared entry is one grey code.  The solver computes the exact
set of integer codes valid for every target on **both** backgrounds
and runs a right-endpoint greedy interval stabbing; this is the
minimum number of entries for that alpha class.  The test file
recomputes the bound independently by exhaustive search.

A conflict certificate is emitted for any two labels that need the
same alpha but have no common valid code.  Each certificate records
whether the pair merges on white and on dark separately, so the
"merges on white, splits on dark" case is visible rather than merely
asserted.  `conflict_summary.interval_pairs` counts the underlying
interval pairs before they are reduced to one certificate per label
pair.

`merges` lists each shared entry with the distinct source counts and
labels it absorbs.  This is what "can merge several codes" means in
practice: for the sample, the transparent index and the no-sample count
share index 0, the counted zero and the over-range count share index 2,
and two sample counts share index 12.

## sBIT

Regions are read with `png.Reader.read`, not `asDirect`.  `asDirect`
applies the `sBIT` shift; a 10-significant-bit declaration in a
16-bit file would then arrive divided by 64.  `report.json` keeps the
original and `asDirect` values side by side as evidence.

## Accounting

`accounting.buckets` separates `transparent` (tRNS/no-sample), 
`true_zero` (a genuinely counted zero), `over_range` (a count above
`count_max`), `default` (the region's default class), and `visible`.
`buckets_per_region` repeats this per source file.  This prevents a
transparent source and a real zero from being collapsed into one
count.
