"""Tests that packaging evidence is read from real parsed X12."""

from unittest.mock import mock_open, patch

from x12.inventory.evidence import Source
from x12.inventory.packing import ApprovedPackaging, CartonSpec
from x12.inventory.quantity import Quantity
from x12.inventory.reconcile import Reconciler
from x12.inventory.segments import (
    quantity_from_segment,
    read_aggregate,
    read_tickets,
)
from x12.parser.context import Context
from x12.parser.parse import parse
from x12.parser.segment import Segment
from x12.schema.schema import Schema, Usage, by_segment


def make_schema():
    x12 = Schema("X12", Usage.REQUIRED)
    x12.add_child("ISA", Usage.REQUIRED, by_segment("ISA"))
    gs = x12.add_child("GS", Usage.REQUIRED, by_segment("GS"))
    st = gs.add_child("ST", Usage.REQUIRED, by_segment("ST"))
    st.add_child("TICKET", Usage.REQUIRED, by_segment("QTY"))
    gs.add_child("GE", Usage.REQUIRED, by_segment("GE"))
    x12.add_child("IEA", Usage.REQUIRED, by_segment("IEA"))
    return x12


def parse_text(text):
    with patch("builtins.open", mock_open(read_data=text)):
        return parse("mocked.x12", make_schema(), Context("~", "*", ":"))


def test_quantity_from_triple_segment():
    segment = Segment(Context("~", "*", ":")).add_elements("QTY*SET*1*2*0")

    quantity, shape = quantity_from_segment(segment)

    assert shape == "triple"
    assert quantity == Quantity(pallets=1, boxes=2, pieces=0)


def test_quantity_from_single_pallet_segment():
    segment = Segment(Context("~", "*", ":")).add_elements("QTY*P*1")

    quantity, shape = quantity_from_segment(segment)

    assert shape == "single"
    assert quantity == Quantity(pallets=1)


def test_unrelated_qty_is_skipped():
    segment = Segment(Context("~", "*", ":")).add_elements("QTY*BAD*xx")

    assert quantity_from_segment(segment) is None


def test_read_tickets_keeps_control_and_segment_positions():
    text = (
        "ISA*00*          *00*          *ZZ*SENDER         *ZZ*RECEIVER       "
        "*261205*1200*U*00401*000000101*0*P*>~\n"
        "GS*PO*SENDER*RECEIVER*20261205*1200*1*X*004010~\n"
        "ST*856*1001~\n"
        "QTY*P*1~\n"
        "REF*PK*OLD~\n"
        "QTY*SET*1*2*0~\n"
        "SE*2*1001~\n"
        "GE*1*1~\n"
        "IEA*1*000000101~\n"
    )
    root = parse_text(text)
    st = root.find_loops("ST", True)[0]

    lodgements = read_tickets(st, ticket_id="T1", factory="F", item="I")

    assert len(lodgements) == 2
    first, second = lodgements
    assert first.ticket.ticket_id == "T1"
    assert first.ticket.quantity == Quantity(pallets=1)
    assert first.ticket.version == "OLD"
    assert first.quantity_source.segment_index == 0
    assert first.quantity_source.segment_id == "QTY"
    assert first.quantity_source.control_number == "1001"
    assert first.quantity_source.elements == ("QTY", "P", "1")
    assert first.quantity_source.document_index == 1
    assert second.ticket.ticket_id == "T1#2"
    assert second.ticket.quantity == Quantity(pallets=1, boxes=2, pieces=0)
    assert second.quantity_source.segment_index == 0
    assert second.quantity_source.elements == ("QTY", "SET", "1", "2", "0")
    assert second.quantity_source.document_index == 3


def test_empty_elements_are_preserved():
    text = (
        "ISA*00~\nGS*PO*S*R*20261205*1200*1*X*004010~\nST*856*1001~\n"
        "QTY*P*1*~\nSE*1*1001~\nGE*1*1~\nIEA*1*1~\n"
    )
    root = parse_text(text)
    st = root.find_loops("ST", True)[0]

    lodgement = read_tickets(
        st, ticket_id="T1", factory="F", item="I", version="V1"
    )[0]

    assert lodgement.quantity_source.elements == ("QTY", "P", "1", "")


def test_read_aggregate_is_group_level_not_per_ticket():
    text = (
        "ISA*00~\nGS*PO*S*R*20261205*1200*1*X*004010~\nST*856*1001~\n"
        "QTY*SETTLE*44~\nSE*1*1001~\nGE*1*1~\nIEA*1*1~\n"
    )
    root = parse_text(text)
    st = root.find_loops("ST", True)[0]

    record = read_aggregate(st, group="G")

    assert record is not None
    assert record.observation.pieces == 44
    assert record.observation.source.segment_id == "QTY"
    assert record.observation.source.control_number == "1001"


def test_ticket_quantity_is_not_read_as_settlement_total():
    text = (
        "ISA*00~\nGS*PO*S*R*20261205*1200*1*X*004010~\nST*856*1001~\n"
        "QTY*SETTLE*1*2*0~\nSE*1*1001~\nGE*1*1~\nIEA*1*1~\n"
    )
    root = parse_text(text)
    st = root.find_loops("ST", True)[0]

    assert read_aggregate(st, group="G") is None


def test_reconcile_from_parsed_segments():
    text = (
        "ISA*00~\nGS*PO*S*R*20261205*1200*1*X*004010~\nST*856*1001~\n"
        "QTY*SET*1*2*0~\nREF*PK*V1~\nSE*1*1001~\nGE*1*1~\nIEA*1*1~\n"
    )
    root = parse_text(text)
    st = root.find_loops("ST", True)[0]

    packaging = ApprovedPackaging()
    packaging.approve("F", "I", "V1", CartonSpec(4, 3), CartonSpec(6, 2))
    lodgement = read_tickets(st, ticket_id="T1", factory="F", item="I")[0]

    resolution = Reconciler(packaging).reconcile([lodgement.ticket])

    answer = resolution.ticket("T1").to_dict()
    assert answer["pieces"] is None
    assert len(resolution.scenarios) == 2
    assert answer["source"]["segment_index"] == 0
    assert answer["source"]["control_numbers"]["st"] == "1001"
    assert answer["source"]["document_index"] == 1
