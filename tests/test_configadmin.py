import json

import pytest

from strictyaml import Int, Map, Optional, Str, load
from strictyaml.configadmin import (
    MANUAL,
    MIXED,
    SCHEMA_DEFAULT,
    ConfigDocument,
)


DELIVERY_SCHEMA = Map(
    {
        Optional("compression", default="none"): Str(),
        Optional("retries", default=7): Int(),
    }
)

SCHEMA = Map(
    {
        "pipeline": Str(),
        Optional("delivery", default={"compression": "gzip"}): DELIVERY_SCHEMA,
        Optional("audit_retries", default=7): Int(),
    }
)

SOURCE = "pipeline: orders\naudit_retries: 7  # 审计重试次数\n"


def make_document():
    return ConfigDocument.from_source(SOURCE, SCHEMA)


def test_source_values_are_manual_and_defaults_are_marked():
    doc = make_document()

    assert doc.origin(("pipeline",)) == MANUAL
    assert doc.origin(("audit_retries",)) == MANUAL
    assert doc.origin(("delivery",)) == SCHEMA_DEFAULT
    assert doc.origin(("delivery", "compression")) == SCHEMA_DEFAULT
    assert doc.origin(("delivery", "retries")) == SCHEMA_DEFAULT

    values = doc.effective_values()
    assert values["pipeline"] == "orders"
    assert values["audit_retries"] == 7
    assert values["delivery"] == {"compression": "gzip", "retries": 7}


def test_manual_yaml_only_contains_written_lines_with_comment():
    doc = make_document()
    assert doc.manual_yaml() == SOURCE


def test_published_yaml_is_full_and_plain_strictyaml():
    doc = make_document()
    published = doc.published_yaml()

    assert published == (
        "pipeline: orders\n"
        "delivery:\n"
        "  compression: gzip\n"
        "  retries: 7\n"
        "audit_retries: 7  # 审计重试次数\n"
    )

    downstream = load(published)
    assert downstream.data == {
        "pipeline": "orders",
        "delivery": {"compression": "gzip", "retries": "7"},
        "audit_retries": "7",
    }


def test_provenance_records_origin_and_default_source():
    doc = make_document()
    records = {tuple(r["path"]): r for r in doc.provenance()["records"]}

    assert records[("pipeline",)]["origin"] == MANUAL
    assert records[("audit_retries",)]["origin"] == MANUAL
    assert records[("audit_retries",)]["comment"] == "# 审计重试次数"

    assert records[("delivery", "compression")]["origin"] == SCHEMA_DEFAULT
    assert (
        records[("delivery", "compression")]["default_from"]
        == "schema:delivery.default.compression"
    )
    assert records[("delivery", "retries")]["origin"] == SCHEMA_DEFAULT
    assert records[("delivery", "retries")]["default_from"] == (
        "schema:delivery.retries.default"
    )
    assert records[("audit_retries",)]["default_from"] is None


def test_edit_inherited_retries_to_eight_then_publish_and_restore(tmp_path):
    doc = make_document()
    doc.set_manual(("delivery", "retries"), 8)

    assert doc.origin(("delivery",)) == MIXED
    assert doc.origin(("delivery", "retries")) == MANUAL
    assert doc.origin(("delivery", "compression")) == SCHEMA_DEFAULT

    assert doc.manual_yaml() == (
        "pipeline: orders\n"
        "delivery:\n"
        "  retries: 8\n"
        "audit_retries: 7  # 审计重试次数\n"
    )

    published_path = tmp_path / "orders.yaml"
    provenance_path = tmp_path / "orders.provenance.json"
    doc.save_bundle(str(published_path), str(provenance_path))

    published = published_path.read_text(encoding="utf-8")
    assert published == (
        "pipeline: orders\n"
        "delivery:\n"
        "  compression: gzip\n"
        "  retries: 8\n"
        "audit_retries: 7  # 审计重试次数\n"
    )

    # Simulate a process restart: rebuild from the two saved files only.
    restored = ConfigDocument.restore_from_files(
        str(published_path), str(provenance_path), SCHEMA
    )

    assert restored.effective_values() == {
        "pipeline": "orders",
        "delivery": {"compression": "gzip", "retries": 8},
        "audit_retries": 7,
    }
    assert restored.origin(("delivery", "retries")) == MANUAL
    assert restored.origin(("delivery", "compression")) == SCHEMA_DEFAULT
    assert restored.origin(("audit_retries",)) == MANUAL
    # Generated lines in the published file are not treated as manual spots.
    assert ("delivery", "compression") not in restored._manual
    assert restored.manual_yaml() == (
        "pipeline: orders\n"
        "delivery:\n"
        "  retries: 8\n"
        "audit_retries: 7  # 审计重试次数\n"
    )


