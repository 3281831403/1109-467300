"""Deterministic synthetic study used to exercise the collection audit.

The study encodes the three audit scenarios as an ordered chain of ODM 1.3.2
records (one Snapshot followed by Transactional files linked through
PriorFileOID):

1. A YES answer opens a second form, one field is filled and the form is
   signed/closed; a later correction changes the controlling answer to NO and
   backfills a value into the closed form.
2. A visit is closed and a discontinuation decision is signed; a status row
   arrives late and would satisfy the opening condition today, but no form may
   appear historically because no FormData node ever existed.
3. A later visit reuses the same FormOID and ItemGroupRepeatKey; occurrence
   keys keep its entries separate from the first visit.

The builder writes XML files but never mutates previously written ones.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import odmlib.ns_registry as NS
import odmlib.odm_1_3_2.model as ODM

STUDY_OID = "ST.AUDIT"
MDV_OID = "MDV.AUDIT.1"
EVENT_OID = "EV.VISIT"
SCREEN_FORM = "FM.SCREEN"
FOLLOWUP_FORM = "FM.FOLLOWUP"
SCREEN_GROUP = "IG.SCREEN"
FOLLOWUP_GROUP = "IG.FU"
PREQUYN_ITEM = "IT.PREQUYN"
TERMSTAT_ITEM = "IT.TERMSTAT"
FUDESC_ITEM = "IT.FUDESC"
CONDITION_OID = "CD.FU_HIDDEN_WHEN_NO"
SUBJECT_KEY = "SUBJ.001"
SITE_OID = "LOC.SITE01"
INVESTIGATOR_OID = "USER.INV"
DATA_MANAGER_OID = "USER.DM"
CLOSE_SIGNATURE = "SIG.CLOSE"
ABORT_SIGNATURE = "SIG.ABORT"

ODM_NS_URI = "http://www.cdisc.org/ns/odm/v1.3"


def register_namespaces() -> None:
    """Register the ODM 1.3.2 namespace before serializing generated roots."""
    NS.NamespaceRegistry(prefix="odm", uri=ODM_NS_URI, is_default=True, is_reset=True)
    NS.NamespaceRegistry(prefix="xs", uri="http://www.w3.org/2001/XMLSchema-instance")
    NS.NamespaceRegistry(prefix="xml", uri="http://www.w3.org/XML/1998/namespace")


# --------------------------------------------------------------------------- metadata
def _question(item_oid: str, text: str) -> ODM.Question:
    return ODM.Question(TranslatedText=[ODM.TranslatedText(_content=text, lang="en")])


def _codelist_yn() -> ODM.CodeList:
    def option(coded: str) -> ODM.CodeListItem:
        return ODM.CodeListItem(
            CodedValue=coded,
            Decode=ODM.Decode(
                TranslatedText=[ODM.TranslatedText(_content=coded, lang="en")]
            ),
        )

    return ODM.CodeList(
        OID="CL.YN",
        Name="Yes No",
        DataType="text",
        CodeListItem=[option("YES"), option("NO")],
    )


def _codelist_term_status() -> ODM.CodeList:
    def option(coded: str, label: str) -> ODM.CodeListItem:
        return ODM.CodeListItem(
            CodedValue=coded,
            Decode=ODM.Decode(
                TranslatedText=[ODM.TranslatedText(_content=label, lang="en")]
            ),
        )

    return ODM.CodeList(
        OID="CL.TERMSTAT",
        Name="Termination Status",
        DataType="text",
        CodeListItem=[
            option("ONGOING", "Ongoing"),
            option("DISCONTINUED", "Discontinued"),
        ],
    )


def _build_metadata() -> ODM.MetaDataVersion:
    condition = ODM.ConditionDef(
        OID=CONDITION_OID,
        Name="Follow-up form hidden when prior question is NO",
    )
    condition.Description = ODM.Description(
        TranslatedText=[
            ODM.TranslatedText(
                _content="Collection exception: skip follow-up when IT.PREQUYN is NO",
                lang="en",
            )
        ]
    )
    condition.FormalExpression = [
        ODM.FormalExpression(Context="audit-expression", _content=f"{PREQUYN_ITEM} == 'NO'")
    ]

    screen_group_def = ODM.ItemGroupDef(
        OID=SCREEN_GROUP,
        Name="Screening",
        Repeating="No",
        ItemRef=[
            ODM.ItemRef(ItemOID=PREQUYN_ITEM, OrderNumber=1, Mandatory="Yes"),
            ODM.ItemRef(ItemOID=TERMSTAT_ITEM, OrderNumber=2, Mandatory="No"),
        ],
    )
    followup_group_def = ODM.ItemGroupDef(
        OID=FOLLOWUP_GROUP,
        Name="Follow Up Array",
        Repeating="Yes",
        ItemRef=[
            ODM.ItemRef(
                ItemOID=FUDESC_ITEM,
                OrderNumber=1,
                Mandatory="No",
                CollectionExceptionConditionOID=CONDITION_OID,
            )
        ],
    )

    screen_form_def = ODM.FormDef(
        OID=SCREEN_FORM,
        Name="Screening Form",
        Repeating="No",
        ItemGroupRef=[
            ODM.ItemGroupRef(ItemGroupOID=SCREEN_GROUP, OrderNumber=1, Mandatory="Yes")
        ],
    )
    followup_form_def = ODM.FormDef(
        OID=FOLLOWUP_FORM,
        Name="Follow Up Form",
        Repeating="Yes",
        ItemGroupRef=[
            ODM.ItemGroupRef(ItemGroupOID=FOLLOWUP_GROUP, OrderNumber=1, Mandatory="No")
        ],
    )

    event_def = ODM.StudyEventDef(
        OID=EVENT_OID,
        Name="Audit Visit",
        Repeating="Yes",
        Type="Scheduled",
        FormRef=[
            ODM.FormRef(FormOID=SCREEN_FORM, OrderNumber=1, Mandatory="Yes"),
            ODM.FormRef(
                FormOID=FOLLOWUP_FORM,
                OrderNumber=2,
                Mandatory="No",
                CollectionExceptionConditionOID=CONDITION_OID,
            ),
        ],
    )

    item_defs = [
        ODM.ItemDef(
            OID=PREQUYN_ITEM,
            Name="Prior Qualifying Question",
            DataType="text",
            Length=3,
            Question=_question(PREQUYN_ITEM, "Prior qualifying event present?"),
            CodeListRef=ODM.CodeListRef(CodeListOID="CL.YN"),
        ),
        ODM.ItemDef(
            OID=TERMSTAT_ITEM,
            Name="Termination Status",
            DataType="text",
            Length=20,
            Question=_question(TERMSTAT_ITEM, "Termination status"),
            CodeListRef=ODM.CodeListRef(CodeListOID="CL.TERMSTAT"),
        ),
        ODM.ItemDef(
            OID=FUDESC_ITEM,
            Name="Follow Up Description",
            DataType="text",
            Length=200,
            Question=_question(FUDESC_ITEM, "Follow-up description"),
        ),
    ]

    protocol = ODM.Protocol(
        StudyEventRef=[
            ODM.StudyEventRef(StudyEventOID=EVENT_OID, OrderNumber=1, Mandatory="Yes")
        ]
    )

    return ODM.MetaDataVersion(
        OID=MDV_OID,
        Name="Audit Metadata 1",
        Protocol=protocol,
        StudyEventDef=[event_def],
        FormDef=[screen_form_def, followup_form_def],
        ItemGroupDef=[screen_group_def, followup_group_def],
        ItemDef=item_defs,
        CodeList=[_codelist_yn(), _codelist_term_status()],
        ConditionDef=[condition],
    )


def _build_study() -> ODM.Study:
    global_variables = ODM.GlobalVariables(
        StudyName=ODM.StudyName(_content="Synthetic Collection Audit Study"),
        StudyDescription=ODM.StudyDescription(
            _content="Deterministic fixtures for the as-entered vs current audit"
        ),
        ProtocolName=ODM.ProtocolName(_content="AUDIT-PROTO-1"),
    )
    return ODM.Study(
        OID=STUDY_OID,
        GlobalVariables=global_variables,
        MetaDataVersion=[_build_metadata()],
    )


def _build_admin_data() -> ODM.AdminData:
    investigator = ODM.User(OID=INVESTIGATOR_OID, UserType="Investigator")
    investigator.DisplayName = ODM.DisplayName(_content="Investigator One")
    data_manager = ODM.User(OID=DATA_MANAGER_OID, UserType="Sponsor")
    data_manager.DisplayName = ODM.DisplayName(_content="Data Manager Two")
    location = ODM.Location(
        OID=SITE_OID,
        Name="Site 01",
        LocationType="Site",
        MetaDataVersionRef=[
            ODM.MetaDataVersionRef(
                StudyOID=STUDY_OID,
                MetaDataVersionOID=MDV_OID,
                EffectiveDate="2026-01-01",
            )
        ],
    )
    close_def = ODM.SignatureDef(
        OID=CLOSE_SIGNATURE,
        Methodology="Electronic",
        Meaning=ODM.Meaning(_content="Form or visit closure"),
        LegalReason=ODM.LegalReason(_content="21 CFR Part 11 closure attestation"),
    )
    abort_def = ODM.SignatureDef(
        OID=ABORT_SIGNATURE,
        Methodology="Electronic",
        Meaning=ODM.Meaning(_content="Discontinuation decision"),
        LegalReason=ODM.LegalReason(_content="Signed investigator discontinuation decision"),
    )
    return ODM.AdminData(
        StudyOID=STUDY_OID,
        User=[investigator, data_manager],
        Location=[location],
        SignatureDef=[close_def, abort_def],
    )


# --------------------------------------------------------------------------- data helpers
def _audit_record(
    timestamp: str,
    user_oid: str,
    edit_point: str = "Monitoring",
    reason: Optional[str] = None,
    source_id: Optional[str] = None,
) -> ODM.AuditRecord:
    record = ODM.AuditRecord(EditPoint=edit_point)
    record.UserRef = ODM.UserRef(UserOID=user_oid)
    record.LocationRef = ODM.LocationRef(LocationOID=SITE_OID)
    record.DateTimeStamp = ODM.DateTimeStamp(_content=timestamp)
    if reason:
        record.ReasonForChange = ODM.ReasonForChange(_content=reason)
    if source_id:
        record.SourceID = ODM.SourceID(_content=source_id)
    return record


def _signature(timestamp: str, signature_oid: str, user_oid: str, sig_id: str) -> ODM.Signature:
    signature = ODM.Signature(ID=sig_id)
    signature.UserRef = ODM.UserRef(UserOID=user_oid)
    signature.LocationRef = ODM.LocationRef(LocationOID=SITE_OID)
    signature.SignatureRef = ODM.SignatureRef(SignatureOID=signature_oid)
    signature.DateTimeStamp = ODM.DateTimeStamp(_content=timestamp)
    return signature


def _item(
    item_oid: str,
    value: str,
    timestamp: str,
    user_oid: str = INVESTIGATOR_OID,
    transaction_type: Optional[str] = None,
    edit_point: str = "Monitoring",
    reason: Optional[str] = None,
    source_id: Optional[str] = None,
) -> ODM.ItemData:
    kwargs: dict[str, Any] = {"ItemOID": item_oid, "Value": value}
    if transaction_type:
        kwargs["TransactionType"] = transaction_type
    item_data = ODM.ItemData(**kwargs)
    item_data.AuditRecord = _audit_record(
        timestamp, user_oid, edit_point=edit_point, reason=reason, source_id=source_id
    )
    return item_data


def _root(
    file_oid: str,
    creation_datetime: str,
    file_type: str,
    clinical_data: list[ODM.ClinicalData],
    prior_file_oid: Optional[str] = None,
    include_study: bool = False,
) -> ODM.ODM:
    kwargs: dict[str, Any] = {
        "FileOID": file_oid,
        "CreationDateTime": creation_datetime,
        "FileType": file_type,
        "ODMVersion": "1.3.2",
        "Originator": "synthetic-audit",
        "SourceSystem": "odmlib-audit",
        "SourceSystemVersion": "1.0",
        "ClinicalData": clinical_data,
    }
    if prior_file_oid:
        kwargs["PriorFileOID"] = prior_file_oid
    if include_study:
        kwargs["Study"] = [_build_study()]
        kwargs["AdminData"] = [_build_admin_data()]
    return ODM.ODM(**kwargs)


def _clinical_data(subject_data: list[ODM.SubjectData]) -> ODM.ClinicalData:
    return ODM.ClinicalData(
        StudyOID=STUDY_OID,
        MetaDataVersionOID=MDV_OID,
        SubjectData=subject_data,
    )


# --------------------------------------------------------------------------- the five records
def _file_1_snapshot() -> ODM.ODM:
    # Visit 1: YES opens the follow-up form; one field is entered and signed.
    prequal = _item(PREQUYN_ITEM, "YES", "2026-01-10T09:00:00")
    followup_desc = _item(FUDESC_ITEM, "follow-up note as entered", "2026-01-10T09:05:00")
    followup_form = ODM.FormData(FormOID=FOLLOWUP_FORM, FormRepeatKey="1")
    followup_form.AuditRecord = _audit_record(
        "2026-01-10T09:08:00", INVESTIGATOR_OID, reason="Follow-up form completed"
    )
    followup_form.Signature = _signature(
        "2026-01-10T09:10:00", CLOSE_SIGNATURE, INVESTIGATOR_OID, "SIG-V1-FU-CLOSE"
    )
    followup_form.ItemGroupData = [
        ODM.ItemGroupData(
            ItemGroupOID=FOLLOWUP_GROUP,
            ItemGroupRepeatKey="1",
            ItemData=[followup_desc],
        )
    ]
    screen_form = ODM.FormData(FormOID=SCREEN_FORM)
    screen_form.ItemGroupData = [
        ODM.ItemGroupData(
            ItemGroupOID=SCREEN_GROUP,
            ItemGroupRepeatKey="1",
            ItemData=[prequal],
        )
    ]
    visit_1 = ODM.StudyEventData(
        StudyEventOID=EVENT_OID,
        StudyEventRepeatKey="1",
        FormData=[screen_form, followup_form],
    )
    subject = ODM.SubjectData(SubjectKey=SUBJECT_KEY, StudyEventData=[visit_1])
    return _root(
        "ODM.AUDIT.F1",
        "2026-01-10T12:00:00",
        "Snapshot",
        [_clinical_data([subject])],
        include_study=True,
    )


def _file_2_correction() -> ODM.ODM:
    # Controlling answer corrected to NO; a value is also backfilled into the
    # already-closed follow-up form.
    corrected_prequal = _item(
        PREQUYN_ITEM,
        "NO",
        "2026-01-12T14:00:00",
        user_oid=DATA_MANAGER_OID,
        transaction_type="Update",
        edit_point="DataManagement",
        reason="Source document correction: prior qualifying event not confirmed",
        source_id="SRC-5521",
    )
    backfilled = _item(
        FUDESC_ITEM,
        "follow-up note backfilled after close",
        "2026-01-12T14:05:00",
        user_oid=DATA_MANAGER_OID,
        transaction_type="Update",
        edit_point="DataManagement",
        reason="Late transcript backfill into closed form",
        source_id="SRC-5522",
    )
    screen_form = ODM.FormData(
        FormOID=SCREEN_FORM,
        TransactionType="Update",
        ItemGroupData=[
            ODM.ItemGroupData(
                ItemGroupOID=SCREEN_GROUP,
                ItemGroupRepeatKey="1",
                TransactionType="Update",
                ItemData=[corrected_prequal],
            )
        ],
    )
    followup_form = ODM.FormData(
        FormOID=FOLLOWUP_FORM,
        FormRepeatKey="1",
        TransactionType="Update",
        ItemGroupData=[
            ODM.ItemGroupData(
                ItemGroupOID=FOLLOWUP_GROUP,
                ItemGroupRepeatKey="1",
                TransactionType="Update",
                ItemData=[backfilled],
            )
        ],
    )
    visit_1 = ODM.StudyEventData(
        StudyEventOID=EVENT_OID,
        StudyEventRepeatKey="1",
        TransactionType="Update",
        FormData=[screen_form, followup_form],
    )
    subject = ODM.SubjectData(
        SubjectKey=SUBJECT_KEY,
        TransactionType="Update",
        StudyEventData=[visit_1],
    )
    return _root(
        "ODM.AUDIT.F2",
        "2026-01-12T15:00:00",
        "Transactional",
        [_clinical_data([subject])],
        prior_file_oid="ODM.AUDIT.F1",
    )


def _file_3_visit_two_closed() -> ODM.ODM:
    # Visit 2 is entered and closed with a signed discontinuation decision.
    term_status = _item(TERMSTAT_ITEM, "ONGOING", "2026-02-01T10:00:00")
    screen_form = ODM.FormData(
        FormOID=SCREEN_FORM,
        ItemGroupData=[
            ODM.ItemGroupData(
                ItemGroupOID=SCREEN_GROUP,
                ItemGroupRepeatKey="1",
                ItemData=[term_status],
            )
        ],
    )
    visit_2 = ODM.StudyEventData(
        StudyEventOID=EVENT_OID,
        StudyEventRepeatKey="2",
        FormData=[screen_form],
    )
    visit_2.AuditRecord = _audit_record(
        "2026-02-01T10:05:00",
        DATA_MANAGER_OID,
        edit_point="DataManagement",
        reason="Visit closed before all status rows arrived",
    )
    visit_2.Signature = _signature(
        "2026-02-01T10:10:00", ABORT_SIGNATURE, INVESTIGATOR_OID, "SIG-V2-ABORT"
    )
    subject = ODM.SubjectData(
        SubjectKey=SUBJECT_KEY,
        TransactionType="Update",
        StudyEventData=[visit_2],
    )
    return _root(
        "ODM.AUDIT.F3",
        "2026-02-01T12:00:00",
        "Transactional",
        [_clinical_data([subject])],
        prior_file_oid="ODM.AUDIT.F2",
    )


def _file_4_late_status() -> ODM.ODM:
    # The late status row makes the current data satisfy the opening condition,
    # but no Follow-Up FormData node ever existed for the closed visit 2.
    late_prequal = _item(
        PREQUYN_ITEM,
        "YES",
        "2026-02-03T08:00:00",
        user_oid=DATA_MANAGER_OID,
        transaction_type="Insert",
        edit_point="DataManagement",
        reason="Status row arrived after the visit closure",
        source_id="SRC-5540",
    )
    screen_form = ODM.FormData(
        FormOID=SCREEN_FORM,
        TransactionType="Update",
        ItemGroupData=[
            ODM.ItemGroupData(
                ItemGroupOID=SCREEN_GROUP,
                ItemGroupRepeatKey="1",
                TransactionType="Update",
                ItemData=[late_prequal],
            )
        ],
    )
    visit_2 = ODM.StudyEventData(
        StudyEventOID=EVENT_OID,
        StudyEventRepeatKey="2",
        TransactionType="Update",
        FormData=[screen_form],
    )
    subject = ODM.SubjectData(
        SubjectKey=SUBJECT_KEY,
        TransactionType="Update",
        StudyEventData=[visit_2],
    )
    return _root(
        "ODM.AUDIT.F4",
        "2026-02-03T09:00:00",
        "Transactional",
        [_clinical_data([subject])],
        prior_file_oid="ODM.AUDIT.F3",
    )


def _file_5_visit_three() -> ODM.ODM:
    # Visit 3 legitimately reuses the same FormOID and group repeat key "1".
    prequal = _item(PREQUYN_ITEM, "YES", "2026-03-01T09:00:00")
    followup_desc = _item(FUDESC_ITEM, "visit 3 own follow-up entry", "2026-03-01T09:06:00")
    screen_form = ODM.FormData(
        FormOID=SCREEN_FORM,
        ItemGroupData=[
            ODM.ItemGroupData(
                ItemGroupOID=SCREEN_GROUP,
                ItemGroupRepeatKey="1",
                ItemData=[prequal],
            )
        ],
    )
    followup_form = ODM.FormData(
        FormOID=FOLLOWUP_FORM,
        FormRepeatKey="1",
        ItemGroupData=[
            ODM.ItemGroupData(
                ItemGroupOID=FOLLOWUP_GROUP,
                ItemGroupRepeatKey="1",
                ItemData=[followup_desc],
            )
        ],
    )
    visit_3 = ODM.StudyEventData(
        StudyEventOID=EVENT_OID,
        StudyEventRepeatKey="3",
        FormData=[screen_form, followup_form],
    )
    subject = ODM.SubjectData(
        SubjectKey=SUBJECT_KEY,
        TransactionType="Update",
        StudyEventData=[visit_3],
    )
    return _root(
        "ODM.AUDIT.F5",
        "2026-03-01T10:00:00",
        "Transactional",
        [_clinical_data([subject])],
        prior_file_oid="ODM.AUDIT.F4",
    )


FILE_BUILDERS = [
    ("odm_audit_f1_snapshot.xml", _file_1_snapshot),
    ("odm_audit_f2_correction.xml", _file_2_correction),
    ("odm_audit_f3_visit2_closed.xml", _file_3_visit_two_closed),
    ("odm_audit_f4_late_status.xml", _file_4_late_status),
    ("odm_audit_f5_visit3.xml", _file_5_visit_three),
]


def build_study_files(output_dir: str | Path) -> list[Path]:
    """Write the full synthetic ODM chain into *output_dir* and return its paths.

    Files are written in chain order so each new file only appends; existing
    files are opened with ``write_xml`` only on their own deterministic path.
    """
    register_namespaces()
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for filename, builder in FILE_BUILDERS:
        path = directory / filename
        root = builder()
        root.write_xml(str(path))
        paths.append(path)
    return paths
