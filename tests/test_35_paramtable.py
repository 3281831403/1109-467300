import json
import os.path

import numpy as np
import pytest

from cfgrib import dataset, messages, paramtable

SAMPLE_DATA_FOLDER = os.path.join(os.path.dirname(__file__), "sample-data")
DEFINITIONS_PATH = os.path.join(
    os.path.dirname(__file__), "parameter-table", "witness-definitions.json"
)


def read_definitions():
    with open(DEFINITIONS_PATH) as file:
        return json.load(file)


def field(centre="ecmf", sub_centre=10, tables_version=4, local_tables_version=5,
          param_id=500, short_name="rh", units="%", values=(40.0, 40.0), date=20261203):
    result = {
        "gridType": "regular_ll",
        "Nx": 2,
        "Ny": 1,
        "distinctLatitudes": [10.0],
        "distinctLongitudes": [0.0, 10.0],
        "centre": centre,
        "subCentre": sub_centre,
        "paramId": param_id,
        "shortName": short_name,
        "name": short_name,
        "units": units,
        "dataDate": date,
        "dataTime": 0,
        "values": list(values),
    }
    if tables_version is not None:
        result["tablesVersion"] = tables_version
    if local_tables_version is not None:
        result["localTablesVersion"] = local_tables_version
    return result


def values_of(variable):
    if hasattr(variable.data, "build_array"):
        return variable.data.build_array()
    return np.asarray(variable.data)


@pytest.fixture
def table():
    return paramtable.ParameterTable.from_mapping(read_definitions())


def test_table_lookup_uses_full_provenance(table):
    legacy = field(tables_version=4)
    revised = field(tables_version=6, short_name="swvl1", units="m^3 m^-3", values=(0.2, 0.2))

    assert table.resolve(legacy).quantity == "rh"
    assert table.resolve(revised).quantity == "swvl1"
    assert table.resolve(legacy).status == paramtable.STATUS_CANONICAL
    assert table.resolve(revised).status == paramtable.STATUS_CANONICAL


def test_short_name_collision_does_not_select_definition(table):
    # Same short name, but the local table revision defines soil moisture.
    revised = field(tables_version=6, short_name="rh", units="m^3 m^-3")
    resolution = table.resolve(revised)
    assert resolution.status == paramtable.STATUS_CANONICAL
    assert resolution.quantity == "swvl1"
    assert resolution.canonical_units == "m^3 m^-3"


def test_legacy_percent_converts_to_canonical_ratio(table):
    res = dataset.open_fieldset([field()], parameter_table=table)
    variable = res.variables["rh"]
    assert variable.attributes["units"] == "1"
    assert variable.attributes["GRIB_sourceUnits"] == "%"
    assert variable.attributes["GRIB_originalParamId"] == 500
    assert np.allclose(values_of(variable), np.array([[0.4, 0.4]]))


def test_other_centre_ratio_stays_ratio(table):
    res = dataset.open_fieldset(
        [field(centre="egrr", sub_centre=0, param_id=750, units="1", values=(0.6, 0.6))],
        parameter_table=table,
    )
    variable = res.variables["rh"]
    assert variable.attributes["units"] == "1"
    assert variable.attributes["GRIB_sourceUnits"] == "1"
    assert np.allclose(values_of(variable), np.array([[0.6, 0.6]]))


def test_two_centres_same_date_share_canonical_quantity(table):
    res = dataset.open_fieldset(
        [
            field(),
            field(centre="egrr", sub_centre=0, param_id=750, units="1", values=(0.6, 0.6)),
        ],
        parameter_table=table,
    )
    assert "definition" in res.variables
    assert res.dimensions["definition"] == 2
    variable = res.variables["rh"]
    assert "definition" in variable.dimensions
    definitions = res.variables["definition"].data.tolist()
    assert len(definitions) == 2
    assert variable.attributes["GRIB_definitions"] == definitions
    original = variable.attributes["GRIB_originalDefinitions"]
    assert {item["paramId"] for item in original} == {500, 750}
    assert {item["centre"] for item in original} == {"ecmf", "egrr"}
    data = values_of(variable)
    assert data.shape == (2, 1, 2)
    assert np.allclose(data[0], np.array([[0.4, 0.4]]))
    assert np.allclose(data[1], np.array([[0.6, 0.6]]))


