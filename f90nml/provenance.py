"""Cell-level provenance for Fortran namelist array assignments.

The parser normally collapses a namelist into nested Python lists.  That is
enough to read values, but it discards the mapping between a Python list cell
and the Fortran index that wrote it.  It also loses the order in which repeated
sections were received.

This module keeps that mapping.  It is deliberately independent of the
``Namelist`` container so that it can also be used to merge several versions of
a namelist in receive order.
"""
from __future__ import print_function

import itertools


class SourceRef(object):
    """Reference to the assignment statement that produced a cell.

    ``version`` is the zero-based receive order of the namelist source,
    ``group`` is the zero-based occurrence of the section within that source,
    and ``statement`` is the zero-based assignment within the section.  The
    ``segment`` string is the compact form used in reports.
    """

    def __init__(self, version=0, group=0, statement=0, variable=None,
                 bounds=None, order=None):
        self.version = version
        self.group = group
        self.statement = statement
        self.variable = variable
        self.bounds = bounds
        self.order = order

    @property
    def segment(self):
        return 'v{0}:g{1}:s{2}'.format(self.version, self.group,
                                      self.statement)

    def __str__(self):
        return self.segment

    def __repr__(self):
        return 'SourceRef({0})'.format(self.segment)

    def to_dict(self):
        return {
            'version': self.version,
            'group': self.group,
            'statement': self.statement,
            'variable': self.variable,
            'bounds': self.bounds,
            'order': self.order,
            'segment': self.segment,
        }


class ProvenanceEvent(object):
    """A value (or a sparse null) written by one assignment statement."""

    def __init__(self, variable, value, logical=None, chosen_start=None,
                 candidates=None, source=None, rank=1, explicit=False,
                 bounds=None, order=None, default_start_index=None):
        self.variable = variable
        self.value = value
        self.logical = tuple(logical) if logical is not None else None
        self.chosen_start = (tuple(chosen_start)
                             if chosen_start is not None else None)
        self.candidates = list(candidates or [])
        self.source = source or SourceRef()
        self.rank = rank
        self.explicit = explicit
        self.bounds = bounds
        self.order = order or self.source.order or 'column_major'
        self.default_start_index = default_start_index

    @property
    def possible(self):
        """Return every logical index compatible with the recorded evidence.

        Candidate starts are held per dimension.  The parser's selected
        logical index fixes the offset within that dimension, so each possible
        start produces one candidate index.
        """
        if self.logical is None:
            return []
        if self.explicit or not self.candidates:
            return [self.logical]

        defaults = [1] * len(self.logical)
        default = self.default_start_index
        if isinstance(default, int):
            defaults = [default] * len(self.logical)
        base = tuple((defaults[d] if s is None else s)
                     for d, s in
                     enumerate(self.chosen_start or self.logical))
        offsets = tuple(i - s for i, s in zip(self.logical, base))
        out = []
        for starts in itertools.product(*self.candidates):
            out.append(tuple(s + d for s, d in zip(starts, offsets)))
        return _unique(out)

    @property
    def confirmed(self):
        return self.explicit or len(self.possible) == 1

    def __repr__(self):
        return ('ProvenanceEvent({0!r}, {1!r}, logical={2!r}, '
                'source={3})'.format(self.variable, self.value, self.logical,
                                     self.source))


class Cell(object):
    """Provenance of one physical cell in the parsed Python array."""

    def __init__(self, physical, logical=None, value=None, source=None,
                 written=False, confirmed=True, candidates=None,
                 order=None, sparse_source=None, chosen=None):
        self.physical = tuple(physical)
        self.logical = tuple(logical) if logical is not None else None
        self.value = value
        self.source = source
        self.written = written
        self.confirmed = confirmed
        self.candidates = [tuple(c) for c in (candidates or [])]
        self.order = order
        self.sparse_source = sparse_source
        self.chosen = tuple(chosen) if chosen is not None else None

    def to_dict(self):
        return {
            'physical': self.physical,
            'logical': self.logical,
            'value': self.value,
            'source': str(self.source) if self.source else None,
            'written': self.written,
            'confirmed': self.confirmed,
            'candidates': [list(c) for c in self.candidates],
            'order': self.order,
            'sparse_source': (str(self.sparse_source)
                              if self.sparse_source else None),
            'chosen': list(self.chosen) if self.chosen else None,
        }

    def __repr__(self):
        return ('Cell(physical={0}, logical={1}, value={2!r}, '
                'source={3}, written={4}, confirmed={5})'
                ''.format(self.physical, self.logical, self.value,
                          self.source, self.written, self.confirmed))


