"""Reopen products with stock fontTools and verify references and preservation."""
import json
import os
import sys

from fontTools.ttLib import TTFont

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from recognizer import lookup_name, field_name_id  # noqa: E402

FONTS = os.path.abspath(os.path.join(HERE, "..", "fonts"))
OUT = os.path.abspath(os.path.join(HERE, "..", "out"))

UNCHANGED_BINARY_TABLES = ["glyf", "loca", "gvar", "cmap", "hmtx", "hhea", "maxp", "post", "OS/2"]
REWRITTEN_TABLES = {"name", "fvar", "STAT", "head"}


def load_json(base, name):
    with open(os.path.join(base, name), encoding="utf-8") as fp:
        return json.load(fp)


def field_references(font, field):
    kind = field["kind"]
    if kind == "fvar_axis":
        axis = next(a for a in font["fvar"].axes if a.axisTag == field["axis_or_item"])
        return [axis.axisNameID]
    if kind == "fvar_instance":
        wanted = {
            key: float(value)
            for key, value in (part.split("=") for part in field["axis_or_item"].split(","))
        }
        instance = next(
            inst
            for inst in font["fvar"].instances
            if all(inst.coordinates.get(key) == value for key, value in wanted.items())
        )
        return [instance.subfamilyNameID]
    stat = font["STAT"].table
    return [
        stat.DesignAxisRecord.Axis[0].AxisNameID,
        stat.AxisValueArray.AxisValue[0].ValueNameID,
    ]


def standard_name_records(font):
    return sorted(
        (r.nameID, r.platformID, r.platEncID, r.langID, r.toUnicode())
        for r in font["name"].names
        if r.nameID < 256
    )


def custom_name_records(font):
    return sorted(
        (r.nameID, r.platformID, r.platEncID, r.langID, r.toUnicode())
        for r in font["name"].names
        if r.nameID >= 256
    )


def fvar_semantics(font):
    return {
        "axes": [
            (a.axisTag, a.flags, a.minValue, a.defaultValue, a.maxValue)
            for a in font["fvar"].axes
        ],
        "instances": [
            (i.flags, tuple(sorted(i.coordinates.items())), i.postscriptNameID)
            for i in font["fvar"].instances
        ],
    }


def stat_semantics(font):
    table = font["STAT"].table
    return {
        "axes": [
            (a.AxisTag, a.AxisOrdering) for a in table.DesignAxisRecord.Axis
        ],
        "values": [
            (v.Format, v.Flags, v.AxisIndex, getattr(v, "Value", None), v.ValueNameID)
            for v in table.AxisValueArray.AxisValue
        ],
        "elided": table.ElidedFallbackNameID,
    }


def main():
    registry = load_json(HERE, "registry.json")
    analysis = load_json(OUT, "analysis.json")
    assignment = analysis["solution"]["assignment"]
    machines = registry["machines"]
    failures = []
    readouts = {}

    for source_name in sorted({field["source"] for field in registry["fields"]}):
        product_name = source_name.replace(".ttf", "-product.ttf")
        source = TTFont(os.path.join(FONTS, source_name))
        product = TTFont(os.path.join(OUT, product_name))
        source_key = source_name
        readouts[source_key] = {}

        # 1. Every rewritten reference is on the allowlist and resolves in name.
        allowlist = set(registry["custom_nameid_allowlist"])
        present_ids = {r.nameID for r in product["name"].names}
        for field in (f for f in registry["fields"] if f["source"] == source_name):
            refs = field_references(product, field)
            for ref in refs:
                if ref not in allowlist:
                    failures.append(f"{product_name} {field['id']}: ref {ref} outside allowlist")
                if ref not in present_ids:
                    failures.append(f"{product_name} {field['id']}: dangling nameID {ref}")
            if refs[0] != assignment[field["id"]]:
                failures.append(
                    f"{product_name} {field['id']}: points at {refs[0]}, "
                    f"assignment says {assignment[field['id']]}"
                )

            # 2. Each registered reader gets its approved actual record.
            expected = {
                (p, e, lang): string
                for p, e, lang, string in field["approved_records"]
            }
            readouts[source_key][field["id"]] = {}
            for machine_id in field["machines"]:
                order = machines[machine_id]["search_order"]
                resolved = lookup_name(product["name"], refs[0], order)
                readouts[source_key][field["id"]][machine_id] = resolved
                triplet = (resolved["platformID"], resolved["platEncID"], resolved["langID"])
                if expected.get(triplet) != resolved["string"]:
                    failures.append(
                        f"{product_name} {field['id']}@{machine_id}: got {resolved}, "
                        f"approved {expected}"
                    )

        # 3. Non-name table bytes are untouched (outlines, deltas, metrics...).
        for tag in UNCHANGED_BINARY_TABLES:
            before = source.getTableData(tag)
            after = product.getTableData(tag)
            if before != after:
                failures.append(f"{product_name}: table {tag} bytes changed")

        # 3b. Table directory is unchanged except for the name-related tables.
        source_tags = set(source.reader.tables)
        product_tags = set(product.reader.tables)
        if source_tags != product_tags:
            failures.append(f"{product_name}: table set changed {source_tags ^ product_tags}")
        for tag in sorted(source_tags - REWRITTEN_TABLES):
            if source.getTableData(tag) != product.getTableData(tag):
                failures.append(f"{product_name}: unexpected byte change in table {tag}")

        # 4. fvar / STAT structure preserved apart from the integer name refs.
        if fvar_semantics(source) != fvar_semantics(product):
            failures.append(f"{product_name}: fvar semantics changed")
        if "STAT" in source:
            before_stat = stat_semantics(source)
            after_stat = stat_semantics(product)
            comparable = {
                "axes": before_stat["axes"],
                "elided": before_stat["elided"],
                "values_format": [v[:4] for v in before_stat["values"]],
            }
            comparable_after = {
                "axes": after_stat["axes"],
                "elided": after_stat["elided"],
                "values_format": [v[:4] for v in after_stat["values"]],
            }
            if comparable != comparable_after:
                failures.append(f"{product_name}: STAT structure changed")

        # 5. Standard name IDs (<256) carried over verbatim.
        if standard_name_records(source) != standard_name_records(product):
            failures.append(f"{product_name}: standard name records changed")

        readouts[source_key]["custom_name_records"] = custom_name_records(product)
        source.close()
        product.close()

    report = {
        "failures": failures,
        "readouts": readouts,
        "slot_count_used": analysis["solution"]["used_slot_count"],
        "used_slots": analysis["solution"]["used_slots"],
    }
    with open(os.path.join(OUT, "verification.json"), "w", encoding="utf-8") as fp:
        json.dump(report, fp, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
