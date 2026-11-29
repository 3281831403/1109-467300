import asyncio
import os
from unittest import TestCase

from piccolo.columns import Integer, Varchar
from piccolo.engine.sqlite import SQLiteEngine
from piccolo.query import (
    ImportAuditTable,
    ImportColumnMapping,
    ImportStatus,
)
from piccolo.query.methods import import_ as import_module
from piccolo.table import Table
from tests.base import sqlite_only

DB_PATH = "test_import_raw.sqlite"
ENGINE = SQLiteEngine(path=DB_PATH)


class Inventory(Table, db=ENGINE):
    sku = Varchar(unique=True)
    revision = Integer()
    quantity = Integer(null=True)
    source = Varchar(null=True, default="待复核")


class InventoryAudit(Table, db=ENGINE):
    source_line = Integer()
    inventory_id = Integer(null=True)
    status = Varchar()
    conflict_fields = Varchar(null=True)
    revision = Integer(null=True)
    quantity = Integer(null=True)
    source = Varchar(null=True)


class Reconciliation(Table, db=ENGINE):
    note = Varchar()


def mapping():
    return ImportColumnMapping(
        key_column="sku",
        revision_column="revision",
        source_line_column="source_line",
        business_columns=["quantity", "source"],
        quantity_column="quantity",
        source_column="source",
    )


def audit_table():
    return ImportAuditTable(
        table=InventoryAudit,
        source_line_column="source_line",
        primary_key_column="inventory_id",
        status_column="status",
        conflict_fields_column="conflict_fields",
        revision_column="revision",
        quantity_column="quantity",
        source_column="source",
    )


SCENARIO = [
    {"source_line": 101, "sku": "A", "revision": 7, "quantity": 11},
    {"source_line": 102, "sku": "B", "revision": 1, "quantity": 3},
    {"source_line": 103, "sku": "A", "revision": 8, "source": None},
    {"source_line": 104, "sku": "A", "revision": 9, "quantity": 12},
    {"source_line": 105, "sku": "A", "revision": 8, "source": "迟到"},
    {"source_line": 106, "sku": "B", "revision": 1, "quantity": 3},
    {"source_line": 107, "sku": "A", "revision": 9, "source": None},
    {"source_line": 108, "sku": "B", "revision": 1, "source": None},
]


