"""Collation-aware paged autocomplete for pyuca-sorted name rosters.

A goods roster is ordered with a :class:`pyuca.Collator` table.  This module
splits the globally ordered records into fixed-size pages and stores the
complete sort key of every name at build time, so a query only loads the
pages that can hold a match and never recomputes full-length sort keys.

Matching normalises short *real prefixes* of a stored name through the same
collation table and compares level-1 (primary) weights.  Primary-only
comparison makes accent storage forms (NFC versus NFD) equivalent and handles
expansion (``ß`` yields the same two primary weights as ``ss``).

If the typed text ends inside a multi-character collation unit (for example
``c`` while the table defines the contraction ``ch`` as its own unit), the
page range of the completed unit is added to the touched pages.  The per
candidate result records the exact stored prefix that matched and the primary
weights it took, which makes every answer auditable.
"""

from __future__ import annotations

import json
import os
import unicodedata
import weakref
from dataclasses import dataclass
from typing import Any, List, Tuple

from .collator import Collator

DEFAULT_PAGE_SIZE = 64
DEFAULT_LIMIT = 10
DEFAULT_PREFIX_SCAN_SLACK = 8
MANIFEST_FILENAME = "manifest.json"
PAGES_DIRECTORY = "pages"
MANIFEST_FORMAT = "pyuca-goods-name-index/1"

_COLLATION_KEY_CACHE = weakref.WeakKeyDictionary()

_RECORD_ID_KEYS = (
    "record_id", "record_no", "record_number", "original_record_no",
    "recordId", "recordNo", "id", "oid",
    "原记录号", "记录号", "编号",
    "货号",
)
_NAME_KEYS = (
    "name", "goods_name", "product_name", "item_name", "goods",
    "product", "title", "label",
    "货名", "商品名", "货品名",
    "名称",
)


def resolve_collator(collator=None, table_path=None, uca_version=None):
    """Return the collator to use, from an instance, table path or version."""
    if collator is not None:
        return collator
    if table_path is not None:
        return Collator(filename=os.fspath(table_path))
    if uca_version is not None:
        from . import collator as collator_module

        class_name = "Collator_" + str(uca_version).replace(".", "_")
        collator_class = getattr(collator_module, class_name, None)
        if collator_class is None:
            raise ValueError("unknown pyuca UCA version: %r" % (uca_version,))
        return collator_class()
    return Collator()


def primary_weights(collator, text):
    """Return the non-zero level-1 weights of *text* under *collator*.

    This is exactly the primary section that ``Collator.sort_key`` places at
    the front of its multi-level key (zero primary weights, such as those of
    combining marks, are omitted).
    """
    normalized = unicodedata.normalize("NFD", text)
    elements = collator.collation_elements(normalized)
    return tuple(element[0] for element in elements if element[0])


def primary_section(sort_key):
    """Extract the primary-weight prefix of a pyuca multi-level sort key."""
    primary = []
    for weight in sort_key:
        if weight == 0:
            break
        primary.append(weight)
    return tuple(primary)


def record_id_sort_key(record_id):
    """Ordering key for original record numbers with mixed scalar types."""
    if isinstance(record_id, bool):
        return (2, int(record_id))
    if isinstance(record_id, (int, float)):
        return (0, record_id)
    if isinstance(record_id, str):
        return (1, record_id)
    return (3, str(record_id))


def _first_present(mapping, keys):
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def coerce_roster(roster):
    """Normalise a roster of ``(record_id, name)`` pairs or mappings."""
    records = []
    for entry in roster:
        if isinstance(entry, dict):
            record_id = _first_present(entry, _RECORD_ID_KEYS)
            name = _first_present(entry, _NAME_KEYS)
            if record_id is None:
                record_id = len(records)
        else:
            try:
                record_id, name = entry[0], entry[1]
            except (IndexError, TypeError) as exc:
                raise ValueError(
                    "roster entry must be a (record_id, name) pair: %r"
                    % (entry,)
                ) from exc
        if name is None:
            raise ValueError(
                "roster record is missing a goods name: %r" % (entry,)
            )
        records.append((record_id, str(name)))
    return records


