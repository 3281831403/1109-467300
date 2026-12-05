"""First-hit probe transfers between two probe configurations.

The two drainage archives share one flow-direction grid; only the accepted
probes change.  Each archive has already reported the rainfall that reached
its first accepted probes.  What is missing is the joint table: how much
signed for one old probe is later signed for one new probe.

Every realization of flow gets one first accepted probe from each
configuration, in whichever order the two probes occur along the path.  Two
independent marginals do not determine that pairing.  A source splitting
into B/C and later into X/Y gives four 2/2 pairs; two unmixed branches give
two 4/4 diagonal pairs, with identical B/C and X/Y marginals.  This module
tracks the joint state, so both the pairing and the order of the probes are
respected.

The state machine visits each cell once in topological order.  At a cell it
keeps the amount with neither side decided, the amount with only the old side
decided, and the amount with only the new side decided.  Meeting the second
probe fixes a pair and removes the amount from routing.  The report therefore
has at most one entry per probe pair and its size does not grow with the
number of distinct paths through the network.
"""

import numpy as np

__all__ = ['TransferReport', 'CellTransferReport', 'first_hit_transfer']


# Offsets for dirmap order N, NE, E, SE, S, SW, W, NW.
_DIRECTION_OFFSETS = (
    (-1, 0),
    (-1, 1),
    (0, 1),
    (1, 1),
    (1, 0),
    (1, -1),
    (0, -1),
    (-1, -1),
)


def _project(array, shape, name='array'):
    array = np.asarray(array)
    if array.shape == shape:
        return array
    if array.size == int(np.prod(shape)):
        return array.reshape(shape)
    raise ValueError("{0} must have shape {1!r} or size {2}"
                     .format(name, tuple(shape), int(np.prod(shape))))


def _cell_to_flat(cell, shape, side):
    nrows, ncols = shape
    n = nrows * ncols
    if np.isscalar(cell):
        flat = int(cell)
        if flat < 0 or flat >= n:
            raise ValueError("Probe cell {0} for '{1}' is out of bounds"
                             .format(flat, side))
        return flat
    try:
        row, col = cell
    except (TypeError, ValueError):
        raise ValueError("Probe cell {0!r} for '{1}' must be (row, column) or "
                         "a flat index".format(cell, side))
    if not (isinstance(row, (int, np.integer)) and
            isinstance(col, (int, np.integer))):
        raise ValueError("Probe cell {0!r} for '{1}' must use integer row and "
                         "column indices".format(cell, side))
    row, col = int(row), int(col)
    if row < 0 or row >= nrows or col < 0 or col >= ncols:
        raise ValueError("Probe cell ({0}, {1}) for '{2}' is out of bounds"
                         .format(row, col, side))
    return row * ncols + col


def _normalize_probes(probes, shape, side):
    """Return an ordered mapping from probe label to flat cell index.

    Accepted forms are a mapping ``{label: cell}``, an iterable of cells or
    ``(label, cell)`` pairs, a boolean mask, and an integer label raster.  A
    cell is either ``(row, column)`` or a flat index.
    """
    shape = tuple(int(x) for x in shape)
    if probes is None:
        return {}
    if isinstance(probes, dict):
        items = list(probes.items())
    elif isinstance(probes, np.ndarray):
        probes = _project(probes, shape, 'probe raster')
        rows, cols = np.nonzero(probes)
        if probes.dtype == np.bool_:
            items = [((int(r), int(c)), (int(r), int(c)))
                     for r, c in zip(rows, cols)]
        else:
            items = [(probes[r, c].item(), (int(r), int(c)))
                     for r, c in zip(rows, cols)]
    else:
        seq = list(probes)
        if not seq:
            return {}
        first = seq[0]
        if (isinstance(first, (tuple, list)) and len(first) == 2 and
                isinstance(first[1], (tuple, list, np.ndarray))):
            items = [(item[0], item[1]) for item in seq]
        else:
            items = [(item, item) for item in seq]

    result = {}
    occupancy = {}
    for label, cell in items:
        if label in result:
            raise ValueError("Duplicate probe label {0!r} for '{1}'"
                             .format(label, side))
        flat = _cell_to_flat(cell, shape, side)
        if flat in occupancy:
            raise ValueError(
                "Two probes for '{0}' occupy cell {1}: {2!r} and {3!r}"
                .format(side, np.unravel_index(flat, shape),
                        occupancy[flat], label))
        occupancy[flat] = label
        result[label] = flat
    return result


