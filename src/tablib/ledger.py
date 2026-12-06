"""Approval-aware row and tag values for a minimal hot table.

A :class:`TransferTable` owns the original physical rows.  Each cell and tag is
a small history of signed values.  Approvals are staged and become visible only
when committed; the effective value at any time is the last signed value in
registration order.  Revoking an approval removes only the values for which it
is still that last signature.

Exports deliberately use the :class:`tablib.Dataset` ``filter`` and
``remove_duplicates`` entry points: a tag selects rows, then duplicate values
are reduced to their first physical row.
"""

from tablib.core import Dataset


class ApprovalConflict(Exception):
    """Raised when mutually exclusive approvals would be effective together."""


class ApprovalState(Exception):
    """Raised when an approval is committed or revoked out of turn."""


class _Entry:
    __slots__ = ["seq", "ticket", "value", "active"]

    def __init__(self, seq, ticket, value):
        self.seq = seq
        self.ticket = ticket
        self.value = value
        self.active = True


class _Cell:
    __slots__ = ["base", "entries"]

    def __init__(self, base):
        self.base = base
        self.entries = []

    def sign(self, seq, ticket, value):
        self.entries.append(_Entry(seq, ticket, value))
        self.entries.sort(key=lambda entry: entry.seq)

    def unsign(self, ticket):
        for entry in self.entries:
            if entry.ticket == ticket and entry.active:
                entry.active = False
                return entry
        return None

    def effective_entry(self):
        for entry in reversed(self.entries):
            if entry.active:
                return entry
        return None

    def value(self):
        entry = self.effective_entry()
        return self.base if entry is None else entry.value

    def last_signer(self):
        entry = self.effective_entry()
        return None if entry is None else entry.ticket

    def history(self):
        last = self.last_signer()
        return [
            {
                "seq": entry.seq,
                "ticket": entry.ticket,
                "value": entry.value,
                "active": entry.active,
                "last_signer": last == entry.ticket and entry.active,
            }
            for entry in self.entries
        ]


class Approval:
    """A staged set of value and tag changes."""

    def __init__(self, table, ticket_id, conflicts=()):
        self.table = table
        self.id = ticket_id
        self.conflicts = set(conflicts)
        self.seq = table._next_seq()
        self.status = "pending"
        self._changes = {}

    def set(self, row, column, value):
        """Stages a value for a physical row and column."""
        self.table._check_row(row)
        self.table._check_column(column)
        self._changes[("cell", row, column)] = value
        return self

    def set_tag(self, row, tag, present=True):
        """Stages the presence or absence of a tag on a row."""
        self.table._check_row(row)
        self._changes[("tag", row, tag)] = bool(present)
        return self

    def clear_tag(self, row, tag):
        """Stages removal of a tag from a row."""
        return self.set_tag(row, tag, False)

    @property
    def changes(self):
        return dict(self._changes)

    def __repr__(self):
        return "<approval {0} {1}>".format(self.id, self.status)


