"""Build the three registered source variable fonts for the name-table case."""
import json
import os

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import newTable
from fontTools.ttLib.tables._f_v_a_r import Axis, NamedInstance
from fontTools.ttLib.tables.TupleVariation import TupleVariation

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.abspath(os.path.join(HERE, "..", "fonts"))

WIN_EN = (3, 1, 1033)
WIN_FR = (3, 1, 1036)
MAC_EN = (1, 0, 0)


def base_font(family_name, variation_tag):
    fb = FontBuilder(1000, isTTF=True)
    glyph_order = [".notdef", "a"]
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap({0x61: "a"})
    pen = TTGlyphPen(None)
    pen.moveTo((0, 0))
    pen.lineTo((500, 0))
    pen.lineTo((500, 500))
    pen.closePath()
    fb.setupGlyf({name: pen.glyph() for name in glyph_order})
    fb.setupHorizontalMetrics({name: (600, 0) for name in glyph_order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": family_name, "styleName": "Regular"})
    fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    fb.setupPost()
    fb.font["gvar"] = newTable("gvar")
    fb.font["gvar"].version = 1
    fb.font["gvar"].reserved = 0
    fb.font["gvar"].variations = {
        "a": [TupleVariation({variation_tag: (0.0, 1.0, 1.0)}, [(0, 0), (50, 0), (50, 50), (0, 50)])]
    }
    return fb


def add_name(font, name_id, triplet, string):
    platform_id, plat_enc_id, lang_id = triplet
    font["name"].setName(string, name_id, platform_id, plat_enc_id, lang_id)


def make_axis(tag, name_id, min_v=0.0, default=0.0, max_v=1.0):
    axis = Axis()
    axis.axisTag = tag
    axis.axisNameID = name_id
    axis.flags = 0
    axis.minValue = min_v
    axis.defaultValue = default
    axis.maxValue = max_v
    return axis


def make_instance(name_id, coordinates, postscript_name_id=0xFFFF):
    inst = NamedInstance()
    inst.subfamilyNameID = name_id
    inst.postscriptNameID = postscript_name_id
    inst.flags = 0
    inst.coordinates = coordinates
    return inst


def add_fvar(font, axes, instances):
    fvar = newTable("fvar")
    fvar.axes = axes
    fvar.instances = instances
    font["fvar"] = fvar


def add_stat_axis(font, axis_tag, axis_name_id, value_name_id):
    from fontTools.otlLib.builder import buildStatTable

    buildStatTable(
        font,
        [
            {
                "tag": axis_tag,
                "name": axis_name_id,
                "values": [dict(value=125, name=value_name_id)],
            }
        ],
        elidedFallbackName=2,
        macNames=any(nr.platformID == 1 for nr in font["name"].names),
    )


def build_source1():
    fb = base_font("Source One", "wdth")
    font = fb.font
    # nameID 256: Width, English only. Referenced by the frozen wdth axis and
    # the STAT entry; the FR machine reaches it only through English fallback.
    add_name(font, 256, WIN_EN, "Width")
    # nameID 258: bilingual instance slot - English Width plus the French
    # Largeur line that later product work may borrow.
    add_name(font, 258, WIN_EN, "Width")
    add_name(font, 258, WIN_FR, "Largeur")
    add_fvar(
        font,
        [make_axis("wdth", 256, 50.0, 100.0, 125.0)],
        [make_instance(258, {"wdth": 125.0})],
    )
    add_stat_axis(font, "wdth", 256, 256)
    path = os.path.join(OUT, "source1.ttf")
    font.save(path)
    return path


def build_source2():
    fb = base_font("Source Two", "cntr")
    font = fb.font
    # nameID 256: Width (English only) - same number and same string as source1.
    add_name(font, 256, WIN_EN, "Width")
    # nameID 257: English-only Width synonym for the opsz axis.
    add_name(font, 257, WIN_EN, "Width")
    # nameID 258: Wide / Largeur instance records.
    add_name(font, 258, WIN_EN, "Wide")
    add_name(font, 258, WIN_FR, "Largeur")
    add_fvar(
        font,
        [make_axis("cntr", 256), make_axis("opsz", 257)],
        [make_instance(258, {"cntr": 100.0, "opsz": 0.0})],
    )
    path = os.path.join(OUT, "source2.ttf")
    font.save(path)
    return path


def build_source3():
    fb = base_font("Source Three", "wght")
    font = fb.font
    # nameID 258: Width on Windows English and Mac Roman. Same number as
    # source2's Wide/Largeur 258 but different records - number-only merge banned.
    add_name(font, 258, WIN_EN, "Width")
    add_name(font, 258, MAC_EN, "Width")
    # nameID 259: English-only Width synonym for the slnt axis.
    add_name(font, 259, WIN_EN, "Width")
    add_fvar(
        font,
        [make_axis("wght", 258), make_axis("slnt", 259, -12.0, 0.0, 0.0)],
        [],
    )
    path = os.path.join(OUT, "source3.ttf")
    font.save(path)
    return path


def main():
    os.makedirs(OUT, exist_ok=True)
    paths = [build_source1(), build_source2(), build_source3()]
    with open(os.path.join(HERE, "registry.json"), encoding="utf-8") as fp:
        json.load(fp)
    for path in paths:
        print("wrote", path)


if __name__ == "__main__":
    main()