def deduplicate_records(records):
    """Keep the first actual name seen for each original record number."""
    seen = set()
    unique = []
    for record_id, name in records:
        if record_id in seen:
            continue
        seen.add(record_id)
        unique.append((record_id, name))
    return unique


def multi_character_keys(collator):
    """Return all trie keys of two or more code points defined by the table."""
    cached = _COLLATION_KEY_CACHE.get(collator)
    if cached is not None:
        return cached

    keys = []

    def walk(node, path):
        if node.value is not None and len(path) >= 2:
            keys.append(tuple(path))
        children = node.children
        if children:
            for codepoint in sorted(children):
                walk(children[codepoint], path + [codepoint])

    walk(collator.table.root, [])
    result = tuple(sorted(keys))
    _COLLATION_KEY_CACHE[collator] = result
    return result


def extension_primary_targets(collator, query, multi_keys):
    """Primary signatures for units the typed tail may be opening.

    For every multi-character table key whose longest suffix overlap with the
    NFD-normalised query is a proper prefix of that key, complete the query
    with the rest of the key and return the primary signature of the
    completed literal prefix.  These signatures select the sort region of
    names that continue the unfinished unit (the ``c`` -> ``ch`` case).
    """
    query_codepoints = list(
        collator.build_lookup_key(unicodedata.normalize("NFD", query))
    )
    targets = []
    seen = set()

    for key in multi_keys:
        key_codepoints = list(key)
        if len(query_codepoints) >= len(key) and (
            query_codepoints[-len(key):] == key_codepoints
        ):
            continue

        max_overlap = min(len(key_codepoints) - 1, len(query_codepoints))
        for overlap in range(max_overlap, 0, -1):
            if query_codepoints[-overlap:] != key_codepoints[:overlap]:
                continue
            completed = (
                query_codepoints[: len(query_codepoints) - overlap]
                + key_codepoints
            )
            signature = primary_weights(
                collator, "".join(chr(codepoint) for codepoint in completed)
            )
            if signature not in seen:
                seen.add(signature)
                targets.append(signature)
            break

    return tuple(targets)


def primary_cone_upper(signature):
    """Exclusive upper bound of the primary-tuple cone for *signature*."""
    return signature[:-1] + (signature[-1] + 1,)


def page_may_contain(page_first_primary, page_last_primary, signature):
    """Whether a page's primary-weight interval overlaps a prefix cone."""
    if not signature:
        return True
    upper = primary_cone_upper(signature)
    return page_last_primary >= signature and page_first_primary < upper


def find_matching_prefix(collator, name, query_primary, scan_limit):
    """Find the shortest real prefix of *name* with the query primary weights.

    Only the leading ``scan_limit`` code points are normalised, so a very long
    stored name is never keyed in full during a query.  Returns
    ``(prefix, primary_weights)`` or ``None``.
    """
    length_limit = min(len(name), scan_limit)
    for length in range(1, length_limit + 1):
        prefix = name[:length]
        weights = primary_weights(collator, prefix)
        if weights == query_primary:
            return prefix, weights
    return None


@dataclass(frozen=True)
class IndexRecord:
    """One indexed roster row with its precomputed full sort key."""

    record_id: Any
    name: str
    sort_key: Tuple[int, ...]
    primary_key: Tuple[int, ...]
    page: int = 0

    def to_json(self):
        return {
            "record_id": self.record_id,
            "name": self.name,
            "sort_key": list(self.sort_key),
            "primary_key": list(self.primary_key),
            "page": self.page,
        }

    @classmethod
    def from_json(cls, data):
        return cls(
            record_id=data["record_id"],
            name=data["name"],
            sort_key=tuple(data["sort_key"]),
            primary_key=tuple(data.get("primary_key", [])),
            page=int(data.get("page", 0)),
        )


