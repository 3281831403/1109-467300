"""Tests for the spherical-bin catalog feasibility helpers."""

import json
import math

import pytest

from catalog_bins import (
    Catalog,
    Observation,
    Source,
    SphericalBin,
    analyze_catalog,
    common_epoch,
    joint_count_combinations,
    load_catalogs,
    recompute_summary,
    source_options,
    source_region,
    witness_counts,
    witness_is_valid,
)
from pymeeus.Epoch import JDE2000


def make_source(source_id, observations):
    return Source(source_id, observations)


def test_tangent_caps_meet_at_one_ordered_boundary_point():
    source = make_source("S", [
        Observation("o1", (2000, 1, 1.5), 0.0, 0.0, 21600.0),
        Observation("o2", (2000, 1, 1.5), 12.0, 0.0, 21600.0),
    ])
    region = source_region(source, JDE2000)
    assert region.feasible
    assert len(region.points) == 1
    ra, dec = region.points[0][0], region.points[0][1]
    catalog = Catalog("cat", [
        SphericalBin("A", 0.0, 6.0, -12.0, 12.0),
        SphericalBin("B", 6.0, 12.0, -12.0, 12.0),
    ], [source])
    options = source_options(region, catalog)
    assert [option.bin_name for option in options] == ["A"]


def test_single_cap_does_not_spill_outside_its_bin():
    source = make_source("S", [
        Observation("o1", (2000, 1, 1.5), 0.0, 0.0, 7200.0),
    ])
    catalog = Catalog("cat", [
        SphericalBin("A", 10.0, 12.0, -1.0, 1.0),
    ], [source])
    region = source_region(source, JDE2000)
    assert region.feasible
    assert source_options(region, catalog) == []
    table = analyze_catalog(catalog, JDE2000)
    assert table["ranges"]["A"]["min"] == 0
    assert table["ranges"]["A"]["max"] == 0


def test_polar_bin_accepts_any_right_ascension_at_the_pole():
    source = make_source("S", [
        Observation("o1", (2000, 1, 1.5), 180.0, 89.99, 3600.0),
    ])
    catalog = Catalog("cat", [
        SphericalBin("P", 10.0, 20.0, 80.0, 90.0),
    ], [source])
    region = source_region(source, JDE2000)
    assert region.feasible
    assert [option.bin_name for option in source_options(
        region, catalog
    )] == ["P"]


def test_empty_duplicate_cap_intersection_is_unbookable():
    source = make_source("S", [
        Observation("o1", (1968, 4, 10.0), 15.0, 0.0, 3600.0),
        Observation("o2", (1999, 10, 20.0), 19.0, 0.0, 3600.0),
    ])
    catalog = Catalog("cat", [
        SphericalBin("A", 0.0, 30.0, -15.0, 15.0),
    ], [source])
    region = source_region(source, JDE2000)
    assert not region.feasible
    table = analyze_catalog(catalog, JDE2000)
    assert table["sources"]["S"]["status"] == "empty_intersection"
    assert table["unbookable"][0]["observation_ids"] == ["o1", "o2"]
    for values in table["ranges"].values():
        assert values["min_witness"] == {}
        assert values["max_witness"] == {}


def test_bound_witnesses_recompute_the_whole_table():
    crossing = make_source("X", [
        Observation("x1", (2000, 1, 1.5), 356.0, 5.0, 12600.0),
        Observation("x2", (2000, 1, 1.5), 4.0, 5.0, 12600.0),
    ])
    spill = make_source("Y", [
        Observation("y1", (2000, 1, 1.5), 357.0, 0.0, 23400.0),
        Observation("y2", (2000, 1, 1.5), 9.0, 0.0, 23400.0),
    ])
    catalog = Catalog("cat", [
        SphericalBin("A", 354.0, 6.0, -12.0, 12.0),
        SphericalBin("B", 6.0, 18.0, -12.0, 12.0),
    ], [crossing, spill])
    table = analyze_catalog(catalog, JDE2000)
    assert table["ranges"]["A"]["max"] >= 1
    summary = recompute_summary(catalog, table)
    assert summary["A.min"]["A"] == table["ranges"]["A"]["min"]
    assert summary["A.max"]["A"] == table["ranges"]["A"]["max"]
    for values in table["ranges"].values():
        for bound in ("min", "max"):
            witness = values["{}_witness".format(bound)]
            assert witness_is_valid(catalog, witness, JDE2000)


def test_joint_table_counts_shared_sources_once():
    first = make_source("S", [
        Observation("o1", (2000, 1, 1.5), 0.0, 0.0, 21600.0),
        Observation("o2", (2000, 1, 1.5), 12.0, 0.0, 21600.0),
    ])
    catalog_a = Catalog("a", [
        SphericalBin("A", 0.0, 6.0, -12.0, 12.0),
        SphericalBin("B", 6.0, 12.0, -12.0, 12.0),
    ], [first])
    catalog_b = Catalog("b", [
        SphericalBin("W", 350.0, 10.0, -15.0, 15.0),
    ], [first])
    combos, unbookable = joint_count_combinations(
        catalog_a, "A", catalog_b, "W", JDE2000
    )
    assert [(item["first_count"], item["second_count"])
            for item in combos] == [(1, 1)]
    assert unbookable == []


def test_example_file_is_internally_consistent():
    with open("examples/two_catalogs.json", encoding="utf-8") as handle:
        data = json.load(handle)
    source_ids = [item["source_id"] for item in data["sources"]]
    assert len(source_ids) == len(set(source_ids))
    observations = [
        obs["obs_id"]
        for item in data["sources"]
        for obs in item["observations"]
    ]
    assert len(observations) == len(set(observations))


def test_shifted_fixture_reports_duplicate_by_original_ids():
    with open(
        "examples/two_catalogs_shifted.json", encoding="utf-8"
    ) as handle:
        data = json.load(handle)
    catalogs = load_catalogs(data)
    epoch = common_epoch(data)
    for catalog in catalogs:
        table = analyze_catalog(catalog, epoch)
        duplicate = [
            item for item in table["unbookable"]
            if item["source_id"] == "S-DUP"
        ]
        assert duplicate[0]["observation_ids"] == ["D-0001", "D-0002"]
    combos, unbookable = joint_count_combinations(
        catalogs[0], "A", catalogs[1], "west", epoch
    )
    assert all(
        item["witness"].get("S-DUP") is None for item in combos
    )
    assert {
        item["source_id"] for item in unbookable
    } >= {"S-DUP", "S-EMPTY"}