def test_revised_local_500_is_separate_soil_moisture(table):
    res = dataset.open_fieldset(
        [
            field(),
            field(tables_version=6, short_name="swvl1", units="m^3 m^-3", values=(0.2, 0.2)),
        ],
        parameter_table=table,
    )
    assert "rh" in res.variables
    assert "swvl1" in res.variables
    assert res.variables["swvl1"].attributes["units"] == "m^3 m^-3"
    assert res.variables["swvl1"].attributes["GRIB_originalTablesVersion"] == 6
    assert np.allclose(values_of(res.variables["rh"]), 0.4)


def test_unknown_table_version_is_pending_not_inherited(table):
    pending = field(tables_version=None)
    res = dataset.open_fieldset([pending], parameter_table=table)
    variable = res.variables["rh"]
    assert variable.attributes["GRIB_definitionStatus"] == "pending_review"
    assert variable.attributes["GRIB_originalTablesVersion"] is None
    assert variable.attributes["units"] == "%"
    assert np.allclose(values_of(variable), np.array([[40.0, 40.0]]))


def test_pending_message_does_not_borrow_neighbouring_definition(table):
    res = dataset.open_fieldset(
        [field(tables_version=4), field(tables_version=None)], parameter_table=table
    )
    assert "rh" in res.variables
    assert "rh_2" in res.variables
    assert res.variables["rh"].attributes["GRIB_definitionStatus"] == "canonical"
    assert res.variables["rh_2"].attributes["GRIB_definitionStatus"] == "pending_review"
    assert np.allclose(values_of(res.variables["rh"]), 0.4)
    assert np.allclose(values_of(res.variables["rh_2"]), 40.0)


def test_unverified_unit_is_problem_field(table):
    # Declared as RH but carries a unit the approved table never verified.
    bad = field(units="Pa")
    res = dataset.open_fieldset([bad], parameter_table=table, errors="ignore")
    variable = res.variables["rh"]
    assert variable.attributes["GRIB_definitionStatus"] == "problem"
    reason = variable.attributes["GRIB_definitionStatusReason"]
    assert "no explicitly verified conversion" in reason


def test_pair_merge_requires_approved_definitions():
    mapping = read_definitions()
    mapping["definitions"].append(
        {
            "centre": "egrr",
            "subCentre": 0,
            "tablesVersion": 4,
            "localTablesVersion": 5,
            "paramId": 751,
            "units": "%",
            "physicalQuantity": "rh",
            "canonicalUnits": "1",
            "verifiedConversions": {"%": {"to": "1", "factor": 0.01}},
            "mergeWith": [],
            "allowMerge": False,
        }
    )
    table = paramtable.ParameterTable.from_mapping(mapping)
    res = dataset.open_fieldset(
        [
            field(),
            field(centre="egrr", sub_centre=0, param_id=751, units="%", values=(60.0, 60.0)),
        ],
        parameter_table=table,
    )
    assert "rh" in res.variables
    assert "rh_2" in res.variables
    assert res.variables["rh_2"].attributes["GRIB_definitionStatus"] == "canonical"
    assert np.allclose(values_of(res.variables["rh_2"]), 0.6)


def test_standard_table_keeps_legacy_behaviour():
    path = os.path.join(SAMPLE_DATA_FOLDER, "regular_ll_sfc.grib")
    res = dataset.open_file(path, parameter_table={"definitions": []})
    variable = res.variables["skt"]
    assert variable.attributes["GRIB_definitionStatus"] == "legacy"
    assert variable.attributes["GRIB_originalParamId"] == 235


def test_message_level_original_definition_is_preserved(table):
    # The message interface must still see the true GRIB provenance, even after
    # the dataset exposes a canonical variable.
    path = os.path.join(SAMPLE_DATA_FOLDER, "regular_ll_sfc.grib")
    stream = messages.FileStream(path)
    index = messages.FileIndex.from_fieldset(stream, ["paramId", "shortName", "units"])
    message = index.first()
    assert message["paramId"] == 235
    assert message["shortName"] == "skt"
    assert message["units"] == "K"
    resolution = table.resolve(message)
    assert resolution.original["paramId"] == 235
    assert resolution.original["shortName"] == "skt"


