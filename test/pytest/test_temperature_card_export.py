"""Tests for the temperature-card export workbench.

These tests exercise the standalone export tool in
``temperature_card_export/`` against the worked acceptance-template
scenario shipped alongside it, plus synthetic fixtures for top-level
extend name filters and the external-macro limitation.
"""

import json
import sys
from pathlib import Path

import pytest

WORKSPACE = Path(__file__).resolve().parents[2]
PKG_DIR = WORKSPACE / "temperature_card_export"
sys.path.insert(0, str(WORKSPACE))
sys.path.insert(0, str(PKG_DIR))

import exporter  # noqa: E402
from ttp import ttp  # noqa: E402

MASTER = PKG_DIR / "master"
ORIGINALS = PKG_DIR / "originals"
APPROVAL = PKG_DIR / "approval_list.json"

PROBES = [
    ("probe_type_1_pt100.txt", "PT100 铂电阻(A级)"),
    ("probe_type_2_ktype.txt", "K型热电偶"),
]

LOOKUP_GRANT = "master/temperature_card_sub.txt#lookup[map]"
VARS_GRANT = "master/temperature_card_sub.txt#vars[temperature_card_meta]"


def _baseline_card(probe_file, monkeypatch):
    data = (ORIGINALS / probe_file).read_text(encoding="utf-8")
    monkeypatch.chdir(MASTER)
    parser = ttp(template="root_acceptance.txt", data=data, log_level="ERROR")
    parser.parse(one=True)
    for template_obj in parser._templates:
        if template_obj.name == "temperature_card_sub":
            return template_obj.results[0]
    raise AssertionError("temperature_card_sub namespace missing")


def _export_and_parse(tmp_path, grants=None, approval_name="approval.json", group="temperature_card",
                      root=None, approval_path=None):
    approval_file = approval_path or (tmp_path / approval_name)
    if grants is not None:
        approval_file.write_text(
            json.dumps({"granted": grants}, ensure_ascii=False), encoding="utf-8"
        )
    out_file = tmp_path / "temperature_card_export.txt"
    report_file = tmp_path / "report.json"
    report = exporter.run_export(
        root_template=root or (MASTER / "root_acceptance.txt"),
        group_name=group,
        approval_path=approval_file if (grants is not None or approval_path is not None) else None,
        out_path=out_file,
        report_path=report_file,
        base_dir=PKG_DIR,
    )
    return report, out_file


def test_canonical_export_parity_for_both_probes(tmp_path, monkeypatch):
    approval = json.loads(APPROVAL.read_text(encoding="utf-8"))
    report, out_file = _export_and_parse(tmp_path, grants=approval["granted"])
    assert report["status"] == "ok", report["summary_zh"]
    assert out_file.is_file()

    export_text = out_file.read_text(encoding="utf-8")
    assert "<extend" not in export_text
    assert 'name="temperature_card_map"' in export_text
    assert "ARCHIVE-RACK" not in export_text
    assert "probe_accessory" not in export_text

    for probe_file, expected_model in PROBES:
        baseline = _baseline_card(probe_file, monkeypatch)
        data_path = ORIGINALS / probe_file
        parser = ttp(template=str(out_file), data=str(data_path), log_level="ERROR")
        parser.parse(one=True)
        delivered = parser._templates[0].results[0]
        assert delivered == baseline
        assert delivered["temperature_card"]["probe_model"] == expected_model


