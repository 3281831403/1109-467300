"""Tests for manifest-driven asset repacking (Catalog.repack_assets)."""

from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone
from typing import Any

import pytest

import pystac
from pystac import (
    Catalog,
    CatalogType,
    Collection,
    Extent,
    Item,
    SpatialExtent,
    TemporalExtent,
)
from pystac.errors import RepackError

RENDER_URI = "https://stac-extensions.github.io/render/v2.0.0/schema.json"


def _card(title: str, expression: str) -> dict[str, Any]:
    return {
        "title": title,
        "assets": ["a", "b", "c"],
        "bidx": [1, 1, 1],
        "expression": expression,
    }


def _item(item_id: str) -> Item:
    item = Item(
        id=item_id,
        geometry=None,
        bbox=None,
        datetime=datetime.now(timezone.utc),
        properties={},
        stac_extensions=[RENDER_URI],
    )
    for key in ("a", "b", "c"):
        asset = pystac.Asset(href=f"{key}.tif", title=key.upper())
        asset.extra_fields["bands"] = [{"name": key.upper()}]
        item.add_asset(key, asset)
    return item


def _catalog() -> Catalog:
    catalog = Catalog(id="root", description="root")
    collection = Collection(
        id="shared",
        description="shared",
        extent=Extent(
            spatial=SpatialExtent([[-1.0, -1.0, 1.0, 1.0]]),
            temporal=TemporalExtent([[None, None]]),
        ),
        stac_extensions=[RENDER_URI],
    )
    catalog.add_child(collection)
    collection.extra_fields["renders"] = {
        "contrast": _card("Contrast", "(b1-b3)/(b1+b3)")
    }
    for item_id in ("harbor", "river", "upstream"):
        item = _item(item_id)
        if item_id == "harbor":
            item.properties["renders"] = {
                "contrast": _card("Harbor Contrast", "(b1-b3)/(b1+b3)"),
                "difference": _card("Difference", "b1-b2"),
            }
        collection.add_item(item)
    return catalog


def _bands(*formulas: str, names: tuple[str, ...] = ("U", "V", "T")) -> dict[str, Any]:
    return {
        "pack": {
            "bands": [
                {"index": index, "name": names[index - 1], "formula": formula}
                for index, formula in enumerate(formulas, start=1)
            ]
        }
    }


def _batch1() -> dict[str, Any]:
    pack = _bands("A+B", "B+C", "A+C")
    return {
        "items": [
            {"id": "harbor", "replace": ["a", "b", "c"], "assets": pack},
            {"id": "river", "replace": ["a", "b", "c"], "assets": pack},
        ]
    }


def _batch2(formula3: str) -> dict[str, Any]:
    pack = _bands("U-V", "T", formula3)
    return {
        "items": [
            {"id": "river", "replace": ["pack"], "assets": pack},
            {"id": "harbor", "replace": ["pack"], "assets": pack},
        ]
    }


def _evaluate(card: dict[str, Any], band_values: dict[int, Any]) -> Any:
    """Evaluate a card whose assets are all the single ``pack`` asset."""
    env = {
        f"b{position}": band_values[band]
        for position, band in enumerate(card["bidx"], start=1)
    }
    return eval(card["expression"], {"__builtins__": {}}, env)


def _read_cards(item: Item) -> dict[str, dict[str, Any]]:
    return item.properties.get("renders", {})


def _save_and_read(catalog: Catalog) -> Catalog:
    tmp = tempfile.mkdtemp()
    catalog.normalize_and_save(tmp, catalog_type=CatalogType.ABSOLUTE_PUBLISHED)
    reread = Catalog.from_file(os.path.join(tmp, "catalog.json"))
    # Resolve the tree before the temporary directory is removed.
    list(reread.get_items(recursive=True))
    list(reread.get_all_collections())
    return reread


# First batch: U = A+B = 30, V = B+C = 70, T = A+C = 80.
GEN1_VALUES = {1: 30, 2: 70, 3: 80}
# Second batch: D = U-V = -40, T = T = 80, and a constant 7.
GEN2_VALUES = {1: -40, 2: 80, 3: 7}


def test_map_assets_still_works() -> None:
    catalog = _catalog()

    def mapper(key: str, asset: pystac.Asset) -> pystac.Asset:
        asset.title = f"{key}-mapped"
        return asset

    mapped = catalog.map_assets(mapper)
    assert all(
        asset.title == f"{key}-mapped"
        for item in mapped.get_items(recursive=True)
        for key, asset in item.assets.items()
    )


