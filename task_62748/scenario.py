"""Canonical definition of the GSB1109-PERSONAL-62748 sealed handoff.

This module is the authored fixture: it turns the task narrative into a
concrete, deterministic DICOM measurement instance.  The builder materialises
it as real pydicom-readable files; the solver and the two-endpoint verifier
work from the emitted artifacts (not from this module) so the checks are
independent re-openings.

Narrative clauses encoded here
-----------------------------
* Seven sealed segments (SEG-01..SEG-07) of tiny signed-16-bit measurement
  volumes, 12 DICOM frame instances in total; original pixel codes are fixed
  and are never rewritten.
* Reviewer L (linear-only) reads only (0028,1053)/(0028,1052).
* Reviewer P (pydicom) reads ModalityLUTSequence (0028,3000) exactly like
  ``pydicom.pixels.apply_modality_lut`` and falls back to rescale fields when
  no LUT is present.
* ATT-A is shared by the non-contiguous segments SEG-01 and SEG-04.
* SEG-02 has three frames whose originally signed fixed references point at
  ATT-B (frames 1-2) and ATT-C (frame 3) - per-frame own parameters.
* SEG-03 is pinned only by an old sticker on the series label to ATT-O; the
  no-rebind rule forbids building new attachments that make it read other
  parameters.
* SEG-05 is the slope-rewrite incident: its linear fields were overwritten with
  the existing ATT-D linear pair while the original ATT-G Modality LUT still
  exists in the file, so the linear bench reproduces the ATT-D readings while
  the pydicom bench obtains the ATT-G readings.
* SEG-06 and SEG-07 are the two middle-of-LUT calibrations ATT-M1 / ATT-M2;
  the approved supplementary re-verification shares the negative code stretch
  N = [-4,-3,-2,-1], where the two calibrations give different readings,
  proving the pair cannot share one attachment.

Counting result (computed by solve.py, asserted by tests): the complete
two-endpoint archive closure needs 8 distinct signed attachments
{A,B,C,O,D,G,M1,M2}; the approved-candidate-only closure is 7 and the
SEG-05 linear old checks are the single +1 (ATT-D); the MID pair is forced to
two attachments by the negative witness instead of one merged attachment.
"""

from __future__ import annotations

from typing import Any

QUESTION_ID = "GSB1109-PERSONAL-62748"

# The shared negative code stretch used by the approved supplementary check
# of SEG-06 and SEG-07.
SHARED_NEGATIVE_CODES = [-4, -3, -2, -1]

# Grid used for every frame instance: one row, one column per critical code
# plus two filler columns.  Critical codes occupy flat pixel indices
# 0..k-1 in the exact order given by ``codes``.
FILLER_CODE = 7
FILLER_COLUMNS = 2

