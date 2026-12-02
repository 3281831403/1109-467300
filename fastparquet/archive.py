"""Registered archival of withdrawn parquet row groups.

This module implements a *row-group aware* alternative to removing whole
physical parquet files (see :meth:`ParquetFile.remove_row_groups`).  When a
catalog (a published ``_metadata`` dataset) withdraws one of its row groups,
the physical file backing that row group is never touched:

* the catalog metadata is rewritten without the withdrawn row group only;
* the withdrawal is *registered* in an archive registry, together with the
  full thrift description of the row group and its physical (row group)
  ordinal, so the operation is auditable and reversible;
* a physical file is handed over to the recycling job only once **no**
  catalog that is still reopenable references any of its row groups.

Physical files are identified by a content/inode based *physical
identifier*, never by their path alone: a new physical version later stored
at the same path gets a different identifier and can therefore never be
deleted on the strength of a recycling record produced for the previous
version.

Two catalogs may reference the same physical file through different local
relative paths; sharing is decided solely from the verified physical
identifier.
"""
import base64
import datetime
import json
import os

import fsspec

from fastparquet.cencoding import ThriftObject, from_buffer
from fastparquet.util import join_path, default_open, default_remove

ARCHIVE_FILENAME = ".fastparquet_archive.json"
REGISTRY_VERSION = 1


def _fs_of(pf):
    """Filesystem of a catalog, defaulting to the local filesystem."""
    return getattr(pf, "fs", None) or fsspec.filesystem("file")


# ---------------------------------------------------------------------------
# Registry persistence
# ---------------------------------------------------------------------------

def default_registry_fn(pf):
    """Default location of the archive registry for a catalog."""
    return join_path(pf.basepath, ARCHIVE_FILENAME)


def load_registry(registry_fn):
    """Load the archive registry, returning an empty registry if absent."""
    if not os.path.exists(registry_fn):
        return {"registry_version": REGISTRY_VERSION, "physical_files": {}}
    with open(registry_fn, "r", encoding="utf-8") as f:
        registry = json.load(f)
    registry.setdefault("registry_version", REGISTRY_VERSION)
    registry.setdefault("physical_files", {})
    return registry


def write_registry(registry_fn, registry):
    """Persist the archive registry as JSON (local filesystem)."""
    parent = os.path.dirname(registry_fn)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{registry_fn}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(registry, f, indent=2, sort_keys=True)
    os.replace(tmp, registry_fn)


# ---------------------------------------------------------------------------
# Physical file identification
# ---------------------------------------------------------------------------

def physical_identifier(fs, full_path):
    """Return a stable identifier of the *physical* version of a file.

    The identifier never relies on the path alone.  Content based markers
    exposed by the filesystem (``ETag``) are preferred, then inode/size/mtime
    for local files, and finally a filesystem checksum of the contents.  A
    different physical version later written at the same path therefore
    yields a different identifier.
    """
    info = fs.info(full_path)
    etag = info.get("ETag")
    if etag:
        return f"etag:{etag}"
    ino = info.get("ino")
    if ino is not None:
        mtime = info.get("mtime")
        mtime_ns = int(mtime * 1_000_000_000) if mtime is not None else 0
        return f"ino:{ino}:{info.get('size')}:{mtime_ns}"
    return f"checksum:{fs.checksum(full_path)}"


def row_group_offsets(rg):
    """Offset signature of a row group within its physical file."""
    return tuple(chunk.file_offset for chunk in rg.columns)


def physical_ordinals(pf):
    """Map each catalog row group to its true ordinal in the physical file.

    The ordinal is the position of the row group inside its physical file,
    resolved from the physical file footer (not from its position in the
    catalog, which may skip row groups claimed by other catalogs).
    """
    footers = {}
    out = {}
    for rg in pf.row_groups:
        full = pf.row_group_filename(rg)
        if full not in footers:
            footer_pf = _open_physical(pf, full)
            footers[full] = {
                row_group_offsets(physical_rg): index
                for index, physical_rg in enumerate(footer_pf.row_groups)
            }
        offsets = row_group_offsets(rg)
        if offsets not in footers[full]:
            raise ValueError(
                f"Row group {offsets} not found in physical file {full}; "
                "the catalog does not match the data on disk.")
        out[rg_key(rg)] = footers[full][offsets]
    return out


def _open_physical(pf, full_path):
    from fastparquet.api import ParquetFile
    open_with = getattr(pf, "open", default_open)
    try:
        return ParquetFile(full_path, open_with=open_with)
    except (TypeError, ValueError):
        fs = getattr(pf, "fs", None)
        return ParquetFile(full_path, fs=fs)


