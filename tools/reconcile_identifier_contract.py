#!/usr/bin/env python3
"""Reconcile legacy Marshmallow identifier validation with the device contract.

The work order (GSB1109-PERSONAL-59508) asks for one APISpec ``pattern`` per
identifier column that a foreign device evaluates with *whole-string*
matching, while the legacy Marshmallow entry point runs every attached
``Regexp`` validator with start-anchored ``re.match`` plus a ``Length``
judgement (real orders allow at most 80 bytes; the handled charset is ASCII
letters, digits and hyphen, so characters == bytes).

This tool:

1. builds the Marshmallow field exactly as the legacy entry point would
   (all ``Regexp`` validators + ``Length``);
2. generates the APISpec property through the patched
   ``apispec.ext.marshmallow`` converter (one merged ``pattern`` plus
   ``minLength``/``maxLength``);
3. checks the new full-string contract against the original validators
   value by value -- the explicit ticket vectors, an exhaustive short
   corpus over the identifier alphabet and random longer strings;
4. records mutually exclusive constraints and expressions outside the
   supported device dialect as a pending-review list;
5. writes ``task-output/identifier-contract.json`` and
   ``task-output/reconciliation-report.md``.

Built-in cases encode every concrete scenario from the work-order prompt.
The real (unquoted) suffix columns can be supplied with ``--columns`` using
``task-output/identifier-columns.example.json`` as the template.

Exit code is non-zero when a reconciliation mismatch is found.  Expected
diagnostic columns (a synthetic contradiction / unsupported expression) are
reported, not treated as failures.
"""

import argparse
import itertools
import json
import random
import re
import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path

from marshmallow import ValidationError, fields, validate

from apispec import APISpec
from apispec.ext.marshmallow import MarshmallowPlugin
from apispec.ext.marshmallow.regex_merge import merge_regexp_validators

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = REPO_ROOT / "task-output"
MAX_BYTES = 80

# The column quoted verbatim in the work-order prompt.
TICKET_COLUMN = {
    "name": "ticket_identifier_ab_cd",
    "kind": "work_order_verbatim",
    "description": "工单明示列：两条 Regexp 与长度范围",
    "regexes": [r"AB[0-9]{1,3}", r"A[BCD][13579][0-9]$"],
    "length_min": None,
    "length_max": MAX_BYTES,
    "vectors": [
        {"value": "AB10", "expected_combined": True, "note": "两条都过"},
        {"value": "AB20", "expected_combined": False, "note": "只过第一条"},
        {"value": "AC14", "expected_combined": False, "note": "只过第二条"},
        {"value": "AB14", "expected_combined": True, "note": "交集内号码"},
        {"value": "AB30", "expected_combined": True, "note": "交集内号码"},
        {"value": "AB00", "expected_combined": False, "note": "第二位数字不在 [13579]"},
    ],
}

# Same-shape self-check columns for the two work-order columns whose
# expressions are described only as "start-match and allow a remaining
# suffix".  Their literals are representative of that shape; replace them
# with the real column definitions via --columns.
SUFFIX_COLUMNS = [
    {
        "name": "suffix_prefix_pair_alpha",
        "kind": "suffix_self_check",
        "description": "同型自检：两条均从头命中且允许后缀（字母+数字前缀）",
        "regexes": [r"[A-Z]{2}[0-9]{3}", r"[A-Z]{2}[0-9]{2}"],
        "length_min": None,
        "length_max": MAX_BYTES,
        "vectors": [
            {"value": "AB123", "expected_combined": True, "note": "无前缀后缀"},
            {"value": "AB123-BATCH7", "expected_combined": True, "note": "带允许的剩余后缀"},
            {"value": "AB123456", "expected_combined": True, "note": "数字后缀"},
            {"value": "AB12", "expected_combined": False, "note": "前缀位数不足"},
        ],
    },
    {
        "name": "suffix_prefix_pair_hyphen",
        "kind": "suffix_self_check",
        "description": "同型自检：两条均从头命中且允许后缀（短横前缀）",
        "regexes": [r"AB-[0-9]{4}", r"[A-Z]{2}-[0-9]{4}"],
        "length_min": None,
        "length_max": MAX_BYTES,
        "vectors": [
            {"value": "AB-1234", "expected_combined": True, "note": "无前缀后缀"},
            {"value": "AB-1234-X2026", "expected_combined": True, "note": "带允许的剩余后缀"},
            {"value": "AB-9999-extra", "expected_combined": True, "note": "带短横后缀"},
            {"value": "AC-1234", "expected_combined": False, "note": "第一条要求字面 AB-"},
        ],
    },
]

