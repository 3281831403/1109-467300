import numpy as np
import pytest

from pysheds.transfer import first_hit_transfer

D8 = (64, 128, 1, 2, 4, 8, 16, 32)  # N, NE, E, SE, S, SW, W, NW

SOUTH = np.deg2rad(270)
SOUTH_EAST = np.deg2rad(315)
SOUTH_WEST = np.deg2rad(225)
SPLIT_S_SE = np.deg2rad(292.5)
SPLIT_E_NE = np.deg2rad(22.5)


def d8_grid(directions, shape):
    grid = np.zeros(shape, dtype=np.int64)
    for (row, col), direction in directions.items():
        grid[row, col] = D8[direction]
    return grid


def angle_grid(angles, shape):
    grid = np.full(shape, np.nan)
    for (row, col), angle in angles.items():
        grid[row, col] = angle
    return grid


def unit(shape, cells):
    weights = np.zeros(shape)
    for cell, value in cells.items():
        weights[cell] = value
    return weights


class TestMixedBranches:
    """A splits into B/C; the branches rejoin at R and split into X/Y.

    A sends eight units, four through B and four through C.  Both branches
    meet at R, which sends four to X and four to Y.  Old probes accept B and
    C, new probes accept X and Y.  The joint table must be four pairs of two,
    not two independent 4/4 edge totals.
    """

    shape = (5, 6)
    angles = {
        (1, 3): SPLIT_S_SE,   # A: half south (B), half southeast (C)
        (2, 3): SOUTH,        # B continues to R
        (2, 4): SOUTH_WEST,   # C continues to R
        (3, 3): SPLIT_S_SE,   # R: half south (X), half southeast (Y)
    }
    old = {'B': (2, 3), 'C': (2, 4)}
    new = {'X': (4, 3), 'Y': (4, 4)}
    weights = unit(shape, {(1, 3): 8})

    def build(self):
        return angle_grid(self.angles, self.shape)

    def report(self):
        return first_hit_transfer(
            self.build(), self.shape, self.old, self.new,
            weights=self.weights, routing='dinf', nodata_in=np.nan)

    def test_four_pairs_of_two(self):
        report = self.report()
        assert report[('B', 'X')] == pytest.approx(2)
        assert report[('B', 'Y')] == pytest.approx(2)
        assert report[('C', 'X')] == pytest.approx(2)
        assert report[('C', 'Y')] == pytest.approx(2)
        assert report.old_shares['B'] == pytest.approx(4)
        assert report.old_shares['C'] == pytest.approx(4)
        assert report.old_shares[None] == pytest.approx(0)
        assert report.new_shares['X'] == pytest.approx(4)
        assert report.new_shares['Y'] == pytest.approx(4)
        assert report.new_shares[None] == pytest.approx(0)

    def test_marginals_alone_do_not_fix_the_table(self):
        report = self.report()
        assert report.old_shares['B'] == pytest.approx(4)
        assert report.old_shares['C'] == pytest.approx(4)
        assert report.new_shares['X'] == pytest.approx(4)
        assert report.new_shares['Y'] == pytest.approx(4)
        assert report[('B', 'X')] == pytest.approx(2)


class TestUnmixedBranches:
    """B and C never mix and go straight to X and Y.

    The old and new marginals are again 4/4 each, but the joint table is now
    two diagonal eight-unit entries.
    """

    shape = (5, 6)
    angles = {
        (1, 3): SPLIT_S_SE,   # half to B at (2,3), half to C at (2,4)
        (2, 3): SOUTH,        # B -> X
        (2, 4): SOUTH,        # C -> Y
        (3, 3): SOUTH,
        (3, 4): SOUTH,
    }
    old = {'B': (2, 3), 'C': (2, 4)}
    new = {'X': (4, 3), 'Y': (4, 4)}
    weights = unit(shape, {(1, 3): 8})

    def test_diagonal_pairs(self):
        fdir = angle_grid(self.angles, self.shape)
        report = first_hit_transfer(
            fdir, self.shape, self.old, self.new, weights=self.weights,
            routing='dinf', nodata_in=np.nan)
        assert report.old_shares['B'] == pytest.approx(4)
        assert report.old_shares['C'] == pytest.approx(4)
        assert report.new_shares['X'] == pytest.approx(4)
        assert report.new_shares['Y'] == pytest.approx(4)
        assert report[('B', 'X')] == pytest.approx(4)
        assert report[('C', 'Y')] == pytest.approx(4)
        assert report[('B', 'Y')] == pytest.approx(0)
        assert report[('C', 'X')] == pytest.approx(0)


