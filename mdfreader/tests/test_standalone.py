"""Standalone unit and integration tests for mdfreader that require no sample files."""
import numpy as np
import pytest

import mdfreader
from mdfreader.mdf3reader import _formula_conversion as formula_conv3
from mdfreader.mdf4reader import _formula_conversion as formula_conv4


@pytest.mark.parametrize("formula", [
    "sin(X)",
    "sin(x)",
    "SIN(X)",
    "cos(X)",
    "2*x + 1",
    "exp(X)",
    "1 / (X + 1)",
])
def test_formula_conversion_mdf4_and_mdf3(formula):
    vec = np.array([0.0, 1.0, 2.0])
    res4 = formula_conv4(vec, formula)
    res3 = formula_conv3(vec, {"textFormula": formula})
    assert np.allclose(res4, res3, atol=1e-5)


def test_mdf_roundtrip_write_and_read(tmp_path):
    """Create an MDF in memory from raw numpy arrays, write to disk, read back."""
    m = mdfreader.Mdf()
    t = np.linspace(0.0, 1.0, 51)
    sig = np.sin(2 * np.pi * t)
    m.add_channel("Time", t, "Time", master_type=1, unit="s", description="Time master")
    m.add_channel("SineWave", sig, "Time", unit="V", description="Output sine wave")

    out_file = str(tmp_path / "synthetic_test.mf4")
    m.write(out_file)

    # Read back
    m_read = mdfreader.Mdf(out_file)
    assert "Time" in m_read
    assert "SineWave" in m_read
    assert np.allclose(m_read.get_channel_data("Time"), t, atol=1e-5)
    assert np.allclose(m_read.get_channel_data("SineWave"), sig, atol=1e-5)
    assert m_read.get_channel_unit("Time") == "s"
    assert m_read.get_channel_unit("SineWave") == "V"


def test_mdf_resample_and_filtering(tmp_path):
    m = mdfreader.Mdf()
    t = np.linspace(0.0, 1.0, 101)
    sig1 = t * 2.0
    sig2 = t ** 2
    m.add_channel("Time", t, "Time", master_type=1, unit="s")
    m.add_channel("Linear", sig1, "Time", unit="m")
    m.add_channel("Quad", sig2, "Time", unit="m/s")

    # Resample to 0.05s
    m.resample(0.05)
    t_res = m.get_channel_data("Time")
    assert len(t_res) == 20

    # Keep only Linear
    m.keep_channels(["Linear"])
    assert "Linear" in m
    assert "Quad" not in m


def test_export_csv_and_xlsx_with_special_characters(tmp_path):
    m = mdfreader.Mdf()
    t = np.linspace(0.0, 1.0, 11)
    sig = np.array([10.0] * 11)
    # Channel name containing null bytes and control chars (as found in some legacy files)
    bad_name = "ENGSPD_\x00\x00A5E2"
    m.add_channel("Time", t, "Time", master_type=1, unit="s")
    m.add_channel(bad_name, sig, "Time", unit="rpm\x01")

    csv_path = str(tmp_path / "export.csv")
    m.export_to_csv(csv_path)
    assert (tmp_path / "export.csv").stat().st_size > 0

    xlsx_path = str(tmp_path / "export.xlsx")
    m.export_to_xlsx(xlsx_path)
    assert (tmp_path / "export.xlsx").stat().st_size > 0


def test_mdf_single_inheritance_and_mro():
    """Verify Mdf uses single inheritance from MdfSkeleton and eliminates diamond inheritance."""
    from mdfreader.mdf import MdfSkeleton
    from mdfreader.mdf3reader import Mdf3
    from mdfreader.mdf4reader import Mdf4
    from mdfreader.mdfreader import Mdf

    # Must inherit directly from MdfSkeleton
    assert issubclass(Mdf, MdfSkeleton)
    assert not issubclass(Mdf, Mdf3)
    assert not issubclass(Mdf, Mdf4)

    # Flattened MRO: no diamond inheritance
    assert [c.__name__ for c in Mdf.__mro__] == ['Mdf', 'MdfSkeleton', 'dict', 'object']

    # All format-specific methods are delegated
    for method in ['read3', 'write3', '_get_channel_data3', '_convert_all_channel3',
                   '_convert_channel3', '_convert3']:
        assert hasattr(Mdf, method), f"Missing MDF3 delegation: {method}"

    for method in ['read4', 'write4', '_get_channel_data4', '_convert_all_channel4',
                   '_convert_channel4', '_convert_channel_data4', '_write4_column',
                   '_write4_non_column', 'get_channel_name4']:
        assert hasattr(Mdf, method), f"Missing MDF4 delegation: {method}"


