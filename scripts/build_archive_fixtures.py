#!/usr/bin/env python3
"""Generate GSB1109-PERSONAL-59411 archive-check fixtures with odmlib.

Produces, under ``tests/data/archive_check/``:

* ``template_archive.xml`` / ``template_archive.json`` -- ODM 1.3.2 metadata
  template: visits VE.V1/VE.V2, repeating form F.MIN with STATUS/TYPE items,
  F.FOLLOW with FOLLOW_SIGNED, ConditionDefs carrying the whitelisted structured
  AST in ``FormalExpression Context="archive-rule-ast"``, and the
  ``CollectionExceptionConditionOID`` wiring for C.FOLLOW.EXC.R1;
* ``records_*.xml`` / ``records_*.json`` -- the same manual record documents in
  ODM XML and ODM JSON (byte-for-byte logical twins);
* ``catalog_*.xml`` -- XML twins of the hand-authored JSON catalogs.

Run from the repository root:

    PYTHONPATH=. .venv/bin/python scripts/build_archive_fixtures.py
"""

from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import odmlib.odm_1_3_2.model as M  # noqa: E402
from odmlib.archive_check.catalog import catalog_to_xml_string, load_catalog  # noqa: E402

FIXTURE_DIR = os.path.join(ROOT, "tests", "data", "archive_check")

STUDY_OID = "ST.GSB59411"
MDV_OID = "MDV.ARCHIVE.1"
CREATED = "2026-12-04T09:00:00"


def write_pair(root: M.ODM, basename: str) -> None:
    xml_path = os.path.join(FIXTURE_DIR, basename + ".xml")
    json_path = os.path.join(FIXTURE_DIR, basename + ".json")
    with open(xml_path, "w", encoding="utf-8") as handle:
        handle.write(root.to_xml_string(xml_declaration=True))
    root.write_json(json_path)
    print(f"wrote {os.path.relpath(xml_path, ROOT)} and {os.path.relpath(json_path, ROOT)}")


