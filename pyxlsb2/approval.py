from .richtext import evaluate_runs


class ApprovalLedger(object):
    """Registry of reviewed strike-through cells for one workbook.

    Registrations snapshot the actual rich text runs at review time, so a
    later font correction is replayed from the evidence alone. Worksheet
    parts are never reopened, which keeps unregistered sheets and cells (for
    example a C7 that has not arrived yet) out of every receipt.

    The ledger is scoped to a single workbook, so correcting a font index
    here cannot invalidate the same font number in another workbook.
    """

    def __init__(self, workbook, workbook_version=None):
        self._workbook = workbook
        self.workbook_version = workbook_version
        self._approved_fonts = set(workbook.get_strike_fonts())
        self._entries = {}

    def _key(self, sheet_name, address):
        return (self.workbook_version, sheet_name, address)

    @property
    def approved_fonts(self):
        return frozenset(self._approved_fonts)

    def register(self, cell):
        """Register a cell and snapshot its shared string or inline evidence."""
        audit = cell.audit_lookup()
        if audit is None:
            raise ValueError('only text cells can be registered')

        entry = {
            'workbook_version': self.workbook_version,
            'sheet': audit['sheet'],
            'address': audit['address'],
            'sst_index': audit['sst_index'],
            'display': audit['display'],
            'runs': tuple(audit['runs']),
            'lookup': audit['lookup'],
            'removed_ranges': tuple(audit['removed_ranges']),
            'verifiable': audit['verifiable'],
        }
        self._entries[self._key(entry['sheet'], entry['address'])] = entry
        return dict(entry)

    def get_entry(self, sheet_name, address):
        """Echo a registered entry once, keyed by version, sheet and address."""
        entry = self._entries.get(self._key(sheet_name, address))
        return dict(entry) if entry is not None else None

    def registered_entries(self):
        return [dict(entry) for entry in self._entries.values()]

    def correct_strike_fonts(self, updated_fonts):
        """Replace the approved strike-through fonts and replay the evidence.

        Args:
            updated_fonts: The new approved font index set.

        Returns:
            list(dict): Change receipts for registered cells whose lookup
            value changed. Unregistered cells produce no receipt and no
            worksheet content is read.
        """
        updated = set(updated_fonts)
        receipts = []
        for entry in self._entries.values():
            previous_lookup = entry['lookup']
            previous_ranges = entry['removed_ranges']

            lookup, ranges, verifiable = evaluate_runs(
                entry['display'], entry['runs'], updated)

            if not verifiable:
                continue
            if lookup == previous_lookup and ranges == previous_ranges:
                continue

            receipts.append({
                'workbook_version': self.workbook_version,
                'sheet': entry['sheet'],
                'address': entry['address'],
                'sst_index': entry['sst_index'],
                'display': entry['display'],
                'previous_lookup': previous_lookup,
                'updated_lookup': lookup,
                'previous_ranges': tuple(previous_ranges),
                'updated_ranges': tuple(ranges),
            })

            entry['lookup'] = lookup
            entry['removed_ranges'] = tuple(ranges)

        self._approved_fonts = updated
        self._workbook.set_strike_fonts(updated)
        return receipts