@dataclass(frozen=True)
class CompletionItem:
    """One returned candidate with the audit trail of the matched prefix."""

    record_id: Any
    name: str
    prefix: str
    primary_weights: Tuple[int, ...]
    sort_key: Tuple[int, ...]
    page: int

    def to_dict(self):
        return {
            "record_id": self.record_id,
            "name": self.name,
            "prefix": self.prefix,
            "primary_weights": list(self.primary_weights),
            "sort_key": list(self.sort_key),
            "page": self.page,
        }

    @property
    def record_no(self):
        """Alias for the original record number."""
        return self.record_id

    @property
    def real_prefix(self):
        """Alias for the exact stored prefix that matched."""
        return self.prefix


@dataclass(frozen=True)
class CompletionResult:
    """The top candidates plus page-targeting and matching diagnostics."""

    query: str
    query_primary_weights: Tuple[int, ...]
    items: Tuple[CompletionItem, ...]
    touched_pages: Tuple[int, ...]
    target_primary_keys: Tuple[Tuple[int, ...], ...]
    total_matches: int

    def to_dict(self):
        return {
            "query": self.query,
            "query_primary_weights": list(self.query_primary_weights),
            "items": [item.to_dict() for item in self.items],
            "touched_pages": list(self.touched_pages),
            "target_primary_keys": [
                list(signature) for signature in self.target_primary_keys
            ],
            "total_matches": self.total_matches,
        }

    def __iter__(self):
        return iter(self.items)

    def __len__(self):
        return len(self.items)


class MemoryPageSource:
    """Page source backed by in-memory pages (and a read log for tests)."""

    def __init__(self, pages):
        self.pages = [list(page) for page in pages]
        self.loaded_pages: List[int] = []

    @property
    def page_count(self):
        return len(self.pages)

    def load_page(self, page_index):
        self.loaded_pages.append(page_index)
        return self.pages[page_index]


class DiskPageSource:
    """Page source that reads one JSONL page file only when touched."""

    def __init__(self, directory, page_count):
        self.directory = directory
        self._page_count = page_count
        self.loaded_pages: List[int] = []

    @property
    def page_count(self):
        return self._page_count

    def load_page(self, page_index):
        filename = "page-%06d.jsonl" % page_index
        path = os.path.join(self.directory, PAGES_DIRECTORY, filename)
        records = []
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    records.append(IndexRecord.from_json(json.loads(line)))
        self.loaded_pages.append(page_index)
        return records


