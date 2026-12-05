"""CLI and combined attachment query tests."""

from rainreplay.cli import main
from rainreplay.query import query_signings, query_timeline
from rainreplay.replay import run_correction, run_first

from .conftest import PROMPT_CASE


def test_cli_compare_and_queries(tmp_path, capsys):
    v1 = run_first(PROMPT_CASE / "incoming", tmp_path / "v1", issuance="V1")
    combined = tmp_path / "combined.sqlite"
    run_correction(
        v1.run_dir,
        [PROMPT_CASE / "corrections" / "corr_A_no_rain.json"],
        tmp_path / "v2",
        issuance="V2",
        combined_db=combined,
    )

    assert main(["compare", "--db", str(combined)]) == 0
    captured = capsys.readouterr().out
    assert "v_two_issuance" not in captured
    assert "P" in captured and "O" in captured and "Q" in captured

    assert main(["query-signings", "--db", str(combined), "--source", "B"]) == 0
    output = capsys.readouterr().out
    assert "P" in output and "O" in output

    rows = query_signings(combined, source_id="C")
    assert len(rows) == 2
    assert {row["issuance"] for row in rows} == {"V1", "V2"}
    assert all(row["receiving_port"] == "Q" for row in rows)

    timeline_b = query_timeline(combined, "B")
    kinds = {(row["issuance"], row["kind"]) for row in timeline_b}
    assert ("V1", "sign") in kinds
    assert ("V2", "sign") in kinds
    v1_p_sign = [row for row in timeline_b if row["issuance"] == "V1" and row["kind"] == "sign"]
    assert v1_p_sign[0]["node"] == "P"


def test_cli_state_at_minute(tmp_path, capsys):
    v1 = run_first(PROMPT_CASE / "incoming", tmp_path / "v1", issuance="V1")
    assert main(["state-at", "--db", str(v1.run_dir / "attachments.sqlite"), "--minute", "2"]) == 0
    output = capsys.readouterr().out
    assert "already_first_received" in output
    assert "in_transit" in output


def test_cli_version_exits_cleanly(capsys):
    import pytest

    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])
    assert excinfo.value.code == 0
    assert "rainreplay" in capsys.readouterr().out