def test_restore_then_fill_retries_back_to_seven(tmp_path):
    doc = make_document()
    doc.set_manual(("delivery", "retries"), 8)
    published_path = tmp_path / "orders.yaml"
    provenance_path = tmp_path / "orders.provenance.json"
    doc.save_bundle(str(published_path), str(provenance_path))

    restored = ConfigDocument.restore_from_files(
        str(published_path), str(provenance_path), SCHEMA
    )
    restored.set_manual(("delivery", "retries"), 7)

    assert restored.origin(("delivery", "retries")) == MANUAL
    assert restored.origin(("audit_retries",)) == MANUAL

    republished_path = tmp_path / "orders-2.yaml"
    reprovenance_path = tmp_path / "orders-2.provenance.json"
    restored.save_bundle(str(republished_path), str(reprovenance_path))

    assert republished_path.read_text(encoding="utf-8") == (
        "pipeline: orders\n"
        "delivery:\n"
        "  compression: gzip\n"
        "  retries: 7\n"
        "audit_retries: 7  # 审计重试次数\n"
    )

    reopened = ConfigDocument.restore_from_files(
        str(republished_path), str(reprovenance_path), SCHEMA
    )
    assert reopened.origin(("delivery", "retries")) == MANUAL
    assert reopened.origin(("audit_retries",)) == MANUAL


def test_unset_delivery_retries_drops_whole_delivery_from_manual(tmp_path):
    doc = make_document()
    doc.set_manual(("delivery", "retries"), 8)
    doc.save_bundle(
        str(tmp_path / "a.yaml"), str(tmp_path / "a.json")
    )
    restored = ConfigDocument.restore_from_files(
        str(tmp_path / "a.yaml"), str(tmp_path / "a.json"), SCHEMA
    )
    restored.set_manual(("delivery", "retries"), 7)

    restored.unset_manual(("delivery", "retries"))

    assert restored.origin(("delivery",)) == SCHEMA_DEFAULT
    assert "delivery" not in restored.manual_yaml()
    assert restored.manual_yaml() == SOURCE

    published = restored.published_yaml()
    assert published == (
        "pipeline: orders\n"
        "delivery:\n"
        "  compression: gzip\n"
        "  retries: 7\n"
        "audit_retries: 7  # 审计重试次数\n"
    )

    reopened_provenance = restored.provenance()
    records = {tuple(r["path"]): r for r in reopened_provenance["records"]}
    assert records[("delivery", "retries")]["origin"] == SCHEMA_DEFAULT
    assert records[("audit_retries",)]["origin"] == MANUAL
    assert records[("audit_retries",)]["comment"] == "# 审计重试次数"


def test_audit_retries_comment_survives_every_cycle(tmp_path):
    doc = make_document()
    doc.set_manual(("delivery", "retries"), 8)
    doc.save_bundle(str(tmp_path / "p.yaml"), str(tmp_path / "p.json"))
    restored = ConfigDocument.restore_from_files(
        str(tmp_path / "p.yaml"), str(tmp_path / "p.json"), SCHEMA
    )

    assert "# 审计重试次数" in restored.manual_yaml()
    assert "# 审计重试次数" in restored.published_yaml()


def test_view_marks_every_entry_with_origin():
    doc = make_document()
    doc.set_manual(("delivery", "retries"), 8)
    view = {tuple(entry["path"]): entry for entry in _flatten(doc.view())}

    assert view[("pipeline",)]["origin"] == MANUAL
    assert view[("audit_retries",)]["origin"] == MANUAL
    assert view[("delivery",)]["origin"] == MIXED
    assert view[("delivery", "compression")]["origin"] == SCHEMA_DEFAULT
    assert view[("delivery", "compression")]["default_from"] == (
        "schema:delivery.default.compression"
    )
    assert view[("delivery", "retries")]["origin"] == MANUAL
    assert view[("delivery", "retries")]["value"] == 8


def _flatten(entries):
    for entry in entries:
        yield entry
        if "children" in entry:
            for child in _flatten(entry["children"]):
                yield child


def test_provenance_is_json_serialisable():
    doc = make_document()
    json.dumps(doc.provenance(), ensure_ascii=False)
