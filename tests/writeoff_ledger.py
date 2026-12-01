# -----------------------------------------------------------------------------
# writeoff_ledger.py
#
# Archive-side bookkeeping for the write-off feed.  Two semantic styles are
# supported:
#
#   ImmediateLedger -- the legacy style.  Entering a detail's semantic action
#     immediately consumes an archive number and registers a fee.  If the
#     enclosing record later fails, a pre-registered fee can be left dangling
#     and may get attached to the next readable record.
#
#   PendingLedger -- the optional style.  A detail's semantic action only
#     registers a *pending* fee bound to the request number it used.  Fees are
#     committed (consuming an archive number) solely when the whole record
#     closes legally, so business can see which semantic region was actually
#     signed for last.  Records that fail are rolled back and never occupy a
#     committed fee number.
# -----------------------------------------------------------------------------


class ImmediateLedger:
    def __init__(self):
        self.next_archive_no = 1
        self.fees = []
        self.records = []
        self.rejections = []

    def enter_detail(self, record, request, detail):
        archive_no = self.next_archive_no
        self.next_archive_no += 1
        fee = (archive_no, request, detail, record)
        self.fees.append(fee)
        print("IMMEDIATE register fee archive=%s request=%s detail=%s record=%s"
              % (archive_no, request, detail, record))
        return archive_no

    def accept_record(self, record, request, details):
        print("IMMEDIATE accept record=%s request=%s details=%s"
              % (record, request, ','.join(details)))
        self.records.append((record, request, tuple(details)))

    def reject_record(self, record, reason, dropped=None):
        print("IMMEDIATE reject record=%s reason=%s" % (record, reason))
        self.rejections.append((record, reason, tuple(dropped or ())))

    def truncate_record(self, record):
        print("IMMEDIATE truncate record=%s at EOF, pre-registered fees "
              "left dangling=%s" % (record,
                                    [fee for fee in self.fees
                                     if fee[3] == record]))
        self.rejections.append((record, 'truncated at EOF', ()))

    def drop_group_item(self, record, detail, item):
        print("IMMEDIATE drop group item record=%s detail=%s item=%s"
              % (record, detail, item))

    def audit_report(self):
        print("IMMEDIATE audit records=%s" % (self.records,))
        print("IMMEDIATE audit fees=%s" % (self.fees,))
        print("IMMEDIATE audit rejections=%s" % (self.rejections,))


class PendingLedger:
    def __init__(self):
        self.next_archive_no = 1
        self.pending = []
        self.fees = []
        self.records = []
        self.rejections = []
        self.corrections = []

    def enter_detail(self, record, request, detail):
        entry = (record, request, detail)
        self.pending.append(entry)
        print("PENDING register record=%s request=%s detail=%s" % entry)
        return entry

    def rollback_record(self, record):
        kept = [entry for entry in self.pending if entry[0] != record]
        dropped = [entry for entry in self.pending if entry[0] == record]
        self.pending = kept
        for entry in dropped:
            print("PENDING rollback record=%s request=%s detail=%s" % entry)
        return dropped

    def accept_record(self, record, request, details):
        committed = []
        for entry_record, entry_request, detail in self.pending:
            if entry_record != record:
                continue
            archive_no = self.next_archive_no
            self.next_archive_no += 1
            fee = (archive_no, entry_request, detail, record)
            self.fees.append(fee)
            committed.append(fee)
            print("PENDING commit fee archive=%s request=%s detail=%s record=%s"
                  % fee)
        self.pending = [entry for entry in self.pending if entry[0] != record]
        print("PENDING accept record=%s request=%s details=%s"
              % (record, request, ','.join(details)))
        self.records.append((record, request, tuple(details)))
        return committed

    def reject_record(self, record, reason, dropped=None):
        rolled = self.rollback_record(record)
        print("PENDING reject record=%s reason=%s" % (record, reason))
        self.rejections.append((record, reason,
                                tuple(dropped or ())
                                + tuple(entry[2] for entry in rolled)))

    def truncate_record(self, record):
        rolled = self.rollback_record(record)
        print("PENDING truncate record=%s at EOF, pending fees rolled back=%s"
              % (record, [entry[2] for entry in rolled]))
        self.rejections.append((record, 'truncated at EOF',
                                tuple(entry[2] for entry in rolled)))

    def drop_group_item(self, record, detail, item):
        print("PENDING correction drop group item record=%s detail=%s item=%s"
              % (record, detail, item))
        self.corrections.append((record, detail, item))

    def open_pending(self):
        return tuple(self.pending)

    def audit_report(self):
        print("PENDING audit records=%s" % (self.records,))
        print("PENDING audit fees=%s" % (self.fees,))
        print("PENDING audit rejections=%s" % (self.rejections,))
        print("PENDING audit corrections=%s" % (self.corrections,))