def _angle_to_directions(angle, dirmap):
    """Split D-infinity angles into two D8 directions and proportions.

    The convention matches :meth:`pysheds.grid.Grid.angle_to_d8`: angle zero
    points east and angles increase counter-clockwise.  Invalid angles
    (NaN, negative, or greater than ``2*pi``) produce no flow.
    """
    dirmap = list(dirmap)
    if len(dirmap) != 8:
        raise AssertionError('dirmap must be a sequence of length 8')
    mod = np.pi / 4
    c0_order = [2, 1, 0, 7, 6, 5, 4, 3]
    c1_order = [1, 0, 7, 6, 5, 4, 3, 2]
    c0 = np.asarray([dirmap[i] for i in c0_order] + [0], dtype=np.int64)
    c1 = np.asarray([dirmap[i] for i in c1_order] + [0], dtype=np.int64)

    angle = np.asarray(angle, dtype=float)
    valid = np.isfinite(angle) & (angle >= 0) & (angle <= 2 * np.pi)
    wrapped = np.where(valid, angle % (2 * np.pi), 0.0)
    zmod = np.where(valid, wrapped % mod, 0.0)
    zfloor = np.where(valid, np.floor(wrapped / mod), 8).astype(np.int64)
    prop_1 = np.where(valid, zmod / mod, 0.0)
    prop_0 = 1.0 - prop_1
    return c0[zfloor], c1[zfloor], prop_0, prop_1, valid


def _direction_to_successor(direction, shape, dirmap):
    """Map an array of D8 direction codes to flat successor indices."""
    nrows, ncols = shape
    successor = np.full(nrows * ncols, -1, dtype=np.int64)
    rows, cols = np.divmod(np.arange(nrows * ncols, dtype=np.int64), ncols)
    offset_for_code = dict(zip([int(code) for code in dirmap],
                               _DIRECTION_OFFSETS))
    direction = np.asarray(direction)
    for code, (dr, dc) in offset_for_code.items():
        selected = direction.ravel() == code
        if not selected.any():
            continue
        rr = rows[selected] + dr
        cc = cols[selected] + dc
        inside = (rr >= 0) & (rr < nrows) & (cc >= 0) & (cc < ncols)
        if inside.any():
            targets = np.flatnonzero(selected)[inside]
            successor[targets] = rr[inside] * ncols + cc[inside]
    return successor


def _build_edges(fdir, shape, dirmap, routing, nodata_in):
    """Return successor/proportion arrays for the requested routing mode."""
    fdir = _project(fdir, shape, 'flow direction data')
    routing = routing.lower()

    def missing(values):
        if nodata_in is None:
            return np.zeros(values.shape, dtype=bool)
        if isinstance(nodata_in, float) and np.isnan(nodata_in):
            return np.isnan(np.asarray(values, dtype=float))
        return np.asarray(values) == nodata_in

    if routing == 'd8':
        values = np.asarray(fdir)
        successor_0 = _direction_to_successor(values, shape, dirmap)
        successor_0[missing(values).ravel()] = -1
        successor_1 = np.full(successor_0.size, -1, dtype=np.int64)
        proportion_0 = np.where(successor_0 >= 0, 1.0, 0.0)
        proportion_1 = np.zeros(successor_0.size, dtype=float)
    elif routing == 'dinf':
        values = np.asarray(fdir, dtype=float)
        direction_0, direction_1, proportion_0, proportion_1, valid = \
            _angle_to_directions(values, dirmap)
        valid = (valid & ~missing(values)).ravel()
        successor_0 = _direction_to_successor(direction_0, shape, dirmap)
        successor_1 = _direction_to_successor(direction_1, shape, dirmap)
        successor_0[~valid] = -1
        successor_1[~valid] = -1
        proportion_0 = np.where(valid & (successor_0 >= 0),
                                proportion_0.ravel(), 0.0)
        proportion_1 = np.where(valid & (successor_1 >= 0),
                                proportion_1.ravel(), 0.0)
    else:
        raise ValueError("routing must be 'd8' or 'dinf', got {0!r}"
                         .format(routing))
    return successor_0, successor_1, proportion_0, proportion_1


