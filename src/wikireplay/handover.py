"""Build the handover report: rendered text, per-piece sources, old versions in use."""

from __future__ import annotations

from pathlib import Path

from .expander import Expander
from .store import WikiStore

REPO_ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = REPO_ROOT / "wiki_archive"

KIND_LABELS = {
    "page": "页面正文",
    "template": "模板正文",
    "loop-placeholder": "循环占位（未展开）",
    "missing-param": "缺参占位（未展开）",
    "missing-template": "缺模板占位（未展开）",
}


def _source_label(piece):
    if piece.source_version:
        return f"模板《{piece.source_title}》{piece.source_version}"
    return f"页面《{piece.source_title}》"


def _piece_table(result):
    lines = ["| 片段 | 实际来源 | 渠道 |", "| --- | --- | --- |"]
    for piece in result.pieces:
        if not piece.text.strip():
            continue
        text = piece.text.strip().replace("|", "\\|").replace("\n", "⏎")
        kind = KIND_LABELS.get(piece.kind, piece.kind)
        lines.append(f"| {text} | {_source_label(piece)}（{kind}） | {piece.via} |")
    return "\n".join(lines)


def _publication_label(pub, index):
    label = f"{pub['page']}（第 {index + 1} 次发布）"
    if pub.get("signed"):
        label += "〔已签章〕"
    return label


def build_report(store):
    renders = []
    for index, pub in enumerate(store.publications):
        result = Expander(store, pins=pub.get("pins")).render_page(pub["page"])
        renders.append((index, pub, result))

    demo_jia = Expander(store).render_page("甲报告")
    demo_view = Expander(store, pins={"备用": "v1"}).render_template_page("汇总", "v1")

    out = []
    out.append("# 交班报告：旧 Wiki 模板展开复刻")
    out.append("")
    out.append(
        "本报告由 `python -m wikireplay.handover` 依据 `wiki_archive/` 的本地存档生成，"
        "展开引擎在 `src/wikireplay/`，解析用 mwparserfromhell。"
        "只复刻普通模板、参数默认值、onlyinclude/noinclude/includeonly 与存档所列的模板改名；"
        "空参数按空处理，未传参数才走默认值。"
    )

    out.append("")
    out.append("## 一、发布页的实用文字")
    for index, pub, result in renders:
        pins = "、".join(f"《{k}》{v}" for k, v in sorted(pub.get("pins", {}).items()))
        out.append("")
        out.append(f"### {_publication_label(pub, index)}")
        out.append("")
        out.append(f"- 钉版：{pins}")
        out.append(f"- 备注：{pub['note']}")
        out.append("")
        out.append("```")
        out.append(result.text.rstrip("\n"))
        out.append("```")

    out.append("")
    out.append("## 二、各片实际来源")
    out.append("")
    out.append(
        "甲、乙两页都显示“未提交”，但出处不同：甲来自甲报告页面亲手写入的"
        "读数参数，乙来自备用模板。核对时可按下表逐片回查。"
    )
    for index, pub, result in renders:
        out.append("")
        out.append(f"### {_publication_label(pub, index)}")
        out.append("")
        out.append(_piece_table(result))

    out.append("")
    out.append("## 三、更正影响范围（2026-12-01 备用模板升 v2）")
    out.append("")
    jia = next(r for _, p, r in renders if p["page"] == "甲报告")
    yi_old, yi_new = [
        r for _, p, r in renders if p["page"] == "乙报告"
    ]
    changed_old = [p for p in yi_old.pieces if p.source_title == "备用"]
    changed_new = [p for p in yi_new.pieces if p.source_title == "备用"]
    out.append(
        f"- 受影响的片只有乙报告的读数栏目："
        f"「{changed_old[0].text.strip()}」（模板《备用》v1）→ "
        f"「{changed_new[0].text.strip()}」（模板《备用》v2），已随乙报告第 3 次发布重发。"
    )
    out.append(
        "- 甲报告为签章原件，钉《汇总》v1，本次未重跑、未改版；"
        "公共外层模板《汇总》虽同样被引用，但甲的读数栏目是页面亲写参数，"
        "不经备用模板，不受本次更正影响，仍沿旧出处回查。"
    )
    out.append(
        f"- 核对：甲报告原件实际用到的模板版号 {jia.templates_used}，不含《备用》。"
    )

    out.append("")
    out.append("## 四、循环占位与实际出处")
    out.append("")
    out.append(
        "《汇总》v1 主文本在 onlyinclude 内，noinclude 段含回到入口页《甲报告》的调用；"
        "甲报告引用《汇总》时 noinclude 不转入，故不构成循环。"
        "《汇总》v2 新增“参见”参数，其默认值才会调用本次栈上的旧入口《甲报告》。"
        "若误把甲报告按最新模板重跑，该调用成环："
    )
    out.append("")
    out.append("```")
    out.append(demo_jia.text.rstrip("\n"))
    out.append("```")
    out.append("")
    for loop in demo_jia.loops:
        out.append(
            f"- 占位 `{loop.placeholder}` 原样保留；循环出处：{loop.via}"
            f"（展开栈：{' → '.join(loop.stack)}）。"
        )
    out.append(
        "- 旁边没问题的字照常产出；为甲保留的签章展开不外借给此调用，循环不作假完成。"
        "甲报告仍以第一节的签章原件为准。"
    )
    out.append("")
    out.append("直读《汇总》v1 模板页时，noinclude 段可见，其中的回链会真实成环，同样留占位：")
    out.append("")
    out.append("```")
    out.append(demo_view.text.rstrip("\n"))
    out.append("```")
    out.append("")
    for loop in demo_view.loops:
        out.append(
            f"- 占位 `{loop.placeholder}`；循环出处：{loop.via}"
            f"（展开栈：{' → '.join(loop.stack)}）。"
        )

    out.append("")
    out.append("## 五、哪些旧片还在用")
    out.append("")
    usage = {}
    for index, pub, result in renders:
        label = _publication_label(pub, index)
        for title, version in result.templates_used.items():
            usage.setdefault((title, version), []).append(label)
    for (title, version), labels in sorted(usage.items()):
        out.append(f"- 模板《{title}》{version}：{('、'.join(labels))}")
    unused = []
    for title in ("汇总", "备用"):
        for version in store.versions(title):
            if (title, version) not in usage:
                unused.append(f"《{title}》{version}")
    out.append(
        f"- 未进入任何发布的存档版：{'、'.join(unused)}"
        "（仅见于第四节的重跑演示）。"
    )
    out.append(
        "- 《备用》v1 虽被 v2 取代，仍是乙报告第 2 次发布（原版）的留档出处，继续保留可查。"
    )

    out.append("")
    out.append("## 六、可见性约定核对")
    out.append("")
    out.append(
        "- 被引用时：onlyinclude 之外的内容不转入，noinclude 不转入，includeonly 才显示"
        "（甲、乙正文均不见模板说明行）。"
    )
    out.append(
        "- 在本页直读时：noinclude 可见，includeonly 隐藏，onlyinclude 照常"
        "（见第四节《汇总》v1 直读；直读《备用》只见说明行，不见“未提交”）。"
    )
    out.append("")
    return "\n".join(out)


def main():
    store = WikiStore(ARCHIVE)
    report = build_report(store)
    out = REPO_ROOT / "HANDOVER.md"
    out.write_text(report, encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