ATTACHMENTS: dict[str, dict[str, Any]] = {
    "ATT-A": {
        "id": "ATT-A",
        "title": "共用定标 A（线性 1*x+20，一致 Modality LUT）",
        "role": "shared-across-noncontiguous-segments",
        "linear": {"slope": 1, "intercept": 20},
        "lut": {"number_of_entries": 24, "first_input_mapped": -8, "bits_per_entry": 16},
        "status": "approved-shared",
        "used_by": ["SEG-01", "SEG-04"],
        "narrative": "附件可由不连续的几段共用：SEG-01 与 SEG-04 之间隔着 SEG-02/SEG-03。",
    },
    "ATT-B": {
        "id": "ATT-B",
        "title": "段内帧定标 B（线性 2*x+50，一致 Modality LUT）",
        "role": "within-segment-frame-parameter",
        "linear": {"slope": 2, "intercept": 50},
        "lut": {"number_of_entries": 20, "first_input_mapped": -6, "bits_per_entry": 16},
        "status": "signed-fixed-reference",
        "used_by": ["SEG-02-F1", "SEG-02-F2"],
        "narrative": "SEG-02 的帧按原来签过的固定引用取 ATT-B。",
    },
    "ATT-C": {
        "id": "ATT-C",
        "title": "段内帧定标 C（线性 4*x+80，一致 Modality LUT）",
        "role": "within-segment-frame-parameter",
        "linear": {"slope": 4, "intercept": 80},
        "lut": {"number_of_entries": 16, "first_input_mapped": -5, "bits_per_entry": 16},
        "status": "signed-fixed-reference",
        "used_by": ["SEG-02-F3"],
        "narrative": "同一段 SEG-02 的第 3 帧按原签固定引用取自己的参数 ATT-C。",
    },
    "ATT-O": {
        "id": "ATT-O",
        "title": "旧签老定标 OLD-7（线性 1*x+100，线性时代无 LUT）",
        "role": "legacy-series-label-pinned",
        "linear": {"slope": 1, "intercept": 100},
        "lut": None,
        "status": "legacy-label-immutable",
        "used_by": ["SEG-03"],
        "legacy_sticker": "GSB62748-OLD-SIGN-7|ref=ATT-O|check=OLDCHK-O-SERIES-7",
        "narrative": "只有序列标签上贴了旧签 OLD-SIGN-7；不得为建新附件令其改读另一套参数。",
    },
    "ATT-D": {
        "id": "ATT-D",
        "title": "既有斜率定标 D（线性 2*x+200，带一致 LUT 的库内既有附件）",
        "role": "existing-slope-copied-in-incident",
        "linear": {"slope": 2, "intercept": 200},
        "lut": {"number_of_entries": 24, "first_input_mapped": -10, "bits_per_entry": 16},
        "status": "archived-existing-library-attachment",
        "used_by": ["SEG-05-linear-view"],
        "narrative": "SEG-05 某组的线性参数曾被改成这份既有附件的斜率/截距；旧台（线性读端）据此值相符。",
    },
    "ATT-G": {
        "id": "ATT-G",
        "title": "突变组原定标 G（线性 3*x+300，Modality LUT 仍封存在卷内）",
        "role": "incident-original-lut-and-approved-candidate",
        "linear": {"slope": 3, "intercept": 300},
        "lut": {"number_of_entries": 32, "first_input_mapped": -10, "bits_per_entry": 16},
        "status": "approved-candidate",
        "used_by": ["SEG-05-lut-view", "SEG-05-approved-candidate"],
        "narrative": "线性字段被改写后，仍存在的 ATT-G LUT 使 pydicom 新台取另一结果；G 是该段批准的候选定标。",
    },
    "ATT-M1": {
        "id": "ATT-M1",
        "title": "中段 LUT 定标 M1（线性 5*x+400）",
        "role": "middle-lut-calibration-segment-06",
        "linear": {"slope": 5, "intercept": 400},
        "lut": {"number_of_entries": 32, "first_input_mapped": -8, "bits_per_entry": 16},
        "status": "approved-candidate",
        "used_by": ["SEG-06"],
        "narrative": "SEG-06 实测码只落在 LUT 中间，采用自己的不同定标 M1。",
    },
    "ATT-M2": {
        "id": "ATT-M2",
        "title": "中段 LUT 定标 M2（线性 7*x+350）",
        "role": "middle-lut-calibration-segment-07",
        "linear": {"slope": 7, "intercept": 350},
        "lut": {"number_of_entries": 32, "first_input_mapped": -8, "bits_per_entry": 16},
        "status": "approved-candidate",
        "used_by": ["SEG-07"],
        "narrative": "SEG-07 实测码只落在 LUT 中间，采用自己的不同定标 M2；共用负码证明 M1/M2 不能合并。",
    },
}

# Virtual counterfactual attachment: the single shared MID calibration that the
# approved supplementary check briefly attempted.  It has no consistent
# mapping because the shared negative codes demand two different tables.
VIRTUAL_MID_SHARED = {
    "id": "ATT-MID-SHARED",
    "title": "反事实：SEG-06/SEG-07 拟共用的一份中段定标（经负码证伪）",
    "linear": None,
    "lut": None,
    "status": "counterfactual-infeasible",
}