class PhysicalReferences:
    """Index of the physical identifiers referenced by open catalogs."""

    def __init__(self):
        self._ids = {}
        # physical identifier -> list of (catalog ParquetFile, rel path)
        self.references = {}

    def identifier(self, pf, full_path):
        fs = _fs_of(pf)
        key = (id(fs), full_path)
        if key not in self._ids:
            self._ids[key] = physical_identifier(fs, full_path)
        return self._ids[key]

    def index_catalog(self, pf):
        seen = set()
        for rg in pf.row_groups:
            rel = rg.columns[0].file_path or ""
            if (id(pf), rel) in seen:
                continue
            seen.add((id(pf), rel))
            full = pf.row_group_filename(rg) if rel else pf.fn
            pid = self.identifier(pf, full)
            self.references.setdefault(pid, []).append((pf, rel))


def index_active_catalogs(active_pfs):
    refs = PhysicalReferences()
    for pf in active_pfs:
        refs.index_catalog(pf)
    return refs


# ---------------------------------------------------------------------------
# Row group (de)serialisation and registry helpers
# ---------------------------------------------------------------------------

def serialize_row_group(rg):
    """Serialise a row group thrift object to a base64 string."""
    return base64.b64encode(bytes(rg.to_bytes())).decode("ascii")


def deserialize_row_group(payload):
    """Rebuild a row group thrift object from :func:`serialize_row_group`."""
    return from_buffer(base64.b64decode(payload.encode("ascii")), "RowGroup")


def row_group_path(rg):
    return rg.columns[0].file_path


def rg_key(rg):
    """Stable identity of a row group across thrift wrapper instances.

    Accessing ``fmd.row_groups`` materialises fresh ``ThriftObject``
    wrappers around the same underlying thrift dictionaries, so object
    ``id()`` cannot be used to match row groups.
    """
    return id(rg.contents)


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _ensure_physical_record(registry, pid, rel_path, size, basepath):
    record = registry["physical_files"].get(pid)
    if record is None:
        record = {
            "path": rel_path,
            "basepath": basepath,
            "size": size,
            "recycled": False,
            "recycled_at": None,
            "last_error": None,
            "row_groups": [],
        }
        registry["physical_files"][pid] = record
    return record


def _find_rg_entry(record, ordinal):
    for entry in record["row_groups"]:
        if entry["ordinal"] == ordinal:
            return entry
    return None


def _is_recyclable(record, refs, pid):
    if record["recycled"]:
        return False
    # An open, still published catalog referencing the physical file keeps
    # it reopenable, regardless of registered withdrawals.
    active = refs.references.get(pid, [])
    return not any(catalog_pf.fmd.row_groups for catalog_pf, _ in active)


# ---------------------------------------------------------------------------
# Withdrawal
# ---------------------------------------------------------------------------