DIAGNOSTIC_COLUMNS = [
    {
        "name": "conflict_demo_mutually_exclusive",
        "kind": "diagnostic_conflict",
        "description": "机制演示：两条定长、字符集互斥的表达式",
        "regexes": [r"[0-9]{3}$", r"[A-Z]{3}$"],
        "length_min": None,
        "length_max": MAX_BYTES,
        "vectors": [],
    },
    {
        "name": "review_demo_unsupported_lookahead",
        "kind": "diagnostic_review",
        "description": "机制演示：含设备不支持的前后查找，需单列待核",
        "regexes": [r"AB(?=1)[0-9]", r"AB[0-9]"],
        "length_min": None,
        "length_max": MAX_BYTES,
        "vectors": [],
    },
]

PROBE_ALPHABET = "AB0123456789CD-"


def build_field(column):
    validators = [validate.Regexp(pattern) for pattern in column["regexes"]]
    length_kwargs = {}
    if column.get("length_min") is not None:
        length_kwargs["min"] = column["length_min"]
    if column.get("length_max") is not None:
        length_kwargs["max"] = column["length_max"]
    if length_kwargs:
        validators.append(validate.Length(**length_kwargs))
    return fields.Str(validate=validators)


def original_entry_accepts(field, value):
    """Run the legacy entry's validators exactly as Marshmallow does."""
    failures = []
    for validator in field.validators:
        try:
            validator(value)
        except ValidationError as exc:
            messages = exc.messages if hasattr(exc, "messages") else [str(exc)]
            failures.append(
                {
                    "validator": type(validator).__name__,
                    "pattern": getattr(getattr(validator, "regex", None), "pattern", None),
                    "messages": messages,
                }
            )
    return (not failures), failures


def contract_accepts(property_dict, value):
    if "pattern" in property_dict:
        if re.fullmatch(property_dict["pattern"], value) is None:
            return False
    length = len(value)
    if "minLength" in property_dict and length < property_dict["minLength"]:
        return False
    if "maxLength" in property_dict and length > property_dict["maxLength"]:
        return False
    return True


def probe_corpus(column):
    values = [vector["value"] for vector in column.get("vectors", [])]
    seen = set(values)
    for length in range(0, 5):
        for combo in itertools.product(PROBE_ALPHABET, repeat=length):
            value = "".join(combo)
            if value not in seen:
                seen.add(value)
                values.append(value)
    rng = random.Random(110959508)
    for _ in range(250):
        length = rng.randint(0, MAX_BYTES)
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"
        value = "".join(rng.choice(alphabet) for _ in range(length))
        if value not in seen:
            seen.add(value)
            values.append(value)
    # Explicit 81-byte boundary probes (ASCII -> bytes == chars).
    values.append("A" * (MAX_BYTES + 1))
    return values