class TransferTable:
    """A hot table whose visible values can be signed and revoked."""

    def __init__(self, rows, columns, row_ids=None, exports=(None,)):
        self.columns = list(columns)
        self.exports = list(exports)
        self._seq = 0
        self._order = []
        self._rows = {}
        self._cells = {}
        self._approvals = {}
        self._approval_order = []

        for index, item in enumerate(rows):
            row_id = row_ids[index] if row_ids is not None else index + 1
            if row_id in self._rows:
                raise ValueError("duplicate row id: {0}".format(row_id))
            values, tags = item
            if len(values) != len(self.columns):
                raise ValueError("row {0} has the wrong width".format(row_id))
            self._order.append(row_id)
            self._rows[row_id] = {"values": list(values), "tags": set(tags)}
            for column, value in zip(self.columns, values):
                self._cell(("cell", row_id, column), value)
            for tag in set(tags):
                self._cell(("tag", row_id, tag), True)

    def _next_seq(self):
        self._seq += 1
        return self._seq

    def _check_row(self, row):
        if row not in self._rows:
            raise KeyError("unknown row: {0}".format(row))

    def _check_column(self, column):
        if column not in self.columns:
            raise KeyError("unknown column: {0}".format(column))

    def _cell(self, coordinate, base):
        cell = self._cells.get(coordinate)
        if cell is None:
            cell = _Cell(base)
            self._cells[coordinate] = cell
        return cell

    def _base(self, coordinate):
        kind, row_id, name = coordinate
        if kind == "cell":
            index = self.columns.index(name)
            return self._rows[row_id]["values"][index]
        return name in self._rows[row_id]["tags"]

    def _row_values(self, row_id):
        return [
            self._cell(("cell", row_id, column), self._rows[row_id]["values"][index]).value()
            for index, column in enumerate(self.columns)
        ]

    def _row_tags(self, row_id):
        return set(
            name
            for (kind, owner, name), cell in self._cells.items()
            if kind == "tag" and owner == row_id and cell.value()
        )

    def register(self, ticket_id, conflicts=()):
        """Registers a pending approval."""
        if ticket_id in self._approvals:
            raise ValueError("duplicate approval id: {0}".format(ticket_id))
        approval = Approval(self, ticket_id, conflicts)
        self._approvals[ticket_id] = approval
        self._approval_order.append(ticket_id)
        return approval

    def _approval(self, approval):
        if isinstance(approval, str):
            try:
                return self._approvals[approval]
            except KeyError:
                raise KeyError("unknown approval: {0}".format(approval))
        return approval

    def _effective_conflict(self, approval):
        for other in self._approvals.values():
            if other.status != "applied":
                continue
            if other.id in approval.conflicts or approval.id in other.conflicts:
                return other
        return None

    def commit(self, approval):
        """Makes a pending approval effective.

        Values take effect in registration order, not in commit order.  The
        approval is refused while a mutually exclusive approval is effective.
        """
        approval = self._approval(approval)
        if approval.status != "pending":
            raise ApprovalState("{0} is not pending".format(approval.id))
        conflict = self._effective_conflict(approval)
        if conflict is not None:
            raise ApprovalConflict(
                "{0} conflicts with effective approval {1}".format(
                    approval.id, conflict.id
                )
            )
        for coordinate, value in approval.changes.items():
            self._cell(coordinate, self._base(coordinate)).sign(
                approval.seq, approval.id, value
            )
        approval.status = "applied"
        return approval

    def commit_pending(self):
        """Commits every pending approval in registration order."""
        for approval in self.approvals:
            if approval.status == "pending":
                self.commit(approval)

    def revoke(self, approval):
        """Revokes an effective approval.

        Only cells and tags for which this approval is still the last
        effective signature change.  A later approval that signed the same
        value keeps it in place.
        """
        approval = self._approval(approval)
        if approval.status != "applied":
            raise ApprovalState("{0} is not effective".format(approval.id))
        for coordinate in approval.changes:
            self._cells[coordinate].unsign(approval.id)
        approval.status = "revoked"
        return approval

    @property
    def approvals(self):
        return [self._approvals[ticket_id] for ticket_id in self._approval_order]

    def rows(self):
        """Returns visible rows in original physical order."""
        return [
            {
                "row": row_id,
                "values": self._row_values(row_id),
                "tags": sorted(self._row_tags(row_id)),
            }
            for row_id in self._order
        ]

    def row(self, row_id):
        self._check_row(row_id)
        return {
            "row": row_id,
            "values": self._row_values(row_id),
            "tags": sorted(self._row_tags(row_id)),
        }

    def history(self, row_id):
        """Returns the signed history of every cell and tag on a row."""
        self._check_row(row_id)
        result = []
        for coordinate, cell in self._cells.items():
            kind, owner, name = coordinate
            if owner != row_id:
                continue
            for entry in cell.history():
                result.append(
                    {
                        "row": row_id,
                        "kind": kind,
                        "field": name,
                        "seq": entry["seq"],
                        "ticket": entry["ticket"],
                        "value": entry["value"],
                        "active": entry["active"],
                        "last_signer": entry["last_signer"],
                    }
                )
        return sorted(result, key=lambda item: (item["seq"], item["kind"], item["field"]))

    def dataset(self):
        """Builds a Dataset whose rows can be filtered and de-duplicated."""
        data = Dataset(headers=self.columns)
        for row in self.rows():
            data.append(tuple(row["values"]), tags=row["tags"])
        return data

    def export_rows(self, tag=None):
        """Returns ``(row_id, values)`` for the first physical row of each value."""
        seen = set()
        result = []
        for row in self.rows():
            if tag is not None and tag not in row["tags"]:
                continue
            value = tuple(row["values"])
            if value in seen:
                continue
            seen.add(value)
            result.append((row["row"], value))
        return result

    def export(self, tag=None):
        """Filters by tag, then keeps the first row of each distinct value."""
        data = self.dataset()
        if tag is not None:
            data = data.filter(tag)
        data.remove_duplicates()
        return data

    def first(self, tag=None):
        """Returns the first exported row, or ``None`` for an empty export."""
        data = self.export(tag)
        return data[0] if data else None

    def first_row(self, tag=None):
        """Returns the physical row supplying the first exported row."""
        rows = self.export_rows(tag)
        return None if not rows else rows[0][0]

    def essential_rows(self):
        """Returns the minimal rows needed to reproduce every export.

        The comparison keeps the physical row that supplies each exported
        value, so dropping a row cannot silently change which original row is
        the first item of a route.
        """
        essential = []
        baseline = {tag: self.export_rows(tag) for tag in self.exports}
        for row_id in self._order:
            copy = self._copy_without(row_id)
            if any(copy.export_rows(tag) != baseline[tag] for tag in self.exports):
                essential.append(row_id)
        return essential

    def _copy_without(self, removed):
        rows = []
        row_ids = []
        for row in self.rows():
            if row["row"] == removed:
                continue
            rows.append((row["values"], row["tags"]))
            row_ids.append(row["row"])
        copy = TransferTable(rows, self.columns, row_ids=row_ids, exports=self.exports)
        for coordinate, cell in self._cells.items():
            if coordinate[1] == removed:
                continue
            target = copy._cell(coordinate, self._base(coordinate))
            for entry in cell.entries:
                if entry.active:
                    target.sign(entry.seq, entry.ticket, entry.value)
        return copy

    def audit(self):
        """Returns a serialisable review of the current hot-table state."""
        essential = self.essential_rows()
        rows = []
        for row in self.rows():
            rows.append(
                {
                    "row": row["row"],
                    "values": list(row["values"]),
                    "tags": list(row["tags"]),
                    "essential": row["row"] in essential,
                    "history": self.history(row["row"]),
                }
            )
        exports = {}
        for tag in self.exports:
            export_rows = self.export_rows(tag)
            exports[str(tag)] = {
                "first_row": None if not export_rows else export_rows[0][0],
                "rows": [
                    {"row": row_id, "values": list(value)}
                    for row_id, value in export_rows
                ],
            }
        return {
            "columns": list(self.columns),
            "approvals": [
                {
                    "ticket": approval.id,
                    "seq": approval.seq,
                    "status": approval.status,
                    "conflicts": sorted(approval.conflicts),
                    "changes": [
                        {
                            "kind": kind,
                            "row": row_id,
                            "field": name,
                            "value": value,
                        }
                        for (kind, row_id, name), value in approval.changes.items()
                    ],
                }
                for approval in self.approvals
            ],
            "rows": rows,
            "essential_rows": essential,
            "exports": exports,
        }