class GoodsNameIndex:
    """Paged collation-aware autocomplete index over a goods name roster.

    Build with :meth:`build` from an in-memory roster or :meth:`open` from a
    directory written by :meth:`save`; then call :meth:`query` (aliases
    :meth:`complete`, :meth:`suggest`, :meth:`autocomplete`).
    """

    def __init__(
        self,
        collator,
        page_source,
        page_bounds,
        multi_keys,
        page_size=DEFAULT_PAGE_SIZE,
        prefix_scan_slack=DEFAULT_PREFIX_SCAN_SLACK,
        table_path=None,
        record_count=0,
    ):
        self._collator = collator
        self._source = page_source
        self._page_bounds = list(page_bounds)
        self._multi_keys = multi_keys
        self.page_size = page_size
        self.prefix_scan_slack = prefix_scan_slack
        self.table_path = table_path
        self.record_count = record_count

    @classmethod
    def build(
        cls,
        roster,
        *,
        collator=None,
        table_path=None,
        uca_version=None,
        page_size=DEFAULT_PAGE_SIZE,
        prefix_scan_slack=DEFAULT_PREFIX_SCAN_SLACK,
        dedupe=True,
    ):
        """Build a paged index from ``(record_id, name)`` pairs or mappings.

        Records are deduplicated by original record number (the first name
        wins), ordered by the full pyuca sort key and then record number, and
        split into pages of ``page_size`` records.
        """
        if page_size <= 0:
            raise ValueError("page_size must be positive")
        collator = resolve_collator(collator, table_path, uca_version)
        records = coerce_roster(roster)
        if dedupe:
            records = deduplicate_records(records)

        indexed = []
        for record_id, name in records:
            sort_key = tuple(collator.sort_key(name))
            indexed.append(
                (record_id, name, sort_key, primary_section(sort_key))
            )
        indexed.sort(
            key=lambda row: (row[2], record_id_sort_key(row[0]))
        )

        pages = []
        page_bounds = []
        for start in range(0, len(indexed), page_size):
            chunk = indexed[start:start + page_size]
            page_index = len(pages)
            page_records = [
                IndexRecord(
                    record_id=record_id,
                    name=name,
                    sort_key=sort_key,
                    primary_key=primary_key,
                    page=page_index,
                )
                for record_id, name, sort_key, primary_key in chunk
            ]
            pages.append(page_records)
            page_bounds.append((chunk[0][3], chunk[-1][3]))

        source = MemoryPageSource(pages)
        multi_keys = multi_character_keys(collator)
        if table_path is not None:
            resolved_table = os.fspath(table_path)
        else:
            resolved_table = getattr(collator, "table_filename", None)
        return cls(
            collator=collator,
            page_source=source,
            page_bounds=page_bounds,
            multi_keys=multi_keys,
            page_size=page_size,
            prefix_scan_slack=prefix_scan_slack,
            table_path=resolved_table,
            record_count=len(indexed),
        )

    def save(self, directory):
        """Write pages and manifest to *directory* for later :meth:`open`."""
        if not isinstance(self._source, MemoryPageSource):
            raise RuntimeError("only an in-memory built index can be saved")
        os.makedirs(
            os.path.join(directory, PAGES_DIRECTORY), exist_ok=True
        )

        manifest_pages = []
        for page_index, page in enumerate(self._source.pages):
            page_path = os.path.join(
                directory, PAGES_DIRECTORY, "page-%06d.jsonl" % page_index
            )
            with open(page_path, "w", encoding="utf-8") as handle:
                for record in page:
                    handle.write(
                        json.dumps(record.to_json(), ensure_ascii=False) + "\n"
                    )
            manifest_pages.append({
                "page": page_index,
                "record_count": len(page),
                "first_primary": list(page[0].primary_key) if page else [],
                "last_primary": list(page[-1].primary_key) if page else [],
                "first_sort_key": list(page[0].sort_key) if page else [],
                "last_sort_key": list(page[-1].sort_key) if page else [],
            })

        manifest = {
            "format": MANIFEST_FORMAT,
            "page_size": self.page_size,
            "record_count": self.record_count,
            "table_path": self.table_path,
            "prefix_scan_slack": self.prefix_scan_slack,
            "pages": manifest_pages,
        }
        manifest_path = os.path.join(directory, MANIFEST_FILENAME)
        with open(manifest_path, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, ensure_ascii=False, indent=2)
        return directory

    @classmethod
    def open(cls, directory, *, collator=None, table_path=None,
             uca_version=None):
        """Open a saved index directory without loading any page files."""
        directory = os.fspath(directory)
        manifest_path = os.path.join(directory, MANIFEST_FILENAME)
        with open(manifest_path, "r", encoding="utf-8") as handle:
            manifest = json.load(handle)

        manifest_table = manifest.get("table_path")
        resolved_table = table_path
        if resolved_table is None and manifest_table:
            if os.path.exists(manifest_table):
                resolved_table = manifest_table
            else:
                basename = os.path.basename(manifest_table)
                relative_table = os.path.join(directory, basename)
                if os.path.exists(relative_table):
                    resolved_table = relative_table
                else:
                    raise FileNotFoundError(
                        "collation table %r recorded in the index manifest "
                        "is unavailable; pass table_path= or collator= to "
                        "GoodsNameIndex.open" % (manifest_table,)
                    )

        collator = resolve_collator(
            collator, resolved_table, uca_version
        )
        page_bounds = [
            (
                tuple(page.get("first_primary", [])),
                tuple(page.get("last_primary", [])),
            )
            for page in manifest["pages"]
        ]
        source = DiskPageSource(directory, len(manifest["pages"]))
        return cls(
            collator=collator,
            page_source=source,
            page_bounds=page_bounds,
            multi_keys=multi_character_keys(collator),
            page_size=manifest.get("page_size", DEFAULT_PAGE_SIZE),
            prefix_scan_slack=manifest.get(
                "prefix_scan_slack", DEFAULT_PREFIX_SCAN_SLACK
            ),
            table_path=(
                resolved_table if isinstance(resolved_table, str) else None
            ),
            record_count=manifest.get(
                "record_count",
                sum(page.get("record_count", 0) for page in manifest["pages"]),
            ),
        )

    @property
    def touched_pages(self):
        """Page indices the backing source has loaded so far."""
        return tuple(self._source.loaded_pages)

    def query(self, prefix, limit=DEFAULT_LIMIT, offset=0):
        """Return up to *limit* completions for the clerk-typed *prefix*.

        Candidates are ordered by the complete sort key of the whole name and
        then the original record number.  The result records the real prefix
        and primary weights chosen for every candidate and the pages touched.
        """
        if not isinstance(prefix, str):
            prefix = str(prefix)

        query_primary = primary_weights(self._collator, prefix)
        if not query_primary:
            return self._browse(prefix, query_primary, limit, offset)

        targets = [query_primary]
        targets.extend(
            extension_primary_targets(
                self._collator, prefix, self._multi_keys
            )
        )

        touched = []
        for page_index, (first_primary, last_primary) in enumerate(
            self._page_bounds
        ):
            if any(
                page_may_contain(first_primary, last_primary, signature)
                for signature in targets
            ):
                touched.append(page_index)

        normalized_query_length = len(
            self._collator.build_lookup_key(
                unicodedata.normalize("NFD", prefix)
            )
        )
        scan_limit = (
            max(len(prefix), normalized_query_length)
            + self.prefix_scan_slack
        )

        matches = []
        for page_index in touched:
            for record in self._source.load_page(page_index):
                hit = find_matching_prefix(
                    self._collator,
                    record.name,
                    query_primary,
                    scan_limit,
                )
                if hit is None:
                    continue
                taken_prefix, taken_weights = hit
                matches.append(
                    CompletionItem(
                        record_id=record.record_id,
                        name=record.name,
                        prefix=taken_prefix,
                        primary_weights=taken_weights,
                        sort_key=record.sort_key,
                        page=page_index,
                    )
                )

        matches = self._deduplicate_matches(matches)
        matches.sort(
            key=lambda item: (
                item.sort_key,
                record_id_sort_key(item.record_id),
            )
        )

        total_matches = len(matches)
        if limit is None:
            items = tuple(matches[offset:])
        else:
            items = tuple(matches[offset:offset + limit])

        return CompletionResult(
            query=prefix,
            query_primary_weights=query_primary,
            items=items,
            touched_pages=tuple(touched),
            target_primary_keys=tuple(dict.fromkeys(targets)),
            total_matches=total_matches,
        )

    complete = query
    suggest = query
    autocomplete = query

    def _browse(self, prefix, query_primary, limit, offset):
        """Serve a leading global-order slice for an empty/ignorable prefix."""
        wanted = None if limit is None else max(limit + offset, 0)
        chosen = []
        touched = []

        for page_index in range(len(self._page_bounds)):
            touched.append(page_index)
            for record in self._source.load_page(page_index):
                chosen.append(
                    CompletionItem(
                        record_id=record.record_id,
                        name=record.name,
                        prefix="",
                        primary_weights=(),
                        sort_key=record.sort_key,
                        page=page_index,
                    )
                )
            if wanted is not None and len(chosen) >= wanted:
                break

        chosen.sort(
            key=lambda item: (
                item.sort_key,
                record_id_sort_key(item.record_id),
            )
        )
        if limit is None:
            items = tuple(chosen[offset:])
        else:
            items = tuple(chosen[offset:offset + limit])

        return CompletionResult(
            query=prefix,
            query_primary_weights=query_primary,
            items=items,
            touched_pages=tuple(touched),
            target_primary_keys=(),
            total_matches=self.record_count,
        )

    @staticmethod
    def _deduplicate_matches(matches):
        seen = set()
        unique = []
        for item in matches:
            if item.record_id in seen:
                continue
            seen.add(item.record_id)
            unique.append(item)
        return unique


