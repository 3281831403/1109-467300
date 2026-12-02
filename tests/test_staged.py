"""
Tests for formencode.staged: dependency-declared segmented validation.

This file is the executable specification of the two-shift maintenance
order scenario (GSB1109-PERSONAL-59385):

* the first shift records temperature raw string ``"32"`` while the supply
  unit is still missing; the temperature column reports ``等待单位`` and the
  built-in Celsius default is never written into a checked column;
* another record with unit and quantity already signed validates normally on
  the first pass;
* when the last shift supplies Fahrenheit, the closing calculation reads
  Celsius ``0`` (32 F == 0 C);
* correcting a field that only feeds the attachment hint does not re-invoke
  the metrology conversion (cache reuse, only affected steps re-run);
* a dependency cycle between two preprocessors is reported with both step
  labels and the concrete keys, independent of input dict order;
* the completed table is re-validated through the ordinary ``Schema`` path
  with the same Schema;
* without staged mode the old Schema behaviour is unchanged and only steps
  that declare dependencies are wired into the graph.
"""

import re

import pytest

from formencode import Invalid, Schema, validators
from formencode.api import Validator
from formencode.staged import (
    DependencyCycleError,
    DependencyWait,
    Pending,
    StagedWorkstation,
    assert_dependency_order,
    build_dependency_plan,
    declare_dependencies,
    run_staged,
)


def _identity_translation(message):
    return message


def setup_module(module):
    import builtins
    builtins._ = _identity_translation


def teardown_module(module):
    import builtins
    if hasattr(builtins, '_'):
        del builtins._


UNIT_CELSIUS = {"C", "c", "摄氏", "celsius", "°C"}
UNIT_FAHRENHEIT = {"F", "f", "华氏", "fahrenheit", "°F"}

CHANGE_NO_RE = re.compile(r"^CHG-([A-Z])-\d{3,}$")
ORDER_NO_RE = re.compile(r"^MO-([A-Z])-\d{3,}$")


def celsius_from(raw_temperature, unit):
    value = float(str(raw_temperature).strip())
    if unit in UNIT_FAHRENHEIT:
        converted = (value - 32.0) * 5.0 / 9.0
    else:
        converted = value
    if isinstance(converted, float) and converted.is_integer():
        return int(converted)
    return converted


class UnitMeasure(Validator):
    """计量单位 / 供应单位核验，带内置摄氏默认值。"""

    if_missing = "C"

    def to_python(self, value, state=None):
        if not isinstance(value, str):
            raise Invalid("不支持的计量单位: %r" % (value,), value, state)
        normalized = value.strip()
        if normalized in UNIT_CELSIUS:
            return "C"
        if normalized in UNIT_FAHRENHEIT:
            return "F"
        raise Invalid("不支持的计量单位: %s" % value, value, state)


class ChangeOrderNo(Validator):
    """改单号核验：格式 + 与维护单号的站点一致（声明读 order_no）。"""

    staged_reads = ("order_no",)

    def to_python(self, value, state=None):
        if not isinstance(value, str) or not CHANGE_NO_RE.match(value.strip()):
            raise Invalid("改单号格式应为 CHG-<站点>-<序号>: %r" % (value,),
                          value, state)
        site = CHANGE_NO_RE.match(value.strip()).group(1)
        full_dict = getattr(state, "full_dict", None)
        order_no = full_dict.get("order_no") if isinstance(full_dict, dict) \
            else None
        if order_no:
            match = ORDER_NO_RE.match(str(order_no).strip())
            if match and match.group(1) != site:
                raise Invalid("改单号站点与维护单号不一致", value, state)
        return value.strip()


class TemperatureRaw(Validator):
    """温度原字符串 -> 数值的基础转换（与单位无关）。"""

    def to_python(self, value, state=None):
        try:
            return float(str(value).strip())
        except (TypeError, ValueError):
            raise Invalid("温度必须是数字: %r" % (value,), value, state)