def _topological_order(successor_0, successor_1, proportion_0, proportion_1):
    """Kahn topological order, with a clear error for cyclic flow grids."""
    from collections import deque

    n = successor_0.size
    indegree = np.zeros(n, dtype=np.int64)
    for successor, proportion in ((successor_0, proportion_0),
                                  (successor_1, proportion_1)):
        active = (successor >= 0) & (proportion > 0)
        np.add.at(indegree, successor[active], 1)
    queue = deque(np.flatnonzero(indegree == 0).tolist())
    order = []
    while queue:
        node = queue.popleft()
        order.append(node)
        for successor, proportion in ((successor_0, proportion_0),
                                      (successor_1, proportion_1)):
            target = int(successor[node])
            if target >= 0 and proportion[node] > 0:
                indegree[target] -= 1
                if indegree[target] == 0:
                    queue.append(target)
    if len(order) != n:
        cyclic = np.flatnonzero(indegree > 0)
        raise ValueError(
            "Flow direction grid contains a cycle or a chain fed by a cycle; "
            "first-hit routing requires an acyclic grid ({0} cells remain "
            "unresolved)".format(cyclic.size))
    return order



def _run_states(order, successor_0, successor_1, proportion_0, proportion_1,
                weights, old_probe_cells, new_probe_cells, probe_count_old,
                probe_count_new):
    """Run the joint first-hit state machine over the flow graph.

    Returns the joint table plus the amounts that leave the grid with only the
    old side, only the new side, or neither side decided.
    """
    n = successor_0.size
    open_amount = np.asarray(weights, dtype=float).copy()
    old_only = np.zeros((probe_count_old, n), dtype=float)
    new_only = np.zeros((probe_count_new, n), dtype=float)
    table = np.zeros((probe_count_old, probe_count_new), dtype=float)
    old_exit = np.zeros(probe_count_old, dtype=float)
    new_exit = np.zeros(probe_count_new, dtype=float)
    both_exit = 0.0

    for node in order:
        old_index = old_probe_cells.get(node, -1)
        new_index = new_probe_cells.get(node, -1)

        open_amount_node = open_amount[node]
        old_node = old_only[:, node].copy()
        new_node = new_only[:, node].copy()
        open_amount[node] = 0.0
        old_only[:, node] = 0.0
        new_only[:, node] = 0.0

        if old_index >= 0 and new_index >= 0:
            table[old_index, new_index] += open_amount_node
            open_amount_node = 0.0
            table[:, new_index] += old_node
            old_node[:] = 0.0
            table[old_index, :] += new_node
            new_node[:] = 0.0
        elif old_index >= 0:
            # Old is decided here; new may still be decided downstream.
            old_node[old_index] += open_amount_node
            open_amount_node = 0.0
            table[old_index, :] += new_node
            new_node[:] = 0.0
        elif new_index >= 0:
            new_node[new_index] += open_amount_node
            open_amount_node = 0.0
            table[:, new_index] += old_node
            old_node[:] = 0.0

        remaining = 1.0
        for successor, proportion in ((successor_0, proportion_0),
                                      (successor_1, proportion_1)):
            target = int(successor[node])
            p = proportion[node]
            if target >= 0 and p > 0:
                open_amount[target] += open_amount_node * p
                old_only[:, target] += old_node * p
                new_only[:, target] += new_node * p
                remaining -= p
        if remaining > 0:
            both_exit += open_amount_node * remaining
            old_exit += old_node * remaining
            new_exit += new_node * remaining

    return table, old_exit, new_exit, both_exit


def _joint_matrix(result, probe_count_old, probe_count_new):
    table, old_exit, new_exit, both_exit = result
    matrix = np.zeros((probe_count_old + 1, probe_count_new + 1), dtype=float)
    matrix[:probe_count_old, :probe_count_new] = table
    matrix[:probe_count_old, -1] = old_exit
    matrix[-1, :probe_count_new] = new_exit
    matrix[-1, -1] = both_exit
    return matrix