def autocomplete_goods_names(
    roster,
    query,
    *,
    collator=None,
    table_path=None,
    uca_version=None,
    limit=DEFAULT_LIMIT,
    page_size=DEFAULT_PAGE_SIZE,
    prefix_scan_slack=DEFAULT_PREFIX_SCAN_SLACK,
    index_directory=None,
):
    """Build an index from *roster* and return the completions for *query*.

    This is the one-call entry point for callers that do not need to persist
    or reuse the index.  Pass ``index_directory`` to also write a paged index.
    """
    index = GoodsNameIndex.build(
        roster,
        collator=collator,
        table_path=table_path,
        uca_version=uca_version,
        page_size=page_size,
        prefix_scan_slack=prefix_scan_slack,
    )
    if index_directory is not None:
        index.save(index_directory)
    return index.query(query, limit=limit)


def load_roster_file(path):
    """Load a roster from a ``.csv``, ``.json`` or JSONL file."""
    path = os.fspath(path)
    lower_path = path.lower()
    if lower_path.endswith(".csv"):
        import csv

        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))
    if lower_path.endswith(".jsonl") or lower_path.endswith(".ndjson"):
        records = []
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    records.append(json.loads(line))
        return records
    with open(path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if isinstance(payload, list):
        return payload
    for key in ("records", "roster", "items", "goods"):
        if isinstance(payload, dict) and isinstance(payload.get(key), list):
            return payload[key]
    raise ValueError("unsupported roster JSON structure in %s" % path)


def build_index_from_file(roster_path, index_directory=None, **build_kwargs):
    """Build a :class:`GoodsNameIndex` from a roster file."""
    roster = load_roster_file(roster_path)
    index = GoodsNameIndex.build(roster, **build_kwargs)
    if index_directory is not None:
        index.save(index_directory)
    return index


def main(argv=None):
    """Command-line entry: build a paged index or query one."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Pyuca collation-aware paged goods-name autocomplete."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    build_parser = subparsers.add_parser(
        "build", help="build a page index from a CSV/JSON/JSONL roster"
    )
    build_parser.add_argument("roster")
    build_parser.add_argument("index_dir")
    build_parser.add_argument("--table", default=None)
    build_parser.add_argument("--uca-version", default=None)
    build_parser.add_argument(
        "--page-size", type=int, default=DEFAULT_PAGE_SIZE
    )

    query_parser = subparsers.add_parser("query", help="query a built index")
    query_parser.add_argument("index_dir")
    query_parser.add_argument("prefix")
    query_parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    query_parser.add_argument("--table", default=None)
    query_parser.add_argument("--uca-version", default=None)
    query_parser.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.command == "build":
        index = build_index_from_file(
            args.roster,
            args.index_dir,
            table_path=args.table,
            uca_version=args.uca_version,
            page_size=args.page_size,
        )
        print(
            "built %d records (%d pages) into %s"
            % (index.record_count, len(index._source.pages), args.index_dir)
        )
        return 0

    index = GoodsNameIndex.open(
        args.index_dir,
        table_path=args.table,
        uca_version=args.uca_version,
    )
    result = index.query(args.prefix, limit=args.limit)
    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        for item in result.items:
            weights = ",".join(
                "%04X" % weight for weight in item.primary_weights
            )
            print(
                "%s\t%s\tprefix=%r\tprimary=[%s]\tpage=%d"
                % (
                    item.record_id,
                    item.name,
                    item.prefix,
                    weights,
                    item.page,
                )
            )
        print(
            "touched pages: %s"
            % ", ".join(str(page) for page in result.touched_pages)
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