def test_pandas_parquet_and_datetime_delegations(tmp_path):
    """Test dataframe, parquet export, and datetime master conversions delegated to mdfreader.export."""
    m = mdfreader.Mdf()
    t = np.linspace(0.0, 1.0, 21)
    sig = 5.0 * t
    m.add_channel("Time", t, "Time", master_type=1, unit="s")
    m.add_channel("Voltage", sig, "Time", unit="V")

    # Master datetimes
    dt = m.get_master_channel_datetimes("Time")
    assert dt is not None
    assert len(dt) == len(t)
    assert str(dt.dtype).startswith("datetime64")

    # Return pandas DataFrame
    df = m.return_pandas_dataframe("Time")
    assert df is not None
    assert "Voltage" in df.columns
    assert len(df) == 21

    # Parquet export (if optional dependency pyarrow is available)
    try:
        import pyarrow  # noqa: F401
        has_pyarrow = True
    except ImportError:
        has_pyarrow = False

    pq_path = str(tmp_path / "test.parquet")
    m.export_to_parquet(pq_path)
    if has_pyarrow:
        assert (tmp_path / "test.parquet").stat().st_size > 0

    # In-place pandas conversion
    m.convert_to_pandas()
    assert "Time_group" in m
    assert m._pandasframe is True


def test_functional_export_api(tmp_path):
    """Verify top-level export functions are directly callable."""
    m = mdfreader.Mdf()
    t = np.linspace(0.0, 1.0, 11)
    m.add_channel("Time", t, "Time", master_type=1, unit="s")
    m.add_channel("Speed", t * 10, "Time", unit="km/h")

    csv_path = str(tmp_path / "functional_export.csv")
    out = mdfreader.export_csv(m, csv_path)
    assert out == csv_path
    assert (tmp_path / "functional_export.csv").stat().st_size > 0


def test_resample_with_non_interpolatable_channels():
    """Regression test for issue #223: removing string/array channels during resample_group
    must not skip subsequent channels in masterChannelList."""
    m = mdfreader.Mdf()
    t = np.linspace(0.0, 1.0, 101)
    m.add_channel("Time", t, "Time", master_type=1, unit="s")
    m.add_channel("StrChan1", np.array(["a"] * 101, dtype="U4"), "Time")
    m.add_channel("FloatAfterStr1", t * 2.0, "Time", unit="V")
    m.add_channel("Array2DChan", np.zeros((101, 3), dtype=np.float64), "Time")
    m.add_channel("FloatAfterArray", t * 3.0, "Time", unit="A")

    m.resample(sampling=0.1)

    assert "StrChan1" not in m
    assert "Array2DChan" not in m
    assert "FloatAfterStr1" in m
    assert "FloatAfterArray" in m
    channel_lengths = {len(a["data"]) for a in m.values()}
    assert len(channel_lengths) == 1
    assert next(iter(channel_lengths)) == 10


def test_mask_integer_bits_big_endian():
    """Regression test for big-endian bitfields where aligned container exceeds span."""
    from mdfreader.mdf4reader import _mask_integer_bits

    # 3-byte span (bit_offset=5, bit_count=12) viewed in 4-byte >i4 container
    # Bytes 0..2 = 0xa0 0x24 0x80 -> 0x124 = 292; byte 3 = 0xfc (trailing neighbor byte)
    arr_pos = np.frombuffer(b"\xa0\x24\x80\xfc", dtype=">i4").copy()
    res_pos = _mask_integer_bits(arr_pos, sig_dt=3, bit_count=12, bit_offset=5, in_place=True)
    assert res_pos.tolist() == [292]

    # Negative 12-bit BE value (-1 = 0xfff << 5 in bytes 0..2 = 0x01ffe0), byte 3 = 0xab
    arr_neg = np.frombuffer(b"\x01\xff\xe0\xab", dtype=">i4")  # read-only view, in_place=False
    res_neg = _mask_integer_bits(arr_neg, sig_dt=3, bit_count=12, bit_offset=5, in_place=False)
    assert res_neg.tolist() == [-1]

    # 32-bit BE signed at bit_offset=4 in 8-byte >i8 (actual=5 bytes, extra=3 bytes)
    raw = ((-12345 & 0xFFFFFFFF) << 28).to_bytes(8, "big")
    arr_64 = np.frombuffer(raw, dtype=">i8")
    res_64 = _mask_integer_bits(arr_64, sig_dt=3, bit_count=32, bit_offset=4, in_place=False)
    assert res_64.tolist() == [-12345]