def first_hit_transfer(fdir, shape, old_probes, new_probes, weights=None,
                       routing='d8',
                       dirmap=(64, 128, 1, 2, 4, 8, 16, 32),
                       nodata_in=None):
    """Compute the joint first-hit transfer table.

    Parameters
    ----------
    fdir : ndarray
        Flow direction values.  For D8 these are direction codes from
        ``dirmap``.  For D-infinity these are angles in radians using the same
        convention as ``Grid.flowdir(routing='dinf')``.
    shape : tuple of int
        Grid shape ``(rows, columns)``.
    old_probes, new_probes : mapping, sequence, mask, or label raster
        Probe sets accepted by :func:`_normalize_probes`.  A probe's own cell
        weight belongs to that probe.
    weights : ndarray, optional
        Per-cell source weights, for example an already reported per-cell
        rainfall amount.  Defaults to one per cell.  Weights must be
        non-negative.
    routing : {'d8', 'dinf'}
        Flow routing scheme of ``fdir``.
    dirmap : sequence of int (length 8)
        Direction codes in the order N, NE, E, SE, S, SW, W, NW.
    nodata_in : int or float, optional
        Value indicating no flow direction.  Such cells have no outgoing edge.

    Returns
    -------
    TransferReport
    """
    shape = tuple(int(x) for x in shape)
    if len(shape) != 2:
        raise ValueError("shape must be a (rows, columns) pair")
    old_map = _normalize_probes(old_probes, shape, 'old_probes')
    new_map = _normalize_probes(new_probes, shape, 'new_probes')

    n = int(np.prod(shape))
    if weights is None:
        weights = np.ones(n, dtype=float)
    else:
        weights = _project(weights, shape, 'weights').ravel()
        weights = np.asarray(weights, dtype=float)
        if not np.all(np.isfinite(weights)):
            raise ValueError("weights must be finite")
        if np.any(weights < 0):
            raise ValueError("weights must be non-negative")

    edges = _build_edges(fdir, shape, dirmap, routing, nodata_in)
    order = _topological_order(*edges)

    old_cells = list(old_map.values())
    new_cells = list(new_map.values())
    old_labels = list(old_map.keys())
    new_labels = list(new_map.keys())
    old_probe_cells = {cell: i for i, cell in enumerate(old_cells)}
    new_probe_cells = {cell: i for i, cell in enumerate(new_cells)}

    result = _run_states(order, edges[0], edges[1], edges[2], edges[3],
                         weights, old_probe_cells, new_probe_cells,
                         len(old_cells), len(new_cells))
    matrix = _joint_matrix(result, len(old_cells), len(new_cells))

    transfer = {}
    old_shares = {label: 0.0 for label in old_labels}
    new_shares = {label: 0.0 for label in new_labels}
    for i, old_label in enumerate(old_labels):
        for j, new_label in enumerate(new_labels):
            value = float(matrix[i, j])
            if value:
                transfer[(old_label, new_label)] = value
        value = float(matrix[i, -1])
        if value:
            transfer[(old_label, None)] = value
    for j, new_label in enumerate(new_labels):
        value = float(matrix[-1, j])
        if value:
            transfer[(None, new_label)] = value
    value = float(matrix[-1, -1])
    if value:
        transfer[(None, None)] = value
    # Marginals: a side's None entry is its last row/column, regardless of
    # whether the other side was decided.
    for i, old_label in enumerate(old_labels):
        old_shares[old_label] = float(matrix[i, :].sum())
    old_shares[None] = float(matrix[-1, :].sum())
    for j, new_label in enumerate(new_labels):
        new_shares[new_label] = float(matrix[:, j].sum())
    new_shares[None] = float(matrix[:, -1].sum())

    model = {
        'shape': shape,
        'edges': edges,
        'order': order,
        'old_labels': old_labels,
        'new_labels': new_labels,
        'old_cells': old_cells,
        'new_cells': new_cells,
        'old_probe_cells': old_probe_cells,
        'new_probe_cells': new_probe_cells,
        '_cell_cache': {},
    }
    return TransferReport(old_labels, new_labels, transfer, old_shares,
                          new_shares, float(weights.sum()), model=model)


class CellTransferReport(object):
    """First-hit shares for flow starting at one specified cell.

    ``before`` is the old first-hit distribution, ``after`` is the new one,
    and ``transfer`` keeps how the two are paired on the same realization.
    Amounts are shares of the cell's own flow.
    """

    def __init__(self, cell, old_labels, new_labels, transfer, old_shares,
                 new_shares):
        self.cell = cell
        self.old_labels = list(old_labels)
        self.new_labels = list(new_labels)
        self.transfer = transfer
        self.old_shares = old_shares
        self.new_shares = new_shares
        self.before = self.old_shares
        self.after = self.new_shares

    @property
    def old_unclaimed(self):
        return self.old_shares.get(None, 0.0)

    @property
    def new_unclaimed(self):
        return self.new_shares.get(None, 0.0)

    def to_table(self, include_zero=False):
        rows = []
        for old in self.old_labels + [None]:
            for new in self.new_labels + [None]:
                value = self.transfer.get((old, new), 0.0)
                if include_zero or value:
                    rows.append({'old': old, 'new': new, 'amount': value})
        return rows

    def __getitem__(self, key):
        return self.transfer[key]

    def __repr__(self):
        return ("CellTransferReport(cell={0!r}, before={1}, after={2}, "
                "transfer={3})".format(self.cell, self.old_shares,
                                       self.new_shares,
                                       dict(self.transfer)))