SEGMENTS: list[dict[str, Any]] = [
    {
        "segment_id": "SEG-01",
        "index": 1,
        "title": "甲段：与不连续的 SEG-04 共用 ATT-A",
        "series_description": "GSB62748 封存测量 SEG-01 甲段；固定引用 ATT-A；事后重验码域已归档",
        "role": "shared-attachment-member",
        "sharing_group": "SHARE-ATT-A",
        "frames": [
            {
                "frame_id": "S01-F1",
                "frame_no": 1,
                "codes": [(-4, "primary"), (0, "primary"), (6, "primary")],
                "linear_attachment": "ATT-A",
                "lut_attachment": "ATT-A",
                "approved_candidate": "ATT-A",
                "reference_kind": "signed_fixed_reference",
                "reference_id": "REF-S01-F1-ATT-A",
            },
            {
                "frame_id": "S01-F2",
                "frame_no": 2,
                "codes": [(-8, "primary-boundary-first"), (2, "primary"), (15, "primary-boundary-last")],
                "linear_attachment": "ATT-A",
                "lut_attachment": "ATT-A",
                "approved_candidate": "ATT-A",
                "reference_kind": "signed_fixed_reference",
                "reference_id": "REF-S01-F2-ATT-A",
            },
        ],
    },
    {
        "segment_id": "SEG-02",
        "index": 2,
        "title": "乙段：段内各帧按原签固定引用取 ATT-B / ATT-C",
        "series_description": "GSB62748 SEG-02 乙段；帧引用 F1/F2->ATT-B, F3->ATT-C",
        "role": "per-frame-parameters",
        "sharing_group": None,
        "frames": [
            {
                "frame_id": "S02-F1",
                "frame_no": 1,
                "codes": [(-3, "primary"), (0, "primary"), (5, "primary")],
                "linear_attachment": "ATT-B",
                "lut_attachment": "ATT-B",
                "approved_candidate": "ATT-B",
                "reference_kind": "signed_fixed_reference",
                "reference_id": "REF-S02-F1-ATT-B",
            },
            {
                "frame_id": "S02-F2",
                "frame_no": 2,
                "codes": [(-6, "primary-boundary-first"), (2, "primary"), (11, "primary")],
                "linear_attachment": "ATT-B",
                "lut_attachment": "ATT-B",
                "approved_candidate": "ATT-B",
                "reference_kind": "signed_fixed_reference",
                "reference_id": "REF-S02-F2-ATT-B",
            },
            {
                "frame_id": "S02-F3",
                "frame_no": 3,
                "codes": [(-2, "primary"), (1, "primary"), (6, "primary")],
                "linear_attachment": "ATT-C",
                "lut_attachment": "ATT-C",
                "approved_candidate": "ATT-C",
                "reference_kind": "signed_fixed_reference",
                "reference_id": "REF-S02-F3-ATT-C",
            },
        ],
    },
    {
        "segment_id": "SEG-03",
        "index": 3,
        "title": "丙段：仅序列标签贴旧签 OLD-SIGN-7，强制 ATT-O",
        "series_description": ATTACHMENTS["ATT-O"]["legacy_sticker"],
        "role": "legacy-label-only-pin",
        "sharing_group": None,
        "legacy_label": {
            "tag": "SeriesDescription (0008,103E)",
            "sticker": ATTACHMENTS["ATT-O"]["legacy_sticker"],
            "pinned_attachment": "ATT-O",
            "immutable": True,
            "no_rebind_to_new_attachment": True,
        },
        "frames": [
            {
                "frame_id": "S03-F1",
                "frame_no": 1,
                "codes": [(-4, "old-critical"), (0, "old-critical"), (7, "old-critical")],
                "linear_attachment": "ATT-O",
                "lut_attachment": None,
                "approved_candidate": "ATT-O",
                "reference_kind": "legacy_series_label_sticker",
                "reference_id": "REF-S03-F1-OLD-SIGN-7",
            },
            {
                "frame_id": "S03-F2",
                "frame_no": 2,
                "codes": [(-8, "old-critical-boundary"), (-1, "old-critical"), (12, "old-critical")],
                "linear_attachment": "ATT-O",
                "lut_attachment": None,
                "approved_candidate": "ATT-O",
                "reference_kind": "legacy_series_label_sticker",
                "reference_id": "REF-S03-F2-OLD-SIGN-7",
            },
        ],
    },
    {
        "segment_id": "SEG-04",
        "index": 4,
        "title": "丁段：与不连续的 SEG-01 共用 ATT-A",
        "series_description": "GSB62748 封存测量 SEG-04 丁段；固定引用 ATT-A（与 SEG-01 共用，段序不连续）",
        "role": "shared-attachment-member",
        "sharing_group": "SHARE-ATT-A",
        "frames": [
            {
                "frame_id": "S04-F1",
                "frame_no": 1,
                "codes": [(-2, "primary"), (1, "primary"), (10, "primary")],
                "linear_attachment": "ATT-A",
                "lut_attachment": "ATT-A",
                "approved_candidate": "ATT-A",
                "reference_kind": "signed_fixed_reference",
                "reference_id": "REF-S04-F1-ATT-A",
            },
            {
                "frame_id": "S04-F2",
                "frame_no": 2,
                "codes": [(-7, "primary"), (3, "primary"), (14, "primary")],
                "linear_attachment": "ATT-A",
                "lut_attachment": "ATT-A",
                "approved_candidate": "ATT-A",
                "reference_kind": "signed_fixed_reference",
                "reference_id": "REF-S04-F2-ATT-A",
            },
        ],
    },
    {
        "segment_id": "SEG-05",
        "index": 5,
        "title": "戊段：线性字段被改成既有 ATT-D 斜率，ATT-G LUT 仍存在",
        "series_description": "GSB62748 SEG-05: linear=ATT-D; LUT=ATT-G; candidate ATT-G",
        "role": "slope-rewrite-two-endpoint-divergence",
        "sharing_group": None,
        "incident": {
            "id": "INC-SLOPE-REWRITE-1",
            "title": "某组参数改成既有斜率后旧台相符、新台另取结果",
            "rewritten_linear_attachment": "ATT-D",
            "surviving_lut_attachment": "ATT-G",
            "old_bench_endpoint": "linear",
            "new_bench_endpoint": "pydicom_lut",
            "detail": (
                "改写只动了 RescaleSlope/RescaleIntercept 为 ATT-D 的线性对；"
                "ModalityLUTSequence(ATT-G) 未删除。线性读端按新字段得到 ATT-D 旧台读数并相符；"
                "pydicom 读端因 LUT 优先仍得到 ATT-G 读数。"
            ),
        },
        "frames": [
            {
                "frame_id": "S05-G",
                "frame_no": 1,
                "codes": [(-6, "incident-critical"), (-2, "incident-critical"), (0, "incident-critical"), (4, "incident-critical")],
                "linear_attachment": "ATT-D",
                "lut_attachment": "ATT-G",
                "approved_candidate": "ATT-G",
                "reference_kind": "signed_original_lut",
                "reference_id": "REF-S05-G-ATT-G",
                "view_origins": {"linear": "ATT-D", "pydicom_lut": "ATT-G"},
            },
        ],
    },
    {
        "segment_id": "SEG-06",
        "index": 6,
        "title": "己段：实测只在 LUT 中段，定标 ATT-M1；补验共用负码 N",
        "series_description": "GSB62748 封存测量 SEG-06 己段；中段定标 ATT-M1；批准补验含共用负码段 N",
        "role": "middle-lut-calibration",
        "sharing_group": "MID-PAIR",
        "supplementary_crosscheck": {
            "shared_negative_codes": SHARED_NEGATIVE_CODES,
            "joint_attempt": "share-one-attachment-ATT-MID-SHARED-with-SEG-07",
            "witness": "shared negative codes yield different M1/M2 readings -> cannot share",
        },
        "frames": [
            {
                "frame_id": "S06-M1",
                "frame_no": 1,
                "codes": [(2, "mid-lut-measurement"), (5, "mid-lut-measurement"), (9, "mid-lut-measurement"), (12, "mid-lut-measurement")]
                + [(c, "shared-negative-supplementary") for c in SHARED_NEGATIVE_CODES],
                "linear_attachment": "ATT-M1",
                "lut_attachment": "ATT-M1",
                "approved_candidate": "ATT-M1",
                "reference_kind": "signed_fixed_reference",
                "reference_id": "REF-S06-M1-ATT-M1",
            },
        ],
    },
    {
        "segment_id": "SEG-07",
        "index": 7,
        "title": "庚段：实测只在 LUT 中段，定标 ATT-M2；补验共用负码 N",
        "series_description": "GSB62748 封存测量 SEG-07 庚段；中段定标 ATT-M2；批准补验含共用负码段 N",
        "role": "middle-lut-calibration",
        "sharing_group": "MID-PAIR",
        "supplementary_crosscheck": {
            "shared_negative_codes": SHARED_NEGATIVE_CODES,
            "joint_attempt": "share-one-attachment-ATT-MID-SHARED-with-SEG-06",
            "witness": "shared negative codes yield different M1/M2 readings -> cannot share",
        },
        "frames": [
            {
                "frame_id": "S07-M2",
                "frame_no": 1,
                "codes": [(3, "mid-lut-measurement"), (6, "mid-lut-measurement"), (10, "mid-lut-measurement"), (14, "mid-lut-measurement")]
                + [(c, "shared-negative-supplementary") for c in SHARED_NEGATIVE_CODES],
                "linear_attachment": "ATT-M2",
                "lut_attachment": "ATT-M2",
                "approved_candidate": "ATT-M2",
                "reference_kind": "signed_fixed_reference",
                "reference_id": "REF-S07-M2-ATT-M2",
            },
        ],
    },
]


def iter_frames() -> list[tuple[dict[str, Any], dict[str, Any]]]:
    out: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for segment in SEGMENTS:
        for frame in segment["frames"]:
            out.append((segment, frame))
    return out


def check_id(frame_id: str, code: int, seq: int) -> str:
    return f"OLDCHK-{frame_id}-{seq:02d}-c{code:+d}"