def test_apply_ca_inverse_layout():
    """Verify ca_flags bit 6 (inverse / column-major layout) reorders per-sample dimensions."""
    from mdfreader.mdf4reader import _apply_ca_inverse_layout

    # Two samples of (3, 4) stored column-major
    expected = np.array(
        [[[0.1 * i + 0.01 * j + 0.001 * s for j in range(4)] for i in range(3)] for s in range(2)]
    )
    raw_bytes = b"".join(expected[s].tobytes(order="F") for s in range(2))
    raw_c = np.frombuffer(raw_bytes, dtype="<f8").reshape((2, 3, 4))
    reordered = _apply_ca_inverse_layout(raw_c, {"CABlock": {"ca_dim_size": (3, 4), "ca_flags": 64}})
    assert reordered.flags["C_CONTIGUOUS"]
    np.testing.assert_allclose(reordered, expected)

    # Without bit 6, data stays unchanged
    unchanged = _apply_ca_inverse_layout(raw_c, {"CABlock": {"ca_dim_size": (3, 4), "ca_flags": 0}})
    assert unchanged is raw_c

    # 1D array with bit 6 is a no-op
    arr_1d = np.arange(8, dtype="<f8").reshape((2, 4))
    assert _apply_ca_inverse_layout(arr_1d, {"CABlock": {"ca_dim_size": 4, "ca_flags": 64}}) is arr_1d


def test_extract_invalid_mask_and_conversion_preservation():
    """Verify _extract_invalid_mask (bits 0/1, multi-byte, zero-invalid -> None) and CC mask preservation."""
    from mdfreader.mdf4reader import Mdf4, _extract_invalid_mask
    from mdfreader.mdf import conversionField, dataField

    # Byte 0: 0b01000001 (bits 0 and 6), Byte 1: 0b00000010 (bit 9)
    # Sample 1 byte 0 = 0b00111110 (62): bit 6 is 0 (must NOT match 6 & 0x07!)
    inv = np.array([[0x41, 0x00], [0x3E, 0x02], [0x01, 0x00], [0x40, 0x02]], dtype=np.uint8)

    mask0 = _extract_invalid_mask(inv, 0, cn_flags=0b10, n_records=4)
    mask6 = _extract_invalid_mask(inv, 6, cn_flags=0b10, n_records=4)
    mask9 = _extract_invalid_mask(inv, 9, cn_flags=0b10, n_records=4)
    assert mask0.dtype == bool and mask0.tolist() == [True, False, True, False]
    assert mask6.dtype == bool and mask6.tolist() == [True, False, False, True]
    assert mask9.dtype == bool and mask9.tolist() == [False, True, False, True]

    # Zero masked samples -> None (keep plain ndarray, do not allocate MaskedArray)
    assert _extract_invalid_mask(inv, 7, cn_flags=0b10, n_records=4) is None

    # cn_flags bit 0 (ALL_INVALID) masks all samples even without invalidation bytes
    mask_all = _extract_invalid_mask(None, 0, cn_flags=0b01, n_records=4)
    assert mask_all.tolist() == [True, True, True, True]

    # _convert_channel_data4 preserves MaskedArray mask across table/interpolation conversions
    raw_masked = np.ma.array([0.0, 9999.0, 2.0, 3.0], mask=[False, True, False, False])
    chan_dict = {
        dataField: raw_masked,
        conversionField: {"type": 4, "parameters": {"cc_val": [0.0, 0.0, 3.0, 30.0]}},
    }
    converted = Mdf4._convert_channel_data4(chan_dict, "sig", convert_tables=True)["sig"]
    assert isinstance(converted, np.ma.MaskedArray)
    assert converted.mask.tolist() == [False, True, False, False]
    np.testing.assert_allclose(converted.compressed(), [0.0, 20.0, 30.0])


