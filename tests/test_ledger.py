#!/usr/bin/env python
"""Tests for approval-aware hot table transfers."""

import unittest

from tablib.ledger import ApprovalConflict, ApprovalState, TransferTable


def build_table():
    return TransferTable(
        [
            (["8"], ["甲"]),
            (["8"], ["乙"]),
            (["9"], ["甲", "乙"]),
        ],
        columns=["price"],
        exports=["甲", "乙"],
    )


class TransferTableTestCase(unittest.TestCase):
    def test_pending_approval_is_not_visible(self):
        table = build_table()
        approval = table.register("A")
        approval.set(3, "price", "8")

        self.assertEqual(table.row(3)["values"], ["9"])

        table.commit("A")
        self.assertEqual(table.row(3)["values"], ["8"])

    def test_commit_order_follows_registration(self):
        table = build_table()
        early = table.register("early")
        late = table.register("late")
        early.set(3, "price", "7")
        late.set(3, "price", "8")

        table.commit("late")
        self.assertEqual(table.row(3)["values"], ["8"])

        table.commit("early")
        self.assertEqual(table.row(3)["values"], ["8"])

    def test_mutually_exclusive_approvals_cannot_coexist(self):
        table = build_table()
        approval_a = table.register("A", conflicts=["B"])
        approval_b = table.register("B", conflicts=["A"])
        approval_a.set(3, "price", "8").clear_tag(1, "甲")
        approval_b.set(3, "price", "8").clear_tag(2, "乙")

        table.commit("A")
        with self.assertRaises(ApprovalConflict):
            table.commit("B")

    def test_each_route_makes_third_row_the_first_eight(self):
        route_a = build_table()
        approval_a = route_a.register("A", conflicts=["B"])
        approval_a.set(3, "price", "8").clear_tag(1, "甲")
        route_a.commit("A")

        route_b = build_table()
        approval_b = route_b.register("B", conflicts=["A"])
        approval_b.set(3, "price", "8").clear_tag(2, "乙")
        route_b.commit("B")

        self.assertEqual(route_a.first_row("甲"), 3)
        self.assertEqual(route_b.first_row("乙"), 3)

    def test_revoke_without_later_signature_restores_third_row(self):
        table = build_table()
        approval = table.register("A")
        approval.set(3, "price", "8").clear_tag(1, "甲")
        table.commit("A")
        table.revoke("A")

        self.assertEqual(table.row(3)["values"], ["9"])
        self.assertEqual(table.row(1)["tags"], ["甲"])
        self.assertEqual(table.first_row("甲"), 1)

    def test_later_equal_signature_survives_revoke_of_earlier_approval(self):
        table = build_table()
        approval_a = table.register("A")
        approval_a.set(3, "price", "8").clear_tag(1, "甲")
        table.commit("A")

        approval_c = table.register("C")
        approval_c.set(3, "price", "8")
        table.commit("C")

        table.revoke("A")

        self.assertEqual(table.row(3)["values"], ["8"])
        self.assertEqual(table.row(1)["tags"], ["甲"])
        self.assertEqual(
            [
                (item["ticket"], item["seq"], item["value"], item["active"], item["last_signer"])
                for item in table.history(3)
            ],
            [
                ("A", 1, "8", False, False),
                ("C", 2, "8", True, True),
            ],
        )

    def test_revoke_before_commit_is_rejected(self):
        table = build_table()
        approval = table.register("A")
        with self.assertRaises(ApprovalState):
            table.revoke(approval)

    def test_alternate_route_does_not_include_earlier_route(self):
        table = build_table()
        approval_b = table.register("B")
        approval_b.set(3, "price", "8").clear_tag(2, "乙")
        table.commit("B")

        self.assertEqual(table.row(1)["tags"], ["甲"])
        self.assertEqual(table.row(2)["tags"], [])
        self.assertEqual(table.first_row("甲"), 1)
        self.assertEqual(table.first_row("乙"), 3)

    def test_exports_use_tablib_filter_and_remove_duplicates(self):
        table = build_table()
        data = table.export("甲")

        self.assertEqual(data.headers, ["price"])
        self.assertEqual(list(data), [("8",), ("9",)])
        self.assertEqual(table.first("乙"), ("8",))

    def test_essential_rows_track_each_route(self):
        table = build_table()
        self.assertEqual(table.essential_rows(), [1, 2, 3])

        approval = table.register("A")
        approval.set(3, "price", "8").clear_tag(1, "甲")
        table.commit("A")
        self.assertEqual(table.essential_rows(), [2, 3])

        route_b = build_table()
        approval_b = route_b.register("B")
        approval_b.set(3, "price", "8").clear_tag(2, "乙")
        route_b.commit("B")
        self.assertEqual(route_b.essential_rows(), [1, 3])

    def test_audit_records_history_and_route_fields(self):
        table = build_table()
        approval = table.register("A")
        approval.set(3, "price", "8").clear_tag(1, "甲")
        table.commit("A")

        audit = table.audit()
        self.assertEqual(audit["essential_rows"], [2, 3])
        self.assertEqual(audit["exports"]["甲"]["first_row"], 3)
        self.assertEqual(audit["exports"]["乙"]["first_row"], 2)
        self.assertEqual(
            audit["exports"]["甲"]["rows"],
            [{"row": 3, "values": ["8"]}],
        )
        self.assertEqual(
            [(item["ticket"], item["status"]) for item in audit["approvals"]],
            [("A", "applied")],
        )

    def test_same_value_resign_is_visible_after_revoke(self):
        table = build_table()
        approval_a = table.register("A")
        approval_a.set(3, "price", "8").clear_tag(1, "甲")
        table.commit("A")
        approval_c = table.register("C")
        approval_c.set(3, "price", "8")
        table.commit("C")
        table.revoke("A")

        audit = table.audit()
        self.assertEqual(audit["exports"]["甲"]["first_row"], 1)
        self.assertFalse(next(row for row in audit["rows"] if row["row"] == 3)["essential"])
        self.assertEqual(
            [
                (item["ticket"], item["active"], item["last_signer"])
                for item in table.history(3)
            ],
            [("A", False, False), ("C", True, True)],
        )
        self.assertEqual(
            [(item["ticket"], item["status"]) for item in audit["approvals"]],
            [("A", "revoked"), ("C", "applied")],
        )


if __name__ == "__main__":
    unittest.main()
