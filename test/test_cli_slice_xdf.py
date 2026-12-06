"""CLI tests for ``python -m pyxdf.cli.slice_xdf``."""

import numpy as np
import pytest

import test_xdf_writer as fixtures
from pyxdf import load_xdf
from pyxdf.cli.slice_xdf import _parse_range, main


def _args(**kwargs):
    class Args:
        file = None
        output = None
        samples = None
        budget = None
        no_verify = False

    args = Args()
    for key, value in kwargs.items():
        setattr(args, key, value)
    return args


def test_parse_range():
    assert _parse_range("2:10:20") == (2, (10, 20))
    assert _parse_range("10:20") == (None, (10, 20))
    with pytest.raises(Exception):
        _parse_range("nonsense")


def test_cli_slice_writes_and_reports(tmp_path, capsys):
    recording = tmp_path / "recording.xdf"
    fixtures.make_recording(recording)
    output = tmp_path / "slice.xdf"
    args = _args(
        file=str(recording),
        output=str(output),
        samples=[(1, (0, 300)), (1, (900, 1000))],
        budget=[(1, 4)],
    )
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "Stream 1: 400 samples" in out
    assert "4 explicit time stamps" in out
    echo = load_xdf(output)
    full = load_xdf(recording)
    np.testing.assert_allclose(
        echo[0][0]["time_stamps"],
        np.concatenate(
            [full[0][0]["time_stamps"][:300], full[0][0]["time_stamps"][900:1000]]
        ),
        rtol=0,
        atol=1e-9,
    )


def test_cli_reports_budget_shortfall(tmp_path, capsys):
    recording = tmp_path / "recording.xdf"
    fixtures.make_recording(recording)
    args = _args(
        file=str(recording),
        output=str(tmp_path / "slice.xdf"),
        samples=[(2, (0, 10))],
        budget=[(2, 3)],
    )
    assert main(args) == 2
    err = capsys.readouterr().err
    assert "minimum explicit budget: 10" in err
    assert "relax by 7" in err


def test_cli_reports_structural_conflict(tmp_path, capsys):
    recording = tmp_path / "recording.xdf"
    fixtures.make_recording(recording)
    args = _args(
        file=str(recording),
        output=str(tmp_path / "slice.xdf"),
        samples=[(1, (0, 100)), (1, (140, 500))],
    )
    assert main(args) == 2
    err = capsys.readouterr().err
    assert "jitter_break_threshold_seconds" in err