def test_open_file_groups_splits_mixed_centres(tmpdir):
    import eccodes
    import py

    path = str(tmpdir.join("mixed.grib"))
    with open(path, "wb") as file:
        for item in [
            field(),
            field(centre="egrr", sub_centre=0, param_id=750, units="1", values=(0.6, 0.6)),
        ]:
            message = eccodes.codes_grib_new_from_samples("regular_ll_sfc_grib2")
            eccodes.codes_set(message, "Ni", 2)
            eccodes.codes_set(message, "Nj", 1)
            eccodes.codes_set(message, "latitudeOfFirstGridPointInDegrees", 10)
            eccodes.codes_set(message, "longitudeOfFirstGridPointInDegrees", 0)
            eccodes.codes_set(message, "latitudeOfLastGridPointInDegrees", 10)
            eccodes.codes_set(message, "longitudeOfLastGridPointInDegrees", 10)
            eccodes.codes_set(message, "dataDate", item["dataDate"])
            eccodes.codes_set(message, "dataTime", 0)
            eccodes.codes_set(message, "centre", item["centre"])
            eccodes.codes_set(message, "subCentre", item["subCentre"])
            eccodes.codes_set_array(message, "values", item["values"])
            eccodes.codes_write(message, file)
            eccodes.codes_release(message)

    # ecCodes without installed local definitions cannot synthesize paramId 500/750;
    # the binary file still proves that provenance grouping works on real messages.
    stream = messages.FileStream(path)
    index = messages.FileIndex.from_fieldset(
        stream, ["centre", "subCentre", "paramId", "tablesVersion", "localTablesVersion"]
    )
    assert index.get("centre") == ["ecmf", "egrr"]
    datasets = dataset.open_file_groups(
        path, {"definitions": []}, indexpath=""
    )
    assert len(datasets) == 2
    assert {ds.attributes["GRIB_centre"] for ds in datasets} == {"ecmf", "egrr"}



def test_three_witness_messages(table):
    """The three acceptance witnesses in one scenario.

    W1: county legacy paramId=500 shortName=rh at 40% -> canonical RH 0.4.
    W2: other office paramId=750 shortName=rh at 0.6 ratio -> canonical RH 0.6.
    W3: revised county 500 is soil moisture -> separate swvl1 field.
    """
    county = field(tables_version=4, values=(40.0, 40.0))
    other = field(centre="egrr", sub_centre=0, param_id=750, units="1", values=(0.6, 0.6))
    revised = field(
        tables_version=6, short_name="swvl1", units="m^3 m^-3", values=(0.2, 0.2)
    )

    res = dataset.open_fieldset([county, other], parameter_table=table)
    rh = res.variables["rh"]
    definitions = res.variables["definition"].data.tolist()
    ordered = np.asarray(values_of(rh))
    by_definition = dict(zip(definitions, ordered))
    county_values = [v for k, v in by_definition.items() if "ecmf" in k][0]
    other_values = [v for k, v in by_definition.items() if "egrr" in k][0]
    assert np.allclose(county_values, 0.4)
    assert np.allclose(other_values, 0.6)

    soil = dataset.open_fieldset([county, revised], parameter_table=table)
    assert np.allclose(values_of(soil.variables["rh"]), 0.4)
    assert np.allclose(values_of(soil.variables["swvl1"]), 0.2)

    # A 500 with no complete source-table declaration must stay pending at raw %,
    # even when a neighbouring field in the same file is canonical.
    unknown_source = field(tables_version=None, values=(40.0, 40.0))
    mixed = dataset.open_fieldset([county, unknown_source], parameter_table=table)
    pending_names = [
        name
        for name, variable in mixed.variables.items()
        if variable.attributes.get("GRIB_definitionStatus") == "pending_review"
    ]
    assert pending_names == ["rh_2"]
    assert np.allclose(values_of(mixed.variables["rh_2"]), 40.0)