def ast(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def build_template() -> M.ODM:
    status_item = M.ItemDef(OID="I.MIN.STATUS", Name="STATUS", DataType="text")
    type_item = M.ItemDef(OID="I.MIN.TYPE", Name="TYPE", DataType="text")
    signed_item = M.ItemDef(OID="I.FOLLOW.SIGNED", Name="FOLLOW_SIGNED", DataType="text")

    min_group = M.ItemGroupDef(
        OID="IG.MIN",
        Name="MIN",
        Repeating="Yes",
        ItemRef=[
            M.ItemRef(ItemOID="I.MIN.STATUS", Mandatory="Yes", KeySequence=1),
            M.ItemRef(ItemOID="I.MIN.TYPE", Mandatory="No", KeySequence=2),
        ],
    )
    follow_group = M.ItemGroupDef(
        OID="IG.FOLLOW",
        Name="FOLLOW",
        Repeating="No",
        ItemRef=[M.ItemRef(ItemOID="I.FOLLOW.SIGNED", Mandatory="Yes", KeySequence=1)],
    )

    min_form = M.FormDef(
        OID="F.MIN",
        Name="最小重复表单",
        Repeating="Yes",
        ItemGroupRef=[M.ItemGroupRef(ItemGroupOID="IG.MIN", Mandatory="Yes")],
    )
    follow_form = M.FormDef(
        OID="F.FOLLOW",
        Name="后项附加表单",
        Repeating="No",
        ItemGroupRef=[M.ItemGroupRef(ItemGroupOID="IG.FOLLOW", Mandatory="Yes")],
    )

    event_v1 = M.StudyEventDef(
        OID="VE.V1",
        Name="访视 V1（新一轮归档）",
        Repeating="No",
        Type="Scheduled",
        FormRef=[
            M.FormRef(FormOID="F.MIN", OrderNumber=1, Mandatory="Yes"),
            M.FormRef(
                FormOID="F.FOLLOW",
                OrderNumber=2,
                Mandatory="Yes",
                CollectionExceptionConditionOID="C.FOLLOW.EXC.R1",
            ),
        ],
    )
    event_v2 = M.StudyEventDef(
        OID="VE.V2",
        Name="访视 V2（复用重复号与条件 OID）",
        Repeating="No",
        Type="Scheduled",
        FormRef=[M.FormRef(FormOID="F.MIN", OrderNumber=1, Mandatory="Yes")],
    )

    both_complete_batch = {
        "and": [
            {"eq": {"field": "STATUS", "value": "complete"}},
            {"eq": {"field": "TYPE", "value": "batch"}},
        ]
    }
    conditions = [
        M.ConditionDef(
            OID="C.MIN.COMPLETE_BATCH",
            Name="同一实际实例同时 STATUS=complete 且 TYPE=batch",
            FormalExpression=[
                M.FormalExpression(Context="archive-rule-ast", _content=ast(both_complete_batch))
            ],
        ),
        M.ConditionDef(
            OID="C.FOLLOW.EXC.R1",
            Name="豁免：F.MIN r1 两个相等同时成立",
            FormalExpression=[
                M.FormalExpression(Context="archive-rule-ast", _content=ast(both_complete_batch))
            ],
        ),
        M.ConditionDef(
            OID="C.FOLLOW.SIGNED",
            Name="后项表单已签署",
            FormalExpression=[
                M.FormalExpression(
                    Context="archive-rule-ast",
                    _content=ast({"eq": {"field": "FOLLOW_SIGNED", "value": "yes"}}),
                )
            ],
        ),
        M.ConditionDef(
            OID="C.NULL.TYPE.R1",
            Name="r1 TYPE 显式为空",
            FormalExpression=[
                M.FormalExpression(Context="archive-rule-ast", _content=ast({"is_null": {"field": "TYPE"}}))
            ],
        ),
        M.ConditionDef(
            OID="C.BAD.RAW",
            Name="未受支持的任意字符串表达式（不得执行）",
            FormalExpression=[
                M.FormalExpression(
                    Context="Python 3.7",
                    _content="__import__('os').system('echo archive-rule-should-never-run')",
                )
            ],
        ),
        M.ConditionDef(
            OID="C.MIN.TEXTGRAMMAR",
            Name="受限文本语法规则示例（安全解析）",
            FormalExpression=[
                M.FormalExpression(
                    Context="archive-safe-text",
                    _content="STATUS == 'complete' AND TYPE == 'batch'",
                )
            ],
        ),
    ]

    mdv = M.MetaDataVersion(
        OID=MDV_OID,
        Name="GSB59411 档案核查模板",
        Protocol=M.Protocol(
            StudyEventRef=[
                M.StudyEventRef(StudyEventOID="VE.V1", OrderNumber=1, Mandatory="Yes"),
                M.StudyEventRef(StudyEventOID="VE.V2", OrderNumber=2, Mandatory="Yes"),
            ]
        ),
        StudyEventDef=[event_v1, event_v2],
        FormDef=[min_form, follow_form],
        ItemGroupDef=[min_group, follow_group],
        ItemDef=[status_item, type_item, signed_item],
        ConditionDef=conditions,
    )
    study = M.Study(OID=STUDY_OID, MetaDataVersion=[mdv])
    return M.ODM(
        FileOID="ODM.TEMPLATE.ARCHIVE.59411",
        FileType="Snapshot",
        CreationDateTime=CREATED,
        ODMVersion="1.3.2",
        Study=[study],
    )


def item(item_oid: str, value=None, is_null: Optional[str] = None) -> M.ItemData:
    kwargs = {"ItemOID": item_oid}
    if is_null is not None:
        kwargs["IsNull"] = is_null
    elif value is not None:
        kwargs["Value"] = value
    return M.ItemData(**kwargs)


def form_data(form_oid: str, repeat: str, items: list[M.ItemData], group_oid: str = "IG.MIN") -> M.FormData:
    return M.FormData(
        FormOID=form_oid,
        FormRepeatKey=str(repeat),
        ItemGroupData=[M.ItemGroupData(ItemGroupOID=group_oid, ItemData=items)],
    )


def event_data(visit: str, forms: list[M.FormData]) -> M.StudyEventData:
    return M.StudyEventData(StudyEventOID=visit, FormData=forms)


def record_document(basename: str, events: list[M.StudyEventData], file_oid: str) -> M.ODM:
    clinical = M.ClinicalData(
        StudyOID=STUDY_OID,
        MetaDataVersionOID=MDV_OID,
        SubjectData=[M.SubjectData(SubjectKey="SUBJ.59411", StudyEventData=events)],
    )
    return M.ODM(
        FileOID=file_oid,
        FileType="Transactional",
        CreationDateTime=CREATED,
        ODMVersion="1.3.2",
        ClinicalData=[clinical],
    )


def build_records() -> None:
    # Base manual record for V1: r1 has STATUS=complete but TYPE never submitted;
    # r2 has TYPE=batch but STATUS explicitly empty string; F.FOLLOW signed=yes.
    v1_base = event_data(
        "VE.V1",
        [
            form_data("F.MIN", "1", [item("I.MIN.STATUS", "complete")]),
            form_data(
                "F.MIN",
                "2",
                [item("I.MIN.TYPE", "batch"), item("I.MIN.STATUS", "")],
            ),
            form_data(
                "F.FOLLOW",
                "1",
                [item("I.FOLLOW.SIGNED", "yes")],
                group_oid="IG.FOLLOW",
            ),
        ],
    )
    write_pair(record_document("records_min_v1", [v1_base], "ODM.REC.MIN.V1"), "records_min_v1")

    # Another visit reusing repeat numbers 1/2 and the same condition OID,
    # with data that does NOT satisfy the conjunction in any instance.
    v2 = event_data(
        "VE.V2",
        [
            form_data(
                "F.MIN",
                "1",
                [item("I.MIN.STATUS", "complete"), item("I.MIN.TYPE", "paper")],
            ),
            form_data(
                "F.MIN",
                "2",
                [item("I.MIN.TYPE", "batch"), item("I.MIN.STATUS", "draft")],
            ),
        ],
    )
    write_pair(record_document("records_visit2", [v2], "ODM.REC.MIN.V2"), "records_visit2")

    # Correction 1: supplement r1 TYPE=batch (triple-scoped column replacement).
    rev_r1_batch = event_data(
        "VE.V1",
        [form_data("F.MIN", "1", [item("I.MIN.TYPE", "batch")])],
    )
    write_pair(
        record_document("rev_r1_type_batch", [rev_r1_batch], "ODM.REV.R1.TYPE.BATCH"),
        "rev_r1_type_batch",
    )

    # Correction 2 (rev2): only correct r2 STATUS; r1 columns untouched.
    rev_r2_status = event_data(
        "VE.V1",
        [form_data("F.MIN", "2", [item("I.MIN.STATUS", "complete")])],
    )
    write_pair(
        record_document("rev_r2_status_complete", [rev_r2_status], "ODM.REV.R2.STATUS"),
        "rev_r2_status_complete",
    )

    # Correction 3: change r1 TYPE to an explicit null (IsNull=Yes).
    rev_r1_null = event_data(
        "VE.V1",
        [form_data("F.MIN", "1", [item("I.MIN.TYPE", is_null="Yes")])],
    )
    write_pair(
        record_document("rev_r1_type_null", [rev_r1_null], "ODM.REV.R1.TYPE.NULL"),
        "rev_r1_type_null",
    )


def build_catalog_xml_twins() -> None:
    for name in ("catalog_main", "catalog_cycle", "catalog_unsupported"):
        json_path = os.path.join(FIXTURE_DIR, name + ".json")
        catalog = load_catalog(json_path)
        xml_text = catalog_to_xml_string(catalog)
        xml_path = os.path.join(FIXTURE_DIR, name + ".xml")
        with open(xml_path, "w", encoding="utf-8") as handle:
            handle.write(xml_text)
        print(f"wrote {os.path.relpath(xml_path, ROOT)}")


def self_check() -> None:
    from odmlib.archive_check import TemplateModel, load_manual_record

    template = TemplateModel.load(os.path.join(FIXTURE_DIR, "template_archive.xml"))
    assert "C.MIN.COMPLETE_BATCH" in template.conditions
    assert template.is_registered_exception("C.FOLLOW.EXC.R1")
    assert not template.conditions["C.BAD.RAW"].expression
    assert template.conditions["C.MIN.TEXTGRAMMAR"].expression is not None
    for basename in ("records_min_v1", "records_visit2", "rev_r1_type_batch",
                     "rev_r2_status_complete", "rev_r1_type_null"):
        xml_rec = load_manual_record(os.path.join(FIXTURE_DIR, basename + ".xml"))
        json_rec = load_manual_record(os.path.join(FIXTURE_DIR, basename + ".json"))
        assert len(xml_rec.rows) == len(json_rec.rows), basename
        for xr, jr in zip(xml_rec.rows, json_rec.rows):
            assert xr.triple == jr.triple, (basename, xr.triple, jr.triple)
            assert set(xr.cells) == set(jr.cells), (basename, xr.triple)
            for key in xr.cells:
                assert xr.cells[key].kind == jr.cells[key].kind, (basename, key)
                assert xr.cells[key].value == jr.cells[key].value, (basename, key)
    print("fixture self-check passed")


def main() -> int:
    os.makedirs(FIXTURE_DIR, exist_ok=True)
    template_root = build_template()
    write_pair(template_root, "template_archive")
    build_records()
    build_catalog_xml_twins()
    self_check()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