class ShiftRulePre(Validator):
    """真实 pre 步骤：按班次解析适用规则，声明读 shift / 写 applicable_rule。"""

    staged_reads = ("shift",)
    staged_writes = ("applicable_rule",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = 0

    def to_python(self, value_dict, state=None):
        self.calls += 1
        shift = str(value_dict.get("shift", "")).strip().lower()
        rules = {
            "1": "standard", "early": "standard", "早班": "standard",
            "2": "closing", "late": "closing", "末班": "closing",
        }
        result = dict(value_dict)
        result["applicable_rule"] = rules.get(shift, "standard")
        return result


class TemperatureConversionChained(Validator):
    """
    实际计量转换：温度原字符串 + 供应单位 -> 摄氏值。

    声明读 temperature/unit，写 temperature_c；单位未到时抛出
    :class:`DependencyWait`（等待单位），绝不静默默认摄氏。
    """

    staged_reads = ("temperature", "unit")
    staged_writes = ("temperature_c",)
    wait_message = "等待单位"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.conversion_calls = 0

    def to_python(self, value_dict, state=None):
        unit = value_dict.get("unit")
        if unit is None or str(unit).strip() == "":
            raise DependencyWait("等待单位", missing=("unit",),
                                 key="temperature_c")
        temperature = value_dict.get("temperature")
        if temperature is None or str(temperature).strip() == "":
            raise DependencyWait("等待温度", missing=("temperature",),
                                 key="temperature_c")
        self.conversion_calls += 1
        result = dict(value_dict)
        result["temperature_c"] = celsius_from(temperature, unit)
        return result


class ClosingAccounting(Validator):
    """关账计算 chained 步骤：读摄氏温度与数量，写关账摘要。"""

    staged_reads = ("temperature_c", "quantity")
    staged_writes = ("closing_summary", "closing_temperature_c")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = 0
        self.last_temperature_c = None
        self.last_quantity = None

    def to_python(self, value_dict, state=None):
        temperature_c = value_dict.get("temperature_c")
        quantity = value_dict.get("quantity")
        missing = tuple(key for key, value in (
            ("temperature_c", temperature_c), ("quantity", quantity))
            if value is None)
        if missing:
            raise DependencyWait("等待关账依赖: %s" % ", ".join(missing),
                                 missing=missing, key="closing_summary")
        self.calls += 1
        self.last_temperature_c = temperature_c
        self.last_quantity = quantity
        result = dict(value_dict)
        result["closing_temperature_c"] = temperature_c
        result["closing_summary"] = "关账计算读取摄氏 %s 度，数量 %s" % (
            temperature_c, quantity)
        return result


class AttachmentHint(Validator):
    """只影响附件提示的 chained 步骤：读 attachment_note，写 attachment_hint。"""

    staged_reads = ("attachment_note",)
    staged_writes = ("attachment_hint",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = 0

    def to_python(self, value_dict, state=None):
        note = value_dict.get("attachment_note")
        if note is None or str(note).strip() == "":
            raise DependencyWait("等待附件提示字段",
                                 missing=("attachment_note",),
                                 key="attachment_hint")
        self.calls += 1
        result = dict(value_dict)
        result["attachment_hint"] = "附件提示：%s" % note
        return result


def build_maintenance_schema():
    """
    Build a fresh Schema instance with real pre / field / chained steps,
    each carrying declared read/write dependencies.  A factory keeps the
    per-record call counters isolated.
    """

    class MaintenanceOrderSchema(Schema):
        allow_extra_fields = True

        order_no = validators.String(not_empty=True)
        change_no = ChangeOrderNo()
        unit = UnitMeasure()
        quantity = validators.Int(not_empty=True, min=1)
        temperature = TemperatureRaw()
        attachment_note = validators.String()
        shift = validators.String()

        pre_validators = [ShiftRulePre()]
        chained_validators = [
            TemperatureConversionChained(),
            ClosingAccounting(),
            AttachmentHint(),
        ]

    return MaintenanceOrderSchema()


def test_first_shift_waits_for_unit_without_defaulting_celsius():
    schema = build_maintenance_schema()
    workstation = StagedWorkstation(schema)
    meter = schema.chained_validators[0]
    closing = schema.chained_validators[1]
    shift_pre = schema.pre_validators[0]

    report = workstation.submit({
        "order_no": "MO-A-001",
        "change_no": "CHG-A-001",
        "temperature": "32",
        "shift": "1",
    })

    assert report.status == "pending"
    assert report.errors == {}

    marker = report.values["temperature_c"]
    assert isinstance(marker, Pending)
    assert str(marker) == "等待单位"
    assert marker.message == "等待单位"
    assert marker.missing == ("unit",)
    assert marker.reason == "dependency"
    assert report.pending["temperature_c"] is marker

    # The unit field declares the built-in Celsius default, but it must not
    # be materialised while the dependency set is incomplete.
    assert schema.fields["unit"].if_missing == "C"
    assert "unit" not in workstation.inputs
    assert workstation.raw_view().get("unit") is None
    assert workstation.py_view.get("unit") is None
    assert report.pending["unit"].reason == "default"
    assert report.pending["unit"].default == "C"
    assert str(report.values["unit"]).startswith("内置默认值")

    # The metrology conversion is never called with the guessed default.
    assert meter.conversion_calls == 0
    assert closing.calls == 0

    # Steps whose inputs were actually present still run for real.
    assert report.values["change_no"] == "CHG-A-001"
    assert report.values["order_no"] == "MO-A-001"
    assert report.values["temperature"] == 32.0
    assert report.values["applicable_rule"] == "standard"
    assert shift_pre.calls == 1

    # The report is a plain-data serialisable structure too.
    data = report.to_dict()
    assert data["status"] == "pending"
    assert data["values"]["temperature_c"] == "等待单位"
    assert data["pending"]["temperature_c"]["missing"] == ["unit"]


def test_complete_record_with_unit_and_quantity_validates_first_pass():
    schema = build_maintenance_schema()
    workstation = StagedWorkstation(schema)
    meter = schema.chained_validators[0]
    closing = schema.chained_validators[1]
    hint = schema.chained_validators[2]

    report = workstation.submit({
        "order_no": "MO-B-009",
        "change_no": "CHG-B-009",
        "unit": "摄氏",
        "quantity": "7",
        "temperature": "32",
        "attachment_note": "首轮附件记录",
        "shift": "1",
    })

    assert report.status == "complete", report.pending
    assert report.errors == {}
    assert report.is_valid

    assert report.values["unit"] == "C"
    assert report.values["quantity"] == 7
    assert report.values["temperature_c"] == 32
    assert meter.conversion_calls == 1
    assert closing.calls == 1
    assert closing.last_temperature_c == 32
    assert closing.last_quantity == 7
    assert report.values["closing_temperature_c"] == 32
    assert hint.calls == 1
    assert report.values["attachment_hint"] == "附件提示：首轮附件记录"


def test_last_shift_fahrenheit_closing_reads_celsius_zero_then_cache():
    schema = build_maintenance_schema()
    workstation = StagedWorkstation(schema)
    meter = schema.chained_validators[0]
    closing = schema.chained_validators[1]
    hint = schema.chained_validators[2]
    shift_pre = schema.pre_validators[0]

    workstation.submit({
        "order_no": "MO-A-001",
        "change_no": "CHG-A-001",
        "temperature": "32",
        "shift": "1",
    })

    # Last shift supplies Fahrenheit and the signed quantity.
    report = workstation.submit({"unit": "F", "quantity": "10",
                                 "shift": "2"})

    assert report.pending  # attachment_note still missing in this record
    assert report.errors == {}
    # Reasons are preserved when a pending result is served from cache.
    assert report.pending["attachment_note"].reason == "input"
    assert report.pending["attachment_hint"].reason == "dependency"
    assert report.values["temperature_c"] == 0
    assert meter.conversion_calls == 1
    assert closing.last_temperature_c == 0
    assert closing.last_quantity == 10
    assert report.values["closing_temperature_c"] == 0
    assert "摄氏 0" in report.values["closing_summary"]
    assert report.values["applicable_rule"] == "closing"
    assert shift_pre.calls == 2

    # Correct a field that only affects the attachment hint.
    calls_before = meter.conversion_calls
    report_correction = workstation.submit(
        {"attachment_note": "更正后的附件清单.pdf"})

    assert report_correction.status == "complete"
    assert report_correction.errors == {}
    assert meter.conversion_calls == calls_before == 1
    assert closing.calls == 1
    assert hint.calls == 1
    assert report_correction.values["attachment_hint"] == \
        "附件提示：更正后的附件清单.pdf"

    # Only the attachment field and its chained hint step were re-evaluated;
    # the metrology chain was served from cache.
    assert set(report_correction.executed) == {
        "field:attachment_note", "chained:2"}
    assert "chained:0" in report_correction.cached
    assert "chained:1" in report_correction.cached
    assert "field:unit" in report_correction.cached
    assert "field:temperature" in report_correction.cached

    info = workstation.cache_info()
    assert info["hits"] >= 4
    assert info["entries"] == len(workstation.plan.steps)


def test_completed_table_revalidates_through_ordinary_schema():
    schema = build_maintenance_schema()
    workstation = StagedWorkstation(schema)
    workstation.submit({
        "order_no": "MO-A-001",
        "change_no": "CHG-A-001",
        "temperature": "32",
        "shift": "1",
    })
    workstation.submit({"unit": "F", "quantity": "10", "shift": "2"})
    workstation.submit({"attachment_note": "更正后的附件清单.pdf"})

    full_table = {
        "order_no": "MO-A-001",
        "change_no": "CHG-A-001",
        "unit": "F",
        "quantity": "10",
        "temperature": "32",
        "attachment_note": "更正后的附件清单.pdf",
        "shift": "2",
    }

    # Same Schema object, ordinary one-pass submission (no staged session).
    revalidated = schema.to_python(full_table)

    assert revalidated["unit"] == "F"
    assert revalidated["quantity"] == 10
    assert revalidated["temperature"] == 32.0
    assert revalidated["temperature_c"] == 0
    assert revalidated["closing_temperature_c"] == 0
    assert "摄氏 0" in revalidated["closing_summary"]
    assert revalidated["attachment_hint"] == \
        "附件提示：更正后的附件清单.pdf"
    assert revalidated["applicable_rule"] == "closing"
    assert revalidated["change_no"] == "CHG-A-001"

    # A fresh instance of the same Schema class gives the same result.
    assert schema.__class__().to_python(full_table)["temperature_c"] == 0


def test_real_validation_failures_are_reported_separately_from_pending():
    schema = build_maintenance_schema()
    workstation = StagedWorkstation(schema)

    report = workstation.submit({
        "order_no": "MO-A-001",
        "change_no": "CHG-X-001",
        "unit": "K",
        "quantity": "-3",
        "temperature": "hot",
        "attachment_note": "附件",
        "shift": "1",
    })

    assert report.status == "invalid"
    assert isinstance(report.errors["change_no"], Invalid)
    assert isinstance(report.errors["unit"], Invalid)
    assert isinstance(report.errors["quantity"], Invalid)
    assert isinstance(report.errors["temperature"], Invalid)
    assert "站点" in str(report.errors["change_no"])
    assert "不支持的计量单位" in str(report.errors["unit"])

    unpacked = report.unpack_errors()
    assert "unit" in unpacked
    with pytest.raises(Invalid):
        report.raise_for_errors()


class CyclePreA(Validator):
    staged_label = "循环预处理 A"
    staged_reads = ("beta_value",)
    staged_writes = ("alpha_value",)

    def to_python(self, value_dict, state=None):
        result = dict(value_dict)
        result["alpha_value"] = result.get("beta_value", 0) + 1
        return result


class CyclePreB(Validator):
    staged_label = "循环预处理 B"
    staged_reads = ("alpha_value",)
    staged_writes = ("beta_value",)

    def to_python(self, value_dict, state=None):
        result = dict(value_dict)
        result["beta_value"] = result.get("alpha_value", 0) + 1
        return result


class CycleSchema(Schema):
    allow_extra_fields = True
    pre_validators = [CyclePreA(), CyclePreB()]


class ReversedCycleSchema(Schema):
    allow_extra_fields = True
    pre_validators = [CyclePreB(), CyclePreA()]


def test_dependency_cycle_names_both_preprocessors_and_keys():
    plan = build_dependency_plan(CycleSchema)
    assert plan.cycles
    error = plan.cycle_error()
    assert isinstance(error, DependencyCycleError)
    message = str(error)
    assert "循环预处理 A" in message
    assert "循环预处理 B" in message
    assert "alpha_value" in error.keys
    assert "beta_value" in error.keys
    assert {"alpha_value", "beta_value"} <= set(error.keys)
    participating = {step.label for step in error.steps}
    assert {"循环预处理 A", "循环预处理 B"} <= participating

    with pytest.raises(DependencyCycleError) as excinfo:
        StagedWorkstation(CycleSchema())
    assert "循环预处理 A" in str(excinfo.value)
    assert "循环预处理 B" in str(excinfo.value)
    assert {"alpha_value", "beta_value"} <= set(excinfo.value.keys)

    with pytest.raises(DependencyCycleError):
        assert_dependency_order(CycleSchema)

    # Declaration order must not matter.
    reversed_plan = build_dependency_plan(ReversedCycleSchema)
    assert reversed_plan.cycles
    assert set(reversed_plan.cycle_keys) == {"alpha_value", "beta_value"}


@pytest.mark.parametrize("first_key,second_key", [
    ("alpha_value", "beta_value"),
    ("beta_value", "alpha_value"),
])
def test_cycle_detection_independent_of_input_dict_order(first_key,
                                                         second_key):
    data = {first_key: "1", second_key: "2"}
    workstation = StagedWorkstation(CycleSchema(), raise_on_cycle=False)
    with pytest.raises(DependencyCycleError) as excinfo:
        workstation.submit(data)
    assert {"alpha_value", "beta_value"} <= set(excinfo.value.keys)
    assert "循环预处理 A" in str(excinfo.value)
    assert "循环预处理 B" in str(excinfo.value)


def test_builtin_default_fills_only_on_final_complete_pass():
    class DefaultDependentSchema(Schema):
        allow_extra_fields = True
        unit = UnitMeasure()
        temperature = TemperatureRaw()
        chained_validators = [TemperatureConversionChained()]

    workstation = StagedWorkstation(DefaultDependentSchema())

    first = workstation.submit({"temperature": "32"})
    assert str(first.values["temperature_c"]) == "等待单位"
    assert first.pending["unit"].reason == "default"
    assert workstation.py_view.get("unit") is None
    assert workstation.schema.chained_validators[0].conversion_calls == 0

    final = workstation.finalize()
    assert final.status == "complete", final.pending
    assert final.values["unit"] == "C"
    assert final.values["temperature_c"] == 32
    assert workstation.schema.chained_validators[0].conversion_calls == 1


def test_run_staged_helper_and_schema_entry_point():
    schema = build_maintenance_schema()
    report = run_staged(schema, [
        {"order_no": "MO-C-001", "change_no": "CHG-C-001",
         "temperature": "32", "shift": "1"},
        {"unit": "C", "quantity": "1", "attachment_note": "附件",
         "shift": "1"},
    ])
    assert report.status == "complete"
    assert report.values["temperature_c"] == 32

    workstation = schema.staged_workstation()
    assert isinstance(workstation, StagedWorkstation)
    quick = workstation.submit({
        "order_no": "MO-D-001", "change_no": "CHG-D-001",
        "unit": "C", "quantity": "2", "temperature": "32",
        "attachment_note": "x", "shift": "1"})
    assert quick.is_valid


def test_old_schema_path_unchanged_with_dependency_metadata():
    class DeclaredChainedSchema(Schema):
        a = validators.String()
        b = validators.String()
        chained_validators = [
            declare_dependencies(
                validators.FieldsMatch("a", "b"),
                reads=("a", "b"), writes=("match",),
                label="字段一致校验"),
        ]

    result = DeclaredChainedSchema().to_python({"a": "x", "b": "x"})
    assert result == {"a": "x", "b": "x"}

    with pytest.raises(Invalid) as excinfo:
        DeclaredChainedSchema().to_python({"a": "x", "b": "y"})
    errors = excinfo.value.unpack_errors()
    assert "b" in errors or "a" in errors

    # Dependency metadata alone never changes plain Schema validation.
    plain = Schema()
    assert plain.to_python({}) == {}
