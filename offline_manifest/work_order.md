# Offline manifest check: pentagon-neighbourhood-res2

Target resolution 2; universe `820807fffffffff`…`8209b7fffffffff` (41 cells).
Expansion touched exactly the 8 named source cells: True.

## Summary

- Row limit per page: 9
- Minimum reproducible rows: 10
- Signed rows kept: 10 of 10
- Fits the limit: False
- Page limit is short: True

## Manifest

| # | group | role | cell | children at target |
|---|-------|------|------|--------------------|
| 1 | red | include | 81083ffffffffff | 6 |
| 2 | red | include | 8108bffffffffff | 7 |
| 3 | red | include | 81093ffffffffff | 7 |
| 4 | red | include | 81097ffffffffff | 7 |
| 5 | red | deduct | 820887fffffffff | 1 |
| 6 | blue | include | 8108bffffffffff | 7 |
| 7 | blue | include | 8108fffffffffff | 7 |
| 8 | blue | include | 81093ffffffffff | 7 |
| 9 | blue | include | 8109bffffffffff | 7 |
| 10 | blue | deduct | 820907fffffffff | 1 |

## Coverage by group

| scenario | rows kept | covered | unavailable | expansion sources |
|----------|-----------|---------|-------------|-------------------|
| full | 10 | 41 | 0 | 8 |
| withdraw-red | 5 | 27 | 14 | 5 |
| withdraw-blue | 5 | 26 | 15 | 5 |

### red

- Before withdrawal: 26 actual cells.
- After withdrawal: 27 surviving cells.
- Unavailable after withdrawal: 14 cells (listed in `work_order.json`).

### blue

- Before withdrawal: 27 actual cells.
- After withdrawal: 26 surviving cells.
- Unavailable after withdrawal: 15 cells (listed in `work_order.json`).

## Blocked coarse parents

- red `8009fffffffffff` leaves 15 excess cells; 14 cannot be deducted.
- red `8108fffffffffff` leaves 7 excess cells; 7 cannot be deducted.
- red `8109bffffffffff` leaves 7 excess cells; 7 cannot be deducted.
- blue `8009fffffffffff` leaves 14 excess cells; 13 cannot be deducted.
- blue `81083ffffffffff` leaves 6 excess cells; 6 cannot be deducted.
- blue `81097ffffffffff` leaves 7 excess cells; 7 cannot be deducted.

## Page-limit sensitivity

| limit | fits | minimum rows |
|-------|------|--------------|
| 9 | False | 10 |
| 10 | True | 10 |
| 12 | True | 10 |
| 14 | True | 10 |

## Asymmetric overlaps

- `820887fffffffff` sampled raw by blue, red; retained only by blue; lost when red withdraws.
- `820907fffffffff` sampled raw by blue, red; retained only by red; lost when blue withdraws.

## Blocking cells

### red

- `8208c7fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8108fffffffffff`
- `8208cffffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8108fffffffffff`
- `8208d7fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8108fffffffffff`
- `8208dffffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8108fffffffffff`
- `8208e7fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8108fffffffffff`
- `8208effffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8108fffffffffff`
- `8208f7fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8108fffffffffff`
- `820987fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8109bffffffffff`
- `82098ffffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8109bffffffffff`
- `820997fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8109bffffffffff`
- `82099ffffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8109bffffffffff`
- `8209a7fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8109bffffffffff`
- `8209affffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8109bffffffffff`
- `8209b7fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `8109bffffffffff`

### blue

- `820807fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81083ffffffffff`
- `820817fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81083ffffffffff`
- `82081ffffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81083ffffffffff`
- `820827fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81083ffffffffff`
- `82082ffffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81083ffffffffff`
- `820837fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81083ffffffffff`
- `820947fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81097ffffffffff`
- `82094ffffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81097ffffffffff`
- `820957fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81097ffffffffff`
- `82095ffffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81097ffffffffff`
- `820967fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81097ffffffffff`
- `82096ffffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81097ffffffffff`
- `820977fffffffff` blocks 2 coarse parent(s): `8009fffffffffff`, `81097ffffffffff`

## Native expansion check

Run `h3.uncompact_cells([cell], target)` on each manifest row; the surviving source set is the union of these expansions minus the deduct expansions.
