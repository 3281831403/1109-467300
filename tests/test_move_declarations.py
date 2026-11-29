import tomllib

import pytest
import tomlkit

import move_declarations
from move_declarations import MissingApprovalsError, plan_move

SAMPLE = """\
[[sources]]
name = "east"
hosts = [
  "10.0.0.1",
  "10.0.0.2",
]

[[sources.steps]]
action = "decode"  # 解码

# --- 审计配置，保留在原处 ---
[audit]
enabled = true

# 解码规则的说明，随规则表移动
[sources.steps.rules]
charset = "utf-8"

[[sources.steps]]
action = "load"  # 装载

[[sources]]
name = "west"

[[sources.steps]]
action = "load"  # 装载

[delivery.metrics]
batch.size = 50
"""

EXPECTED_FULL_MOVE = (
    "\n"
    "\n"
    "# --- 审计配置，保留在原处 ---\n"
    "[audit]\n"
    "enabled = true\n"
    "\n"
    "\n"
    "\n"
    "\n"
    "\n"
    "[delivery.metrics]\n"
    "batch.size = 50\n"
    "\n"
    "[[sources]]\n"
    'name = "east"\n'
    "hosts = [\n"
    '  "10.0.0.1",\n'
    '  "10.0.0.2",\n'
    "]\n"
    "\n"
    "[[sources.steps]]\n"
    'action = "decode"  # 解码\n'
    "\n"
    "# 解码规则的说明，随规则表移动\n"
    "[sources.steps.rules]\n"
    'charset = "utf-8"\n'
    "\n"
    "[[sources.steps]]\n"
    'action = "load"  # 装载\n'
    "\n"
    "[[sources]]\n"
    'name = "west"\n'
    "\n"
    "[[sources.steps]]\n"
    'action = "load"  # 装载\n'
)


def test_preview_lists_all_required_headers():
    plan = plan_move(SAMPLE, [16])
    assert [d.header_line for d in plan.required] == [1, 8, 16, 19, 22, 25]
    preview = plan.preview()
    for line in (1, 8, 16, 19, 22, 25):
        assert f"第 {line} 行" in preview


def test_partial_approval_points_out_missing_headers():
    plan = plan_move(SAMPLE, [16])
    missing = plan.missing(approved_lines=[1, 8, 19])
    assert [d.header_line for d in missing] == [22, 25]
    assert missing[0].header_text == "[[sources]]"
    assert missing[1].header_text == "[[sources.steps]]"
    preview = plan.preview(approved_lines=[1, 8, 19])
    assert "第 22 行" in preview and "第 25 行" in preview


def test_missing_approval_leaves_text_unchanged():
    plan = plan_move(SAMPLE, [16])
    with pytest.raises(MissingApprovalsError) as excinfo:
        plan.apply(approved_lines=[1, 8, 19], comment_assignments={15: 16})
    message = str(excinfo.value)
    assert "第 22 行 [[sources]]" in message
    assert "第 25 行 [[sources.steps]]" in message
    assert "原文不变" in message


def test_full_approval_moves_declarations_to_end():
    plan = plan_move(SAMPLE, [16])
    result = plan.apply(
        approved_lines=[1, 8, 19, 22, 25], comment_assignments={15: 16}
    )
    assert result == EXPECTED_FULL_MOVE
    tomlkit.parse(result)
    assert tomllib.loads(result) == tomllib.loads(SAMPLE)

    data = tomllib.loads(result)
    assert [s["name"] for s in data["sources"]] == ["east", "west"]
    east, west = data["sources"]
    assert [step["action"] for step in east["steps"]] == ["decode", "load"]
    assert east["steps"][0]["rules"] == {"charset": "utf-8"}
    assert "rules" not in east["steps"][1]
    assert [step["action"] for step in west["steps"]] == ["load"]
    assert "rules" not in west["steps"][0]
    assert data["audit"] == {"enabled": True}
    assert data["delivery"]["metrics"]["batch"]["size"] == 50

    audit_pos = result.index("[audit]")
    assert result.index("# --- 审计配置，保留在原处 ---") < audit_pos
    assert audit_pos < result.index("[delivery.metrics]") < result.index("[[sources]]")
    assert "batch.size = 50" in result


def test_subtable_of_last_array_element_moves_alone():
    plan = plan_move(SAMPLE, [25])
    assert [d.header_line for d in plan.required] == [25]
    result = plan.apply()
    assert tomllib.loads(result) == tomllib.loads(SAMPLE)


def test_identical_headers_are_selected_by_line():
    first_step = plan_move(SAMPLE, [8])
    assert 25 in [d.header_line for d in first_step.required]
    last_step = plan_move(SAMPLE, [25])
    assert [d.header_line for d in last_step.required] == [25]


def test_unassigned_comment_stays_behind():
    plan = plan_move(SAMPLE, [16])
    result = plan.apply(approved_lines=[1, 8, 19, 22, 25])
    assert tomllib.loads(result) == tomllib.loads(SAMPLE)
    remaining, _, moved = result.partition("[[sources]]\nname =")
    assert "# 解码规则的说明，随规则表移动" in remaining
    assert "# 解码规则的说明，随规则表移动" not in moved


def test_plain_table_with_dotted_key_moves_alone():
    plan = plan_move(SAMPLE, [28])
    assert [d.header_line for d in plan.required] == [28]
    result = plan.apply()
    assert "batch.size = 50" in result
    assert tomllib.loads(result) == tomllib.loads(SAMPLE)


def test_selecting_a_non_header_line_fails():
    with pytest.raises(ValueError):
        plan_move(SAMPLE, [2])


def test_assign_requires_standalone_comment():
    plan = plan_move(SAMPLE, [16])
    with pytest.raises(ValueError):
        plan.apply(approved_lines=[1, 8, 19, 22, 25], comment_assignments={9: 16})


def test_cli_preview_and_apply(tmp_path, capsys):
    toml_file = tmp_path / "sources.toml"
    toml_file.write_text(SAMPLE, encoding="utf-8")

    assert move_declarations.main([str(toml_file), "--select", "16"]) == 0
    out = capsys.readouterr().out
    assert "第 22 行" in out and "第 25 行" in out

    assert (
        move_declarations.main(
            [str(toml_file), "--select", "16", "--approve", "1", "8", "19", "--apply"]
        )
        == 1
    )
    assert toml_file.read_text(encoding="utf-8") == SAMPLE

    output = tmp_path / "out.toml"
    assert (
        move_declarations.main(
            [
                str(toml_file),
                "--select", "16",
                "--approve", "1", "8", "19", "22", "25",
                "--assign", "15:16",
                "--apply",
                "-o", str(output),
            ]
        )
        == 0
    )
    assert output.read_text(encoding="utf-8") == EXPECTED_FULL_MOVE