@sqlite_only
class TestImportRaw(TestCase):
    def setUp(self):
        if os.path.exists(DB_PATH):
            os.unlink(DB_PATH)
        asyncio.run(self._setup())

    async def _setup(self):
        await Inventory.create_table().run()
        await InventoryAudit.create_table().run()
        # Shenzhen A already exists: primary key 40, revision 6, 10 items,
        # source 人工. B doesn't exist yet.
        await ENGINE._run_in_new_connection(
            'INSERT INTO inventory (id, sku, revision, quantity, "source") '
            "VALUES (40, 'A', 6, 10, '人工')"
        )

    def tearDown(self):
        for table in (InventoryAudit, Inventory):
            asyncio.run(table.alter().drop_table().run())
        if os.path.exists(DB_PATH):
            os.unlink(DB_PATH)

    def test_scenario(self):
        receipts = asyncio.run(
            Inventory.insert()
            .import_raw(SCENARIO, mapping=mapping(), audit_table=audit_table())
            .run()
        )

        statuses = {
            receipt.source_line: receipt.status for receipt in receipts
        }
        self.assertEqual(
            statuses,
            {
                101: ImportStatus.updated,
                102: ImportStatus.inserted,
                103: ImportStatus.updated,
                104: ImportStatus.updated,
                105: ImportStatus.late,
                106: ImportStatus.duplicate,
                107: ImportStatus.duplicate,
                108: ImportStatus.conflict,
            },
        )

        by_line = {receipt.source_line: receipt for receipt in receipts}

        # Every A receipt points at primary key 40.
        self.assertTrue(
            all(by_line[line].primary_key == 40 for line in (101, 103, 104))
        )
        self.assertTrue(
            all(by_line[line].primary_key == 40 for line in (105, 107))
        )

        self.assertEqual(
            (
                by_line[101].revision,
                by_line[101].quantity,
                by_line[101].source,
            ),
            (7, 11, "人工"),
        )
        self.assertEqual(
            (
                by_line[103].revision,
                by_line[103].quantity,
                by_line[103].source,
            ),
            (8, 11, None),
        )
        self.assertEqual(
            (
                by_line[104].revision,
                by_line[104].quantity,
                by_line[104].source,
            ),
            (9, 12, None),
        )

        # B's three receipts share one allocated primary key, and keep the
        # column default source.
        b_pk = by_line[102].primary_key
        self.assertIsNotNone(b_pk)
        self.assertNotEqual(b_pk, 40)
        for line in (102, 106, 108):
            self.assertEqual(by_line[line].primary_key, b_pk)
            self.assertEqual(by_line[line].source, "待复核")
        self.assertEqual(by_line[108].conflict_fields, ["source"])

        # Final inventory state.
        inventory = asyncio.run(Inventory.select().run())
        self.assertEqual(
            inventory,
            [
                {
                    "id": 40,
                    "sku": "A",
                    "revision": 9,
                    "quantity": 12,
                    "source": None,
                },
                {
                    "id": b_pk,
                    "sku": "B",
                    "revision": 1,
                    "quantity": 3,
                    "source": "待复核",
                },
            ],
        )

        audit = asyncio.run(InventoryAudit.select().run())
        self.assertEqual(len(audit), 8)
        conflict_audit = next(
            row for row in audit if row["source_line"] == 108
        )
        self.assertEqual(conflict_audit["status"], "conflict")
        self.assertEqual(conflict_audit["conflict_fields"], "source")
        self.assertEqual(conflict_audit["inventory_id"], b_pk)

    def test_defaults_and_explicit_null(self):
        rows = [
            # First insert with no business columns at all -> table defaults.
            {"source_line": 1, "sku": "C", "revision": 1},
            # Explicit NULL overwrites the default source.
            {
                "source_line": 2,
                "sku": "C",
                "revision": 2,
                "source": None,
            },
            # Omitting source keeps the now NULL value.
            {"source_line": 3, "sku": "C", "revision": 3, "quantity": 99},
        ]
        receipts = asyncio.run(
            Inventory.insert().import_raw(rows, mapping=mapping()).run()
        )
        by_line = {receipt.source_line: receipt for receipt in receipts}

        self.assertEqual(by_line[1].status, ImportStatus.inserted)
        self.assertEqual(by_line[1].source, "待复核")
        # Omitted quantity gets the table defined Integer default (0).
        self.assertEqual(by_line[1].quantity, 0)

        self.assertEqual(by_line[2].source, None)
        # Omitted source is preserved, omitted quantity is preserved.
        self.assertEqual(by_line[3].source, None)
        self.assertEqual(by_line[3].quantity, 99)

        stored = asyncio.run(
            Inventory.select().where(Inventory.sku == "C").run()
        )
        self.assertEqual(
            stored,
            [
                {
                    "id": by_line[3].primary_key,
                    "sku": "C",
                    "revision": 3,
                    "quantity": 99,
                    "source": None,
                }
            ],
        )

    def test_equal_revision_null_equality(self):
        # Both sides NULL is considered equal, so this is a duplicate.
        rows = [
            {"source_line": 1, "sku": "D", "revision": 1, "source": None},
            {"source_line": 2, "sku": "D", "revision": 1, "source": None},
        ]
        receipts = asyncio.run(
            Inventory.insert().import_raw(rows, mapping=mapping()).run()
        )
        self.assertEqual(
            [receipt.status for receipt in receipts],
            [ImportStatus.inserted, ImportStatus.duplicate],
        )

    def test_batching_keeps_source_order(self):
        original = import_module.MAX_FLUSH_SIZE
        import_module.MAX_FLUSH_SIZE = 5
        try:
            rows = []
            line = 1
            for revision in range(1, 21):
                rows.append(
                    {
                        "source_line": line,
                        "sku": "X",
                        "revision": revision,
                        "quantity": revision,
                    }
                )
                line += 1
                rows.append(
                    {
                        "source_line": line,
                        "sku": f"K{revision}",
                        "revision": 1,
                        "quantity": revision,
                    }
                )
                line += 1

            receipts = asyncio.run(
                Inventory.insert().import_raw(rows, mapping=mapping()).run()
            )

            x = [
                receipt for receipt in receipts if receipt.source_line % 2 == 1
            ]
            self.assertTrue(
                all(receipt.primary_key == x[0].primary_key for receipt in x)
            )
            last = receipts[-2]
            self.assertEqual((last.revision, last.quantity), (20, 20))

            stored = asyncio.run(
                Inventory.select().where(Inventory.sku == "X").run()
            )
            self.assertEqual(stored[0]["revision"], 20)
            self.assertEqual(stored[0]["quantity"], 20)
        finally:
            import_module.MAX_FLUSH_SIZE = original

    def test_rollback_within_caller_transaction(self):
        async def scenario():
            await Reconciliation.create_table().run()
            async with ENGINE.transaction():
                await Reconciliation.insert(
                    Reconciliation(note="retained")
                ).run()

                rows = [
                    {
                        "source_line": 1,
                        "sku": "P",
                        "revision": 1,
                        "quantity": 5,
                    },
                    {
                        "source_line": 2,
                        "sku": "P",
                        "revision": 2,
                        "quantity": 6,
                    },
                ]
                await Inventory.insert().import_raw(
                    rows, mapping=mapping(), audit_table=audit_table()
                ).run()

                # Force a failure in a later flush of a second import call.
                original = import_module.MAX_FLUSH_SIZE
                import_module.MAX_FLUSH_SIZE = 1

                class FailingConnection:
                    def __init__(self, inner):
                        self.inner = inner
                        self.audit_inserts = 0

                    def execute(self, sql, args=()):
                        if (
                            "inventory_audit" in sql
                            and sql.lstrip().startswith("INSERT")
                        ):
                            self.audit_inserts += 1
                            if self.audit_inserts == 2:
                                raise RuntimeError("boom")
                        return self.inner.execute(sql, args)

                    def __getattr__(self, name):
                        return getattr(self.inner, name)

                connection = ENGINE.current_transaction.get().connection
                ENGINE.current_transaction.get().connection = (
                    FailingConnection(connection)
                )
                try:
                    with self.assertRaises(RuntimeError):
                        await Inventory.insert().import_raw(
                            [
                                {
                                    "source_line": i,
                                    "sku": f"S{i}",
                                    "revision": 1,
                                    "quantity": i,
                                }
                                for i in range(1, 5)
                            ],
                            mapping=mapping(),
                            audit_table=audit_table(),
                        ).run()
                finally:
                    ENGINE.current_transaction.get().connection = connection
                    import_module.MAX_FLUSH_SIZE = original

            reconciliation = await Reconciliation.select().run()
            inventory = await Inventory.select().run()
            audit = await InventoryAudit.select().run()
            return reconciliation, inventory, audit

        reconciliation, inventory, audit = asyncio.run(scenario())

        # The caller's earlier write survives; the failed batch doesn't.
        self.assertEqual(reconciliation, [{"id": 1, "note": "retained"}])
        imported = [row["sku"] for row in inventory if row["sku"] != "A"]
        self.assertEqual(imported, ["P"])
        self.assertEqual([row["source_line"] for row in audit], [1, 2])
        asyncio.run(Reconciliation.alter().drop_table().run())

    def test_instance_insert_still_works(self):
        asyncio.run(
            Inventory.insert(
                Inventory(sku="Z", revision=1, quantity=1, source="manual")
            ).run()
        )
        rows = asyncio.run(
            Inventory.select().where(Inventory.sku == "Z").run()
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "manual")