class VariableProvenance(object):
    """Provenance for a single variable."""

    def __init__(self, name, start_index, order, rank, cells,
                 unconfirmed=None, default_start_index=None):
        self.name = name
        self.start_index = start_index
        self.order = order
        self.rank = rank
        self.cells = cells
        self.unconfirmed = [tuple(c) for c in (unconfirmed or [])]
        self.default_start_index = default_start_index

    def cell(self, physical):
        return self.cells[tuple(physical)]

    def logical_cell(self, logical):
        logical = tuple(logical)
        for cell in self.cells.values():
            if cell.logical == logical:
                return cell
        return None

    def possible_cells(self):
        """Return cells whose logical index is not fully confirmed."""
        return [self.cells[p] for p in self.unconfirmed
                if p in self.cells]

    def to_dict(self):
        return {
            'name': self.name,
            'start_index': self.start_index,
            'order': self.order,
            'rank': self.rank,
            'default_start_index': self.default_start_index,
            'cells': [c.to_dict() for c in self.ordered_cells()],
            'unconfirmed': [list(c) for c in self.unconfirmed],
        }

    def ordered_cells(self):
        return [self.cells[k] for k in sorted(self.cells)]


class ProvenanceLedger(object):
    """Ledger of all variables and cells in one or more namelist sections."""

    def __init__(self, variables=None, versions=None, reader=None,
                 unresolved=None):
        self.variables = variables or {}
        self.versions = versions or []
        self.reader = reader
        self.unresolved = list(unresolved or [])

    def variable(self, name):
        return self.variables[name.lower()]

    def cells(self):
        for var in self.variables.values():
            for cell in var.ordered_cells():
                yield cell

    def unconfirmed(self):
        out = []
        for var in self.variables.values():
            for cell in var.ordered_cells():
                if not cell.confirmed:
                    out.append(cell)
        return out

    def report(self):
        """Return a human-readable ledger suitable for handover."""
        lines = []
        if self.reader:
            lines.append('Reader: {0}'.format(self.reader))
        if self.versions:
            lines.append('Versions:')
            for ver in self.versions:
                lines.append(
                    '  v{0} g{1}: order={2}, start_index={3}, path={4}'
                    ''.format(ver.get('version', 0), ver.get('group', 0),
                              ver.get('order'), ver.get('start_index'),
                              ver.get('path', '')))
        for name, var in self.variables.items():
            lines.append(
                'Variable {0}: start_index={1}, order={2}, rank={3}'
                ''.format(name, var.start_index, var.order, var.rank))
            for cell in var.ordered_cells():
                mark = '' if cell.confirmed else '  UNCONFIRMED'
                lines.append(
                    '  physical={0} logical={1} value={2!r} '
                    'written={3} source={4}{5}'
                    ''.format(cell.physical, cell.logical, cell.value,
                              cell.written, cell.source, mark))
                if not cell.confirmed:
                    choices = _cell_choices(cell)
                    lines.append('    candidate logical={0}'
                                 ''.format(choices))
                if cell.sparse_source:
                    lines.append('    sparse observation={0}'
                                 ''.format(cell.sparse_source))
        remaining = self.unconfirmed()
        if remaining:
            lines.append('Unconfirmed positions:')
            for cell in remaining:
                choices = _cell_choices(cell)
                lines.append('  {0}: physical={1} logical={2} candidates={3}'
                             ''.format(cell.source or 'unwritten',
                                       cell.physical, cell.logical,
                                       choices or [cell.logical]))
        if self.unresolved:
            lines.append('Unresolved receipts:')
            for item in self.unresolved:
                lines.append(
                    '  {0}: value={1!r} logical={2} candidates={3}'
                    ''.format(item.source, item.value,
                              item.logical, item.candidates))
        return '\n'.join(lines)

    def to_dict(self):
        return {
            'reader': self.reader,
            'versions': list(self.versions),
            'variables': {name: var.to_dict()
                          for name, var in self.variables.items()},
            'unresolved': [_unresolved_dict(item)
                           for item in self.unresolved],
        }


