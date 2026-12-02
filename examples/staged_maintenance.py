#!/usr/bin/env python
"""
Two-shift maintenance order: dependency-declared segmented validation demo.

Run with the project virtualenv (or any Python with FormEncode installed)::

    .venv/bin/python examples/staged_maintenance.py

The script walks through the whole GSB1109-PERSONAL-59385 scenario:

1. first shift records temperature raw string "32" while the supply unit is
   missing -> the temperature column waits with "等待单位"; the built-in
   Celsius default is never written into a checked column;
2. another record with unit and quantity signed validates immediately;
3. the last shift supplies Fahrenheit -> the closing calculation reads
   Celsius 0 (32 F == 0 C);
4. correcting an attachment-only field does not re-invoke the metrology
   conversion (cache reuse, only the affected chain re-runs);
5. a dependency cycle between two preprocessors is reported with both step
   labels and the concrete keys;
6. the completed table is re-validated with the ordinary Schema path.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from formencode import Schema, validators
from formencode.api import Invalid, Validator
from formencode.staged import (
    DependencyCycleError,
    DependencyWait,
    StagedWorkstation,
)

CELSIUS_UNITS = {"C", "摄氏", "celsius"}
FAHRENHEIT_UNITS = {"F", "华氏", "fahrenheit"}


def to_celsius(raw_temperature, unit):
    value = float(raw_temperature)
    if unit in FAHRENHEIT_UNITS:
        converted = (value - 32.0) * 5.0 / 9.0
    else:
        converted = value
    return int(converted) if float(converted).is_integer() else converted


class UnitMeasure(Validator):
    """计量单位核验；未赋值时的内置默认是摄氏（分段模式下会被暂缓填入）。"""

    if_missing = "C"

    def to_python(self, value, state=None):
        if value in CELSIUS_UNITS:
            return "C"
        if value in FAHRENHEIT_UNITS:
            return "F"
        raise Invalid("不支持的计量单位: %r" % (value,), value, state)


class ChangeOrderNo(Validator):
    """改单号核验，声明读取维护单号 order_no。"""

    staged_reads = ("order_no",)

    def to_python(self, value, state=None):
        if not (isinstance(value, str) and value.startswith("CHG-")):
            raise Invalid("改单号应以 CHG- 开头: %r" % (value,), value, state)
        full_dict = getattr(state, "full_dict", None)
        order_no = full_dict.get("order_no") if isinstance(full_dict, dict) \
            else None
        if order_no and not value[4:].split("-")[0] == \
                str(order_no).split("-")[1]:
            raise Invalid("改单号与维护单号站点不一致", value, state)
        return value


class TemperatureRaw(Validator):
    def to_python(self, value, state=None):
        try:
            return float(str(value).strip())
        except (TypeError, ValueError):
            raise Invalid("温度必须是数字: %r" % (value,), value, state)


class ShiftRulePre(Validator):
    """真实 pre 步骤：按班次解析适用规则。"""

    staged_reads = ("shift",)
    staged_writes = ("applicable_rule",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = 0

    def to_python(self, value_dict, state=None):
        self.calls += 1
        shift = str(value_dict.get("shift", ""))
        result = dict(value_dict)
        result["applicable_rule"] = "closing" if shift in ("2", "末班") \
            else "standard"
        return result


class TemperatureConversion(Validator):
    """实际计量转换（带调用计数）：温度 + 单位 -> 摄氏 temperature_c。"""

    staged_reads = ("temperature", "unit")
    staged_writes = ("temperature_c",)
    wait_message = "等待单位"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.conversion_calls = 0

    def to_python(self, value_dict, state=None):
        unit = value_dict.get("unit")
        if not unit:
            raise DependencyWait("等待单位", missing=("unit",),
                                 key="temperature_c")
        self.conversion_calls += 1
        result = dict(value_dict)
        result["temperature_c"] = to_celsius(
            value_dict["temperature"], unit)
        return result


class ClosingAccounting(Validator):
    """关账计算 chained 步骤：读取摄氏温度与数量。"""

    staged_reads = ("temperature_c", "quantity")
    staged_writes = ("closing_summary", "closing_temperature_c")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.last_temperature_c = None

    def to_python(self, value_dict, state=None):
        temperature_c = value_dict.get("temperature_c")
        quantity = value_dict.get("quantity")
        if temperature_c is None or quantity is None:
            raise DependencyWait("等待关账依赖",
                                 missing=("temperature_c", "quantity"),
                                 key="closing_summary")
        self.last_temperature_c = temperature_c
        result = dict(value_dict)
        result["closing_temperature_c"] = temperature_c
        result["closing_summary"] = "关账读取摄氏 %s，数量 %s" % (
            temperature_c, quantity)
        return result


class AttachmentHint(Validator):
    """只影响附件提示的 chained 步骤。"""

    staged_reads = ("attachment_note",)
    staged_writes = ("attachment_hint",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.calls = 0

    def to_python(self, value_dict, state=None):
        note = value_dict.get("attachment_note")
        if not note:
            raise DependencyWait("等待附件提示字段",
                                 missing=("attachment_note",),
                                 key="attachment_hint")
        self.calls += 1
        result = dict(value_dict)
        result["attachment_hint"] = "附件提示：%s" % note
        return result


def build_schema():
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
            TemperatureConversion(),
            ClosingAccounting(),
            AttachmentHint(),
        ]

    return MaintenanceOrderSchema()


def show(title, report):
    print("\n== %s ==" % title)
    print("status:", report.status)
    for key, marker in sorted(report.pending.items()):
        print("  pending %s: %s (missing=%s, reason=%s)"
              % (key, marker.message, marker.missing, marker.reason))
    for key, error in sorted(report.errors.items()):
        print("  error   %s: %s" % (key, error))
    interesting = ("temperature_c", "closing_temperature_c",
                   "closing_summary", "attachment_hint",
                   "applicable_rule", "unit", "quantity")
    for key in interesting:
        if key in report.values and key not in report.pending:
            print("  value   %s = %r" % (key, report.values[key]))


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


def main():
    schema = build_schema()
    workstation = StagedWorkstation(schema)
    meter = schema.chained_validators[0]
    closing = schema.chained_validators[1]
    hint = schema.chained_validators[2]

    first = workstation.submit({
        "order_no": "MO-A-001",
        "change_no": "CHG-A-001",
        "temperature": "32",
        "shift": "1",
    })
    show("早班：温度 32 已录，供应单位未到", first)
    assert str(first.values["temperature_c"]) == "等待单位"
    assert meter.conversion_calls == 0
    assert workstation.py_view.get("unit") is None

    other = StagedWorkstation(build_schema()).submit({
        "order_no": "MO-B-009",
        "change_no": "CHG-B-009",
        "unit": "摄氏",
        "quantity": "7",
        "temperature": "32",
        "attachment_note": "首轮附件",
        "shift": "1",
    })
    show("另一实录：单位与数量已签，本栏照常先校验", other)
    assert other.status == "complete"
    assert other.values["temperature_c"] == 32

    last = workstation.submit({"unit": "F", "quantity": "10", "shift": "2"})
    show("末班补华氏：关账读摄氏 0", last)
    assert last.values["temperature_c"] == 0
    assert closing.last_temperature_c == 0
    assert meter.conversion_calls == 1

    corrected = workstation.submit(
        {"attachment_note": "更正后的附件清单.pdf"})
    show("更正附件提示字段：计量转换走缓存", corrected)
    assert corrected.status == "complete"
    assert meter.conversion_calls == 1
    assert hint.calls == 1
    assert set(corrected.executed) == {
        "field:attachment_note", "chained:2"}

    full_table = {
        "order_no": "MO-A-001",
        "change_no": "CHG-A-001",
        "unit": "F",
        "quantity": "10",
        "temperature": "32",
        "attachment_note": "更正后的附件清单.pdf",
        "shift": "2",
    }
    ordinary = schema.__class__().to_python(full_table)
    print("\n== 结尾：同一 Schema 普通提交复验 ==")
    print("temperature_c =", ordinary["temperature_c"])
    print("closing_summary =", ordinary["closing_summary"])
    print("attachment_hint =", ordinary["attachment_hint"])
    assert ordinary["temperature_c"] == 0
    assert ordinary["closing_temperature_c"] == 0

    print("\n== 依赖循环：工位无法排出顺序 ==")
    try:
        StagedWorkstation(CycleSchema())
    except DependencyCycleError as exc:
        print(str(exc))
        assert "循环预处理 A" in str(exc)
        assert "循环预处理 B" in str(exc)
        assert {"alpha_value", "beta_value"} <= set(exc.keys)
    else:
        raise AssertionError("cycle was not detected")

    print("\nAll scenario checks passed.")


if __name__ == "__main__":
    main()