def test_resample_filters_masked_samples():
    """Verify Mdf.resample skips masked placeholder values when interpolating."""
    m = mdfreader.Mdf()
    t = np.array([0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    m.add_channel("Time", t, "Time", master_type=1, unit="s")
    sig = np.ma.array([0.0, 1e6, 20.0, 30.0, 40.0, 50.0, 60.0],
                      mask=[False, True, False, False, False, False, False])
    m.add_channel("Sig", sig, "Time", unit="V")
    all_bad = np.ma.array(np.ones(7), mask=np.ones(7, dtype=bool))
    m.add_channel("AllBad", all_bad, "Time", unit="V")

    m.resample(sampling=1.0)
    res_sig = m.get_channel_data("Sig")
    assert not isinstance(res_sig, np.ma.MaskedArray)
    np.testing.assert_allclose(res_sig, [0.0, 10.0, 20.0, 30.0, 40.0, 50.0])

    res_bad = m.get_channel_data("AllBad")
    assert isinstance(res_bad, np.ma.MaskedArray)
    assert res_bad.mask.all()


def test_write4_and_read_masked_array_roundtrip(tmp_path):
    """Verify MaskedArray round-trips via write4 (row/column, uncompressed/compressed) and lazy/selective reads."""
    m = mdfreader.Mdf()
    t = np.array([0.0, 0.1, 0.2, 0.3], dtype=np.float64)
    sig_masked = np.ma.array([1.0, 99.0, 3.0, 4.0], dtype=np.float64, mask=[False, True, False, False])
    sig_valid = np.array([10.0, 20.0, 30.0, 40.0], dtype=np.float64)
    m.add_channel("Time", t, "Time", master_type=1, unit="s")
    m.add_channel("SigMasked", sig_masked, "Time", unit="V")
    m.add_channel("SigValid", sig_valid, "Time", unit="A")

    for suffix, kwargs in [
        ("row.mf4", {"column_oriented": False, "compression": False}),
        ("row_comp.mf4", {"column_oriented": False, "compression": True}),
        ("col.mf4", {"column_oriented": True, "compression": False}),
        ("col_comp.mf4", {"column_oriented": True, "compression": True}),
    ]:
        out = str(tmp_path / suffix)
        m.write4(out, **kwargs)

        # Full read
        r_full = mdfreader.Mdf(out)
        assert not any(k.startswith("invalid_bytes") for k in r_full)
        d_m = r_full.get_channel_data("SigMasked")
        assert isinstance(d_m, np.ma.MaskedArray)
        assert d_m.mask.tolist() == [False, True, False, False]
        np.testing.assert_allclose(d_m.compressed(), [1.0, 3.0, 4.0])
        assert type(r_full.get_channel_data("SigValid")) is np.ndarray

        # Selective read (channel_list)
        r_sel = mdfreader.Mdf(out, channel_list=["SigMasked"])
        d_sel = r_sel.get_channel_data("SigMasked")
        assert isinstance(d_sel, np.ma.MaskedArray)
        assert d_sel.mask.tolist() == [False, True, False, False]

        # Lazy read (no_data_loading=True)
        r_lazy = mdfreader.Mdf(out, no_data_loading=True)
        d_lazy = r_lazy.get_channel_data("SigMasked")
        assert isinstance(d_lazy, np.ma.MaskedArray)
        assert d_lazy.mask.tolist() == [False, True, False, False]


# ---------------------------------------------------------------------------
# merge_mdf: non-mutating, provenance-aware merging
# ---------------------------------------------------------------------------
def _lab_mdf(file_name, data_group, channels=("time", "rpm")):
    """Build an in-memory mdf mimicking a lab file: a time master and measured
    channels, all identified by the same data group number."""
    m = mdfreader.Mdf()
    t = np.linspace(0.0, 1.0, 11)
    for index, name in enumerate(channels):
        data = t if name == "time" else t * (100.0 + index)
        m.add_channel(
            name, data, "time", master_type=1, unit="s" if name == "time" else "rpm",
            identifier=((data_group, 0, index), (name, "", ""), ("", "", "")),
        )
    m.fileName = file_name
    return m


def test_merge_mdf_does_not_mutate_input_and_resolves_id_suffix_collision():
    """Lab1 already owns a measured channel named 'time_2'; lab2's time master
    (data group 2) would be auto-renamed 'time_2' and collide. The generated
    name must skip it, lab2's rpm must follow lab2's master, and lab2 itself
    must stay untouched."""
    lab1 = _lab_mdf("lab1.mf4", 1, channels=("time", "rpm", "time_2"))
    lab2 = _lab_mdf("lab2.mf4", 2)
    lab2_keys_before = list(lab2.keys())
    lab2_mcl_before = {k: list(v) for k, v in lab2.masterChannelList.items()}
    lab2_time_data = lab2.get_channel_data("time")

    lab1.merge_mdf(lab2)

    # input not mutated: names, master list, master field and data
    assert list(lab2.keys()) == lab2_keys_before
    assert {k: list(v) for k, v in lab2.masterChannelList.items()} == lab2_mcl_before
    assert lab2.get_channel_master("rpm") == "time"
    assert lab2.get_channel_data("time") is lab2_time_data

    # lab1's own 'time_2' channel is not stolen by the generated name
    assert "time_2" in lab1
    assert lab1.channel_origin("time_2") == ("lab1.mf4", "time_2")
    lab2_time = lab1.find_channel("lab2.mf4", "time")
    lab2_rpm = lab1.find_channel("lab2.mf4", "rpm")
    assert lab2_time not in ("time", "time_2")
    assert lab2_rpm is not None and lab2_rpm != "rpm"
    # lab2's rpm follows lab2's own master in the product
    assert lab1.get_channel_master(lab2_rpm) == lab2_time
    assert lab1.masterChannelList[lab2_time] == [lab2_time, lab2_rpm]
    np.testing.assert_allclose(lab1.get_channel_data(lab2_time), lab2_time_data)


def test_merge_mdf_input_reusable_for_another_report():
    """The same source object can be merged into several products; looking back
    at it, 'time' is still named 'time' with identical readings."""
    lab1 = _lab_mdf("lab1.mf4", 1, channels=("time", "rpm", "time_2"))
    lab2 = _lab_mdf("lab2.mf4", 2)
    lab3 = _lab_mdf("lab3.mf4", 3)

    lab1.merge_mdf(lab2)  # first report
    lab3.merge_mdf(lab2)  # second report reusing the same object

    assert "time" in lab3 and lab3.find_channel("lab2.mf4", "time") != "time"
    # original second file unchanged, still on its own scale
    assert "time" in lab2 and lab2.get_channel_master("rpm") == "time"
    np.testing.assert_allclose(lab2.get_channel_data("time"),
                               np.linspace(0.0, 1.0, 11))


def test_merge_mdf_swapped_registration_order_keeps_explicit_names():
    """Swapped registration order: incoming file has 'time' (data group 2, so
    the generated candidate would be 'time_2') plus a measured channel
    explicitly named 'time_2'. The explicit name must not be stolen by the
    generated one."""
    lab2 = _lab_mdf("lab2.mf4", 1)
    lab1 = _lab_mdf("lab1.mf4", 2, channels=("time", "rpm", "time_2"))
    lab1_time2_data = lab1.get_channel_data("time_2")

    lab2.merge_mdf(lab1)

    assert lab2.find_channel("lab1.mf4", "time_2") == "time_2"
    assert lab2.get_channel_data("time_2") is lab1_time2_data
    lab1_time = lab2.find_channel("lab1.mf4", "time")
    assert lab1_time not in ("time", "time_2")
    assert lab2.get_channel_master(lab2.find_channel("lab1.mf4", "rpm")) == lab1_time


def test_merge_mdf_chained_provenance_and_no_shared_dicts():
    """A merged catalog used as input for the next batch keeps the chain of
    original file identities; the intermediate alias is not taken as source
    name. Renaming in one product affects neither the sources nor other
    products."""
    lab1 = _lab_mdf("lab1.mf4", 1)
    lab2 = _lab_mdf("lab2.mf4", 2)
    lab3 = _lab_mdf("lab3.mf4", 3)

    report1 = lab1
    report1.merge_mdf(lab2)
    alias_in_report1 = report1.find_channel("lab2.mf4", "time")
    assert alias_in_report1 != "time"

    report1.merge_mdf(lab3)  # chained: catalog as input of next batch
    # provenance still points to the original files, not to report1 aliases
    assert report1.find_channel("lab2.mf4", "time") == alias_in_report1
    assert report1.channel_origin(alias_in_report1) == ("lab2.mf4", "time")
    assert report1.find_channel("lab3.mf4", "time") is not None

    # second product built from the same source
    report2 = _lab_mdf("lab4.mf4", 4)
    report2.merge_mdf(lab2)
    alias_in_report2 = report2.find_channel("lab2.mf4", "time")

    # renaming an alias in one product does not leak into the other or the source
    report1.rename_channel(alias_in_report1, "time_lab2_renamed")
    assert report2.find_channel("lab2.mf4", "time") == alias_in_report2
    assert "time" in lab2 and "time_lab2_renamed" not in lab2
    # channel dicts and master lists are not shared between products and sources
    assert report2[alias_in_report2] is not lab2["time"]
    assert report2.masterChannelList[alias_in_report2] is not lab2.masterChannelList["time"]
    report2.set_channel_master(report2.find_channel("lab2.mf4", "rpm"), "other")
    assert lab2.get_channel_master("rpm") == "time"


def test_merge_mdf_same_source_twice_without_conflict():
    """Benchmark scenario: merging reads of the same file repeatedly
    accumulates channels with generated names, no false conflict is raised."""
    lab = _lab_mdf("lab2.mf4", 2)
    lab.merge_mdf(_lab_mdf("lab2.mf4", 2))
    lab.merge_mdf(_lab_mdf("lab2.mf4", 2))
    times = [name for name in lab
             if lab.channel_origin(name) == ("lab2.mf4", "time")]
    assert len(times) == 3
    assert len(set(times)) == 3  # unique names


def test_merge_mdf_unadjudicated_conflicting_aliases_raise_and_stay_atomic():
    """Two reports from the same original file approved different aliases for
    the same original channel: without adjudication the whole merge reports a
    conflict and neither product is modified."""
    lab1 = _lab_mdf("lab1.mf4", 1, channels=("time", "rpm", "time_2"))
    lab2 = _lab_mdf("lab2.mf4", 2)
    report1 = lab1
    report1.merge_mdf(lab2)  # lab2's time approved as generated alias

    report2 = _lab_mdf("lab2.mf4", 2)  # same original file, other report
    report2.merge_mdf(_lab_mdf("lab3.mf4", 3))  # lab2's time approved as 'time'

    report1_keys = list(report1.keys())
    report1_mcl = {k: list(v) for k, v in report1.masterChannelList.items()}
    report2_keys = list(report2.keys())
    with pytest.raises(mdfreader.MdfMergeError):
        report1.merge_mdf(report2)
    # neither the product nor the input is half-modified
    assert list(report1.keys()) == report1_keys
    assert {k: list(v) for k, v in report1.masterChannelList.items()} == report1_mcl
    assert list(report2.keys()) == report2_keys

    # adjudicated by the sign-off list: both intermediate aliases overridden
    sign_off = {("lab2.mf4", "time"): "time_lab2",
                ("lab2.mf4", "rpm"): "rpm_lab2"}
    report1.merge_mdf(report2, rename_map=sign_off)
    assert report1.find_channel("lab2.mf4", "time") == "time_lab2"
    assert report1.find_channel("lab2.mf4", "rpm") == "rpm_lab2"
    assert report1.channel_origin("time_lab2") == ("lab2.mf4", "time")
    # the duplicate from report2 gets a derived unique name, still traceable
    assert report1.channel_origin("time_lab2_2") == ("lab2.mf4", "time")
    assert report1.get_channel_master("rpm_lab2") == "time_lab2"
    assert report1.get_channel_master("rpm_lab2_2") == "time_lab2_2"


def test_merge_mdf_conflicting_explicit_bindings_raise_and_stay_atomic():
    """Mutually exclusive explicit bindings abort the merge before anything
    is modified."""
    lab1 = _lab_mdf("lab1.mf4", 1)
    lab2 = _lab_mdf("lab2.mf4", 2)
    lab1_keys = list(lab1.keys())
    lab2_keys = list(lab2.keys())

    # two origins signed off to the same name
    with pytest.raises(mdfreader.MdfMergeError):
        lab1.merge_mdf(lab2, rename_map={("lab1.mf4", "time"): "t",
                                         ("lab2.mf4", "time"): "t"})
    # explicit name stealing an existing product channel name
    with pytest.raises(mdfreader.MdfMergeError):
        lab1.merge_mdf(lab2, rename_map={("lab2.mf4", "time"): "rpm"})
    assert list(lab1.keys()) == lab1_keys
    assert list(lab2.keys()) == lab2_keys


def test_merge_mdf_explicit_names_not_stolen_by_unnamed_channels():
    """An incoming channel coincidentally carrying an alias equal to an
    explicit sign-off target is renamed instead of stealing the explicit
    name; its provenance still points to the original source name, the
    intermediate alias is not taken as permanent source name."""
    lab1 = _lab_mdf("lab1.mf4", 1)
    # a product whose source approved the coincidental alias 'rpm_lab1'
    # for lab2's 'rpm'
    product = _lab_mdf("base.mf4", 3)
    product.merge_mdf(_lab_mdf("lab2.mf4", 2),
                      rename_map={("lab2.mf4", "rpm"): "rpm_lab1"})
    assert product.find_channel("lab2.mf4", "rpm") == "rpm_lab1"

    lab1.merge_mdf(product, rename_map={("lab1.mf4", "rpm"): "rpm_lab1"})
    assert lab1.find_channel("lab1.mf4", "rpm") == "rpm_lab1"
    lab2_rpm = lab1.find_channel("lab2.mf4", "rpm")
    assert lab2_rpm is not None and lab2_rpm != "rpm_lab1"
    # alias approved in the source product and not colliding is kept
    assert lab1.find_channel("lab2.mf4", "time") == "time_2"


def test_merge_mdf_associativity_with_sign_off_list():
    """(A+B)+C and A+(B+C) with the same final sign-off list give the same
    catalog by origin lookup, and every channel follows its own file's
    master."""
    sign_off = {}
    for lab in ("a.mf4", "b.mf4", "c.mf4"):
        sign_off[(lab, "time")] = f"time_{lab[0]}"
        sign_off[(lab, "rpm")] = f"rpm_{lab[0]}"

    ab = _lab_mdf("a.mf4", 1)
    ab.merge_mdf(_lab_mdf("b.mf4", 2), rename_map=sign_off)
    ab.merge_mdf(_lab_mdf("c.mf4", 3), rename_map=sign_off)

    bc = _lab_mdf("b.mf4", 2)
    bc.merge_mdf(_lab_mdf("c.mf4", 3), rename_map=sign_off)
    a_bc = _lab_mdf("a.mf4", 1)
    a_bc.merge_mdf(bc, rename_map=sign_off)

    for lab in ("a.mf4", "b.mf4", "c.mf4"):
        for channel in ("time", "rpm"):
            assert ab.find_channel(lab, channel) == a_bc.find_channel(lab, channel)
        time_name = ab.find_channel(lab, "time")
        rpm_name = ab.find_channel(lab, "rpm")
        assert ab.get_channel_master(rpm_name) == time_name
        assert ab.channel_origin(rpm_name) == (lab, "rpm")
        assert rpm_name in ab.masterChannelList[time_name]


def test_channel_origin_and_find_channel_on_plain_mdf():
    """Access pattern of a single, never merged Mdf is unchanged."""
    m = _lab_mdf("lab1.mf4", 1)
    assert m.channel_origin("time") == ("lab1.mf4", "time")
    assert m.find_channel("lab1.mf4", "time") == "time"
    assert m.find_channel("other.mf4", "time") is None
    assert m.channel_origin("missing") is None