class Provenance(object):
    """Build a ledger for a single parsed ``Namelist`` group."""

    def __init__(self, nml):
        self.nml = nml
        self.order = getattr(nml, '_provenance_order', 'column_major')
        self.events = list(getattr(nml, '_provenance_events', []))
        self.versions = list(getattr(nml, '_provenance_versions', []))
        self.default_start = getattr(nml, '_provenance_default_start', None)
        self.reader = getattr(nml, '_provenance_reader', None)
        self.variables = {}
        self.unresolved = []
        self._build()

    def _build(self):
        for name in self.nml:
            lname = str(name).lower()
            if lname.startswith('_'):
                continue

            value = self.nml[name]
            start = self.nml.start_index.get(lname)
            rank = _value_rank(value, start)
            cells = {}
            unconfirmed = []

            events = [e for e in self.events
                      if e.variable is not None and
                      str(e.variable).lower() == lname]

            records, sparse, unresolved = _collapse_events(
                events, start, self.default_start)
            self.unresolved.extend(unresolved)

            mapped = dict(_physical_to_logical(value, start, self.order,
                                               self.default_start))

            if rank == 0 and len(records) == 1:
                # A scalar assignment is recorded with an array offset, but
                # its cell has no index: use the sole record for the scalar.
                scalar_record = next(iter(records.values()))
                scalar_record.logical = ()
                scalar_record.confirmed = scalar_record.source is not None
                scalar_record.candidates = []
                records = {(): scalar_record}
                mapped = {(): ()}

            for physical, logical in mapped.items():
                record = records.get(logical)
                if record is None:
                    cell = Cell(
                        physical=physical,
                        logical=logical,
                        value=_physical_value(value, physical),
                        source=None,
                        written=False,
                        confirmed=logical is not None,
                        order=self.order,
                        sparse_source=sparse.get(logical),
                    )
                else:
                    cell = Cell(
                        physical=physical,
                        logical=record.logical,
                        value=record.value,
                        source=record.source,
                        written=True,
                        confirmed=record.confirmed,
                        candidates=record.candidates,
                        order=self.order,
                        sparse_source=record.sparse_source,
                        chosen=record.chosen,
                    )
                cells[physical] = cell
                if not cell.confirmed:
                    unconfirmed.append(physical)

            effective_start = _effective_start(start, cells)
            self.variables[lname] = VariableProvenance(
                lname, effective_start, self.order, rank, cells, unconfirmed,
                self.default_start)

    def _ledger(self):
        return ProvenanceLedger(self.variables, self.versions, self.reader,
                                getattr(self, 'unresolved', []))

    def variable(self, name):
        return self.variables[name.lower()]

    def cells(self):
        return self._ledger().cells()

    def unconfirmed(self):
        return self._ledger().unconfirmed()

    def to_dict(self):
        return self._ledger().to_dict()

    def report(self):
        return self._ledger().report()


class _Record(object):
    """One parser cell with its resolved logical position."""

    def __init__(self, key, logical, value, source, confirmed,
                 candidates=None, sparse_source=None, chosen=None,
                 options=None, unresolved=False, positions=None):
        self.key = key
        self.logical = logical
        self.value = value
        self.source = source
        self.confirmed = confirmed
        self.candidates = list(candidates or [])
        self.sparse_source = sparse_source
        self.chosen = chosen
        self.options = options
        self.unresolved = unresolved
        self.positions = positions


