"""Negative control: the merge the handover forbids, and why it fails.

Repoint the source1 named instance back at the frozen axis slot 256 and append
the French line there (same nameID, extra language record). The French machine
then reads the axis through French first, losing its approved English fallback.
"""
import os
import sys

from fontTools.ttLib import TTFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from recognizer import lookup_name  # noqa: E402

FONTS = os.path.abspath(os.path.join(HERE, "..", "fonts"))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))

FR_ORDER = [[3, 1, 1036], [3, 1, 1033]]
EN_ORDER = [[3, 1, 1033]]


def main():
    font = TTFont(os.path.join(FONTS, "source1.ttf"))
    axis_id = font["fvar"].axes[0].axisNameID
    instance = font["fvar"].instances[0]

    # The disallowed consolidation: instance joins the axis slot and the French
    # translation is added to that shared slot.
    instance.subfamilyNameID = axis_id
    font["name"].setName("Largeur", axis_id, 3, 1, 1036)

    axis_read_fr = lookup_name(font["name"], axis_id, FR_ORDER)
    axis_read_en = lookup_name(font["name"], axis_id, EN_ORDER)
    instance_read_fr = lookup_name(font["name"], instance.subfamilyNameID, FR_ORDER)

    findings = {
        "forbidden_layout": "axis and instance share nameID 256 with (3,1,1036) 'Largeur' appended",
        "axis_on_M_WIN_FR": axis_read_fr,
        "axis_on_M_WIN_EN": axis_read_en,
        "instance_on_M_WIN_FR": instance_read_fr,
        "regression": (
            axis_read_fr["langID"] == 1036
            and axis_read_fr["string"] == "Largeur"
        ),
        "approved_behavior": "axis must keep resolving (3,1,1033) 'Width' on M_WIN_FR",
    }
    with open(os.path.join(OUT, "counterfactual.json"), "w", encoding="utf-8") as fp:
        import json

        json.dump(findings, fp, ensure_ascii=False, indent=2)
    print(findings)
    if not findings["regression"]:
        raise SystemExit("counterfactual did not reproduce the expected regression")


if __name__ == "__main__":
    main()