def test_map_assets_accepts_manifest_keyword() -> None:
    catalog = _catalog()
    mapped = catalog.map_assets(manifest=_batch1())
    river = next(mapped.get_items("river", recursive=True))
    assert set(river.assets) == {"pack"}


def test_first_batch_preserves_values_after_save_and_read() -> None:
    catalog = _catalog()
    reread = _save_and_read(catalog.repack_assets(_batch1()))

    items = {item.id: item for item in reread.get_items(recursive=True)}
    collection = next(reread.get_all_collections())

    upstream = items["upstream"]
    assert set(upstream.assets) == {"a", "b", "c"}
    assert _read_cards(upstream) == {}

    river_cards = _read_cards(items["river"])
    assert set(river_cards) == {"contrast"}
    assert river_cards["contrast"]["title"] == "Contrast"
    assert _evaluate(river_cards["contrast"], GEN1_VALUES) == -0.5

    harbor_cards = _read_cards(items["harbor"])
    assert set(harbor_cards) == {"contrast", "difference"}
    assert harbor_cards["contrast"]["title"] == "Harbor Contrast"
    assert _evaluate(harbor_cards["contrast"], GEN1_VALUES) == -0.5
    assert _evaluate(harbor_cards["difference"], GEN1_VALUES) == 10

    # The shared Collection card is unchanged and still used by upstream.
    assert collection.extra_fields["renders"]["contrast"]["expression"] == (
        "(b1-b3)/(b1+b3)"
    )


def test_second_batch_rejects_only_harbor_difference_and_retry_works() -> None:
    catalog = _save_and_read(_catalog().repack_assets(_batch1()))

    with pytest.raises(RepackError) as excinfo:
        catalog.repack_assets(_batch2("0*U+7"))
    assert excinfo.value.failures == [("harbor", "difference")]

    # The input catalog is untouched and can be retried directly.
    river = next(catalog.get_items("river", recursive=True))
    assert set(river.assets) == {"pack"}
    assert _evaluate(_read_cards(river)["contrast"], GEN1_VALUES) == -0.5

    result = _save_and_read(catalog.repack_assets(_batch2("V")))
    items = {item.id: item for item in result.get_items(recursive=True)}

    river_cards = _read_cards(items["river"])
    assert _evaluate(river_cards["contrast"], GEN2_VALUES) == -0.5
    # Only D and T are needed; the constant third band is irrelevant.
    assert river_cards["contrast"]["bidx"] == [1, 2]
    # When T is zero the denominator is zero, so the page shows no data.
    zero_t = {1: -40, 2: 0, 3: 7}
    with pytest.raises(ZeroDivisionError):
        _evaluate(river_cards["contrast"], zero_t)

    harbor_cards = _read_cards(items["harbor"])
    # Harbor's corrected pack is D=U-V, T=T, V=V, so band 3 is V=70 there.
    harbor_values = {1: -40, 2: 80, 3: 70}
    assert _evaluate(harbor_cards["contrast"], harbor_values) == -0.5
    # difference = T-V = (A+C)-(B+C) = A-B = 10.
    assert _evaluate(harbor_cards["difference"], harbor_values) == 10

    upstream = items["upstream"]
    assert set(upstream.assets) == {"a", "b", "c"}
    assert _read_cards(upstream) == {}


def test_second_batch_river_missing_d_is_rejected() -> None:
    catalog = _save_and_read(_catalog().repack_assets(_batch1()))
    manifest = {
        "items": [
            {
                "id": "river",
                "replace": ["pack"],
                "assets": {
                    "pack": {
                        "bands": [
                            {"index": 1, "name": "T", "formula": "T"},
                            {"index": 2, "name": "Z", "formula": "0*U+7"},
                        ]
                    }
                },
            }
        ]
    }
    with pytest.raises(RepackError) as excinfo:
        catalog.repack_assets(manifest)
    assert excinfo.value.failures == [("river", "contrast")]

    # The same input catalog still works for a corrected manifest.
    result = catalog.repack_assets(_batch2("V"))
    assert set(next(result.get_items("river", recursive=True)).assets) == {"pack"}