def test_export_artifact_lives_without_original_directory(tmp_path, monkeypatch):
    """The delivered template parses from a directory that has no master tree."""
    clean_dir = tmp_path / "delivery_site"
    clean_dir.mkdir()
    template_dst = clean_dir / "temperature_card_export.txt"
    data_dst = clean_dir / "probe.txt"

    approval = json.loads(APPROVAL.read_text(encoding="utf-8"))
    report = exporter.run_export(
        root_template=MASTER / "root_acceptance.txt",
        group_name="temperature_card",
        approval_path=APPROVAL,
        out_path=template_dst,
        report_path=tmp_path / "report.json",
        base_dir=PKG_DIR,
    )
    assert report["status"] == "ok"
    data_dst.write_text((ORIGINALS / PROBES[0][0]).read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.chdir(clean_dir)
    parser = ttp(template="temperature_card_export.txt", data="probe.txt", log_level="ERROR")
    parser.parse(one=True)
    result = parser._templates[0].results[0]
    assert result["temperature_card"]["probe_model"] == "PT100 铂电阻(A级)"
    assert "master" not in "".join(p.name for p in clean_dir.iterdir())


def test_remove_lookup_grant_clearly_rejects_with_usage(tmp_path):
    approval = json.loads(APPROVAL.read_text(encoding="utf-8"))
    grants = [g for g in approval["granted"] if g != LOOKUP_GRANT]
    report, out_file = _export_and_parse(tmp_path, grants=grants)
    assert report["status"] == "rejected_unapproved"
    assert not out_file.exists()
    rejected_ids = [r["declaration_id"] for r in report["rejections"]]
    assert LOOKUP_GRANT in rejected_ids
    rejection = next(r for r in report["rejections"] if r["declaration_id"] == LOOKUP_GRANT)
    usage_lines = [site["line"] for site in rejection["usage_sites"]]
    assert any('lookup("map"' in line for line in usage_lines)
    assert any(site["group_path"] == "temperature_card" for site in rejection["usage_sites"])
    assert "未在获准表中" in report["summary_zh"]


def test_remove_vars_grant_rejects_with_set_usage(tmp_path):
    approval = json.loads(APPROVAL.read_text(encoding="utf-8"))
    grants = [g for g in approval["granted"] if g != VARS_GRANT]
    report, out_file = _export_and_parse(tmp_path, grants=grants)
    assert report["status"] == "rejected_unapproved"
    assert not out_file.exists()
    rejection = next(
        r for r in report["rejections"] if r["declaration_id"] == VARS_GRANT
    )
    lines = [site["line"] for site in rejection["usage_sites"]]
    assert any('set("card_designation")' in line or 'set("unit_suffix")' in line for line in lines)


def test_unknown_group_is_unselectable(tmp_path):
    report, _ = _export_and_parse(tmp_path, grants=["*"], group="no_such_card")
    assert report["status"] == "blocked_unselectable"
    assert report["unselectable"]
    available = " ".join(report["unselectable"][0].get("available_groups", []))
    assert "temperature_card" in available


def test_external_custom_macro_blocks_with_location(tmp_path):
    macro_root = PKG_DIR / "macro_case" / "root_external_macro.txt"
    macro_approval = PKG_DIR / "macro_case" / "approval_macro.json"
    report, out_file = _export_and_parse(
        tmp_path,
        approval_path=macro_approval,
        root=macro_root,
        grants=None,
    )
    assert report["status"] == "blocked_external_dependency"
    assert not out_file.exists()
    names = {dep["name"] for dep in report["external_dependencies"]}
    assert "probe_decoder" in names
    dep = next(d for d in report["external_dependencies"] if d["name"] == "probe_decoder")
    assert "probe_decoder" in dep["used_at"]["line"]
    assert dep["used_at"]["group_path"] == "temperature_card"
    assert "add_function" in report["summary_zh"]


def test_macro_function_works_once_registered_externally(tmp_path):
    def probe_decoder(data, *args, **kwargs):
        return "DECODED-{}".format(data), None

    parser = ttp(log_level="ERROR")
    parser.add_function(probe_decoder, scope="match", name="probe_decoder")
    parser.add_template(str(PKG_DIR / "macro_case" / "root_external_macro.txt"))
    parser.add_input(
        data=(PKG_DIR / "macro_case" / "macro_probe_sample.txt").read_text(encoding="utf-8"),
        input_name="probe",
        template_name="_all_",
    )
    parser.parse(one=True)
    result = parser._templates[0].results[0]
    assert result["temperature_card"]["decoded_code"] == "DECODED-1"
    assert result["temperature_card"]["probe_model"] == "PT100 铂电阻(A级)"


def test_top_level_extend_name_filters_and_static_selection(tmp_path):
    master = tmp_path / "master"
    master.mkdir()
    (master / "parts.txt").write_text(
        """
<vars name="keep_vars">
card_title = "FILTERED-CARD"
</vars>
<vars name="drop_vars">
secret = "DROPME"
</vars>
<lookup name="keep_map">
{"A": "MODEL-A", "B": "MODEL-B"}
</lookup>
<lookup name="drop_map">
{"A": "WRONG-TABLE"}
</lookup>
<group name="card">
Card {{ code }}
 model {{ code | lookup("keep_map", add_field="model") }}
{{ title | set("card_title") }}
</group>
<group name="other">
Other {{ y }}
</group>
""",
        encoding="utf-8",
    )
    (master / "root.txt").write_text(
        """
<template name="filter_root">
<vars name="root_only">
root_secret = "LEAK"
</vars>
<extend template="./parts.txt" groups="card" vars="keep_vars" lookups="keep_map"/>
<group name="root_other">
RootOther {{ z }}
</group>
</template>
""",
        encoding="utf-8",
    )

    report, out_file = _export_and_parse(
        tmp_path, grants=None, root=master / "root.txt", group="card",
        approval_name="none.json",
    )
    assert report["status"] == "ok", report["summary_zh"]
    required_ids = [d["id"] for d in report["required_declarations"]]
    assert any("parts.txt#vars[keep_vars]" in gid for gid in required_ids)
    assert any("parts.txt#lookup[keep_map]" in gid for gid in required_ids)
    assert any("parts.txt#group[card]" in gid for gid in required_ids)
    assert not any("drop_vars" in gid or "drop_map" in gid for gid in required_ids)
    assert not any("root_only" in gid or "root_other" in gid for gid in required_ids)

    text = out_file.read_text(encoding="utf-8")
    assert "FILTERED-CARD" in text and "MODEL-A" in text
    assert "DROPME" not in text and "WRONG-TABLE" not in text and "LEAK" not in text

    data = tmp_path / "sample.txt"
    data.write_text("Card A\n model A\n", encoding="utf-8")
    parser = ttp(template=str(out_file), data=str(data), log_level="ERROR")
    parser.parse(one=True)
    result = parser._templates[0].results[0]
    assert result["card"]["code"] == "A"
    assert result["card"]["model"] == "MODEL-A"
    assert result["card"]["title"] == "FILTERED-CARD"


def test_cli_rejection_exit_code(tmp_path, capsys):
    approval = json.loads(APPROVAL.read_text(encoding="utf-8"))
    grants = [g for g in approval["granted"] if g != LOOKUP_GRANT]
    approval_file = tmp_path / "approval.json"
    approval_file.write_text(json.dumps({"granted": grants}), encoding="utf-8")
    exit_code = exporter.main([
        "export",
        "--root", str(MASTER / "root_acceptance.txt"),
        "--group", "temperature_card",
        "--approval", str(approval_file),
        "--out", str(tmp_path / "out.txt"),
        "--report", str(tmp_path / "report.json"),
        "--base-dir", str(PKG_DIR),
    ])
    assert exit_code == 2
    captured = capsys.readouterr()
    assert "拒绝" in captured.out or "未在获准表中" in captured.out
    assert not (tmp_path / "out.txt").exists()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
