# Catalog Feasibility

`catalog_bins.py` answers three questions for a catalog whose sources have
finite accuracy circles:

- Is a source's common-epoch accuracy-circle intersection nonempty?
- Which spherical bins can that source occupy?
- What whole-table count ranges and joint two-catalog count pairs are
  actually realizable?

## Inputs

Inputs are JSON descriptions; `examples/two_catalogs.json` is runnable with
`.venv/bin/python run_example.py`. Each observation carries:

- `obs_id`: the verified observation number;
- `epoch`: a PyMeeus-readable `[year, month, day]` tuple;
- `ra_deg`, `dec_deg`: the station center in degrees;
- `error_arcsec`: the angular radius (zero marks a definite point).

The master `sources` list is the set of verified same-source observations.
`S-DUP` keeps its two verified IDs `D-0001`/`D-0002`; `S-EMPTY` is the
independent empty-intersection example with `E-0001`/`E-0002`. A catalog
refers to sources by `source_ids`, so shared sources use identical geometry
in both catalogs. `common_epoch` defaults to J2000.0 and is applied with
`pymeeus.Coordinates.precession_equatorial`.

`examples/two_catalogs_shifted.json` is the same file with only `D-0002`
moved so the two `S-DUP` accuracy caps no longer intersect. Running it
reports `S-DUP` with `D-0001`/`D-0002` as `unbookable`; its row disappears
from both catalogs and from the joint witness.

## Rules

- Bins are closed RA/Dec rectangles. `ra_min > ra_max` denotes a bin that
  crosses the RA zero point. `ra_width` must lie in `(0, 180]`.
- The source region is the intersection of all precessed caps. No intersection
  means the source is reported as `unbookable` by its observation IDs.
- A bin is an option only when the closed region meets it. A witness strictly
  inside the bin is preferred; a boundary-only witness is assigned to the
  first matching bin in the catalog's supplied order.
- A polar bin contains every right ascension at the pole.
- Each `min`/`max` in `ranges` comes with one `*_witness`: one realized point
  per source. `witness_counts()` and `recompute_summary()` rebuild the entire
  table from that witness. An unbookable source has no entry in the witness.
- A source is never independently added to several bins. Joint pairs are
  produced from a single joint witness, so shared sources contribute one
  consistent placement in both catalogs.

## Outputs

`run_example.py` prints the regions, min/max counts, every recomputed whole
table, and the joint `(first_count, second_count)` pairs. The full structured
result is printed at the end as JSON.

## Verification

`.venv/bin/python -m pytest tests/test_catalog_bins.py -q`

The tests cover tangent caps, ordered boundary ownership, a polar bin, an
empty duplicate-cap intersection, bound-witness recomputation, once-only
counting of a shared source in a joint table, and the shifted fixture's
`unbookable` report by observation ID.
