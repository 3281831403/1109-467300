# -*- coding: utf-8 -*-
import toml

from assembly import Assembly, Fragment
from demo_assembly import build


def test_binding_conflict_diagnosed():
    assembly = build(bindings=[("f3", "f4")])
    assert assembly.find_one() is None
    findings = assembly.diagnose()
    assert any("f3 -> f4" in line and "相斥" in line for line in findings)
    assert any("f1、f4、f2、f3" in line for line in findings)


def test_valid_order_after_removal():
    assembly = build(bindings=[])
    found = assembly.find_one()
    assert found is not None
    assert found["order"] == ["f1", "f4", "f2", "f3", "f6"]
    assert found["attribution"]["f4"] == "west-1"
    assert found["attribution"]["f3"] == "west-2"
    parsed = found["parsed"]
    west1, west2 = parsed["station"]
    assert west1["id"] == "west-1"
    assert west1["calibration"][0]["result"] == 0.98
    assert west2["transport"]["carrier"] == "agv-07"
    assert west2["transport"]["slot"] == 4
    assert west2["transport"]["eta"] == 12.5
    # 显示名重复不影响真实工位 ID
    assert west1["name"] == west2["name"] == "总装工位"


def test_quoted_table_is_independent():
    assembly = build(bindings=[])
    found = assembly.find_one()
    parsed = found["parsed"]
    assert parsed["station.calibration"]["note"].startswith("归档摘要")
    assert "calibration" not in parsed["station"][1]
    answer = assembly.check_invariant("f5")
    assert answer == {"invariant": True, "station": None}


def test_calibration_invariant_qc_variable():
    assembly = build(bindings=[])
    answer = assembly.check_invariant("f4")
    assert answer == {"invariant": True, "station": "west-1"}

    answer = assembly.check_invariant("f6")
    assert answer["invariant"] is False
    samples = answer["samples"]
    assert len(samples) == 2
    stations = set()
    for document, station in samples:
        parsed = toml.loads(document)
        stations.add(station)
        owner = parsed["station"][0 if station == "west-1" else 1]
        # 两站同值：数值无法区分归属，只能看结构
        assert owner["qc"]["limit"] == 5
    assert stations == {"west-1", "west-2"}


def test_unrelated_fragments_not_permuted():
    assembly = build(bindings=[])
    assembly.find_one()
    # 相关片只有 5 片（f1,f2,f3,f4,f6），上界 5! = 120；
    # 24 张无关片若被卷入将是 29! 量级
    assert assembly.candidates_evaluated <= 120


def test_duplicate_definition_reported():
    fragments = [
        Fragment("s1", '[[station]]\nid = "west-1"\n'),
        Fragment("t1", '[station.transport]\ncarrier = "a"\n'),
        Fragment("t2", '[station.transport]\ncarrier = "b"\n'),
    ]
    assembly = Assembly(fragments)
    assert assembly.find_one() is None
    findings = assembly.diagnose()
    assert any("重复定义" in line and "transport" in line
               for line in findings)


def test_binding_cycle_reported():
    fragments = [
        Fragment("s1", '[[station]]\nid = "west-1"\n'),
        Fragment("s2", '[[station]]\nid = "west-2"\n'),
    ]
    assembly = Assembly(fragments,
                        bindings=[("s1", "s2"), ("s2", "s1")])
    findings = assembly.diagnose()
    assert any("成环" in line for line in findings)


def test_duplicate_station_id_reported():
    fragments = [
        Fragment("s1", '[[station]]\nid = "west-1"\n'),
        Fragment("s2", '[[station]]\nid = "west-1"\n'),
    ]
    assembly = Assembly(fragments)
    assert assembly.find_one() is None
    findings = assembly.diagnose()
    assert any("重复定义" in line and "west-1" in line
               for line in findings)