class TransferReport(object):
    """Joint first-hit transfer table for two probe configurations.

    Attributes
    ----------
    transfer : dict
        ``{(old_probe, new_probe): amount}``.  ``None`` on either side means
        that side never met an accepted probe.  Missing keys read as zero.
    old_shares, new_shares : dict
        Marginal amounts, including the ``None`` (unclaimed) entry.
    old_unclaimed, new_unclaimed : float
        Convenience aliases for the unclaimed entries.
    """

    def __init__(self, old_labels, new_labels, transfer, old_shares,
                 new_shares, total, model=None):
        from collections import defaultdict

        self.old_labels = list(old_labels)
        self.new_labels = list(new_labels)
        self.transfer = defaultdict(float, transfer)
        self.old_shares = dict(old_shares)
        self.new_shares = dict(new_shares)
        self.total = total
        self._model = model

    @property
    def old_unclaimed(self):
        return self.old_shares.get(None, 0.0)

    @property
    def new_unclaimed(self):
        return self.new_shares.get(None, 0.0)

    def to_table(self, include_zero=False):
        """Return rows of ``{'old', 'new', 'amount'}``."""
        rows = []
        for old in self.old_labels + [None]:
            for new in self.new_labels + [None]:
                value = self.transfer.get((old, new), 0.0)
                if include_zero or value:
                    rows.append({'old': old, 'new': new, 'amount': value})
        return rows

    def to_dataframe(self):
        """Return the transfer table as a pandas DataFrame."""
        import pandas as pd
        index = self.old_labels + [None]
        columns = self.new_labels + [None]
        data = [[self.transfer.get((old, new), 0.0) for new in columns]
                for old in index]
        return pd.DataFrame(data, index=index, columns=columns)

    def at(self, *args):
        """Return a :class:`CellTransferReport` for a specified cell.

        Call as ``report.at(row, column)``, ``report.at((row, column))`` or
        ``report.at(flat_index)``.
        """
        if len(args) == 2:
            cell = (args[0], args[1])
        elif len(args) == 1:
            cell = args[0]
        else:
            raise TypeError("at() takes a cell or a row and column")
        return self._cell_report(cell)

    from_cell = at
    at_cell = at
    cell_report = at

    def _cell_report(self, cell):
        if self._model is None:
            raise RuntimeError("Cell queries need the originating model")
        model = self._model
        shape = model['shape']
        flat = _cell_to_flat(cell, shape, 'cell')

        cache = model['_cell_cache']
        if flat in cache:
            matrix = cache[flat]
        else:
            weights = np.zeros(int(np.prod(shape)), dtype=float)
            weights[flat] = 1.0
            result = _run_states(
                model['order'], model['edges'][0], model['edges'][1],
                model['edges'][2], model['edges'][3], weights,
                model['old_probe_cells'], model['new_probe_cells'],
                len(model['old_labels']), len(model['new_labels']))
            matrix = _joint_matrix(result, len(model['old_labels']),
                                   len(model['new_labels']))
            cache[flat] = matrix

        old_labels = model['old_labels']
        new_labels = model['new_labels']
        from collections import defaultdict
        transfer = defaultdict(float)
        old_shares = {label: 0.0 for label in old_labels}
        new_shares = {label: 0.0 for label in new_labels}
        for i, old_label in enumerate(old_labels):
            for j, new_label in enumerate(new_labels):
                value = float(matrix[i, j])
                if value:
                    transfer[(old_label, new_label)] += value
            value = float(matrix[i, -1])
            if value:
                transfer[(old_label, None)] += value
        for j, new_label in enumerate(new_labels):
            value = float(matrix[-1, j])
            if value:
                transfer[(None, new_label)] += value
        value = float(matrix[-1, -1])
        if value:
            transfer[(None, None)] += value
        for i, old_label in enumerate(old_labels):
            old_shares[old_label] = float(matrix[i, :].sum())
        old_shares[None] = float(matrix[-1, :].sum())
        for j, new_label in enumerate(new_labels):
            new_shares[new_label] = float(matrix[:, j].sum())
        new_shares[None] = float(matrix[:, -1].sum())

        return CellTransferReport(tuple(int(x) for x in
                                        np.unravel_index(flat, shape)),
                                  old_labels, new_labels, transfer,
                                  old_shares, new_shares)

    def __getitem__(self, key):
        return self.transfer[key]

    def __iter__(self):
        return iter(self.transfer)

    def __len__(self):
        return len(self.transfer)

    def __repr__(self):
        return ("TransferReport(total={0}, old={1}, new={2}, pairs={3})"
                .format(self.total, self.old_shares, self.new_shares,
                        dict(self.transfer)))
