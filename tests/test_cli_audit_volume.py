from __future__ import annotations

import json

from charset_normalizer.cli import cli_detect


def test_cli_audit_volume_emits_json(tmp_path, capsys):
    first = "Café, déjà vu.".encode("cp1252")
    second = "東京都".encode("shift_jis")
    (tmp_path / "volume.bin").write_bytes(first + second)
    (tmp_path / "spec.json").write_text(
        json.dumps(
            {
                "volume": "volume.bin",
                "seams": [
                    {"offset": len(first), "kind": "transmission_break"},
                ],
                "allowed_encodings": ["cp1252", "shift_jis"],
                "max_changes": 1,
            }
        ),
        encoding="utf-8",
    )

    status = cli_detect(["--audit-volume", str(tmp_path / "spec.json")])
    output = json.loads(capsys.readouterr().out)

    assert status == 0
    assert output["layout_count"] >= 1
    assert output["truncated"] is False
    assert output["seams"][0]["offset"] == len(first)


def test_cli_audit_volume_can_write_output(tmp_path, capsys):
    raw = "Café déjà vu.".encode("utf_8")
    (tmp_path / "volume.bin").write_bytes(raw)
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps(
            {
                "volume": "volume.bin",
                "allowed_encodings": ["utf_8"],
            }
        ),
        encoding="utf-8",
    )
    output_path = tmp_path / "audit.json"

    status = cli_detect(
        [
            "--audit-volume",
            str(spec_path),
            "--audit-output",
            str(output_path),
        ]
    )

    assert status == 0
    assert capsys.readouterr().out == ""
    payload = json.loads(output_path.read_text(encoding="utf-8"))
    assert payload["unique"] is True


def test_cli_audit_volume_rejects_bad_spec(tmp_path, capsys):
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps({"volume": "missing.bin"}), encoding="utf-8")

    status = cli_detect(["--audit-volume", str(spec_path)])

    assert status == 2
    assert "Unable to audit volume" in capsys.readouterr().err


def test_cli_requires_input_or_audit(capsys):
    status = cli_detect([])

    assert status == 1
    assert "No file to analyse" in capsys.readouterr().err


def test_cli_audit_output_requires_audit(capsys):
    status = cli_detect(["--audit-output", "x.json"])

    assert status == 1
    assert "--audit-output requires --audit-volume" in capsys.readouterr().err