def reconcile_column(plugin, column):
    field = build_field(column)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        property_dict = plugin.converter.field2property(field)
    warning_messages = [
        {"category": type(w.message).__name__, "message": str(w.message)}
        for w in caught
    ]

    regex_validators = [
        v for v in field.validators
        if isinstance(getattr(v, "regex", None), type(re.compile("")))
    ]
    length_validators = [
        v for v in field.validators
        if hasattr(v, "min") and hasattr(v, "max") and hasattr(v, "equal")
    ]
    merge_result = merge_regexp_validators(regex_validators, length_validators)

    corpus = probe_corpus(column)
    mismatches = []
    coverage_gaps = []
    vector_checks = []
    per_regex_vector = []

    for vector in column.get("vectors", []):
        value = vector["value"]
        original_ok, failures = original_entry_accepts(field, value)
        contract_ok = contract_accepts(property_dict, value)
        each_regex = []
        for validator in regex_validators:
            each_regex.append(
                {
                    "pattern": validator.regex.pattern,
                    "matches": validator.regex.match(value) is not None,
                }
            )
        per_regex_vector.append({"value": value, "regexes": each_regex})
        expected = vector.get("expected_combined", original_ok)
        vector_checks.append(
            {
                "value": value,
                "note": vector.get("note", ""),
                "original_entry_accepts": original_ok,
                "contract_accepts": contract_ok,
                "expected_accepts": expected,
                "match": original_ok == contract_ok == expected,
                "byte_length": len(value.encode("ascii", errors="replace")),
            }
        )
        if not (original_ok == contract_ok) and not merge_result.issues:
            mismatches.append(
                {"value": value, "original": original_ok, "contract": contract_ok}
            )

    # Full corpus differential.
    corpus_checked = 0
    if "pattern" in property_dict:
        for value in corpus:
            original_ok, _ = original_entry_accepts(field, value)
            contract_ok = contract_accepts(property_dict, value)
            corpus_checked += 1
            if merge_result.issues:
                # The emitted pattern only covers the translatable subset.
                # It must still be exact for that subset + the length check;
                # strings the excluded validators would reject are recorded as
                # coverage gaps that justify the pending-review list.
                supported_regex_ok = all(
                    regex_validators[index].regex.match(value) is not None
                    for index in merge_result.merged_indexes
                )
                length_ok = all(_validator_passes(validator, value)
                                for validator in length_validators)
                claimed_ok = supported_regex_ok and length_ok
                if contract_ok != claimed_ok:
                    mismatches.append(
                        {
                            "value": value[:120],
                            "original": claimed_ok,
                            "contract": contract_ok,
                            "scope": "supported_subset",
                        }
                    )
                elif contract_ok and not original_ok:
                    coverage_gaps.append(value[:120])
            elif original_ok != contract_ok:
                mismatches.append(
                    {
                        "value": value[:120],
                        "original": original_ok,
                        "contract": contract_ok,
                    }
                )
            if len(mismatches) >= 10:
                break
        coverage_gaps = coverage_gaps[:50]

    byte_ceiling_ok = None
    if "maxLength" in property_dict:
        byte_ceiling_ok = property_dict["maxLength"] <= MAX_BYTES

    enumeration_check = None
    if property_dict.get("pattern"):
        pattern = property_dict["pattern"]
        enumeration_check = {
            "pattern_length": len(pattern),
            "contains_top_level_alternation": "|" in pattern,
            "note": "合同为组合式正则，未枚举号码串",
        }

    return {
        "name": column["name"],
        "kind": column.get("kind", "custom"),
        "description": column.get("description", ""),
        "input_regexes": column["regexes"],
        "length_constraint": {
            "min": column.get("length_min"),
            "max": column.get("length_max"),
        },
        "property": property_dict,
        "warnings": warning_messages,
        "merge": merge_result.to_dict(),
        "vector_checks": vector_checks,
        "per_regex_vector": per_regex_vector,
        "corpus_size": len(corpus),
        "corpus_checked": corpus_checked,
        "mismatches": mismatches,
        "coverage_gaps": {
            "count": len(coverage_gaps),
            "examples": coverage_gaps,
            "note": "部分合同可收、但被未并入的待核表达式拒绝的号码；这正是需要人工核实的覆盖缺口",
        },
        "byte_ceiling_ok": byte_ceiling_ok,
        "enumeration_check": enumeration_check,
        "reconciled": not mismatches
        and (bool(merge_result.issues) or all(check["match"] for check in vector_checks)),
    }


def _validator_passes(validator, value):
    try:
        validator(value)
        return True
    except ValidationError:
        return False


