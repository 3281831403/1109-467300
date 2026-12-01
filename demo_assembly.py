# -*- coding: utf-8 -*-
"""演示：站点采集 TOML 原单的碎片拼接核准。

场景：
- 两片 [[station]] 依次登记 west-1、west-2（显示名重复，ID 不重复）；
- 第三片只有 [station.transport]，签收方说它归 west-2；
- 第四片 [[station.calibration]] 要回到 west-1；
- 原装订顺序要求第三片先于第四片 —— 单核任何一条归属都可行，
  合起来不可能；撤下该装订线后可按 一、四、二、三 重开；
- 另放一片独立的 ["station.calibration"]（带点引号表，独立原件）
  和一片两站都同值的 [station.qc]，核准真实归属。
"""

from assembly import Assembly, Fragment

FRAG_1 = """\
# 第一片：登记 west-1
[[station]]
id = "west-1"
name = "总装工位"   # 显示名，允许与其他工位重复
"""

FRAG_2 = """\
# 第二片：登记 west-2
[[station]]
id = "west-2"
name = "总装工位"
"""

FRAG_3 = """\
# 第三片：运输项，签收方说归 west-2
[station.transport]
carrier = "agv-07"
slot = 4
eta = 12.5
"""

FRAG_4 = """\
# 第四片：校准项，要回到 west-1
[[station.calibration]]
tool = "torque-wrench"
result = 0.98
"""

FRAG_5 = """\
# 第五片：带点引号表，独立原件，不进任何工位
["station.calibration"]
note = "归档摘要，与 station 数组无关"
"""

FRAG_6 = """\
# 第六片：两站都同值的表，归属只能靠结构核准
[station.qc]
limit = 5
"""


def unrelated_fragments(count):
    """与 station 路径无关的独立片，不应被卷进全排列。"""
    return [
        Fragment("pkg%02d" % i,
                 "[pkg%02d]\nversion = %d\n" % (i, i))
        for i in range(count)
    ]


def build(bindings):
    fragments = ([Fragment("f1", FRAG_1), Fragment("f2", FRAG_2),
                  Fragment("f3", FRAG_3), Fragment("f4", FRAG_4),
                  Fragment("f5", FRAG_5), Fragment("f6", FRAG_6)]
                 + unrelated_fragments(24))
    return Assembly(
        fragments,
        bindings=bindings,
        station_order=["west-1", "west-2"],
        requirements=[("f4", "west-1"), ("f3", "west-2")],
    )


def main():
    print("=== 阶段一：留着 三->四 的装订线 ===")
    assembly = build(bindings=[("f3", "f4")])
    found = assembly.find_one()
    if found is None:
        print("核不出合法拼法，诊断：")
        for line in assembly.diagnose():
            print(" ", line)

    print()
    print("=== 阶段二：撤下该装订线，重开 ===")
    assembly = build(bindings=[])
    found = assembly.find_one()
    print("合格拼法（相关片顺序）：", "、".join(found["order"]))
    print("归属：", found["attribution"])
    print("为核准排列评估的候选数：", assembly.candidates_evaluated,
          "（24 张无关片未被排列）")
    parsed = found["parsed"]
    west1, west2 = parsed["station"]
    print("loads 复核：west-1.calibration =", west1["calibration"])
    print("loads 复核：west-2.transport  =", west2["transport"])
    print("loads 复核：独立原件 ['station.calibration'] =",
          parsed["station.calibration"])
    print("---- 整单 ----")
    print(found["document"])

    print("=== 阶段三：核明真实归属 ===")
    assembly = build(bindings=[])
    answer = assembly.check_invariant("f4")
    print("f4 的 [[station.calibration]] 是否恒归同一站：",
          answer["invariant"], "->", answer["station"])

    answer = assembly.check_invariant("f5")
    print("f5 的 [\"station.calibration\"] 是否恒归同一站：",
          answer["invariant"], "->", answer["station"], "（独立原件）")

    answer = assembly.check_invariant("f6")
    print("f6 的 [station.qc] 是否恒归同一站：", answer["invariant"])
    if not answer["invariant"]:
        for document, station in answer["samples"]:
            print("---- 归属 %s 的整单原件 ----" % station)
            print(document)


if __name__ == "__main__":
    main()
