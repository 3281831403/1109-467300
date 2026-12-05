"""End-to-end pipeline: case -> optimisation -> workbooks -> on-disk checks
-> master dossier workbook -> plan.json -> REPORT.md."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import engine
from .case import build_case
from .checks import CheckReport, verify_artifacts
from .filing import build_acceptance_books, ensure_out_dirs, write_input_workbooks
from .reporting import build_master_workbook, render_markdown, write_plan_json

PACKAGE_ROOT = Path(__file__).resolve().parent
DEFAULT_OUT = PACKAGE_ROOT / "out"


@dataclass
class PipelineResult:
    out_dir: Path
    report: CheckReport
    optimization: dict
    master_path: Path
    plan_path: Path
    report_md_path: Path
    best_peak: int
    adopted_reserves: int


def run_pipeline(out_dir: Optional[Path | str] = None, emit_markdown: bool = True) -> PipelineResult:
    out_path = Path(out_dir) if out_dir is not None else DEFAULT_OUT
    dirs = ensure_out_dirs(out_path)

    case = build_case()
    optimization = engine.optimize(case)
    if not optimization["feasible"]:
        raise RuntimeError("optimizer found no feasible policy for the canonical case")
    optimization["naive"] = engine.naive_greedy_trace(case)

    write_input_workbooks(dirs, case)
    build_acceptance_books(dirs, case, optimization)
    report = verify_artifacts(out_path, case, optimization)

    master_path = build_master_workbook(dirs, case, optimization, report)
    plan_path = write_plan_json(dirs["trace"], case, optimization, report)

    report_md_path = PACKAGE_ROOT / "REPORT.md"
    if emit_markdown:
        report_md_path.write_text(
            render_markdown(case, optimization, report), encoding="utf-8")

    if not report.ok:
        failures = [f"[{item.cid}] {item.detail}" for item in report.items if not item.passed]
        raise RuntimeError("artifact verification failed:\n" + "\n".join(failures))

    return PipelineResult(
        out_dir=out_path,
        report=report,
        optimization=optimization,
        master_path=master_path,
        plan_path=plan_path,
        report_md_path=report_md_path,
        best_peak=optimization["best_peak"],
        adopted_reserves=len(optimization["adopted_reserves"]),
    )