def render_markdown(report):
    lines = []
    add = lines.append
    add("# 标识编号 APISpec 合同对账报告")
    add("")
    add("- 题目：GSB1109-PERSONAL-59508")
    add("- 生成时间（UTC）：{}".format(report["generated_at"]))
    add("- 处理范围：工单明确给出的无标志 ASCII 字母、数字、短横字符集正则；其余构造单列待核")
    add("- 原入口语义：Marshmallow `Regexp` 使用 `re.match`（串首匹配，尾部是否受限看每条表达式自身锚点）；`Length` 做长度判断；实单上限 {} 字节（本字符集下字符数=字节数）".format(MAX_BYTES))
    add("- 外地合同语义：单个 `pattern` 整串匹配，仅用字符类、分支、分组、普通次数；不使用前后查找、反向引用、allOf")
    add("")
    add("## 结论摘要")
    add("")
    add("| 列 | 合并后的整串 pattern | minLength | maxLength | 逐条对账 | 互斥/待核 |")
    add("|---|---|---|---|---|---|")
    for col in report["columns"]:
        pattern = col["property"].get("pattern", "（未产出 pattern）")
        if len(pattern) > 60:
            pattern = pattern[:57] + "..."
        if col["merge"]["empty"]:
            status = "无解（互斥）"
        elif col["merge"]["issues"]:
            status = "子集一致，待核"
        elif col["reconciled"]:
            status = "一致 ✅"
        else:
            status = "不一致 ❌"
        add(
            "| `{name}` | `{pattern}` | {min_len} | {max_len} | {status} | {diagnostics} |".format(
                name=col["name"],
                pattern=pattern.replace("|", "\\|"),
                min_len=col["property"].get("minLength", "—"),
                max_len=col["property"].get("maxLength", "—"),
                status=status,
                diagnostics=(
                    "互斥" if col["merge"]["empty"]
                    else ("待核 {} 项".format(len(col["merge"]["issues"])) if col["merge"]["issues"] else "无")
                ),
            )
        )
    add("")

    for col in report["columns"]:
        add("## 列 `{}` ({})".format(col["name"], col["kind"]))
        add("")
        if col["description"]:
            add(col["description"])
            add("")
        add("原表达式：")
        for index, pattern in enumerate(col["input_regexes"]):
            add("- #{} `{}`".format(index + 1, pattern))
        length = col["length_constraint"]
        add(
            "长度范围：min={min}, max={max}（字节上限 {ceiling}）".format(
                min=length["min"] if length["min"] is not None else "未声明",
                max=length["max"] if length["max"] is not None else "未声明",
                ceiling=MAX_BYTES,
            )
        )
        add("")
        add("生成的 APISpec 属性：")
        add("")
        add("```json")
        add(json.dumps(col["property"], ensure_ascii=False, indent=2))
        add("```")
        add("")
        if col["vector_checks"]:
            add("工单向量逐条对账（原入口 = 全部 Regexp + Length；合同 = 整串 pattern + 长度关键字）：")
            add("")
            add("| 号码 | 每条原表达式命中 | 原入口总判定 | 新合同整串判定 | 预期 | 结果 |")
            add("|---|---|---|---|---|---|")
            regex_hits = {
                item["value"]: ["`{}`{}".format(
                    h["pattern"], "✓" if h["matches"] else "✗"
                ) for h in item["regexes"]]
                for item in col["per_regex_vector"]
            }
            for check in col["vector_checks"]:
                hits = "<br>".join(regex_hits.get(check["value"], []))
                add(
                    "| `{value}` | {hits} | {orig} | {contract} | {expected} | {mark} |".format(
                        value=check["value"],
                        hits=hits,
                        orig="过" if check["original_entry_accepts"] else "拒",
                        contract="收" if check["contract_accepts"] else "拒",
                        expected="过" if check["expected_accepts"] else "拒",
                        mark="✅" if check["match"] else "❌",
                    )
                )
            add("")
            if col["kind"] == "work_order_verbatim":
                add("> 说明：`AB20` 只命中第一条 `AB[0-9]{1,3}`，`AC14` 只命中第二条 `A[BCD][13579][0-9]$`；原入口为合取，二者整体都应被拒，新合同 `AB[13579][0-9]` 同样拒绝。`AB10` 两条均命中，新合同收。")
                add("")
        add(
            "全量差分核对：语料 {} 条（工单向量 + 字母数字短横字母表长度 0–4 穷尽 + 随机至 80 字节 + 81 字节边界），实际比对 {} 条；真正的合并不一致 {} 条。".format(
                col["corpus_size"], col["corpus_checked"], len(col["mismatches"])
            )
        )
        if col["mismatches"]:
            add("")
            add("不一致样例：")
            for mismatch in col["mismatches"][:10]:
                add("- `{}` 原判定={} 合同={}".format(
                    mismatch["value"], mismatch["original"], mismatch["contract"]
                ))
        gaps = col.get("coverage_gaps") or {}
        if gaps.get("count"):
            add("")
            add(
                "部分合同覆盖缺口：{} 条号码会被已并入的子集合同收下、却被未并入的待核表达式拒绝（示例：{}）。这正是待核表达式必须先人工核实、不能直接交付的原因。".format(
                    gaps["count"],
                    "、".join("`{}`".format(example) for example in gaps["examples"][:5]),
                )
            )
        add("")
        if col["enumeration_check"]:
            add(
                "反枚举检查：合并 pattern 长度 {} 字符，含顶层分支={}；未把号码枚举成一串合同。".format(
                    col["enumeration_check"]["pattern_length"],
                    col["enumeration_check"]["contains_top_level_alternation"],
                )
            )
            add("")
        if col["byte_ceiling_ok"] is not None:
            add("80 字节上限检查：`maxLength={}` ≤ {} → {}。".format(
                col["property"].get("maxLength"), MAX_BYTES,
                "通过" if col["byte_ceiling_ok"] else "不通过",
            ))
            add("")
        if col["merge"]["conflicts"]:
            add("**互斥限制（组合无解）：**")
            for conflict in col["merge"]["conflicts"]:
                add("- 表达式索引 {}：`{}` —— {}".format(
                    conflict["indexes"],
                    "`、`".join(conflict["patterns"]),
                    conflict["reason"],
                ))
            add("")
        if col["merge"]["issues"]:
            add("**待核清单（不在双方支持范围内，未自动并入合同）：**")
            for issue in col["merge"]["issues"]:
                add(
                    "- 索引 {}：`{}` —— {}".format(
                        issue.get("index"), issue.get("pattern"), issue["reason"]
                    )
                )
            add("")
        if col["warnings"]:
            add("生成器告警：")
            for warning in col["warnings"]:
                add("- `{}`: {}".format(warning["category"], warning["message"]))
            add("")
        if col["merge"]["empty"]:
            conclusion = "组合无解：已标清互斥的真实限制，合同不产出 pattern，需业务侧裁决或改写表达式。"
        elif col["merge"]["issues"]:
            conclusion = "可自动合并的支持子集与原规则逐条一致；但存在 {} 项不在双方支持范围的表达式（见待核清单与覆盖缺口），核实前不应把该合同当作完整合同交付外地设备。".format(len(col["merge"]["issues"]))
        elif col["mismatches"]:
            conclusion = "存在合并不一致，见上，需修复生成器。"
        else:
            conclusion = "原入口的各条 Regexp 校验与长度判断，和新合同的整串 pattern + 长度关键字逐条一致。"
        add("对账结论：{}".format(conclusion))
        add("")
    add("## 复现方式")
    add("")
    add("```bash")
    add(".venv/bin/python -m pytest tests/test_regex_merge.py tests/test_ext_marshmallow_field.py -q")
    add(".venv/bin/python tools/reconcile_identifier_contract.py")
    add("# 接入真实的另外两条后缀列（先复制模板并填入真实表达式）：")
    add("cp task-output/identifier-columns.example.json task-output/identifier-columns.json")
    add(".venv/bin/python tools/reconcile_identifier_contract.py --columns task-output/identifier-columns.json")
    add("```")
    add("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--columns",
        type=Path,
        help="JSON file with real column definitions (see identifier-columns.example.json)",
    )
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args(argv)

    args.out_dir.mkdir(parents=True, exist_ok=True)

    plugin = MarshmallowPlugin()
    APISpec(
        title="Identifier contract reconciliation",
        version="1.0",
        openapi_version="3.0.0",
        plugins=(plugin,),
    )

    if args.columns:
        columns = json.loads(args.columns.read_text(encoding="utf-8"))
        if isinstance(columns, dict):
            columns = columns.get("columns", [])
    else:
        columns = [TICKET_COLUMN] + SUFFIX_COLUMNS + DIAGNOSTIC_COLUMNS

    report = {
        "question_id": "GSB1109-PERSONAL-59508",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "max_bytes": MAX_BYTES,
        "columns": [],
    }
    hard_failure = False
    for column in columns:
        result = reconcile_column(plugin, column)
        report["columns"].append(result)
        if result["mismatches"]:
            hard_failure = True

    json_path = args.out_dir / "identifier-contract.json"
    md_path = args.out_dir / "reconciliation-report.md"
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    md_path.write_text(render_markdown(report), encoding="utf-8")

    print("Wrote {}".format(json_path))
    print("Wrote {}".format(md_path))
    for col in report["columns"]:
        if col["mismatches"]:
            status = "FAIL"
        elif col["merge"]["empty"]:
            status = "CONFLICT"
        elif col["merge"]["issues"]:
            status = "REVIEW"
        else:
            status = "OK"
        print(
            "  [{status}] {name}: pattern={pattern} mismatches={mismatches} "
            "coverage_gaps={gaps} issues={issues} conflicts={conflicts}".format(
                status=status,
                name=col["name"],
                pattern=col["property"].get("pattern"),
                mismatches=len(col["mismatches"]),
                gaps=col.get("coverage_gaps", {}).get("count", 0),
                issues=len(col["merge"]["issues"]),
                conflicts=len(col["merge"]["conflicts"]),
            )
        )
    return 1 if hard_failure else 0


if __name__ == "__main__":
    sys.exit(main())