class TestUnclaimed:
    def test_both_sides_never_meet_a_probe(self):
        shape = (3, 3)
        fdir = d8_grid({(0, 1): 4, (1, 1): 4}, shape)
        weights = unit(shape, {(0, 1): 5})
        report = first_hit_transfer(fdir, shape, {}, {}, weights=weights,
                                    dirmap=D8)
        assert report[(None, None)] == pytest.approx(5)
        assert report.old_unclaimed == 5
        assert report.new_unclaimed == 5

    def test_old_claims_new_never_meets(self):
        shape = (3, 3)
        fdir = d8_grid({(0, 1): 4, (1, 1): 4}, shape)
        weights = unit(shape, {(0, 1): 3})
        report = first_hit_transfer(fdir, shape, {'B': (1, 1)}, {},
                                    weights=weights, dirmap=D8)
        assert report[('B', None)] == pytest.approx(3)
        assert report.old_unclaimed == 0
        assert report.new_unclaimed == 3

    def test_new_probe_assigned_without_old_claim(self):
        shape = (3, 3)
        fdir = d8_grid({(0, 1): 4, (1, 1): 4}, shape)
        weights = unit(shape, {(0, 1): 3})
        report = first_hit_transfer(fdir, shape, {}, {'X': (2, 1)},
                                    weights=weights, dirmap=D8)
        assert report[(None, 'X')] == pytest.approx(3)
        assert report.old_unclaimed == 3
        assert report.new_unclaimed == 0


class TestCellQuery:
    angles = TestMixedBranches.angles
    old = TestMixedBranches.old
    new = TestMixedBranches.new
    shape = TestMixedBranches.shape
    weights = unit(shape, {(1, 3): 8})

    def report(self):
        return first_hit_transfer(
            angle_grid(self.angles, self.shape), self.shape, self.old,
            self.new, weights=self.weights, routing='dinf',
            nodata_in=np.nan)

    def test_cell_shares_before_and_after(self):
        cell = self.report().at(1, 3)
        assert cell.before['B'] == pytest.approx(0.5)
        assert cell.before['C'] == pytest.approx(0.5)
        assert cell.after['X'] == pytest.approx(0.5)
        assert cell.after['Y'] == pytest.approx(0.5)
        assert cell[('B', 'X')] == pytest.approx(0.25)
        assert cell[('C', 'Y')] == pytest.approx(0.25)

    def test_cell_query_uses_unit_share(self):
        cell = self.report().from_cell((4, 4))
        # Y is downstream of B/C, so flow starting at Y has already missed
        # every old probe; the new decision signs it at Y itself.
        assert cell.before['B'] == pytest.approx(0)
        assert cell.before[None] == pytest.approx(1.0)
        assert cell.after['Y'] == pytest.approx(1.0)
        assert cell.after[None] == pytest.approx(0)
        assert cell[(None, 'Y')] == pytest.approx(1.0)

    def test_probe_cell_can_be_first_hit_of_both(self):
        report = first_hit_transfer(
            angle_grid({(1, 1): SOUTH}, (3, 3)), (3, 3),
            {'B': (2, 1)}, {'B': (2, 1)}, weights=unit((3, 3), {(1, 1): 2}),
            routing='dinf', nodata_in=np.nan)
        assert report[('B', 'B')] == pytest.approx(2)


