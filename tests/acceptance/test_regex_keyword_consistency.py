import json

import pytest

UNICODE_WORK_ORDER_PATTERN = r"^工\p{L}+$"

# first contract: patternProperties + additionalProperties: false
SCHEMA_PATTERN_PROPERTIES = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "patternProperties": {UNICODE_WORK_ORDER_PATTERN: {"type": "integer"}},
    "additionalProperties": False,
}

# second contract: conditional patternProperties + unevaluatedProperties: false
SCHEMA_CONDITIONAL = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {"mode": {"type": "string"}},
    "allOf": [
        {
            "if": {
                "properties": {"mode": {"const": "active"}},
                "required": ["mode"],
            },
            "then": {
                "patternProperties": {
                    UNICODE_WORK_ORDER_PATTERN: {"type": "integer"}
                }
            },
        }
    ],
    "unevaluatedProperties": False,
}

# same shape as the two contracts, but using only syntax the python engine supports
ASCII_WORK_ORDER_PATTERN = r"^工[A-Za-z]+$"
SCHEMA_PATTERN_PROPERTIES_ASCII = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "patternProperties": {ASCII_WORK_ORDER_PATTERN: {"type": "integer"}},
    "additionalProperties": False,
}
SCHEMA_CONDITIONAL_ASCII = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "properties": {"mode": {"type": "string"}},
    "allOf": [
        {
            "if": {
                "properties": {"mode": {"const": "active"}},
                "required": ["mode"],
            },
            "then": {
                "patternProperties": {ASCII_WORK_ORDER_PATTERN: {"type": "integer"}}
            },
        }
    ],
    "unevaluatedProperties": False,
}


def _write(tmp_path, name, data):
    path = tmp_path / name
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _run_schema(run_line, tmp_path, *, schema, instance, extra_args=()):
    schemafile = _write(tmp_path, "schema.json", schema)
    doc = _write(tmp_path, "instance.json", instance)
    return run_line(
        [
            "check-jsonschema",
            *extra_args,
            "--schemafile",
            str(schemafile),
            str(doc),
        ]
    )


@pytest.mark.parametrize(
    ("instance", "exit_code", "expected_path", "expected_message"),
    [
        ({"工价": 2}, 0, None, None),
        (
            {"工价": "2"},
            1,
            "$['工价']",
            "'2' is not of type 'integer'",
        ),
        (
            {"工1": 2},
            1,
            "$",
            "'工1' does not match any of the regexes",
        ),
    ],
)
def test_pattern_properties_additional_properties_uses_selected_engine(
    run_line,
    tmp_path,
    instance,
    exit_code,
    expected_path,
    expected_message,
):
    result = _run_schema(
        run_line,
        tmp_path,
        schema=SCHEMA_PATTERN_PROPERTIES,
        instance=instance,
    )
    assert result.exit_code == exit_code, result.stdout + result.stderr
    if expected_path is not None:
        assert f"{tmp_path / 'instance.json'}::{expected_path}:" in result.stdout
        assert expected_message in result.stdout


@pytest.mark.parametrize(
    ("instance", "exit_code", "expected_path"),
    [
        ({"mode": "active", "工价": 2}, 0, None),
        ({"mode": "inactive", "工价": 2}, 1, "$"),
    ],
)
def test_unevaluated_properties_respects_branch_evaluation(
    run_line,
    tmp_path,
    instance,
    exit_code,
    expected_path,
):
    result = _run_schema(
        run_line,
        tmp_path,
        schema=SCHEMA_CONDITIONAL,
        instance=instance,
    )
    assert result.exit_code == exit_code, result.stdout + result.stderr
    if expected_path is not None:
        assert f"{tmp_path / 'instance.json'}::{expected_path}:" in result.stdout
        assert "Unevaluated properties are not allowed" in result.stdout
        assert "'工价' was unexpected" in result.stdout


@pytest.mark.parametrize(
    "schema",
    (SCHEMA_PATTERN_PROPERTIES, SCHEMA_CONDITIONAL),
    ids=("patternProperties", "unevaluatedProperties"),
)
def test_python_engine_rejects_unicode_property_escape_at_schema_check(
    run_line, tmp_path, schema
):
    result = _run_schema(
        run_line,
        tmp_path,
        schema=schema,
        instance={"mode": "active", "工价": 2},
        extra_args=["--regex-variant", "python"],
    )
    assert result.exit_code == 1
    # a schema-stage failure, not a crash raised while reading the instance
    assert "schemafile was not valid" in result.stderr
    assert "does not support the schema regex" in result.stderr
    assert "'python' regex variant" in result.stderr
    assert r"^工\\p{L}+$" in result.stderr
    # error location is given as a schema path
    assert "patternProperties" in result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize(
    ("schema", "instance", "exit_code", "expected_text"),
    [
        (SCHEMA_PATTERN_PROPERTIES_ASCII, {"工a": 2}, 0, None),
        (
            SCHEMA_PATTERN_PROPERTIES_ASCII,
            {"工a": "2"},
            1,
            "$['工a']: '2' is not of type 'integer'",
        ),
        (
            SCHEMA_PATTERN_PROPERTIES_ASCII,
            {"工1": 2},
            1,
            "'工1' does not match any of the regexes",
        ),
        (SCHEMA_CONDITIONAL_ASCII, {"mode": "active", "工a": 2}, 0, None),
        (
            SCHEMA_CONDITIONAL_ASCII,
            {"mode": "inactive", "工a": 2},
            1,
            "Unevaluated properties are not allowed",
        ),
    ],
)
def test_ascii_compatible_schemas_run_under_python_engine(
    run_line, tmp_path, schema, instance, exit_code, expected_text
):
    result = _run_schema(
        run_line,
        tmp_path,
        schema=schema,
        instance=instance,
        extra_args=["--regex-variant", "python"],
    )
    assert result.exit_code == exit_code, result.stdout + result.stderr
    if expected_text is not None:
        assert expected_text in result.stdout


def test_disable_regex_format_does_not_change_keyword_coverage(run_line, tmp_path):
    # '--disable-formats regex' only affects the "format": "regex" check;
    # 'patternProperties' membership for additional/unevaluated properties must
    # still use the selected engine, even for patterns the python engine rejects
    result = _run_schema(
        run_line,
        tmp_path,
        schema=SCHEMA_PATTERN_PROPERTIES,
        instance={"工价": 2},
        extra_args=["--disable-formats", "regex"],
    )
    assert result.exit_code == 0, result.stdout + result.stderr

    result = _run_schema(
        run_line,
        tmp_path,
        schema=SCHEMA_PATTERN_PROPERTIES,
        instance={"工1": 2},
        extra_args=["--disable-formats", "regex"],
    )
    assert result.exit_code == 1
    assert "'工1' does not match any of the regexes" in result.stdout
