"""Build the product fonts: rewire name references into the shared slots.

Non-name material (glyph outlines, gvar deltas, axis ranges, instance
coordinates, STAT structure and the standard name IDs below 256) is carried
over unchanged from each source. Only the registered custom name IDs and the
fvar/STAT integer references are rewritten.
"""
import json
import os
import sys

from fontTools.ttLib import TTFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

FONTS = os.path.abspath(os.path.join(HERE, "..", "fonts"))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))


def load_analysis():
    with open(os.path.join(OUT, "analysis.json"), encoding="utf-8") as fp:
        return json.load(fp)


def load_registry():
    with open(os.path.join(HERE, "registry.json"), encoding="utf-8") as fp:
        return json.load(fp)


def find_instance(font, axis_or_item):
    wanted = {
        key: float(value)
        for key, value in (part.split("=") for part in axis_or_item.split(","))
    }
    for instance in font["fvar"].instances:
        if all(instance.coordinates.get(key) == value for key, value in wanted.items()):
            return instance
    raise KeyError(axis_or_item)


def rewire(font, source_name, fields, assignment):
    for field in fields:
        if field["source"] != source_name:
            continue
        target = assignment[field["id"]]
        kind = field["kind"]
        if kind == "fvar_axis":
            for axis in font["fvar"].axes:
                if axis.axisTag == field["axis_or_item"]:
                    axis.axisNameID = target
                    break
            else:
                raise KeyError(field["axis_or_item"])
        elif kind == "fvar_instance":
            find_instance(font, field["axis_or_item"]).subfamilyNameID = target
        elif kind == "stat_axis":
            stat = font["STAT"].table
            stat.DesignAxisRecord.Axis[0].AxisNameID = target
            stat.AxisValueArray.AxisValue[0].ValueNameID = target
        else:
            raise ValueError(kind)


def rewrite_name_table(font, fields, assignment):
    keep = [record for record in font["name"].names if record.nameID < 256]
    font["name"].names = keep
    needed = {}
    for field in fields:
        target = assignment[field["id"]]
        for platform_id, plat_enc_id, lang_id, string in field["approved_records"]:
            triplet = (platform_id, plat_enc_id, lang_id)
            existing = needed.setdefault((target, triplet), string)
            if existing != string:
                raise RuntimeError(
                    f"product record conflict in slot {target} {triplet}: "
                    f"{existing!r} vs {string!r}"
                )
    for (name_id, (platform_id, plat_enc_id, lang_id)), string in sorted(needed.items()):
        font["name"].setName(string, name_id, platform_id, plat_enc_id, lang_id)


def main():
    analysis = load_analysis()
    registry = load_registry()
    assignment = analysis["solution"]["assignment"]
    os.makedirs(OUT, exist_ok=True)

    products = []
    for source_name in sorted({field["source"] for field in registry["fields"]}):
        font = TTFont(os.path.join(FONTS, source_name))
        fields = [field for field in registry["fields"] if field["source"] == source_name]
        rewire(font, source_name, fields, assignment)
        referenced_slots = sorted({assignment[field["id"]] for field in fields})
        rewrite_name_table(font, fields, assignment)
        product_name = source_name.replace(".ttf", "-product.ttf")
        path = os.path.join(OUT, product_name)
        font.save(path)
        products.append(
            {
                "source": source_name,
                "product": product_name,
                "referenced_custom_nameids": referenced_slots,
            }
        )
    with open(os.path.join(OUT, "products.json"), "w", encoding="utf-8") as fp:
        json.dump(products, fp, ensure_ascii=False, indent=2)
    print(json.dumps(products, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