class TestDinf:
    def test_angle_split_matches_grid_convention(self):
        # 315 degrees is exactly southeast: (0,3) -> (1,4) -> X at (2,4).
        shape = (5, 5)
        angles = {(0, 3): SOUTH_EAST, (1, 4): SOUTH}
        weights = unit(shape, {(0, 3): 4})
        report = first_hit_transfer(
            angles and angle_grid(angles, shape), shape, {},
            {'X': (2, 4)}, weights=weights, routing='dinf',
            nodata_in=np.nan)
        assert report[(None, 'X')] == pytest.approx(4)

    def test_fractional_split(self):
        # 22.5 degrees splits evenly between east and northeast.
        shape = (3, 3)
        angles = {(1, 1): SPLIT_E_NE}
        weights = unit(shape, {(1, 1): 4})
        report = first_hit_transfer(
            angle_grid(angles, shape), shape, {},
            {'E': (1, 2), 'NE': (0, 2)}, weights=weights, routing='dinf',
            nodata_in=np.nan)
        assert report[(None, 'E')] == pytest.approx(2)
        assert report[(None, 'NE')] == pytest.approx(2)

    def test_probe_own_weight_counts_once(self):
        shape = (2, 2)
        angles = {(0, 0): SOUTH}
        weights = unit(shape, {(0, 0): 1, (1, 0): 2})
        report = first_hit_transfer(
            angle_grid(angles, shape), shape, {}, {'X': (1, 0)},
            weights=weights, routing='dinf', nodata_in=np.nan)
        assert report[(None, 'X')] == pytest.approx(3)


class TestReportShapes:
    def test_table_and_dataframe(self):
        shape = (3, 3)
        fdir = d8_grid({(0, 1): 4, (1, 1): 4}, shape)
        weights = unit(shape, {(0, 1): 2})
        report = first_hit_transfer(fdir, shape, {}, {'X': (2, 1)},
                                    weights=weights, dirmap=D8)
        table = report.to_table()
        assert {'old': None, 'new': 'X', 'amount': 2} in table
        frame = report.to_dataframe()
        assert frame.loc[None, 'X'] == pytest.approx(2)

    def test_cycles_are_rejected(self):
        shape = (2, 2)
        fdir = np.zeros(shape, dtype=np.int64)
        fdir[0, 0] = D8[2]
        fdir[0, 1] = D8[6]
        with pytest.raises(ValueError):
            first_hit_transfer(fdir, shape, {}, {}, dirmap=D8)

    def test_bad_weights_and_probes(self):
        shape = (3, 3)
        fdir = d8_grid({(0, 1): 4}, shape)
        with pytest.raises(ValueError):
            first_hit_transfer(fdir, shape, {}, {}, weights=-np.ones(shape),
                               dirmap=D8)
        with pytest.raises(ValueError):
            first_hit_transfer(fdir, shape, {'B': (1, 1), 'C': (1, 1)}, {},
                               dirmap=D8)


class TestGridIntegration:
    shape = (5, 6)

    def grid(self):
        import pyproj
        from affine import Affine
        from pysheds.grid import Grid
        fdir = angle_grid(TestMixedBranches.angles, self.shape)
        grid = Grid()
        grid.add_gridded_data(
            fdir, 'dir', affine=Affine(1, 0, 0, 0, -1, self.shape[0]),
            shape=self.shape, crs=pyproj.Proj('epsg:4326'), nodata=np.nan,
            metadata={'dirmap': D8})
        return grid

    def test_named_raster_and_inplace(self):
        grid = self.grid()
        weights = unit(self.shape, {(1, 3): 8})
        report = grid.first_hit_transfer(
            'dir', TestMixedBranches.old, TestMixedBranches.new,
            weights=weights, routing='dinf', nodata_in=np.nan)
        assert report[('B', 'X')] == pytest.approx(2)
        grid.first_hit_transfer(
            'dir', TestMixedBranches.old, TestMixedBranches.new,
            weights=weights, routing='dinf', nodata_in=np.nan,
            inplace=True, out_name='report')
        assert grid.report[('C', 'Y')] == pytest.approx(2)

    def test_label_mode_snaps_probe_coordinates(self):
        grid = self.grid()
        affine = grid.dir.affine
        # Labels are the centres of (2,3) and (2,4).
        x_b, y_b = affine * (3 + 0.5, 2 + 0.5)
        x_c, y_c = affine * (4 + 0.5, 2 + 0.5)
        x_x, y_x = affine * (3 + 0.5, 4 + 0.5)
        x_y, y_y = affine * (4 + 0.5, 4 + 0.5)
        weights = unit(self.shape, {(1, 3): 8})
        report = grid.first_hit_transfer(
            'dir', {'B': (x_b, y_b), 'C': (x_c, y_c)},
            {'X': (x_x, y_x), 'Y': (x_y, y_y)}, weights=weights,
            routing='dinf', nodata_in=np.nan, xytype='label')
        assert report[('B', 'X')] == pytest.approx(2)
        assert report[('C', 'Y')] == pytest.approx(2)


