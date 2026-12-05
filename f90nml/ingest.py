"""Receive several namelist versions in order and retain cell provenance.

A calibration file may be delivered several times.  Later deliveries are
usually partial: an omitted cell means "keep the value from the previous
version", while an explicit null in a sparse assignment leaves the cell
untouched.  The ordinary ``f90nml`` parser returns only the last parsed array,
which loses both the receive order and the logical index of each cell.

``ingest`` parses each source separately and applies the sections in receive
order.  Values whose logical position is fixed are committed immediately.
Values from unindexed assignments are held back until the whole batch has been
read, then placed only where they do not displace a fixed cell.

The result is a regular ``Namelist`` plus a
:class:`~f90nml.provenance.ProvenanceLedger`.
"""
from __future__ import print_function

from f90nml.namelist import Namelist
from f90nml.parser import Parser
from f90nml.provenance import (Cell, ProvenanceLedger, VariableProvenance,
                               _collapse_events, _Record)


def ingest(sources, row_major=False, sparse_arrays=False):
    """Parse namelist versions in receive order and build a ledger.

    :param sources: iterable of paths or file-like objects
    :param row_major: use row-major ordering for both reader and ledger
    :param sparse_arrays: keep unset rows as empty lists, as in ``Parser``
    :return: ``(Namelist, ProvenanceLedger)``

    Each source receives a zero-based version number in receive order.
    Repeated sections with the same name within one source are applied in the
    order they were read.
    """
    cells = {}
    bases = {}
    physical_starts = {}
    section_meta = []
    group_names = set()
    unresolved = []
    pending = []

    for version, source in enumerate(sources):
        parser = Parser()
        parser.provenance = True
        parser.row_major = row_major
        parser.sparse_arrays = sparse_arrays
        parser._prov_path = getattr(source, 'name', str(source))
        parsed = parser.reads(_read_text(source), version=version)

        for nmlkey in parsed:
            name = str(nmlkey).lower()
            section = parsed[nmlkey]
            if section._provenance_section == 0:
                group_names.add(name)

            section_meta.append({
                'name': name,
                'group': section._provenance_group,
                'version': version,
                'section': section._provenance_section,
                'reader': section._provenance_reader,
                'start_index': dict(section.start_index),
                'order': section._provenance_order,
                'path': section._provenance_path,
            })

            for var_name in section:
                lname = str(var_name).lower()
                if lname.startswith('_'):
                    continue

                events = [e for e in
                          getattr(section, '_provenance_events', ())
                          if str(e.variable).lower() == lname]
                start = section.start_index.get(lname)
                key = (name, lname)
                if key not in bases:
                    bases[key] = start

                records, sparse, section_unresolved = _collapse_events(
                    events, start, section._provenance_default_start)
                unresolved.extend(section_unresolved)

                cell_map = cells.setdefault(key, {})
                _apply_sparse(cell_map, sparse)
                _apply_section(cell_map, records, pending, key)

                if not records:
                    # A variable with no values still carries its section
                    # start index (for example, `x =`).
                    physical_starts.setdefault(key, start)

    unresolved = _resolve_pending(pending, cells)

    order = 'row_major' if row_major else 'column_major'
    merged, physical = _build_merged(
        cells, bases, physical_starts, group_names, order)
    ledger = _ledger_from_cells(cells, bases, physical, section_meta,
                                order, unresolved)

    return merged, ledger


def _read_text(source):
    if hasattr(source, 'read'):
        return source.read()
    with open(source) as nml_file:
        return nml_file.read()


def _apply_sparse(cell_map, sparse):
    """Attach sparse-null observations to existing cells."""
    for logical, source in sparse.items():
        cell = cell_map.get(logical)
        if cell is not None:
            cell.sparse_source = source


def _apply_section(cell_map, records, pending, key):
    """Commit fixed records; queue unindexed statement records."""
    groups = {}
    for logical, record in records.items():
        if logical is None or record.unresolved:
            continue

        if record.confirmed:
            cell_map[logical] = _cell(record, logical, True, [])
        else:
            statement = (record.source.version, record.source.group,
                         record.source.statement)
            groups.setdefault(statement, []).append((logical, record))

    for group in groups.values():
        pending.append((key, cell_map, group))


def _cell(record, logical, confirmed, candidates):
    return Cell(
        physical=logical,
        logical=logical,
        value=record.value,
        source=record.source,
        written=True,
        confirmed=confirmed,
        candidates=candidates,
        order=record.source.order,
        sparse_source=record.sparse_source,
        chosen=record.chosen,
    )


