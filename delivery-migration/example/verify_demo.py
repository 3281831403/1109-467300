#!/usr/bin/env python3
"""
GSB1109-PERSONAL-62772 交割列单位迁移 —— 小例端到端验证器。

在没有可监听 socket / 网络的沙箱里，直接使用真实 PostgreSQL 16 二进制的
单用户后端（`postgres --single`，走 stdin/stdout，不需要启动服务器、
不需要 Unix/TCP socket）依次执行：

  旧目录基线 -> 阶段A 两端探测 -> 改名保权/朴素DROP 诊断 ->
  发布一(round1) -> 阶段B 两端探测 -> 发布二(round2) -> 阶段C 探测 ->
  默认权限诊断 -> 新目录(catalog/new) 独立装载校验

每个阶段的原始输出保存在 example/logs/NN_*.log，并做关键结果断言。
仅使用 Python 标准库；用仓库 .venv/bin/python 或任意 python3 均可运行。

用法：
  python3 verify_demo.py            # 复用/初始化 example/.pgdemo
  REINIT=1 python3 verify_demo.py   # 删除并重建演示集群
  PG_BIN=/path/to/pg/bin python3 verify_demo.py
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PKG = HERE.parent
LOGDIR = HERE / "logs"
PGDATA = Path(os.environ.get("PGDATA", str(HERE / ".pgdemo")))
TARGET_PGDATA = Path(os.environ.get("TARGET_PGDATA", str(HERE / ".pgdemo-target")))


def find_pg_bin() -> Path:
    env = os.environ.get("PG_BIN")
    if env and (Path(env) / "postgres").exists():
        return Path(env)
    candidates = sorted(glob.glob("/Users/guo/.cache/uv/archive-v0/*/pgserver/pginstall/bin"))
    for c in candidates:
        if (Path(c) / "postgres").exists() and (Path(c) / "initdb").exists():
            return Path(c)
    found = shutil.which("postgres")
    if found:
        return Path(found).parent
    for c in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/lib/postgresql/16/bin"):
        if (Path(c) / "postgres").exists():
            return Path(c)
    raise SystemExit("找不到 PostgreSQL 二进制（设置 PG_BIN 或安装 postgresql）")


PG_BIN = find_pg_bin()


def normalize_sql(text: str) -> str:
    """把多行、带 psql 元命令与 -- 注释的 SQL 压成单行（单用户后端按行读取也无妨，
    这里统一成一个 simple-query 字符串；本包 SQL 的字符串字面量内不含 '--' 或反斜杠元命令）。"""
    kept = []
    for raw in text.splitlines():
        line = raw
        stripped = line.lstrip()
        if stripped.startswith("\\"):  # psql 元命令（\set ...）
            continue
        idx = line.find("--")
        if idx != -1:
            line = line[:idx]
        kept.append(line)
    return " ".join(part.strip() for part in " ".join(kept).split()) + "\n"


def init_cluster(pgdata: Path) -> None:
    if (pgdata / "PG_VERSION").exists() and os.environ.get("REINIT") != "1":
        return
    if pgdata.exists() and os.environ.get("REINIT") == "1":
        shutil.rmtree(pgdata)
    pgdata.parent.mkdir(parents=True, exist_ok=True)
    pgdata.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [str(PG_BIN / "initdb"), "-D", str(pgdata), "-U", "postgres",
         "--auth=trust", "-E", "UTF8", "--no-locale"],
        capture_output=True, text=True,
    )
    (LOGDIR / f"initdb_{pgdata.name}.log").write_text(res.stdout + "\n" + res.stderr, encoding="utf-8")
    if res.returncode != 0:
        raise SystemExit(f"initdb 失败: {res.stderr[-2000:]}")


def run_sql_file(sql_path: Path, log_name: str, pgdata: Path = PGDATA,
                 prepend_role: str | None = None) -> dict:
    LOGDIR.mkdir(parents=True, exist_ok=True)
    sql = normalize_sql(sql_path.read_text(encoding="utf-8"))
    if prepend_role:
        sql = f"SET ROLE {prepend_role}; " + sql
    proc = subprocess.run(
        [str(PG_BIN / "postgres"), "--single", "-D", str(pgdata), "postgres"],
        input=sql, capture_output=True, text=True, timeout=180,
    )
    log_path = LOGDIR / log_name
    log_path.write_text(
        f"$ postgres --single -D {pgdata} postgres < {sql_path.name}\n"
        f"$ PG_BIN={PG_BIN}\n"
        f"---- STDOUT ----\n{proc.stdout}\n---- STDERR ----\n{proc.stderr}\n",
        encoding="utf-8",
    )
    combined = proc.stdout + "\n" + proc.stderr
    return {"file": str(sql_path.relative_to(PKG)), "log": str(log_path.relative_to(PKG)),
            "rc": proc.returncode, "output": combined}


def run_inline(sql: str, log_name: str, pgdata: Path = PGDATA) -> dict:
    LOGDIR.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [str(PG_BIN / "postgres"), "--single", "-D", str(pgdata), "postgres"],
        input=normalize_sql(sql), capture_output=True, text=True, timeout=180,
    )
    log_path = LOGDIR / log_name
    log_path.write_text(
        f"$ inline probe\n---- STDOUT ----\n{proc.stdout}\n---- STDERR ----\n{proc.stderr}\n",
        encoding="utf-8",
    )
    return {"log": str(log_path.relative_to(PKG)), "rc": proc.returncode,
            "output": proc.stdout + "\n" + proc.stderr}


# (日志序号, 阶段名, SQL 文件(相对包根), 该日志必须出现的片段, 该日志必须出现的 ERROR 关键词或 None)
STAGES = [
    ("00", "基线-角色与schema", "catalog/old/00_roles_and_schema.sql", [], None),
    ("01", "基线-第一版目录(MV空)", "catalog/old/01_settle_first_version.sql", [], None),
    ("02", "A 旧端查临时旧名视图", "example/probes/p01_stage_a_old_view.sql",
     ['signed_qty = "12.0000"', 'signed_qty = "7.5000"', 'signed_qty = "3.0000"'], None),
    ("03", "A 旧端查未刷新MV(未填充报错)", "example/probes/p02_stage_a_old_mv_empty.sql",
     ["A_old_mv_no_refresh"], 'materialized view "mv_signed_qty_old_unit" has not been populated'),
    ("04", "A 新端未启用被拒", "example/probes/p03_stage_a_new_denied.sql",
     ["A_new_not_enabled"], "permission denied for table delivery_order"),
    ("05", "诊断 改名保权(回滚)", "example/probes/p04_diag_rename_survival.sql",
     ['diag_rename_old_col', 'signed_qty = "12.0000"', 'diag_rename_new_col_via_legacy_grant',
      'signed_qty_shares = "1200.0000"'], None),
    ("06", "诊断 朴素DROP被依赖阻止", "example/probes/p05_diag_naive_drop_blocked.sql",
     [], "because other objects depend on it"),
    ("07", "发布一 R1 事务", "rounds/round1_transition_enable_new_reader.sql",
     [], None),  # 脚本无结果集；只要求日志中无 ERROR
    ("08", "B 旧端旧列(3行)", "example/probes/p06_stage_b_old_line.sql",
     ['B_old_line_old_unit', 'signed_qty = "12.0000"',
      'signed_qty = "7.5000"', 'signed_qty = "3.0000"'], None),
    ("09", "B 旧端试新列被拒(列级收口)", "example/probes/p07_stage_b_old_newcol_deny.sql",
     ["B_old_try_new_col"], "permission denied for view v_delivery_signed_qty_transition"),
    ("10", "B 旧端MV已刷新(聚合完整)", "example/probes/p08_stage_b_old_mv.sql",
     ['B_old_mv_refreshed', 'signed_qty_old_lots = "19.5000"', 'delivery_lines = "2"',
      'signed_qty_old_lots = "3.0000"', 'delivery_lines = "1"'], None),
    ("11", "B 新端自有新列(3行)", "example/probes/p09_stage_b_new_own.sql",
     ['B_new_own_columns', 'signed_qty_shares = "1200.0000"',
      'signed_qty_shares = "750.0000"', 'signed_qty_shares = "300.0000"'], None),
    ("12", "B 新端试旧列被拒", "example/probes/p10_stage_b_new_oldcol_deny.sql",
     ["B_new_try_old_col"], "permission denied for view v_delivery_signed_qty_transition"),
    ("13", "B 新端试金额列被拒", "example/probes/p11_stage_b_new_amount_deny.sql",
     ["B_new_try_amount"], "permission denied for table delivery_order"),
    ("14", "B 新端SELECT *被拒", "example/probes/p12_stage_b_new_star_deny.sql",
     ["B_new_star"], "permission denied for view v_delivery_signed_qty_transition"),
    ("15", "B 新端试旧MV被拒", "example/probes/p13_stage_b_new_mv_deny.sql",
     ["B_new_try_mv"], "permission denied for materialized view mv_signed_qty_old_unit"),
    ("16", "目录/ACL/依赖核对(R1后)", "example/probes/p18_stage_c_catalog.sql",
     ["C_remaining_objects", "v_delivery_signed_qty_transition"], None),
    ("17", "发布二 R2 事务", "rounds/round2_retire_old_interface.sql", [], None),
    ("18", "C 旧端旧列已撤(列不存在)", "example/probes/p14_stage_c_old_denied.sql",
     ["C_old_after_retire"], 'column "signed_qty" does not exist'),
    ("18b", "C 旧端查新视图现存列被拒(默认授权已撤)", "example/probes/p14b_stage_c_old_existing_col_deny.sql",
     ["C_old_existing_col"], "permission denied for view v_delivery_signed_qty_transition"),
    ("19", "C 旧MV已删除", "example/probes/p15_stage_c_old_mv_gone.sql",
     ["C_old_mv_dropped"], "does not exist"),
    ("20", "C 新端仍可取新列(3行)", "example/probes/p16_stage_c_new_works.sql",
     ['C_new_still_works', 'signed_qty_shares = "1200.0000"',
      'signed_qty_shares = "750.0000"', 'signed_qty_shares = "300.0000"'], None),
    ("21", "C 新端金额列仍被拒", "example/probes/p17_stage_c_new_amount_deny.sql",
     ["C_new_amount_still_denied"], "permission denied for table delivery_order"),
    ("22", "C 目录终态核对", "example/probes/p18_stage_c_catalog.sql",
     ["C_table_columns", "signed_qty_shares", "settled_amount_cny"], None),
    ("23", "诊断 默认权限向前生效", "example/probes/p19_diag_default_priv.sql",
     ["diag_default_priv", 'note = "default-priv-forward-effect"'], None),
]


def main() -> int:
    LOGDIR.mkdir(parents=True, exist_ok=True)
    # 默认每次运行都重建演示集群，保证基线 CREATE ROLE/CREATE 不与上次运行冲突；
    # 显式 REINIT=0 可复用已初始化的 PGDATA。
    os.environ.setdefault("REINIT", "1")
    print(f"[pg] binaries: {PG_BIN}")
    print(f"[pg] main data: {PGDATA}")
    init_cluster(PGDATA)

    results = []
    failures = []
    for idx, label, rel, must, errkw in STAGES:
        sql_path = PKG / rel
        log_name = f"{idx}_{label.replace('/', '_').replace(' ', '_')}.log"
        as_owner = idx in ("07", "17")  # 发布脚本生产中以 schema 属主 settle_owner 执行
        r = run_sql_file(sql_path, log_name, prepend_role="settle_owner" if as_owner else None)
        out = r["output"]
        problems = []
        if "ERROR:" in out and errkw is None:
            problems.append("unexpected ERROR in log")
        if errkw is not None and errkw not in out:
            problems.append(f"expected ERROR keyword {errkw!r} not found")
        for needle in must:
            if needle not in out:
                problems.append(f"missing marker {needle!r}")
        status = "PASS" if not problems else "FAIL"
        if problems:
            failures.append((idx, label, problems))
        results.append({"idx": idx, "label": label, "file": rel, "log": r["log"],
                        "status": status, "problems": problems})
        print(f"[{status}] {idx} {label}  -> {r['log']}")
        for p in problems:
            print(f"        ! {p}")

    # 新目录独立装载校验（第二个集群）：证明 catalog/new 规格可执行且输出正确
    print(f"[pg] target data: {TARGET_PGDATA}")
    init_cluster(TARGET_PGDATA)
    t0 = run_sql_file(PKG / "catalog/old/00_roles_and_schema.sql", "90_target_roles.log", TARGET_PGDATA)
    t1 = run_sql_file(PKG / "catalog/new/01_new_transition_catalog.sql", "91_target_catalog.log", TARGET_PGDATA)
    tq = run_inline(
        "SELECT 'target_view' AS probe, delivery_id, contract_code, signed_qty, signed_qty_shares "
        "FROM settle.v_delivery_signed_qty_transition ORDER BY delivery_id;",
        "92_target_query.log", TARGET_PGDATA)
    target_ok = ('signed_qty = "12.0000"' in tq["output"]
                 and 'signed_qty_shares = "1200.0000"' in tq["output"]
                 and "ERROR:" not in t1["output"] and "ERROR:" not in t0["output"])
    print(f"[{'PASS' if target_ok else 'FAIL'}] 90 新目录(catalog/new)独立装载与查询")
    if not target_ok:
        failures.append(("90", "target catalog", ["new catalog load/query mismatch"]))
    results.append({"idx": "90", "label": "新目录独立装载", "status": "PASS" if target_ok else "FAIL"})

    (LOGDIR / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {"total": len(results), "failed": len(failures), "failures": failures}
    (LOGDIR / "verification_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n==== {len(results)}-{len(failures)} stages failed ====" if failures else f"\n==== ALL {len(results)} STAGES PASSED ====")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
