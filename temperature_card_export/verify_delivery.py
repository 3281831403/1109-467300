#!/usr/bin/env python3
"""End-to-end verification for the TTP temperature-card export task.

Checks, in order:
  1. canonical approval-list export -> self-contained template in a clean
     delivery directory that has no copy of the original master tree;
  2. plain ``ttp`` parse of the exported template vs the original master
     reading of the temperature group for both probe types (parity);
  3. removal of one still-used approval entry (the probe ``map`` lookup and
     then the vars block) -> the exporter must clearly refuse;
  4. external custom-macro dependency -> precise blocking report;
  5. negative demos proving why the two naive shortcuts fail:
     same-name ``map`` conflation misidentifies probe codes, and shipping
     all root vars leaks unapproved fields.

Run from the repository root with the project interpreter, e.g.:
    .venv/bin/python temperature_card_export/verify_delivery.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List
import xml.etree.ElementTree as ET

PKG_DIR = Path(__file__).resolve().parent
WORKSPACE = PKG_DIR.parent
sys.path.insert(0, str(WORKSPACE))
sys.path.insert(0, str(PKG_DIR))

import exporter  # noqa: E402
from ttp import ttp  # noqa: E402

MASTER_DIR = PKG_DIR / "master"
ORIG_DIR = PKG_DIR / "originals"
DELIVERY_DIR = PKG_DIR / "delivery" / "standalone"
REPORTS_DIR = PKG_DIR / "reports"
TRAP_DIR = REPORTS_DIR / "trap_demo"
APPROVAL = PKG_DIR / "approval_list.json"
EXPORT_PATH = DELIVERY_DIR / "temperature_card_export.txt"

PROBES = [
    ("probe_type_1_pt100.txt", "1", "PT100 铂电阻(A级)", "ARCHIVE-RACK-01"),
    ("probe_type_2_ktype.txt", "2", "K型热电偶", "ARCHIVE-RACK-02"),
]

CHECKS: List[Dict[str, Any]] = []


def record(name: str, ok: bool, detail: str) -> bool:
    CHECKS.append({"check": name, "ok": bool(ok), "detail": detail})
    print("[{}] {} — {}".format("PASS" if ok else "FAIL", name, detail))
    return ok


@contextmanager
def chdir(path: Path):
    old = os.getcwd()
    os.chdir(str(path))
    try:
        yield
    finally:
        os.chdir(old)


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def baseline_temperature_result(probe_file: str) -> Dict[str, Any]:
    """Read the temperature card from the ORIGINAL master (cwd=master so its
    relative extend paths resolve exactly as on the on-site machine)."""
    data_text = (ORIG_DIR / probe_file).read_text(encoding="utf-8")
    with chdir(MASTER_DIR):
        parser = ttp(template="root_acceptance.txt", data=data_text, log_level="ERROR")
        parser.parse(one=True)
        for template_obj in parser._templates:
            if template_obj.name == "temperature_card_sub":
                return template_obj.results[0]
    raise RuntimeError("temperature_card_sub namespace not found in master run")


def plain_parse(template_path: Path, data_path: Path) -> Dict[str, Any]:
    """Factory-style ordinary parse: plain ttp, no custom functions."""
    parser = ttp(template=str(template_path), data=str(data_path), log_level="ERROR")
    parser.parse(one=True)
    return parser._templates[0].results[0]


def main() -> int:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    TRAP_DIR.mkdir(parents=True, exist_ok=True)
    DELIVERY_DIR.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ #
    # 1. Canonical approved export into the clean delivery location
    # ------------------------------------------------------------------ #
    report = exporter.run_export(
        root_template=MASTER_DIR / "root_acceptance.txt",
        group_name="temperature_card",
        approval_path=APPROVAL,
        out_path=EXPORT_PATH,
        report_path=REPORTS_DIR / "export_report.json",
        base_dir=PKG_DIR,
    )
    ok_export = record(
        "canonical_export_ok",
        report["status"] == "ok" and EXPORT_PATH.is_file(),
        "status={}, export={}".format(report["status"], EXPORT_PATH.relative_to(PKG_DIR)),
    )

    # The delivery directory must NOT contain the original master tree.
    has_master = (DELIVERY_DIR / "master").exists() or (DELIVERY_DIR / "root_acceptance.txt").exists()
    record(
        "delivery_without_original_tree",
        not has_master,
        "delivery dir {} contains no master/ or root template".format(DELIVERY_DIR.relative_to(PKG_DIR)),
    )

    # Stage copies of the two new originals next to the delivered template,
    # so the factory-style run is self-contained in the clean location.
    staged_originals = DELIVERY_DIR / "originals"
    staged_originals.mkdir(exist_ok=True)
    for probe_file, _, _, _ in PROBES:
        shutil.copy2(ORIG_DIR / probe_file, staged_originals / probe_file)

    export_text = EXPORT_PATH.read_text(encoding="utf-8")
    record(
        "export_is_self_contained",
        "<extend" not in export_text
        and "include=" not in export_text
        and 'template="./' not in export_text
        and 'template="master' not in export_text,
        "no <extend>/<include>/relative template references in delivery text "
        "(provenance ids in <doc> are documentation only)",
    )
    record(
        "export_disambiguates_map",
        'name="temperature_card_map"' in export_text
        and 'lookup("temperature_card_map"' in export_text
        and "ARCHIVE-RACK" not in export_text,
        "temperature map renamed/rewritten; cabinet map data absent",
    )

    # ------------------------------------------------------------------ #
    # 2. Parity: original master group read vs plain parse of export
    # ------------------------------------------------------------------ #
    parity_all = True
    parity_payload: Dict[str, Any] = {}
    for probe_file, code, expected_model, wrong_rack in PROBES:
        baseline = baseline_temperature_result(probe_file)
        delivered = plain_parse(EXPORT_PATH, staged_originals / probe_file)
        parity_payload[probe_file] = {"baseline": baseline, "delivered": delivered}
        same = baseline == delivered
        model = delivered.get("temperature_card", {}).get("probe_model")
        correct = model == expected_model
        parity_all &= same and correct
        print("    probe {} code {} -> probe_model={!r} (expected {!r})".format(
            probe_file, code, model, expected_model))
        record(
            "parity_{}".format(probe_file.split("_")[1]),
            same and correct,
            "export plain-parse equals master temperature group; model={}".format(model),
        )
    write_json(REPORTS_DIR / "parity_results.json", parity_payload)

    # Explicitly show the wrong-table outcome that the naive by-name merge
    # would produce, computed from a naive artifact built below.
    # ------------------------------------------------------------------ #
    # 3. Approval removal -> clear rejection
    # ------------------------------------------------------------------ #
    approval = json.loads(APPROVAL.read_text(encoding="utf-8"))

    without_lookup = dict(approval)
    without_lookup["granted"] = [
        gid for gid in approval["granted"]
        if gid != "master/temperature_card_sub.txt#lookup[map]"
    ]
    approval_no_lookup = REPORTS_DIR / "approval_without_lookup.json"
    write_json(approval_no_lookup, without_lookup)
    rej_lookup = exporter.run_export(
        root_template=MASTER_DIR / "root_acceptance.txt",
        group_name="temperature_card",
        approval_path=approval_no_lookup,
        out_path=REPORTS_DIR / "should_not_exist_lookup.txt",
        report_path=REPORTS_DIR / "rejection_lookup_report.json",
        base_dir=PKG_DIR,
    )
    lookup_rej_ok = (
        rej_lookup["status"] == "rejected_unapproved"
        and any(r["declaration_id"].endswith("#lookup[map]") for r in rej_lookup["rejections"])
        and any(
            any('lookup("map"' in s.get("line", "") for s in r["usage_sites"])
            for r in rej_lookup["rejections"]
        )
        and not (REPORTS_DIR / "should_not_exist_lookup.txt").exists()
    )
    record(
        "reject_when_lookup_grant_removed",
        lookup_rej_ok,
        "status={}; {}".format(rej_lookup["status"], rej_lookup["summary_zh"].splitlines()[0]),
    )
    print("    拒绝说明（lookup）：\n      " + rej_lookup["summary_zh"].replace("\n", "\n      "))

    without_vars = dict(approval)
    without_vars["granted"] = [
        gid for gid in approval["granted"]
        if gid != "master/temperature_card_sub.txt#vars[temperature_card_meta]"
    ]
    approval_no_vars = REPORTS_DIR / "approval_without_vars.json"
    write_json(approval_no_vars, without_vars)
    rej_vars = exporter.run_export(
        root_template=MASTER_DIR / "root_acceptance.txt",
        group_name="temperature_card",
        approval_path=approval_no_vars,
        out_path=REPORTS_DIR / "should_not_exist_vars.txt",
        report_path=REPORTS_DIR / "rejection_vars_report.json",
        base_dir=PKG_DIR,
    )
    vars_rej_ok = (
        rej_vars["status"] == "rejected_unapproved"
        and any(
            r["declaration_id"].endswith("#vars[temperature_card_meta]")
            for r in rej_vars["rejections"]
        )
        and any(
            any(
                'set("card_designation")' in s.get("line", "")
                or 'set("unit_suffix")' in s.get("line", "")
                for s in r["usage_sites"]
            )
            for r in rej_vars["rejections"]
        )
    )
    record(
        "reject_when_vars_grant_removed",
        vars_rej_ok,
        "status={}; usage sites reported for set() lines".format(rej_vars["status"]),
    )

    # Unknown group name -> unselectable segment report.
    miss_group = exporter.run_export(
        root_template=MASTER_DIR / "root_acceptance.txt",
        group_name="temperature_card_typo",
        approval_path=APPROVAL,
        report_path=REPORTS_DIR / "unselectable_group_report.json",
        base_dir=PKG_DIR,
    )
    record(
        "unselectable_group_reported",
        miss_group["status"] == "blocked_unselectable" and bool(miss_group["unselectable"]),
        miss_group["summary_zh"][:120],
    )

    # ------------------------------------------------------------------ #
    # 4. External custom macro dependency
    # ------------------------------------------------------------------ #
    macro_report = exporter.run_export(
        root_template=PKG_DIR / "macro_case" / "root_external_macro.txt",
        group_name="temperature_card",
        approval_path=PKG_DIR / "macro_case" / "approval_macro.json",
        out_path=REPORTS_DIR / "macro_case_export.txt",
        report_path=REPORTS_DIR / "macro_report.json",
        base_dir=PKG_DIR,
    )
    macro_block_ok = (
        macro_report["status"] == "blocked_external_dependency"
        and any(d["name"] == "probe_decoder" for d in macro_report["external_dependencies"])
        and any(
            "probe_decoder" in d.get("used_at", {}).get("line", "")
            for d in macro_report["external_dependencies"]
        )
        and not (REPORTS_DIR / "macro_case_export.txt").exists()
    )
    record(
        "external_macro_blocked_with_location",
        macro_block_ok,
        "status={}; deps={}".format(
            macro_report["status"],
            sorted({d["name"] for d in macro_report["external_dependencies"]}),
        ),
    )
    print("    宏限制说明：\n      " + macro_report["summary_zh"].replace("\n", "\n      "))

    # Prove the macro case only works when the external Python function is
    # registered by the site runtime (the thing the template export cannot
    # carry).
    def probe_decoder(data: str, *args: Any, **kwargs: Any):
        return "DECODED-{}".format(data), None

    macro_sample = PKG_DIR / "macro_case" / "macro_probe_sample.txt"
    macro_data = macro_sample.read_text(encoding="utf-8")
    parser_macro = ttp(log_level="ERROR")
    parser_macro.add_function(probe_decoder, scope="match", name="probe_decoder")
    parser_macro.add_template(str(PKG_DIR / "macro_case" / "root_external_macro.txt"))
    parser_macro.add_input(data=macro_data, input_name="probe", template_name="_all_")
    parser_macro.parse(one=True)
    macro_registered_result = parser_macro._templates[0].results[0]
    write_json(REPORTS_DIR / "macro_registered_result.json", macro_registered_result)
    decoded_code = macro_registered_result.get("temperature_card", {}).get("decoded_code")
    record(
        "macro_works_only_with_external_registration",
        decoded_code == "DECODED-1",
        "with add_function(probe_decoder): decoded_code={!r}".format(decoded_code),
    )

    # ------------------------------------------------------------------ #
    # 5. Negative trap demonstrations
    # ------------------------------------------------------------------ #
    project = exporter.TemplateProject(MASTER_DIR / "root_acceptance.txt", PKG_DIR)
    ns, target, _ = project.find_card("temperature_card")
    assert ns is not None and target is not None

    # 5a. Naive by-name registry: every lookup indexed by bare name across
    #     the whole master -> cabinet "map" overwrites temperature "map".
    by_name: Dict[str, exporter.Decl] = {}
    for namespace in project.namespaces:
        decls, _ = project.index_namespace(namespace)
        for decl in decls:
            if decl.kind == "lookup" and decl.name:
                by_name[decl.name] = decl
    naive_map_decl = by_name["map"]
    naive_map_xml = exporter._emit_decl_xml(naive_map_decl)
    card_group_xml = ET.tostring(target.element, encoding="unicode")
    naive_collision_text = (
        "<template name=\"naive_name_collision_trap\">\n"
        + naive_map_xml + "\n" + card_group_xml + "\n</template>\n"
    )
    naive_collision_path = TRAP_DIR / "naive_name_collision.txt"
    naive_collision_path.write_text(naive_collision_text, encoding="utf-8")

    collision_results: Dict[str, Any] = {}
    collision_ok = True
    for probe_file, code, expected_model, wrong_rack in PROBES:
        data_text = (ORIG_DIR / probe_file).read_text(encoding="utf-8")
        trap_parser = ttp(template=str(naive_collision_path), data=data_text, log_level="CRITICAL")
        trap_parser.parse(one=True)
        model = trap_parser._templates[0].results[0]["temperature_card"].get("probe_model")
        collision_results[probe_file] = {"naive_probe_model": model, "correct": expected_model}
        good = model == wrong_rack and model != expected_model
        collision_ok &= good
        print("    naive collision {} code {} -> {!r} (wrong table would give {!r})".format(
            probe_file, code, model, wrong_rack))
    write_json(TRAP_DIR / "trap_name_collision.json", collision_results)
    record(
        "trap_same_name_map_misidentifies",
        collision_ok,
        "naive by-name map merge yields cabinet rack codes for both probes",
    )

    # 5b. Naive wholesale root vars shipment leaks root_meta fields.
    root_ns = project.namespaces[0]
    root_decls, _ = project.index_namespace(root_ns)
    root_vars_decl = next(d for d in root_decls if d.kind == "vars" and d.name == "root_meta")
    temp_lookup_decl = next(
        d for d in project.index_namespace(ns)[0]
        if d.kind == "lookup" and d.name == "map"
    )
    naive_vars_text = (
        "<template name=\"naive_all_root_vars_trap\">\n"
        + exporter._emit_decl_xml(root_vars_decl) + "\n"
        + exporter._emit_decl_xml(temp_lookup_decl) + "\n"
        + card_group_xml + "\n</template>\n"
    )
    naive_vars_path = TRAP_DIR / "naive_all_root_vars.txt"
    naive_vars_path.write_text(naive_vars_text, encoding="utf-8")
    leak_parser = ttp(
        template=str(naive_vars_path),
        data=(ORIG_DIR / PROBES[0][0]).read_text(encoding="utf-8"),
        log_level="CRITICAL",
    )
    leak_parser.parse(one=True)
    leak_result = leak_parser._templates[0].results[0]
    leaked = leak_result.get("root_meta", {})
    canonical_result = plain_parse(EXPORT_PATH, staged_originals / PROBES[0][0])
    leak_ok = (
        bool(leaked.get("outsource_contact")) and bool(leaked.get("internal_ticket"))
        and "root_meta" not in canonical_result
    )
    write_json(TRAP_DIR / "trap_root_vars_leak.json", {
        "naive_root_meta": leaked,
        "canonical_keys": sorted(canonical_result.keys()),
    }, )
    record(
        "trap_all_root_vars_leaks_unapproved_fields",
        leak_ok,
        "naive export emits root_meta={}; canonical delivery keys={}".format(
            sorted(leaked.keys()), sorted(canonical_result.keys())
        ),
    )

    # ------------------------------------------------------------------ #
    # Summary
    # ------------------------------------------------------------------ #
    summary = {
        "all_passed": all(c["ok"] for c in CHECKS) and parity_all and ok_export,
        "checks": CHECKS,
        "artifacts": {
            "export": str(EXPORT_PATH.relative_to(PKG_DIR)),
            "export_report": str((REPORTS_DIR / "export_report.json").relative_to(PKG_DIR)),
            "rejection_lookup_report": str((REPORTS_DIR / "rejection_lookup_report.json").relative_to(PKG_DIR)),
            "rejection_vars_report": str((REPORTS_DIR / "rejection_vars_report.json").relative_to(PKG_DIR)),
            "macro_report": str((REPORTS_DIR / "macro_report.json").relative_to(PKG_DIR)),
            "trap_dir": str(TRAP_DIR.relative_to(PKG_DIR)),
        },
    }
    write_json(REPORTS_DIR / "verification_summary.json", summary)
    print("\n" + "=" * 78)
    print("TOTAL: {}/{} checks passed".format(
        sum(1 for c in CHECKS if c["ok"]), len(CHECKS)))
    print("SUMMARY:", json.dumps(summary["all_passed"]))
    return 0 if summary["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
