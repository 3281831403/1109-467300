"""Simulation of the legacy recognizer's name resolution.

The recognizer reads an integer nameID from an fvar axis, a named instance or a
STAT entry, then walks the machine's registered (platform, encoding, language)
order and returns the first name record that actually exists.
"""


def lookup_name(name_table, name_id, search_order):
    for platform_id, plat_enc_id, lang_id in search_order:
        record = name_table.getName(name_id, platform_id, plat_enc_id, lang_id)
        if record is not None:
            return {
                "nameID": name_id,
                "platformID": platform_id,
                "platEncID": plat_enc_id,
                "langID": lang_id,
                "string": record.toUnicode(),
            }
    return None


def field_name_id(font, field):
    kind = field["kind"]
    if kind == "fvar_axis":
        for axis in font["fvar"].axes:
            if axis.axisTag == field["axis_or_item"]:
                return axis.axisNameID
        raise KeyError(field["axis_or_item"])
    if kind == "fvar_instance":
        wanted = {
            key: float(value)
            for key, value in (
                part.split("=") for part in field["axis_or_item"].split(",")
            )
        }
        for instance in font["fvar"].instances:
            if all(instance.coordinates.get(key) == value for key, value in wanted.items()):
                return instance.subfamilyNameID
        raise KeyError(field["axis_or_item"])
    if kind == "stat_axis":
        stat = font["STAT"].table
        axis_record = stat.DesignAxisRecord.Axis[0]
        axis_value = stat.AxisValueArray.AxisValue[0]
        return {
            "AxisNameID": axis_record.AxisNameID,
            "ValueNameID": axis_value.ValueNameID,
        }
    raise ValueError(kind)


def resolve_field(font, field, machine_order):
    resolved_id = field_name_id(font, field)
    if isinstance(resolved_id, dict):
        return {
            key: lookup_name(font["name"], value, machine_order)
            for key, value in resolved_id.items()
        }
    return lookup_name(font["name"], resolved_id, machine_order)