def _resolve_pending(pending, cells):
    """Place unindexed statements without displacing any fixed cell."""
    unresolved = []

    for key, cell_map, group in pending:
        first = group[0][1]
        options = first.options or []
        if not options:
            # No alternative start was recorded.  This is either a scalar or
            # a statement already fixed by explicit index evidence.
            for logical, record in group:
                cell_map[logical] = _cell(
                    record, logical, record.confirmed,
                    record.candidates)
            continue

        prior_map = cells.get(key, {})
        viable = []
        for start_vector, positions in options:
            blocked = False
            for i, (logical, record) in enumerate(group):
                position = positions[i]
                prior = prior_map.get(position)
                if prior is not None and prior.confirmed and \
                        prior.value != record.value:
                    blocked = True
                    break
            if not blocked:
                viable.append((start_vector, positions))


        if len(viable) == 1:
            chosen_positions = viable[0][1]
            confirmed = True
            alternatives = []
        elif viable:
            # The first viable placement remains the delivered value; all
            # alternatives are retained as candidates only.
            chosen_positions = viable[0][1]
            confirmed = False
            alternatives = [p for _s, ps in viable for p in ps]
        else:
            # Every possible placement collides with a signed cell.  Do not
            # overwrite those cells; report the receipt as unresolved.
            for i, (logical, record) in enumerate(group):
                position = first.positions[i]
                prior = prior_map.get(position)
                unresolved.append(_unresolved(record, position,
                                               record.candidates or []))
                if prior is not None:
                    for candidate in (record.candidates or []):
                        if candidate != prior.logical and \
                                candidate not in prior.candidates:
                            prior.candidates.append(candidate)
            continue

        for i, (logical, record) in enumerate(group):
            position = chosen_positions[i]
            prior = prior_map.get(position)

            if prior is not None and prior.confirmed and not confirmed:
                # A fixed cell is never displaced by an unindexed receipt.
                # Keep the signed value and surface this receipt as
                # unresolved instead of silently dropping it.
                unresolved.append(_unresolved(record, position,
                                               record.candidates or []))
                for candidate in (record.candidates or []):
                    if candidate != prior.logical and \
                            candidate not in prior.candidates:
                        prior.candidates.append(candidate)
                continue

            candidates = []
            if not confirmed:
                candidates = [p for p in alternatives if p != position]

            prior_map[position] = _cell(record, position, confirmed,
                                        candidates)

    return unresolved


def _unresolved(record, logical, candidates):
    return _Record(
        logical, logical, record.value, record.source, False, candidates,
        chosen=record.chosen, unresolved=True)


def _build_merged(cells, bases, physical_starts, group_names, order):
    merged = Namelist()
    physical = {}

    for name in sorted(group_names):
        group = Namelist()
        for (grp, lname), cell_map in cells.items():
            if grp != name:
                continue
            if not [c for c in cell_map.values() if c.logical is not None]:
                group[lname] = None
                physical[(grp, lname)] = {}
                continue
            value, mapping = _build_value(
                cell_map, bases.get((grp, lname)), order)
            group[lname] = value
            physical[(grp, lname)] = mapping

        group.start_index = {
            lname: _value_start(cell_map, bases.get((grp, lname)))
            for (grp, lname), cell_map in cells.items()
            if grp == name and bases.get((grp, lname)) is not None
        }
        merged[name] = group
        merged.start_index[name] = group.start_index

    return merged, physical


def _value_start(cell_map, start):
    """Return the logical lower bound of a rebuilt cell map."""
    records = [c for c in cell_map.values() if c.logical is not None]
    if not records or start is None:
        return start
    return [min(start[d], min(c.logical[d] for c in records))
            for d in range(len(start))]


def _build_value(cell_map, start, order):
    """Rebuild a nested list and its logical-to-physical cell map."""
    records = [c for c in cell_map.values() if c.logical is not None]
    if not records:
        first = next(iter(cell_map.values()), None)
        return (first.value if first else None), {}

    rank = len(records[0].logical)
    bases = list(start) if start else [None] * rank
    for d, base in enumerate(bases):
        if base is None:
            bases[d] = 1

    limits = []
    for d in range(rank):
        values = [c.logical[d] for c in records]
        limits.append((min(min(bases[d], min(values)), max(values)),
                       max(values)))

    def make(level):
        if level == rank:
            return None
        size = limits[level][1] - limits[level][0] + 1
        return [make(level + 1) for _ in range(size)]

    root = make(0)

    mapping = {}
    for cell in records:
        logical = list(cell.logical)
        offsets = [logical[d] - limits[d][0] for d in range(rank)]
        if order == 'column_major':
            offsets = list(reversed(offsets))
        physical_index = tuple(offsets)
        mapping[cell.logical] = physical_index
        node = root
        for offset in offsets[:-1]:
            node = node[offset]
        node[offsets[-1]] = cell.value

    return root, mapping


def _ledger_from_cells(cells, bases, physical, section_meta, order,
                       unresolved=None):
    variables = {}
    for key, cell_map in cells.items():
        name = key[1] if isinstance(key, tuple) else key
        records = [c for c in cell_map.values() if c.logical is not None]
        rank = len(records[0].logical) if records else 1
        start = bases.get(key) if key in bases else None

        cells_out = {}
        unconfirmed = []
        for cell in records:
            cell.physical = physical.get(key, {}).get(
                cell.logical, cell.logical)
            cells_out[cell.physical] = cell
            if not cell.confirmed:
                unconfirmed.append(cell.physical)

        variables[name] = VariableProvenance(
            name, _value_start(cell_map, start), order, rank,
            cells_out, unconfirmed)

    return ProvenanceLedger(variables, section_meta, order, unresolved)
