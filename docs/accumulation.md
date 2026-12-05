# Accumulation

## Preliminaries

The `grid.accumulation` method operates on a flow direction grid. This flow direction grid can be computed from a DEM, as shown in [flow directions](https://mdbartos.github.io/pysheds/flow-directions.html).

```python
>>> from pysheds.grid import Grid

# Instantiate grid from raster
>>> grid = Grid.from_raster('../data/dem.tif', data_name='dem')

# Resolve flats and compute flow directions
>>> grid.resolve_flats(data='dem', out_name='inflated_dem')
>>> grid.flowdir('inflated_dem', out_name='dir')
```

## Computing accumulation

Accumulation is computed using the `grid.accumulation` method.

```python
# Compute accumulation
>>> grid.accumulation(data='dir', out_name='acc')

# Plot accumulation
>>> acc = grid.view('acc')
>>> plt.imshow(acc)
```

![Full accumulation](https://s3.us-east-2.amazonaws.com/pysheds/img/full_accumulation.png)

## Computing weighted accumulation

Weights can be used to adjust the relative contribution of each cell.

```python
import pyproj

# Compute areas of each cell in new projection
new_crs = pyproj.Proj('+init=epsg:3083')
areas = grid.cell_area(as_crs=new_crs, inplace=False)

# Weight each cell by its relative area
weights = (areas / areas.max()).ravel()

# Compute accumulation with new weights
grid.accumulation(data='dir', weights=weights, out_name='acc')
```

## First-hit probe transfers

Two drainage archives can share one flow-direction grid while accepting
different probes.  The `grid.first_hit_transfer` method computes how much of
the old archive's first-hit amount is later signed for by each new probe.  It
keeps the joint pairing on each flow realization, so a source that splits and
rejoins is not reduced to two independent marginals.

```python
>>> dirmap = (64, 128, 1, 2, 4, 8, 16, 32)
>>> weights = np.zeros(grid.shape)
>>> weights[source_row, source_col] = 8
>>> report = grid.first_hit_transfer(
...     data='dir', dirmap=dirmap,
...     old_probes={'B': (2, 2), 'C': (2, 4)},
...     new_probes={'X': (4, 2), 'Y': (4, 4)},
...     weights=weights)
>>> report[('B', 'X')]
2.0
>>> report.old_unclaimed, report.new_unclaimed
(0.0, 0.0)
```

Probes can be supplied as a `{label: (row, column)}` mapping, a sequence of
cells or `(label, cell)` pairs, a boolean mask, or an integer label raster.
The old and new probe sets may overlap.  With `routing='dinf'`, angles use
the same convention as `grid.flowdir(routing='dinf')`, and a cell's flow
splits between two neighbours by angle.

When one archive never meets a probe, the unclaimed amount is reported under
`None`: `report.old_unclaimed` and `report.new_unclaimed`, and the
`(None, new_probe)` or `(old_probe, None)` entries of the transfer table.
`None` can also appear on both sides when the flow leaves the grid without
reaching any probe.

For a single cell, `report.at(row, column)` (or `report.from_cell`) returns
the first-hit shares before and after the change, plus the joint transfer:

```python
>>> cell = report.at(source_row, source_col)
>>> cell.before, cell.after
({'B': 4.0, 'C': 4.0, None: 0.0}, {'X': 4.0, 'Y': 4.0, None: 0.0})
```

The dynamic program visits each cell once, so the report stays proportional
to the number of probe pairs rather than to the number of paths through a
long river network that repeatedly splits and rejoins.
