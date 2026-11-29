"""
Reconciliation of decimal amounts stored by older batches.

On SQLite ``DecimalField`` values are stored as text, so filtering, summing
and ordering must not go through float64.  These tests use amounts whose
cent values still fit in a signed 64-bit integer, while their sums may
exceed it.
"""

from decimal import Decimal

import pytest

from tests.testmodels import DecimalLedgerEntry
from tortoise.functions import Sum

AMOUNT_HIGH = Decimal("92233720368547758.07")
AMOUNT_LOW = Decimal("92233720368547758.06")

# Two posted batches per warehouse: the first two entries are the old batch,
# the reversal (negative) arrives in the new batch.  A pending entry must
# never make it into the report.
LEDGER_ROWS = [
    (1, "warehouse_a", "posted", AMOUNT_HIGH),
    (1, "warehouse_a", "posted", AMOUNT_HIGH),
    (2, "warehouse_a", "posted", -AMOUNT_LOW),
    (1, "warehouse_b", "posted", AMOUNT_HIGH),
    (1, "warehouse_b", "posted", AMOUNT_LOW),
    (2, "warehouse_b", "posted", -AMOUNT_LOW),
    (3, "warehouse_a", "pending", Decimal("1.00")),
]


async def _seed(rows=LEDGER_ROWS):
    for batch, warehouse, status, amount in rows:
        await DecimalLedgerEntry.create(
            batch=batch, warehouse=warehouse, status=status, amount=amount
        )


def _posted_entries():
    return DecimalLedgerEntry.filter(batch__gte=1, batch__lte=2, status="posted")


async def _net_report():
    return (
        await _posted_entries()
        .annotate(net=Sum("amount"))
        .group_by("warehouse")
        .order_by("-net")
        .values("warehouse", "net")
    )


@pytest.mark.asyncio
async def test_detail_amount_threshold_filter(db):
    await _seed()
    rows = (
        await _posted_entries()
        .filter(amount__gt=AMOUNT_LOW)
        .order_by("warehouse", "id")
        .values("warehouse", "amount")
    )
    # the threshold distinguishes the two positive amounts exactly
    assert rows == [
        {"warehouse": "warehouse_a", "amount": AMOUNT_HIGH},
        {"warehouse": "warehouse_a", "amount": AMOUNT_HIGH},
        {"warehouse": "warehouse_b", "amount": AMOUNT_HIGH},
    ]


@pytest.mark.asyncio
async def test_net_sum_order_and_projection(db):
    await _seed()
    rows = await _net_report()
    # posted negatives take part in the sum; nets sort exactly, descending
    assert rows == [
        {"warehouse": "warehouse_a", "net": Decimal("92233720368547758.08")},
        {"warehouse": "warehouse_b", "net": AMOUNT_HIGH},
    ]
    for row in rows:
        assert isinstance(row["net"], Decimal)
        assert row["net"].as_tuple().exponent == -2


@pytest.mark.asyncio
async def test_net_filter(db):
    await _seed()
    rows = (
        await _posted_entries()
        .annotate(net=Sum("amount"))
        .group_by("warehouse")
        .filter(net__gt=AMOUNT_HIGH)
        .values("warehouse", "net")
    )
    assert rows == [{"warehouse": "warehouse_a", "net": Decimal("92233720368547758.08")}]


@pytest.mark.asyncio
async def test_corrected_reversal_balances_nets(db):
    await _seed()
    # correct warehouse_a's reversal from -AMOUNT_LOW to -AMOUNT_HIGH
    await DecimalLedgerEntry.filter(batch=2, warehouse="warehouse_a", status="posted").update(
        amount=-AMOUNT_HIGH
    )
    rows = await _net_report()
    assert sorted(rows, key=lambda row: row["warehouse"]) == [
        {"warehouse": "warehouse_a", "net": AMOUNT_HIGH},
        {"warehouse": "warehouse_b", "net": AMOUNT_HIGH},
    ]
    rows = (
        await _posted_entries()
        .annotate(net=Sum("amount"))
        .group_by("warehouse")
        .filter(net__gt=AMOUNT_HIGH)
        .values("warehouse", "net")
    )
    assert rows == []


@pytest.mark.asyncio
async def test_insertion_order_does_not_change_report(db):
    await _seed()
    report_forward = await _net_report()
    await DecimalLedgerEntry.all().delete()
    await _seed(rows=list(reversed(LEDGER_ROWS)))
    report_reversed = await _net_report()
    assert report_forward == report_reversed