def test_manifest_path_and_numeric_band_map(tmp_path: Any) -> None:
    manifest = {
        "items": [
            {
                "id": "river",
                "assets": {"pack": {"bands": {"1": "A+B", "2": "B+C", "3": "A+C"}}},
            }
        ]
    }
    path = tmp_path / "manifest.json"
    path.write_text(__import__("json").dumps(manifest))
    result = _catalog().repack_assets(str(path))
    river = next(result.get_items("river", recursive=True))
    assert _evaluate(_read_cards(river)["contrast"], GEN1_VALUES) == -0.5
    assert next(result.get_items("upstream", recursive=True)).assets.keys() == {
        "a",
        "b",
        "c",
    }


def test_zero_coefficient_constant_band_is_delivered() -> None:
    manifest = {
        "items": [
            {
                "id": "river",
                "replace": ["a", "b", "c"],
                "assets": {
                    "pack": {
                        "bands": [
                            {"index": 1, "name": "U", "formula": "A+B"},
                            {"index": 2, "name": "V", "formula": "B+C"},
                            {"index": 3, "name": "T", "formula": "A+C"},
                            {"index": 4, "name": "Z", "formula": "0*A+7"},
                        ]
                    }
                },
            }
        ]
    }
    result = _catalog().repack_assets(manifest)
    river = next(result.get_items("river", recursive=True))
    assert river.assets["pack"].extra_fields["repack:bands"] == [
        {"name": "U", "index": 1},
        {"name": "V", "index": 2},
        {"name": "T", "index": 3},
        {"name": "Z", "index": 4},
    ]
    # The zero-coefficient band is constant, not a replacement for a card
    # input; contrast still uses only U, V, and T.
    assert _read_cards(river)["contrast"]["bidx"] == [1, 2, 3]


def test_rejection_leaves_original_and_original_card_lookup() -> None:
    catalog = _catalog()
    original_render = catalog.get_all_collections().__next__().extra_fields["renders"]
    with pytest.raises(RepackError):
        catalog.repack_assets(
            {
                "items": [
                    {
                        "id": "harbor",
                        "replace": ["a", "b", "c"],
                        "assets": {
                            "pack": {
                                "bands": [{"index": 1, "name": "X", "formula": "A"}]
                            }
                        },
                    }
                ]
            }
        )
    # The input is unchanged, including the shared Collection card.
    assert catalog.get_all_collections().__next__().extra_fields["renders"] == (
        original_render
    )
    harbor = next(catalog.get_items("harbor", recursive=True))
    assert set(harbor.assets) == {"a", "b", "c"}
    assert _read_cards(harbor)["contrast"]["expression"] == "(b1-b3)/(b1+b3)"


def test_item_card_precedence_and_collection_fallback() -> None:
    catalog = _catalog()
    # Give river its own card so it should not fall back to the Collection one.
    river = next(catalog.get_items("river", recursive=True))
    river.properties["renders"] = {
        "contrast": _card("River Contrast", "(b1-b3)/(b1+b3)")
    }
    result = _save_and_read(catalog.repack_assets(_batch1()))
    items = {item.id: item for item in result.get_items(recursive=True)}

    assert _read_cards(items["river"])["contrast"]["title"] == "River Contrast"
    # Harbor has its own contrast and difference; upstream keeps the
    # Collection card untouched.
    assert _read_cards(items["harbor"])["contrast"]["title"] == "Harbor Contrast"
    assert _read_cards(items["upstream"]) == {}
    collection = next(result.get_all_collections())
    assert collection.extra_fields["renders"]["contrast"]["title"] == "Contrast"


def test_formatted_expression_round_trips() -> None:
    from pystac.repack import Affine, RenderExpr, _format_expr, parse_expression

    a = ("a", 1)
    b = ("b", 1)
    index_of = {a: 1, b: 2}
    cases = [
        RenderExpr(Affine.band(a), Affine.band(b) * 2),
        RenderExpr(Affine.band(a) + Affine.constant(3), Affine.band(b)),
        RenderExpr(Affine.band(a), Affine.band(b) + Affine.constant(3)),
        RenderExpr(Affine.band(a) + Affine.band(b), Affine.band(b) * 2),
    ]
    for original in cases:
        text = _format_expr(original, index_of)
        parsed = parse_expression(text, lambda name: a if name == "b1" else b)
        original_denominator = (
            Affine.constant(1) if original.denominator is None else original.denominator
        )
        parsed_denominator = (
            Affine.constant(1) if parsed.denominator is None else parsed.denominator
        )
        assert parsed.numerator * original_denominator.const == (
            original.numerator * parsed_denominator.const
        )