def _collapse_events(events, start, default_start):
    """Collapse assignment events into records keyed by parser positions.

    Statements are processed in source order.  Explicitly indexed statements
    are signed anchors.  An unindexed statement is evaluated as a whole: every
    candidate base must place all of its values without contradicting an
    anchor already signed at that point.  The parser's own layout remains the
    physical truth, so records always use its positions as keys.
    """
    written = [e for e in events if e.value is not None]
    sparse = [e for e in events if e.value is None]

    records = {}
    anchors = {}
    unresolved = []

    statements = {}
    for event in written:
        key = (event.source.version, event.source.group,
               event.source.statement)
        statements.setdefault(key, []).append(event)

    for key in sorted(statements, key=lambda k: (k[0], k[1], k[2])):
        group = statements[key]
        first = group[0]

        chosen = tuple(first.chosen_start or first.logical)
        defaults = [default_start if default_start is not None else 1
                    for _ in chosen]

        def base_of(event):
            return tuple(d if s is None else s for d, s in
                         zip(defaults, event.chosen_start or event.logical))

        parser_positions = [tuple(event.logical) for event in group]

        if all(e.confirmed for e in group):
            for event, logical in zip(group, parser_positions):
                anchors[logical] = event.value
                records[logical] = _Record(
                    logical, logical, event.value, event.source, True,
                    chosen=event.logical)
            continue

        starts = first.candidates or [tuple(s,) for s in chosen]
        options = []
        for start_vector in itertools.product(*starts):
            positions = []
            for event in group:
                offsets = tuple(i - s for i, s in
                                zip(event.logical, base_of(event)))
                positions.append(tuple(s + o for s, o in
                                       zip(start_vector, offsets)))
            blocked = any(p in anchors and anchors[p] != event.value
                          for p, event in zip(positions, group))
            if not blocked:
                options.append((start_vector, positions))

        resolved = parser_positions
        confirmed = len(options) == 1 and resolved == options[0][1]

        if not options:
            # No placement avoids a different signed value.  Keep the parser's
            # physical cells, but do not claim the position was confirmed.
            for event, parser_position, target in zip(
                    group, parser_positions, resolved):
                records[parser_position] = _Record(
                    parser_position, target, event.value, event.source, False,
                    _alternatives(event, target, anchors),
                    chosen=event.logical, positions=parser_positions)
                unresolved.append(records[parser_position])
            continue

        for i, (event, parser_position) in enumerate(
                zip(group, parser_positions)):
            target = resolved[i]
            candidates = []
            if not confirmed:
                for _vector, positions in options:
                    if positions[i] != target and \
                            positions[i] not in candidates:
                        candidates.append(positions[i])
            records[parser_position] = _Record(
                parser_position, target, event.value, event.source,
                confirmed, candidates, chosen=event.logical,
                options=(options if not confirmed else None),
                positions=parser_positions)
            if confirmed:
                anchors[target] = event.value

    sparse_by_logical = {}
    for event in sparse:
        possible = event.possible or [event.logical]
        key = event.logical if event.logical in possible else possible[0]
        if key is not None:
            sparse_by_logical[key] = event.source

    for record in records.values():
        record.sparse_source = sparse_by_logical.get(record.key)

    return records, sparse_by_logical, unresolved


def _effective_start(start, cells):
    """Lower the declared start if an ambiguous receipt extended below it."""
    if not start:
        return start
    logicals = [cell.logical for cell in cells.values()
                if cell.logical is not None]
    if not logicals:
        return start
    return [min(start[d], min(logical[d] for logical in logicals))
            for d in range(len(start))]


def _physical_to_logical(value, start, order, default_start=None):
    """Yield ``(physical_index, logical_index)`` pairs for a parsed value."""
    rank = _value_rank(value, start)

    if rank == 0:
        return [((), _scalar_logical(start, default_start))]

    bases = list(start) if start is not None else [None] * rank
    if default_start is None:
        default_start = 1
    for d, base in enumerate(bases):
        if base is None:
            bases[d] = default_start

    if rank == 1:
        s0 = bases[0]
        return [((i,), (s0 + i,)) for i in range(len(value))]

    # Walk only the outer dimensions which carry a Fortran index.  Any deeper
    # nesting is the value of the cell itself.
    def walk(node, depth, prefix):
        if depth == rank:
            if order == 'row_major':
                offsets = prefix
            else:
                offsets = tuple(reversed(prefix))
            return [(prefix, tuple(b + o for b, o in zip(bases, offsets)))]

        if not isinstance(node, list):
            return []
        out = []
        for i, child in enumerate(node):
            out.extend(walk(child, depth + 1, prefix + (i,)))
        return out

    return walk(value, 0, ())


def _scalar_logical(start, default_start):
    """Return the logical key for a scalar value."""
    return ()


def _physical_value(value, physical):
    node = value
    for idx in physical:
        try:
            node = node[idx]
        except (IndexError, TypeError):
            return None
    return node


def _value_rank(value, start):
    """Return the number of Fortran dimensions represented by ``value``."""
    if start:
        return len(start)
    if isinstance(value, list):
        return 1
    return 0


def _alternatives(event, target, anchors):
    """Return plausible positions other than the parser's selection."""
    return [candidate for candidate in event.possible
            if candidate != target and candidate not in anchors]


def _unresolved_dict(item):
    return {
        'source': str(item.source),
        'value': item.value,
        'logical': item.logical,
        'chosen': item.chosen,
        'candidates': [list(c) for c in item.candidates],
    }


def _cell_choices(cell):
    """Return every plausible position, including the parser's selection."""
    choices = []
    if cell.chosen is not None:
        choices.append(cell.chosen)
    for choice in cell.candidates:
        if choice not in choices:
            choices.append(choice)
    return choices or ([cell.logical] if cell.logical else [])


def _unique(items):
    out = []
    for item in items:
        if item not in out:
            out.append(item)
    return out
