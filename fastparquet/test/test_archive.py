"""
   test_archive.py
   Tests for registered archival / recycling of withdrawn row groups.
"""
import hashlib
import os
from copy import copy

import pandas as pd
import pytest

from fastparquet import ParquetFile, write
from fastparquet.archive import (
    ARCHIVE_FILENAME, load_registry, physical_identifier, _fs_of,
)
from fastparquet.writer import write_common_metadata
from .util import tempdir


DF = pd.DataFrame({
    "g": ["rg0", "rg0", "rg1", "rg1"],
    "v": [0, 1, 2, 3],
})


def _make_physical_file(path):
    """One physical parquet file holding two row groups (0 and 1)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write(path, DF, file_scheme="simple", row_group_offsets=[0, 2])
    return ParquetFile(path)


def _make_catalog(root, name, source, phys_path, claims, depth=1):
    """Publish a catalog claiming selected physical row groups.

    The catalog references the shared physical file through its own local
    relative path (``../store/part-3.parquet``). Nested catalogs therefore
    use a different relative path string for the very same physical file.
    """
    d = os.path.join(root, *([name] + ["nested"] * (depth - 1)))
    os.makedirs(d)
    rel = os.path.relpath(phys_path, d)

    fmd = copy(source.fmd)
    rgs = []
    for ordinal in claims:
        rg = copy(source.row_groups[ordinal])
        rg.columns = [copy(chunk) for chunk in rg.columns]
        for chunk in rg.columns:
            chunk.file_path = rel
        rgs.append(rg)
    fmd.row_groups = rgs
    fmd.num_rows = sum(rg.num_rows for rg in rgs)
    write_common_metadata(os.path.join(d, "_metadata"), fmd,
                          no_row_groups=False)
    write_common_metadata(os.path.join(d, "_common_metadata"), fmd)
    return d


def _setup(tempdir):
    phys_path = os.path.join(tempdir, "store", "part-3.parquet")
    source = _make_physical_file(phys_path)
    cat_a = _make_catalog(tempdir, "A", source, phys_path, [0, 1])
    cat_b = _make_catalog(tempdir, "B", source, phys_path, [1])
    registry = os.path.join(tempdir, "archive.json")
    return phys_path, cat_a, cat_b, registry


def test_withdraw_keeps_other_catalog_and_blocks_recycle(tempdir):
    phys_path, cat_a, cat_b, registry = _setup(tempdir)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    assert os.path.samefile(
        pf_a.row_group_filename(pf_a.row_groups[0]),
        pf_b.row_group_filename(pf_b.row_groups[0]))

    # A withdraws row group 1 but keeps reading row group 0.
    summary = pf_a.withdraw_row_groups(
        pf_a.row_groups[1], "report-A", active_pfs=[pf_a, pf_b],
        registry_fn=registry)
    assert summary[list(summary)[0]]["withdrawn_ordinals"] == [1]

    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    assert pf_a.to_pandas()["g"].tolist() == ["rg0", "rg0"]
    # B still reopens its own row group 1.
    assert pf_b.to_pandas()["g"].tolist() == ["rg1", "rg1"]

    recycled, failed = pf_a.recycle_archived_files(
        active_pfs=[pf_a, pf_b], registry_fn=registry)
    assert recycled == [] and failed == []
    assert os.path.exists(phys_path)

    # A withdraws row group 0 as well; B is still an open catalog.
    pf_a.withdraw_row_groups(
        pf_a.row_groups[0], "report-A", active_pfs=[pf_a, pf_b],
        registry_fn=registry)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    assert len(pf_a.row_groups) == 0
    recycled, failed = pf_a.recycle_archived_files(
        active_pfs=[pf_a, pf_b], registry_fn=registry)
    assert recycled == [] and failed == []
    assert os.path.exists(phys_path)


def test_recycle_once_last_catalog_withdraws(tempdir):
    phys_path, cat_a, cat_b, registry = _setup(tempdir)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    pf_a.withdraw_row_groups(list(pf_a.row_groups), "report-A",
                             active_pfs=[pf_a, pf_b], registry_fn=registry)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    # Still no recycling while B remains reopenable.
    recycled, _ = pf_a.recycle_archived_files(
        active_pfs=[pf_a, pf_b], registry_fn=registry)
    assert recycled == [] and os.path.exists(phys_path)

    # B confirms its own withdrawal: exactly one recyclable record.
    pf_b.withdraw_row_groups(pf_b.row_groups[0], "report-B",
                             active_pfs=[pf_a, pf_b], registry_fn=registry)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    recycled, failed = pf_a.recycle_archived_files(
        active_pfs=[pf_a, pf_b], registry_fn=registry)
    assert len(recycled) == 1 and failed == []
    assert not os.path.exists(phys_path)

    status = pf_a.archive_status(registry_fn=registry,
                                 active_pfs=[pf_a, pf_b])
    assert len(status) == 1
    assert status[0]["recycled"] is True
    assert status[0]["recycled_at"] is not None
    assert status[0]["last_error"] is None


def test_new_physical_version_at_same_path_is_protected(tempdir):
    phys_path, cat_a, cat_b, registry = _setup(tempdir)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    pf_a.withdraw_row_groups(list(pf_a.row_groups), "report-A",
                             active_pfs=[pf_a, pf_b], registry_fn=registry)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    pf_b.withdraw_row_groups(pf_b.row_groups[0], "report-B",
                             active_pfs=[pf_a, pf_b], registry_fn=registry)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)

    # Before any recycling, a different physical version is stored at the
    # very same path.
    write(phys_path, pd.DataFrame({"g": ["new"], "v": [99]}),
          file_scheme="simple")
    recycled, failed = pf_a.recycle_archived_files(
        active_pfs=[pf_a, pf_b], registry_fn=registry)
    assert recycled == []
    assert len(failed) == 1
    # The new physical version must survive.
    assert os.path.exists(phys_path)
    assert ParquetFile(phys_path).to_pandas()["g"].tolist() == ["new"]
    status = pf_a.archive_status(registry_fn=registry,
                                 active_pfs=[pf_a, pf_b])[0]
    assert "refuse to remove" in status["last_error"]
    assert status["recycled"] is False


def test_retained_row_groups_are_not_rewritten(tempdir):
    phys_path, cat_a, cat_b, registry = _setup(tempdir)
    before = hashlib.md5(open(phys_path, "rb").read()).hexdigest()
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    pf_a.withdraw_row_groups(pf_a.row_groups[1], "report-A",
                             active_pfs=[pf_a, pf_b], registry_fn=registry)
    after = hashlib.md5(open(phys_path, "rb").read()).hexdigest()
    assert before == after


def test_shared_file_under_distinct_relative_paths(tempdir):
    phys_path = os.path.join(tempdir, "store", "part-3.parquet")
    source = _make_physical_file(phys_path)
    cat_a = _make_catalog(tempdir, "A", source, phys_path, [0, 1], depth=1)
    cat_b = _make_catalog(tempdir, "B", source, phys_path, [1], depth=2)
    registry = os.path.join(tempdir, "archive.json")
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)

    rel_a = pf_a.row_groups[0].columns[0].file_path
    rel_b = pf_b.row_groups[0].columns[0].file_path
    assert rel_a != rel_b
    full_a = pf_a.row_group_filename(pf_a.row_groups[0])
    full_b = pf_b.row_group_filename(pf_b.row_groups[0])
    assert os.path.samefile(full_a, full_b)
    assert (physical_identifier(_fs_of(pf_a), full_a)
            == physical_identifier(_fs_of(pf_b), full_b))

    # Withdrawing from A registers a single physical record shared with B.
    pf_a.withdraw_row_groups(pf_a.row_groups[1], "report-A",
                             active_pfs=[pf_a, pf_b], registry_fn=registry)
    data = load_registry(registry)
    assert len(data["physical_files"]) == 1
    # B keeps reading through its own relative path.
    assert ParquetFile(cat_b).to_pandas()["g"].tolist() == ["rg1", "rg1"]


def test_recycle_failure_is_auditable_and_retryable(tempdir):
    phys_path, cat_a, cat_b, registry = _setup(tempdir)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    pf_a.withdraw_row_groups(list(pf_a.row_groups), "report-A",
                             active_pfs=[pf_a, pf_b], registry_fn=registry)
    pf_b.withdraw_row_groups(pf_b.row_groups[0], "report-B",
                             active_pfs=[pf_a, pf_b], registry_fn=registry)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)

    def failing_remove(paths):
        raise IOError("simulated failure")

    recycled, failed = pf_a.recycle_archived_files(
        active_pfs=[pf_a, pf_b], registry_fn=registry,
        remove_with=failing_remove)
    assert recycled == [] and len(failed) == 1
    assert os.path.exists(phys_path)
    status = pf_a.archive_status(registry_fn=registry,
                                 active_pfs=[pf_a, pf_b])[0]
    assert status["recycled"] is False
    assert "simulated failure" in status["last_error"]

    # A later successful run recycles the still-pending original version.
    recycled, failed = pf_a.recycle_archived_files(
        active_pfs=[pf_a, pf_b], registry_fn=registry)
    assert len(recycled) == 1 and failed == []
    assert not os.path.exists(phys_path)


def test_reopen_restores_true_group_order(tempdir):
    phys_path, cat_a, cat_b, registry = _setup(tempdir)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    pf_a.withdraw_row_groups(pf_a.row_groups[1], "report-A",
                             active_pfs=[pf_a, pf_b], registry_fn=registry)
    pf_a = ParquetFile(cat_a)
    assert pf_a.to_pandas()["g"].tolist() == ["rg0", "rg0"]

    pid = pf_a.archive_status(registry_fn=registry,
                              active_pfs=[pf_a, pf_b])[0]["physical_id"]
    pf_a.reopen_archived_row_group(pid, 1, "report-A", registry_fn=registry)
    reopened = ParquetFile(cat_a)
    assert reopened.to_pandas()["g"].tolist() == ["rg0", "rg0", "rg1", "rg1"]
    # The reinstated group keeps the catalog's own relative path.
    rel_path = os.path.relpath(phys_path, cat_a)
    assert all(rg.columns[0].file_path == rel_path
               for rg in reopened.row_groups)

    # The withdrawal of report-A is consumed, so reopening again fails.
    with pytest.raises(ValueError, match="no archived withdrawal"):
        reopened.reopen_archived_row_group(pid, 1, "report-A",
                                           registry_fn=registry)


def test_unknown_physical_id_on_reopen(tempdir):
    phys_path, cat_a, cat_b, registry = _setup(tempdir)
    pf_a = ParquetFile(cat_a)
    with pytest.raises(KeyError):
        pf_a.reopen_archived_row_group("does-not-exist", 0, "report-A",
                                       registry_fn=registry)


def test_reopen_after_recycle_raises(tempdir):
    phys_path, cat_a, cat_b, registry = _setup(tempdir)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    pf_a.withdraw_row_groups(list(pf_a.row_groups), "report-A",
                             active_pfs=[pf_a, pf_b], registry_fn=registry)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    pf_b.withdraw_row_groups(pf_b.row_groups[0], "report-B",
                             active_pfs=[pf_a, pf_b], registry_fn=registry)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    recycled, failed = pf_a.recycle_archived_files(
        active_pfs=[pf_a, pf_b], registry_fn=registry)
    assert len(recycled) == 1 and not os.path.exists(phys_path)
    pf_a = ParquetFile(cat_a)
    with pytest.raises(FileNotFoundError, match="already been recycled"):
        pf_a.reopen_archived_row_group(recycled[0], 1, "report-A",
                                       registry_fn=registry)


def test_archive_rejects_simple_scheme(tempdir):
    fn = os.path.join(tempdir, "simple.parquet")
    write(fn, DF, file_scheme="simple", row_group_offsets=[0, 2])
    pf = ParquetFile(fn)
    with pytest.raises(ValueError, match="Not possible to archive"):
        pf.withdraw_row_groups(pf.row_groups[0], "report-A",
                               registry_fn=os.path.join(tempdir, "r.json"))


def test_withdraw_empty_list_is_noop(tempdir):
    phys_path, cat_a, cat_b, registry = _setup(tempdir)
    pf_a = ParquetFile(cat_a)
    assert pf_a.withdraw_row_groups([], "report-A",
                                    registry_fn=registry) == {}
    assert not os.path.exists(registry)


def test_default_registry_location(tempdir):
    phys_path, cat_a, cat_b, _ = _setup(tempdir)
    pf_a, pf_b = ParquetFile(cat_a), ParquetFile(cat_b)
    pf_a.withdraw_row_groups(pf_a.row_groups[1], "report-A",
                             active_pfs=[pf_a, pf_b])
    default_registry = os.path.join(cat_a, ARCHIVE_FILENAME)
    assert os.path.exists(default_registry)


def test_legacy_remove_row_groups_still_deletes_whole_file(tempdir):
    # The ordinary, whole-file removal script keeps its previous behaviour.
    dn = os.path.join(tempdir, "hive")
    write(dn, DF, file_scheme="hive", row_group_offsets=[0, 2])
    pf = ParquetFile(dn)
    target = pf.row_groups[0].columns[0].file_path
    pf.remove_row_groups(pf.row_groups[0])
    assert not os.path.exists(os.path.join(dn, target))