class TestScaling:
    def test_report_size_depends_on_probes_not_paths(self):
        # A ladder that splits and rejoins at every stage has exponentially
        # many realizations; the joint table has only one entry per pair.
        stages = 8
        shape = (stages + 1, 4)
        angles = {}
        for stage in range(stages):
            row = stage
            angles[(row, 0)] = SPLIT_S_SE
            angles[(row, 1)] = SOUTH
            angles[(row, 2)] = SOUTH
        fdir = angle_grid(angles, shape)
        weights = unit(shape, {(0, 0): 1})
        old = {'O1': (1, 1), 'O2': (1, 2)}
        new = {'N1': (stages, 1), 'N2': (stages, 2)}
        report = first_hit_transfer(
            fdir, shape, old, new, weights=weights, routing='dinf',
            nodata_in=np.nan)
        assert len(report.transfer) <= (len(old) + 1) * (len(new) + 1)

    def test_long_chain_is_linear_in_cells(self):
        # A straight chain of 200 cells is evaluated in one pass; a
        # path-enumerating algorithm would still be fine here, but the point
        # is that no per-path state is retained.
        shape = (202, 3)
        angles = {(row, 1): SOUTH for row in range(201)}
        weights = unit(shape, {(0, 1): 1})
        report = first_hit_transfer(
            angle_grid(angles, shape), shape, {'O': (50, 1)},
            {'N': (150, 1)}, weights=weights, routing='dinf',
            nodata_in=np.nan)
        assert report[('O', 'N')] == pytest.approx(1)
        assert len(report.transfer) == 1


def enumerate_realizations(fdir, shape, old, new, weights):
    """Enumerate every flow realization for an independent DP check."""
    from pysheds.transfer import _build_edges
    s0, s1, p0, p1 = _build_edges(fdir, shape, D8, 'dinf', np.nan)
    oldf = {cell[0] * shape[1] + cell[1]: label for label, cell in old.items()}
    newf = {cell[0] * shape[1] + cell[1]: label for label, cell in new.items()}

    def expand(node, prob, old_hit, new_hit):
        if old_hit is None and node in oldf:
            old_hit = oldf[node]
        if new_hit is None and node in newf:
            new_hit = newf[node]
        branches = [(int(s0[node]), p0[node]), (int(s1[node]), p1[node])]
        out = []
        total = 0.0
        for target, p in branches:
            if target >= 0 and p > 0:
                out.extend(expand(target, prob * p, old_hit, new_hit))
                total += p
        if total < 1.0:
            out.append((prob * (1.0 - total), old_hit, new_hit))
        if not out:
            out.append((prob, old_hit, new_hit))
        return out

    result = {}
    for row in range(shape[0]):
        for col in range(shape[1]):
            value = float(weights[row, col])
            if value == 0:
                continue
            for prob, old_hit, new_hit in expand(
                    row * shape[1] + col, value, None, None):
                key = (old_hit, new_hit)
                result[key] = result.get(key, 0.0) + prob
    return result


class TestAgainstEnumeration:
    def test_branching_and_merging_lattice(self):
        shape = (8, 8)
        rng = np.random.RandomState(2)
        angles = np.full(shape, np.nan)
        for row in range(shape[0] - 2):
            for col in range(shape[1] - 1):
                base = 225 + 90 * rng.rand()
                angles[row, col] = (np.deg2rad(base)
                                    if rng.rand() < 0.55 else np.nan)
        weights = np.where(rng.rand(*shape) < 0.2, rng.rand(*shape), 0.0)
        cells = list(zip(*np.nonzero(weights)))
        old = {'O%d' % i: cell for i, cell in enumerate(cells[::3][:8])}
        new = {'N%d' % i: cell for i, cell in enumerate(cells[2::4][:8])}

        report = first_hit_transfer(
            angles, shape, old, new, weights=weights, routing='dinf',
            nodata_in=np.nan)
        expected = enumerate_realizations(angles, shape, old, new, weights)
        keys = set(expected) | set(dict(report.transfer))
        for key in keys:
            assert report[key] == pytest.approx(expected.get(key, 0.0),
                                                abs=1e-12)