def withdraw_row_groups(pf, rgs, catalog, active_pfs=None,
                        registry_fn=None, open_with=default_open):
    """Register the withdrawal of row groups and update one catalog.

    The physical files backing the row groups are left untouched.  The
    catalog metadata of ``pf`` is rewritten without the withdrawn row
    groups, and every withdrawal is recorded in the archive registry.

    Parameters
    ----------
    pf: ParquetFile
        The catalog version acknowledging the withdrawal.  Its on-disk
        ``_metadata`` is updated (the retained row groups are not rewritten,
        only dereferenced).
    rgs: row group or list of row groups
        Row groups belonging to ``pf`` that the catalog withdraws.
    catalog: str
        Name of the catalog withdrawing the row groups.
    active_pfs: list of ParquetFile, optional
        Catalog versions that remain reopenable during this run.  Defaults
        to ``[pf]``.  A physical file cannot be recycled while any of these
        catalogs still references it.
    registry_fn: str, optional
        Location of the shared archive registry.  Defaults to a file inside
        the catalog base path.
    open_with: function
        Function used to open the metadata file for writing.

    Returns
    -------
    dict
        Summary keyed by physical identifier, listing the withdrawn
        ordinals, the registered relative path and whether the physical
        file has become recyclable.
    """
    if not isinstance(rgs, list):
        if isinstance(rgs, (ThriftObject, dict)):
            rgs = [rgs]
        else:
            rgs = list(rgs)
    if not rgs:
        return {}
    if pf.file_scheme == "simple":
        raise ValueError("Not possible to archive row groups when file "
                         "scheme is 'simple'.")
    if active_pfs is None:
        active_pfs = [pf]
    registry_fn = registry_fn or default_registry_fn(pf)
    registry = load_registry(registry_fn)
    refs = index_active_catalogs(active_pfs)

    ordinals = physical_ordinals(pf)
    # Group withdrawals per physical file, keyed by the verified identifier.
    withdrawals = {}
    for rg in rgs:
        if rg_key(rg) not in ordinals:
            raise ValueError("Row group does not belong to this catalog "
                             "version.")
        rel = row_group_path(rg)
        full = pf.row_group_filename(rg)
        pid = refs.identifier(pf, full)
        item = withdrawals.setdefault(
            pid, {"rel": rel, "full": full, "groups": []})
        item["groups"].append((ordinals[rg_key(rg)], rg))

    summary = {}
    for pid, item in withdrawals.items():
        size = _fs_of(pf).info(item["full"]).get("size")
        record = _ensure_physical_record(
            registry, pid, item["rel"], size, pf.basepath)
        for ordinal, rg in item["groups"]:
            entry = _find_rg_entry(record, ordinal)
            if entry is None:
                entry = {"ordinal": ordinal,
                         "row_group": serialize_row_group(rg),
                         "catalogs": {}}
                record["row_groups"].append(entry)
                record["row_groups"].sort(key=lambda value: value["ordinal"])
            entry["catalogs"].setdefault(catalog, {
                "basepath": pf.basepath, "path": item["rel"]})
        summary[pid] = {
            "path": item["rel"],
            "withdrawn_ordinals": sorted(
                ordinal for ordinal, _ in item["groups"]),
            "recyclable": False,
        }

    # Rewrite this catalog only: drop the withdrawn row groups; no data file
    # is modified or removed. A fresh list is built from the underlying thrift
    # dictionaries, so no deepcopy is needed and row group identity (the
    # thrift dict) stays stable across wrapper materialisations.
    withdrawn_keys = {rg_key(rg) for rg in rgs}
    kept = [rg for rg in pf.fmd.row_groups
            if rg_key(rg) not in withdrawn_keys]
    for rg in rgs:
        pf.fmd.num_rows -= rg.num_rows
    pf.fmd.row_groups = kept
    pf._set_attrs()

    write_registry(registry_fn, registry)
    pf._write_common_metadata(open_with)

    for pid, item in summary.items():
        item["recyclable"] = _is_recyclable(
            registry["physical_files"][pid], refs, pid)
    return summary


# ---------------------------------------------------------------------------
# Recycling
# ---------------------------------------------------------------------------

def _candidate_paths(pf, record):
    """Every known (basepath, relative path) pair for one physical file."""
    locations = [(record.get("basepath", pf.basepath), record["path"])]
    for entry in record["row_groups"]:
        for info in entry["catalogs"].values():
            locations.append((info["basepath"], info["path"]))
    seen, out = set(), []
    for basepath, rel in locations:
        if not rel:
            continue
        full = join_path(basepath, rel)
        if full not in seen:
            seen.add(full)
            out.append(full)
    return out


def recycle_physical_files(pf, active_pfs=None, registry_fn=None,
                           remove_with=None):
    """Recycle every physical file no longer used by an open catalog.

    Only files with a registry record and with no reference from an active
    catalog are removed.  The current physical identifier of every target is
    re-checked before deletion, so a new physical version stored at a
    previously recycled path is never touched.

    Parameters
    ----------
    pf: ParquetFile
        Any catalog of the archive; used to resolve relative paths and as
        the default source of a filesystem/removal function.
    active_pfs: list of ParquetFile, optional
        Catalog versions still reopenable during this run.  Defaults to
        ``[pf]``.
    registry_fn: str, optional
        Location of the shared archive registry.
    remove_with: function
        Function deleting a list of paths.  Defaults to the filesystem
        ``rm`` or :func:`fastparquet.util.default_remove`.

    Returns
    -------
    (recycled, failed)
        Lists of physical identifiers.  Failures are kept in the registry
        (with the underlying error) and remain queryable as original
        versions not yet recycled.
    """
    if active_pfs is None:
        active_pfs = [pf]
    registry_fn = registry_fn or default_registry_fn(pf)
    registry = load_registry(registry_fn)
    refs = index_active_catalogs(active_pfs)
    if remove_with is None:
        fs = _fs_of(pf)
        remove_with = getattr(fs, "rm", None) or default_remove

    recycled, failed = [], []
    for pid, record in registry["physical_files"].items():
        if not _is_recyclable(record, refs, pid):
            continue
        target = None
        for candidate in _candidate_paths(pf, record):
            if not os.path.exists(candidate):
                continue
            try:
                current = physical_identifier(_fs_of(pf), candidate)
            except OSError as exc:
                record["last_error"] = f"identifier error: {exc}"
                continue
            if current != pid:
                # A different physical version now lives at this path: never
                # delete it on the strength of the previous record.
                record["last_error"] = (
                    "refuse to remove: path now holds physical version "
                    f"{current} (recorded {pid})")
                continue
            target = candidate
            break
        if target is None:
            if record["last_error"] is None:
                record["last_error"] = "no registered path still exists"
            failed.append(pid)
            continue
        try:
            remove_with([target])
        except (IOError, OSError) as exc:
            record["last_error"] = f"removal failed: {exc}"
            failed.append(pid)
            continue
        record["recycled"] = True
        record["recycled_at"] = _utc_now()
        record["last_error"] = None
        recycled.append(pid)

    write_registry(registry_fn, registry)
    return recycled, failed


# ---------------------------------------------------------------------------
# Audit and reopening
# ---------------------------------------------------------------------------

def archive_status(registry_fn, active_pfs=None):
    """Report the state of every registered physical file.

    Returns one record per physical identifier with its registered relative
    path, size, recycling state and the active catalogs still keeping the
    file reopenable.  Records with ``recycled=False`` are the original
    versions not yet recycled, including previous recycling failures.
    """
    registry = load_registry(registry_fn)
    refs = index_active_catalogs(active_pfs or [])
    out = []
    for pid, record in registry["physical_files"].items():
        active = sorted({getattr(catalog_pf, "fn", str(catalog_pf))
                         for catalog_pf, _ in refs.references.get(pid, [])
                         if catalog_pf.fmd.row_groups})
        out.append({
            "physical_id": pid,
            "path": record["path"],
            "size": record["size"],
            "recycled": record["recycled"],
            "recycled_at": record["recycled_at"],
            "last_error": record["last_error"],
            "active_catalogs": active,
            "withdrawn_ordinals": [entry["ordinal"]
                                   for entry in record["row_groups"]],
        })
    return out


def reopen_row_group(pf, physical_id, ordinal, catalog, registry_fn=None,
                     open_with=default_open):
    """Reinstate a previously withdrawn row group into an active catalog.

    The physical data is not rewritten: the thrift row group stored in the
    registry is reinserted at its true physical ordinal among the row
    groups of the same file.
    """
    registry_fn = registry_fn or default_registry_fn(pf)
    registry = load_registry(registry_fn)
    record = registry["physical_files"].get(physical_id)
    if record is None:
        raise KeyError(f"Unknown physical identifier {physical_id!r}")
    entry = _find_rg_entry(record, ordinal)
    if entry is None or catalog not in entry["catalogs"]:
        raise ValueError(
            f"Catalog {catalog!r} has no archived withdrawal of row group "
            f"{ordinal} for physical file {physical_id!r}.")
    rel_path = entry["catalogs"][catalog]["path"]

    rg = deserialize_row_group(entry["row_group"])
    for chunk in rg.columns:
        chunk.file_path = rel_path

    # Confirm the physical data is still present and that the stored row
    # group matches the physical file (true ordinal lookup), otherwise the
    # reinstated catalog would point at missing data.
    physical_full = join_path(pf.basepath, rel_path)
    if not os.path.exists(physical_full):
        raise FileNotFoundError(
            f"Cannot reopen row group {ordinal}: physical file "
            f"{physical_full} has already been recycled.")
    footer = _open_physical(pf, physical_full)
    if row_group_offsets(rg) not in {
            row_group_offsets(physical_rg)
            for physical_rg in footer.row_groups}:
        raise ValueError(
            f"Row group {ordinal} no longer matches the physical file at "
            f"{physical_full}.")

    # Validation passed; only now consume the catalog's withdrawal.
    entry["catalogs"].pop(catalog)

    insert_at = _insertion_index(pf, rel_path, ordinal)
    new_rgs = list(pf.fmd.row_groups)
    new_rgs.insert(insert_at, rg)
    # Assigning (not mutating) is required: the getter materialises a fresh
    # wrapper list on every access, so an in-place insert would be lost.
    pf.fmd.row_groups = new_rgs
    pf.fmd.num_rows += rg.num_rows
    pf._set_attrs()

    write_registry(registry_fn, registry)
    pf._write_common_metadata(open_with)
    return rg


def _insertion_index(pf, rel_path, ordinal):
    """Catalog index where a physical ordinal belongs among same-file groups.

    Compares true physical ordinals (a catalog may skip ordinals claimed by
    other catalogs), so the reinstated row group lands before the first
    same-file group with a greater physical ordinal.
    """
    ordinals = physical_ordinals(pf)
    for index, existing in enumerate(pf.fmd.row_groups):
        if row_group_path(existing) != rel_path:
            continue
        if ordinals[rg_key(existing)] > ordinal:
            return index
    return len(pf.fmd.row_groups)
