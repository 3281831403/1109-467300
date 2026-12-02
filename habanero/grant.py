"""Reconcile grant reports against the funding entries in Crossref works.

A query is an institution plus an award number.  Crossref filtering is
record-level: a work can come back because the award appears in one funder
entry even when the entry being examined belongs to another funder, or when
the work carries the award somewhere else.  This module therefore checks the
``funder`` entries of each candidate work one at a time instead of trusting
the filter result.

Institution directories can list the official funder DOI and any approved
legacy identifiers.  A match keeps the identifier and award number exactly as
they appeared in the Crossref record, while the query keeps the award number
that was asked for.

Works responses can be supplied one at a time or several at a time.  Entries
for the same DOI are merged, so a response that did not select the ``funder``
field cannot erase funder entries seen in another response.
"""

from __future__ import annotations

import re
from collections import OrderedDict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

_DOI_PREFIXES = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi:",
)
_AWARD_KEYS = (
    "award",
    "awards",
    "award_number",
    "award-number",
    "award_numbers",
    "award-numbers",
    "grant_number",
    "grant-number",
    "grant_numbers",
    "grant-numbers",
    "number",
    "numbers",
)
_FUNDER_ID_KEYS = (
    "DOI",
    "doi",
    "funder_doi",
    "funder-doi",
    "funder_id",
    "funder-id",
    "identifier",
    "id",
)
_FUNDER_NAME_KEYS = (
    "name",
    "funder_name",
    "funder-name",
    "institution_name",
    "institution-name",
)
_FUNDER_LIST_KEYS = ("funder", "funders", "funding")
_INSTITUTION_ID_KEYS = (
    "doi",
    "DOI",
    "official_doi",
    "official-doi",
    "canonical_doi",
    "canonical-doi",
    "primary_doi",
    "primary-doi",
    "preferred_doi",
    "preferred-doi",
    "funder_doi",
    "funder-doi",
    "id",
    "identifier",
)
_INSTITUTION_NAME_KEYS = (
    "name",
    "title",
    "institution",
    "institution_name",
    "institution-name",
    "funder",
    "funder_name",
    "funder-name",
    "label",
)
_LEGACY_KEYS = (
    "legacy_ids",
    "legacy-ids",
    "legacy_identifiers",
    "legacy-identifiers",
    "legacy",
    "aliases",
    "ids",
    "approved_ids",
    "approved-ids",
    "approved_identifiers",
    "approved-identifiers",
    "approved_legacy_ids",
    "approved-legacy-ids",
    "approved_legacy_identifiers",
    "approved-legacy-identifiers",
    "former_ids",
    "former-ids",
    "former_identifiers",
    "former-identifiers",
    "old_ids",
    "old-ids",
    "old_identifiers",
    "old-identifiers",
    "previous_ids",
    "previous-ids",
    "prior_ids",
    "prior-ids",
    "historical_ids",
    "historical-ids",
    "superseded_ids",
    "superseded-ids",
    "alternative_ids",
    "alternative-ids",
)
_GRANT_INSTITUTION_KEYS = (
    "institution",
    "funder",
    "funder_name",
    "funder-name",
    "institution_name",
    "institution-name",
    "name",
    "doi",
    "DOI",
    "funder_doi",
    "funder-doi",
    "institution_doi",
    "institution-doi",
    "id",
    "identifier",
)
_GRANT_AWARD_KEYS = (
    "award_number",
    "award-number",
    "award",
    "grant_number",
    "grant-number",
    "grant",
    "number",
    "award_id",
    "award-id",
)


def _first(mapping: Mapping[str, Any], keys: Iterable[str], default=None):
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


def _as_text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def normalize_identifier(value) -> str | None:
    """Normalize an identifier for comparison, not for display."""
    text = _as_text(value)
    if text is None:
        return None
    lower = text.casefold()
    changed = True
    while changed:
        changed = False
        for prefix in _DOI_PREFIXES:
            if lower.startswith(prefix):
                text = text[len(prefix) :]
                lower = lower[len(prefix) :]
                changed = True
    return lower.strip().rstrip("/")


def identifier_keys(value) -> set[str]:
    """Comparison keys for a funder identifier.

    Crossref records usually carry a full funder DOI (``10.13039/123``),
    while directories sometimes list the bare identifier (``123``).
    Compare both, but never rewrite the identifier that is reported.
    """
    normalized = normalize_identifier(value)
    if normalized is None:
        return set()
    keys = {normalized}
    match = re.match(r"^10\.13039/(.+)$", normalized)
    if match is not None:
        keys.add(match.group(1))
    return keys


def normalize_name(value) -> str | None:
    text = _as_text(value)
    if text is None:
        return None
    return " ".join(text.casefold().split())


def normalize_award(value) -> str | None:
    text = _as_text(value)
    if text is None:
        return None
    return " ".join(text.casefold().split())


def award_equal(left, right) -> bool:
    a = normalize_award(left)
    b = normalize_award(right)
    if a is None or b is None:
        return False
    if a == b:
        return True
    try:
        return Decimal(a) == Decimal(b)
    except (InvalidOperation, ValueError):
        return False


def _award_tokens(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        for key in _AWARD_KEYS:
            if key in value:
                return _award_tokens(value[key])
        return []
    if isinstance(value, (list, tuple, set, frozenset)):
        out: list[str] = []
        for item in value:
            out.extend(_award_tokens(item))
        return out
    text = _as_text(value)
    if text is None:
        return []
    if any(sep in text for sep in (",", ";", "\n")):
        parts = text.replace(";", ",").replace("\n", ",").split(",")
        return [part.strip() for part in parts if part.strip()]
    return [text]


def _legacy_values(mapping: Mapping[str, Any]) -> list[str]:
    value = _first(mapping, _LEGACY_KEYS, [])
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        return [str(value)]
    if isinstance(value, Mapping):
        return [str(item) for item in value.values() if item is not None]
    if isinstance(value, Iterable):
        return [str(item) for item in value if item is not None]
    return [str(value)]


class Institution:
    """A funder directory entry.

    ``doi`` is the formal funder DOI.  ``legacy_ids`` are approved older
    identifiers that can also identify the same institution.  Both are kept
    for comparison; matching output reports the identifier actually seen in
    the Crossref record.
    """

    def __init__(
        self,
        name: str | None = None,
        doi: str | None = None,
        legacy_ids: Iterable[str] | str | None = None,
        *,
        official_doi: str | None = None,
        aliases: Iterable[str] | str | None = None,
        ids: Iterable[str] | str | None = None,
        **kwargs,
    ) -> None:
        if name is None:
            name = _first(kwargs, _INSTITUTION_NAME_KEYS)
        if doi is None:
            doi = official_doi
        if doi is None:
            doi = _first(kwargs, ("doi", "DOI", "official_doi", "funder_doi"))
        if legacy_ids is None:
            legacy_ids = aliases
        if legacy_ids is None:
            legacy_ids = ids
        if legacy_ids is None:
            legacy_ids = _first(kwargs, _LEGACY_KEYS, [])
        self.name = _as_text(name) or ""
        self.doi = _as_text(doi)
        if isinstance(legacy_ids, Mapping):
            legacy_ids = list(legacy_ids.values())
        self.legacy_ids = tuple(
            str(item).strip()
            for item in (
                [legacy_ids] if isinstance(legacy_ids, str) else (legacy_ids or [])
            )
            if str(item).strip()
        )

    @property
    def official_doi(self) -> str | None:
        return self.doi

    @property
    def funder_doi(self) -> str | None:
        return self.doi

    @property
    def identifiers(self) -> tuple[str, ...]:
        values = ([self.doi] if self.doi else []) + list(self.legacy_ids)
        return tuple(values)

    def __repr__(self) -> str:
        return (
            f"Institution(name={self.name!r}, doi={self.doi!r}, "
            f"legacy_ids={self.legacy_ids!r})"
        )

    def __eq__(self, other) -> bool:
        if not isinstance(other, Institution):
            return NotImplemented
        return (
            self.name,
            normalize_identifier(self.doi),
            tuple(normalize_identifier(v) for v in self.legacy_ids),
        ) == (
            other.name,
            normalize_identifier(other.doi),
            tuple(normalize_identifier(v) for v in other.legacy_ids),
        )

    def __hash__(self) -> int:
        return hash(
            (
                self.name,
                normalize_identifier(self.doi),
                tuple(normalize_identifier(v) for v in self.legacy_ids),
            )
        )


Funder = Institution


class GrantQuery:
    """An institution plus the award number being checked."""

    def __init__(
        self,
        institution: Institution | Mapping[str, Any] | str | None = None,
        award_number: str | int | None = None,
        *,
        award=None,
        number=None,
        grant_number=None,
        funder=None,
        name=None,
        **kwargs,
    ) -> None:
        if institution is None:
            institution = funder
        if institution is None:
            institution = _first(kwargs, ("institution", "funder", "name"))
        if award_number is None:
            award_number = award
        if award_number is None:
            award_number = number
        if award_number is None:
            award_number = grant_number
        self.institution = institution
        self.award_number = _as_text(award_number)

    @property
    def number(self) -> str | None:
        return self.award_number

    @property
    def award(self) -> str | None:
        return self.award_number

    @property
    def grant_number(self) -> str | None:
        return self.award_number

    @property
    def funder(self):
        return self.institution

    def __repr__(self) -> str:
        return (
            f"GrantQuery(institution={self.institution!r}, "
            f"award_number={self.award_number!r})"
        )


Grant = GrantQuery


@dataclass
class _FunderEntry:
    identifier: str | None = None
    name: str | None = None
    awards: list[str] = field(default_factory=list)

    def key(self) -> tuple[str | None, str | None]:
        identifier = normalize_identifier(self.identifier)
        if identifier is not None:
            return (identifier, None)
        return (None, normalize_name(self.name))


class Match(dict):
    """A reconciliation row, usable as a mapping or with attribute access."""

    _ALIASES = {
        "DOI": "doi",
        "doi": "doi",
        "work_doi": "doi",
        "work-doi": "doi",
        "matched_doi": "doi",
        "matched-doi": "doi",
        "candidate_doi": "doi",
        "candidate-doi": "doi",
        "funder": "funder",
        "identifier": "funder",
        "matched_funder": "funder",
        "matched-funder": "funder",
        "funder_identifier": "funder",
        "funder-identifier": "funder",
        "funder_id": "funder",
        "funder-id": "funder",
        "funder_doi": "funder",
        "funder-doi": "funder",
        "seen_identifier": "funder",
        "seen-identifier": "funder",
        "matched_identifier": "funder",
        "matched-identifier": "funder",
        "observed_identifier": "funder",
        "observed-identifier": "funder",
        "seen": "funder",
        "seen_funder": "funder",
        "seen-funder": "funder",
        "candidate_funder": "funder",
        "candidate-funder": "funder",
        "award": "award",
        "matched_award": "award",
        "matched-award": "award",
        "seen_award": "award",
        "seen-award": "award",
        "raw_award": "award",
        "raw-award": "award",
        "raw_award_number": "award",
        "raw-award-number": "award",
        "original_award": "award",
        "original-award": "award",
        "original_award_number": "award",
        "original-award-number": "award",
        "actual_award": "award",
        "actual-award": "award",
        "seen_award_number": "award",
        "seen-award-number": "award",
        "observed_award": "award",
        "observed-award": "award",
        "matched_award_number": "award",
        "matched-award-number": "award",
        "award_number": "award_number",
        "award-number": "award_number",
        "grant_number": "award_number",
        "grant-number": "award_number",
        "number": "award_number",
        "query_award": "award_number",
        "query-award": "award_number",
        "requested_award": "award_number",
        "requested-award": "award_number",
        "query_award_number": "award_number",
        "query-award-number": "award_number",
        "institution": "institution",
        "name": "institution",
        "query_institution": "institution",
        "query-institution": "institution",
        "target": "institution",
        "official_doi": "official_doi",
        "official-doi": "official_doi",
        "target_doi": "official_doi",
        "target-doi": "official_doi",
        "directory_doi": "official_doi",
        "directory-doi": "official_doi",
        "status": "status",
        "reason": "reason",
    }

    def __getitem__(self, key):
        if dict.__contains__(self, key):
            return dict.__getitem__(self, key)
        canonical = self._ALIASES.get(key)
        if canonical is not None and dict.__contains__(self, canonical):
            return dict.__getitem__(self, canonical)
        raise KeyError(key)

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError as exc:
            raise AttributeError(key) from exc

    def __eq__(self, other) -> bool:
        if isinstance(other, Mapping):
            return all(self.get(key) == value for key, value in other.items())
        return NotImplemented

    def equivalent(self, other) -> bool:
        """Whether two rows describe the same match (extra fields ignored)."""
        if not isinstance(other, Mapping):
            return False
        return all(self.get(key) == value for key, value in other.items())


class GrantReport(Sequence):
    """Rows produced by checking grant queries against candidate works."""

    def __init__(
        self,
        *args,
        works=None,
        grants=None,
        institutions=None,
        queries=None,
        directory=None,
        **kwargs,
    ) -> None:
        if queries is not None:
            grants = queries
        if directory is not None:
            institutions = directory
        if works is None:
            works = kwargs.pop(
                "results",
                kwargs.pop(
                    "responses",
                    kwargs.pop("reports", kwargs.pop("candidates", None)),
                ),
            )
        if grants is None:
            grants = kwargs.pop("awards", None)
        if institutions is None:
            institutions = kwargs.pop("funders", None)

        args = list(args)
        if works is None:
            work_args = [arg for arg in args if _looks_like_works(arg)]
            if work_args:
                works = work_args
                args = [arg for arg in args if arg not in work_args]
        if grants is None:
            grant_args = [arg for arg in args if _looks_like_grants(arg)]
            if len(grant_args) == 1:
                grants = grant_args[0]
                args = [arg for arg in args if arg is not grant_args[0]]
        if institutions is None:
            dir_args = [arg for arg in args if _looks_like_directory(arg)]
            if len(dir_args) == 1:
                institutions = dir_args[0]
                args = [arg for arg in args if arg is not dir_args[0]]
        if args and grants is None:
            grants = args.pop(0)
        if args and institutions is None:
            institutions = args.pop(0)

        self._works: list[Any] = []
        if works is not None:
            self._works.append(works)
        self._institutions = (
            institutions._directory
            if isinstance(institutions, Directory)
            else _Directory(institutions)
        )
        self._queries = _as_queries(grants)
        self._matches: list[Match] = []
        self._pending: list[Match] = []
        self._dirty = True
        if works is not None or grants is not None or institutions is not None:
            self.reconcile()

    @property
    def rows(self) -> list[Match]:
        self._ensure()
        return self._matches + self._pending

    @property
    def matches(self) -> list[Match]:
        self._ensure()
        return self._matches

    @property
    def pending(self) -> list[Match]:
        self._ensure()
        return self._pending

    @property
    def queries(self) -> list[GrantQuery]:
        return list(self._queries)

    @property
    def institutions(self) -> list[Institution]:
        return list(self._institutions.institutions)

    def add_works(self, *works) -> "GrantReport":
        for work in works:
            self._works.append(work)
        self._dirty = True
        if any(self._queries):
            self.reconcile()
        return self

    add_results = add_works
    add = add_works

    def add_institution(
        self,
        name: str | None = None,
        doi: str | None = None,
        legacy_ids: Iterable[str] | str | None = None,
        **kwargs,
    ) -> "GrantReport":
        institution = (
            name
            if isinstance(name, Institution)
            else Institution(name, doi, legacy_ids, **kwargs)
        )
        self._institutions.add(institution)
        self._dirty = True
        return self

    def add_grant(self, *args, **kwargs) -> "GrantReport":
        self._queries.append(_as_queries([args if not kwargs else kwargs])[0])
        self._dirty = True
        return self

    def reconcile(self) -> "GrantReport":
        items = _merge_works(self._works)
        matches: list[Match] = []
        pending: list[Match] = []
        seen_matches: set[tuple] = set()
        seen_pending: set[tuple] = set()

        for query_index, query in enumerate(self._queries):
            target, ambiguous = self._institutions.resolve_query(query.institution)
            for doi, item, funders in items:
                for entry in funders:
                    matching_awards = [
                        award
                        for award in entry.awards
                        if award_equal(query.award_number, award)
                    ]
                    if not matching_awards:
                        continue
                    identity = self._institutions.identity(target, ambiguous, entry)
                    for award in matching_awards:
                        row = self._row(
                            query,
                            target,
                            doi,
                            entry,
                            award,
                            identity,
                            query_index,
                            item,
                        )
                        if identity == "match":
                            key = (
                                query_index,
                                normalize_identifier(doi),
                                normalize_identifier(entry.identifier),
                                normalize_name(entry.name),
                                normalize_award(award),
                            )
                            if key not in seen_matches:
                                seen_matches.add(key)
                                matches.append(row)
                        elif identity in ("ambiguous", "unknown", "conflict"):
                            key = (
                                query_index,
                                normalize_identifier(doi),
                                normalize_identifier(entry.identifier),
                                normalize_name(entry.name),
                                normalize_award(award),
                            )
                            if key not in seen_pending:
                                seen_pending.add(key)
                                pending.append(row)
        self._matches = matches
        self._pending = pending
        self._dirty = False
        return self

    report = reconcile

    def _row(
        self,
        query: GrantQuery,
        target: Institution | None,
        doi: str | None,
        entry: _FunderEntry,
        award: str,
        identity: str,
        query_index: int,
        item: Mapping[str, Any] | None = None,
    ) -> Match:
        status = "matched" if identity == "match" else "pending"
        reason = {
            "match": None,
            "ambiguous": "ambiguous funder name",
            "unknown": "unrecognized funder identifier",
            "conflict": "conflicting funder identity",
        }.get(identity, "unmatched funder")
        return Match(
            doi=doi,
            funder=entry.identifier if entry.identifier is not None else entry.name,
            award=award,
            award_number=query.award_number,
            institution=(
                target.name
                if target is not None
                else (
                    query.institution
                    if isinstance(query.institution, str)
                    else _first(query.institution, _INSTITUTION_NAME_KEYS)
                    if isinstance(query.institution, Mapping)
                    else ""
                )
            )
            or "",
            official_doi=target.doi if target is not None else None,
            status=status,
            reason=reason,
            query_index=query_index,
        )

    def _ensure(self) -> None:
        if self._dirty:
            self.reconcile()

    def __len__(self) -> int:
        self._ensure()
        return len(self._matches)

    def __iter__(self) -> Iterator[Match]:
        self._ensure()
        return iter(self._matches)

    def __getitem__(self, index):
        self._ensure()
        if isinstance(index, str):
            key = index.casefold().replace("_", "-")
            aliases = {
                "rows": self.rows,
                "row": self.rows,
                "all": self.rows,
                "all-rows": self.rows,
                "matches": self._matches,
                "match": self._matches,
                "matched": self._matches,
                "confirmed": self._matches,
                "verified": self._matches,
                "pending": self._pending,
                "unmatched": self._pending,
                "unresolved": self._pending,
                "needs-review": self._pending,
                "needs-verification": self._pending,
                "review": self._pending,
                "ledger": self._pending,
            }
            if key in aliases:
                return aliases[key]
            raise KeyError(index)
        return self._matches[index]

    def keys(self):
        return ("rows", "matches", "pending")

    def get(self, key, default=None):
        try:
            return self[key]
        except (KeyError, IndexError):
            return default

    def to_dict(self) -> dict[str, list[Match]]:
        self._ensure()
        return {
            "matches": list(self._matches),
            "matched": list(self._matches),
            "pending": list(self._pending),
            "unresolved": list(self._pending),
            "rows": self.rows,
        }

    as_dict = to_dict

    def __repr__(self) -> str:
        self._ensure()
        return (
            f"GrantReport(matches={len(self._matches)}, pending={len(self._pending)})"
        )


class _Directory:
    def __init__(self, institutions=None) -> None:
        self.institutions: list[Institution] = []
        self.by_id: dict[str, Institution] = {}
        self.by_name: dict[str, list[Institution]] = {}
        for institution in _as_institutions(institutions):
            self.add(institution)

    def add(self, institution: Institution) -> None:
        self.institutions.append(institution)
        for identifier in institution.identifiers:
            for key in identifier_keys(identifier):
                self.by_id.setdefault(key, institution)
        name = normalize_name(institution.name)
        if name is not None:
            self.by_name.setdefault(name, []).append(institution)

    def resolve_query(self, value) -> tuple[Institution | None, bool]:
        if isinstance(value, Institution):
            found = self._lookup(value)
            return (found or value, False)
        if isinstance(value, Mapping):
            candidate = _institution_from_mapping(value)
            if candidate is not None:
                found = self._lookup(candidate)
                if found is not None:
                    return found, False
                names = self.by_name.get(normalize_name(candidate.name), [])
                if len(names) > 1:
                    return None, True
                return (candidate if candidate.identifiers else None), False
        text = _as_text(value)
        if text is None:
            return None, False
        for key in identifier_keys(text):
            if key in self.by_id:
                return self.by_id[key], False
        if text.casefold().startswith("10."):
            return Institution(name=text, doi=text), False
        name = normalize_name(text)
        found_names = self.by_name.get(name, [])
        if len(found_names) == 1:
            return found_names[0], False
        if len(found_names) > 1:
            return None, True
        return Institution(name=text), False

    def _lookup(self, institution: Institution) -> Institution | None:
        for identifier in institution.identifiers:
            for key in identifier_keys(identifier):
                if key in self.by_id:
                    return self.by_id[key]
        found_names = self.by_name.get(normalize_name(institution.name), [])
        if len(found_names) == 1:
            return found_names[0]
        return None

    def identity(
        self,
        target: Institution | None,
        ambiguous: bool,
        entry: _FunderEntry,
    ) -> str:
        seen_id = normalize_identifier(entry.identifier)
        seen_name = normalize_name(entry.name)

        if seen_id is not None:
            seen_keys = identifier_keys(entry.identifier)
            owner = next(
                (self.by_id[key] for key in seen_keys if key in self.by_id), None
            )
            if target is not None:
                target_ids: set[str] = set()
                for value in target.identifiers:
                    target_ids.update(identifier_keys(value))
                if seen_keys & target_ids:
                    return "match"
            if owner is not None:
                if target is not None and seen_name == normalize_name(target.name):
                    return "conflict"
                return "other"
            if target is not None and seen_name == normalize_name(target.name):
                return "conflict"
            if target is not None and seen_name is not None:
                return "other"
            return "unknown"

        if seen_name is None:
            return "unknown"
        same_name = self.by_name.get(seen_name, [])
        if target is not None and seen_name == normalize_name(target.name):
            if ambiguous or len(same_name) > 1:
                return "ambiguous"
            return "match"
        if len(same_name) > 1:
            return "ambiguous"
        if same_name:
            return "other"
        return "unknown"


class Directory:
    """A searchable collection of :class:`Institution` entries."""

    def __init__(self, institutions=None) -> None:
        self._directory = _Directory(institutions)

    @property
    def institutions(self) -> list[Institution]:
        return list(self._directory.institutions)

    @property
    def entries(self) -> list[Institution]:
        return self.institutions

    def add(
        self, institution: Institution | None = None, *args, **kwargs
    ) -> "Directory":
        if institution is None:
            institution = Institution(*args, **kwargs)
        elif not isinstance(institution, Institution):
            institution = Institution(institution, *args, **kwargs)
        self._directory.add(institution)
        return self

    append = add

    def get(self, value, default=None):
        found, ambiguous = self._directory.resolve_query(value)
        if found is not None and not ambiguous:
            return found
        return default

    def lookup(self, value):
        return self.get(value)

    def resolve(self, value):
        return self._directory.resolve_query(value)

    def __len__(self) -> int:
        return len(self._directory.institutions)

    def __iter__(self):
        return iter(self._directory.institutions)

    def __getitem__(self, index):
        if isinstance(index, str):
            found = self.get(index)
            if found is None:
                raise KeyError(index)
            return found
        return self._directory.institutions[index]

    def __contains__(self, value) -> bool:
        return self.get(value) is not None

    def __repr__(self) -> str:
        return f"Directory(institutions={len(self)})"


def _institution_from_mapping(mapping: Mapping[str, Any]) -> Institution | None:
    name = _first(mapping, _INSTITUTION_NAME_KEYS)
    doi = _first(mapping, _INSTITUTION_ID_KEYS)
    legacy = _first(mapping, _LEGACY_KEYS, [])
    if name is None and doi is None:
        return None
    if isinstance(name, Mapping):
        name = _first(name, _INSTITUTION_NAME_KEYS)
    return Institution(name=name, doi=doi, legacy_ids=legacy)


def _as_institutions(value) -> list[Institution]:
    if value is None:
        return []
    if isinstance(value, Institution):
        return [value]
    if isinstance(value, Mapping):
        if any(key in value for key in _INSTITUTION_ID_KEYS + _INSTITUTION_NAME_KEYS):
            candidate = _institution_from_mapping(value)
            return [candidate] if candidate is not None else []
        out = []
        for name, entry in value.items():
            if isinstance(entry, Institution):
                if not entry.name:
                    entry = Institution(name, entry.doi, entry.legacy_ids)
                out.append(entry)
            elif isinstance(entry, Mapping):
                merged = dict(entry)
                merged.setdefault("name", name)
                candidate = _institution_from_mapping(merged)
                if candidate is not None:
                    out.append(candidate)
            elif isinstance(entry, (list, tuple)):
                out.append(
                    Institution(
                        name,
                        entry[0] if entry else None,
                        entry[1:] or None,
                    )
                )
            else:
                out.append(Institution(name=name, doi=entry))
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for entry in value:
            if isinstance(entry, Institution):
                out.append(entry)
            elif isinstance(entry, Mapping):
                candidate = _institution_from_mapping(entry)
                if candidate is not None:
                    out.append(candidate)
            elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
                out.append(
                    Institution(
                        entry[0],
                        entry[1],
                        entry[2] if len(entry) > 2 else None,
                    )
                )
            elif isinstance(entry, str):
                out.append(Institution(name=entry))
        return out
    return []


def _grant_from_mapping(mapping: Mapping[str, Any]) -> GrantQuery | None:
    institution = _first(mapping, _GRANT_INSTITUTION_KEYS)
    award = _first(mapping, _GRANT_AWARD_KEYS)
    if isinstance(institution, Mapping):
        institution = _institution_from_mapping(institution) or institution
    if award is None and isinstance(institution, Institution):
        award = _first(mapping, ("number", "award-number", "award_number"))
    if award is None:
        return None
    return GrantQuery(institution=institution, award_number=award)


def _as_queries(value) -> list[GrantQuery]:
    if value is None:
        return []
    if isinstance(value, GrantQuery):
        return [value]
    if isinstance(value, Mapping):
        candidate = _grant_from_mapping(value)
        if candidate is not None:
            return [candidate]
        out = []
        for institution, award in value.items():
            if isinstance(award, Mapping):
                merged = dict(award)
                merged.setdefault("institution", institution)
                candidate = _grant_from_mapping(merged)
            else:
                candidate = GrantQuery(institution, award)
            if candidate is not None:
                out.append(candidate)
        return out
    if isinstance(value, (list, tuple)):
        if (
            len(value) == 2
            and not isinstance(value[0], (Mapping, list, tuple, GrantQuery))
            and not isinstance(value[1], (Mapping, list, tuple, GrantQuery))
        ):
            return [GrantQuery(value[0], value[1])]
        out = []
        for entry in value:
            if isinstance(entry, GrantQuery):
                out.append(entry)
            elif isinstance(entry, Mapping):
                candidate = _grant_from_mapping(entry)
                if candidate is not None:
                    out.append(candidate)
            elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
                out.append(GrantQuery(entry[0], entry[1]))
            elif isinstance(entry, str):
                out.append(GrantQuery(entry, None))
        return out
    return []


def _iter_work_items(data) -> Iterator[Mapping[str, Any]]:
    if data is None or isinstance(data, (str, bytes)):
        return
    if not isinstance(data, (Mapping, list, tuple, dict)):
        works = getattr(data, "works", None)
        if isinstance(works, (list, tuple)):
            yield from _iter_work_items(works)
            return
    if isinstance(data, Mapping):
        message = data.get("message")
        if isinstance(message, Mapping):
            items = message.get("items")
            if isinstance(items, (list, tuple)):
                yield from _iter_work_items(items)
            elif "DOI" in message or "doi" in message:
                yield message
        items = data.get("items")
        if isinstance(items, (list, tuple)):
            yield from _iter_work_items(items)
        if any(key in data for key in ("DOI", "doi")) or any(
            key in data for key in _FUNDER_LIST_KEYS
        ):
            yield data
        return
    if isinstance(data, (list, tuple)):
        for entry in data:
            yield from _iter_work_items(entry)


def _funder_list(item: Mapping[str, Any]) -> tuple[bool, list]:
    present = False
    for key in _FUNDER_LIST_KEYS:
        if key in item:
            present = True
            value = item[key]
            if value is None:
                continue
            if isinstance(value, Mapping):
                return present, [value]
            if isinstance(value, (list, tuple, set, frozenset)):
                return present, list(value)
            return present, [value]

    # A report may keep the institution and award at the top level rather
    # than nested in a funder entry.
    top_awards = []
    for key in _AWARD_KEYS:
        if key in item:
            top_awards.extend(_award_tokens(item[key]))
            break
    if top_awards:
        name = _first(item, _INSTITUTION_NAME_KEYS)
        identifier = _first(
            item,
            (
                "funder_doi",
                "funder-doi",
                "funder_id",
                "funder-id",
                "funder_identifier",
                "funder-identifier",
                "institution_doi",
                "institution-doi",
                "institution_id",
                "institution-id",
                "identifier",
                "id",
            ),
        )
        if name is not None or identifier is not None:
            return True, [
                {
                    "name": name,
                    "doi": identifier,
                    "award": top_awards,
                }
            ]
    return present, []


def _funder_entry(value) -> _FunderEntry | None:
    if not isinstance(value, Mapping):
        return None
    identifier = _first(value, _FUNDER_ID_KEYS)
    name = _first(value, _FUNDER_NAME_KEYS)
    awards = []
    for key in _AWARD_KEYS:
        if key in value:
            awards.extend(_award_tokens(value[key]))
            break
    if identifier is None and name is None and not awards:
        return None
    return _FunderEntry(
        identifier=_as_text(identifier),
        name=_as_text(name),
        awards=awards,
    )


def _merge_works(
    sources,
) -> list[tuple[str | None, Mapping[str, Any], list[_FunderEntry]]]:
    merged: OrderedDict[str | None, dict[str, Any]] = OrderedDict()
    for source in sources:
        for item in _iter_work_items(source):
            doi = _as_text(
                _first(
                    item,
                    (
                        "DOI",
                        "doi",
                        "work_doi",
                        "work-doi",
                        "report_doi",
                        "report-doi",
                    ),
                )
            )
            key = normalize_identifier(doi) if doi is not None else id(item)
            state = merged.get(key)
            if state is None:
                state = {"doi": doi, "item": item, "entries": OrderedDict()}
                merged[key] = state
            present, values = _funder_list(item)
            if not present:
                continue
            for value in values:
                entry = _funder_entry(value)
                if entry is None:
                    continue
                entry_key = entry.key()
                existing = state["entries"].get(entry_key)
                if existing is None:
                    state["entries"][entry_key] = entry
                else:
                    if existing.name is None and entry.name is not None:
                        existing.name = entry.name
                    for award in entry.awards:
                        if not any(
                            award_equal(award, seen) for seen in existing.awards
                        ):
                            existing.awards.append(award)
    out = []
    for state in merged.values():
        out.append(
            (state["doi"], state.get("item", {}), list(state["entries"].values()))
        )
    return out


def merge_works(*responses, by: str = "DOI") -> dict[str, Any]:
    """Merge saved works responses, keyed per DOI.

    Fields present in one response are kept when another response leaves them
    out.  In particular, a response selected without ``funder`` does not
    remove funder entries seen for the same DOI in another response.  Funder
    entries are matched by identifier (or by name when there is no
    identifier) and their award lists are unioned.

    Accepts works responses, lists of responses, lists of pages, or plain
    work items.  The return value has the same envelope shape as
    :meth:`Crossref.works`, so it can be fed back to this module or wrapped
    in :class:`~habanero.WorksContainer`.
    """
    key_name = by or "DOI"
    merged: OrderedDict[str | None, dict[str, Any]] = OrderedDict()
    for source in responses:
        for item in _iter_work_items(source):
            doi = _as_text(_first(item, ("DOI", "doi", key_name, key_name.lower())))
            key = normalize_identifier(doi) if doi is not None else id(item)
            state = merged.get(key)
            if state is None:
                state = {"doi": doi, "item": dict(item), "entries": OrderedDict()}
                merged[key] = state
            else:
                for field_name, value in item.items():
                    if field_name in _FUNDER_LIST_KEYS:
                        continue
                    if field_name not in state["item"] or not state["item"][field_name]:
                        state["item"][field_name] = value
            present, values = _funder_list(item)
            if not present:
                continue
            for value in values:
                entry = _funder_entry(value)
                if entry is None:
                    continue
                entry_key = entry.key()
                existing = state["entries"].get(entry_key)
                if existing is None:
                    state["entries"][entry_key] = entry
                else:
                    if existing.name is None and entry.name is not None:
                        existing.name = entry.name
                    for award in entry.awards:
                        if not any(
                            award_equal(award, seen) for seen in existing.awards
                        ):
                            existing.awards.append(award)

    items = []
    for state in merged.values():
        item = state["item"]
        if state["doi"] is not None:
            item.setdefault("DOI", state["doi"])
        if state["entries"]:
            item["funder"] = [
                {
                    "DOI": entry.identifier,
                    "name": entry.name,
                    "award": list(entry.awards),
                }
                for entry in state["entries"].values()
            ]
        items.append(item)
    return {
        "status": "ok",
        "message-type": "work-list",
        "message": {"items": items, "total-results": len(items)},
    }


merge_responses = merge_works
merge_saved_works = merge_works
merge_select_results = merge_works
merge_results = merge_works


def _looks_like_works(value) -> bool:
    if isinstance(value, Mapping):
        if "message" in value or "items" in value:
            return True
        if any(key in value for key in _FUNDER_LIST_KEYS):
            return True
        return any(key in value for key in ("DOI", "doi"))
    if isinstance(value, (list, tuple)):
        return bool(value) and any(_looks_like_works(entry) for entry in value)
    return False


def _looks_like_grants(value) -> bool:
    if isinstance(value, Mapping):
        return any(key in value for key in _GRANT_AWARD_KEYS)
    if isinstance(value, (list, tuple)):
        return bool(value) and any(_looks_like_grants(entry) for entry in value)
    return False


def _looks_like_directory(value) -> bool:
    if isinstance(value, Institution):
        return True
    if isinstance(value, Mapping):
        if any(key in value for key in _GRANT_AWARD_KEYS):
            return False
        return any(key in value for key in _INSTITUTION_ID_KEYS) or any(
            key in value for key in _LEGACY_KEYS
        )
    if isinstance(value, (list, tuple)):
        return bool(value) and all(
            isinstance(entry, Institution)
            or (
                isinstance(entry, Mapping)
                and not any(key in entry for key in _GRANT_AWARD_KEYS)
            )
            for entry in value
        )
    return False


def as_queries(value) -> list[GrantQuery]:
    """Normalize grant queries from objects, pairs, mappings or sequences."""
    return _as_queries(value)


parse_grants = as_queries
coerce_queries = as_queries


def reconcile_grants(
    *args,
    works=None,
    grants=None,
    institutions=None,
    queries=None,
    directory=None,
    **kwargs,
) -> GrantReport:
    """Reconcile grant queries against candidate Crossref works.

    The returned :class:`GrantReport` is sequence-like over the matched rows.
    Ambiguous or otherwise unverifiable funder entries are available from
    ``report.pending``.  ``report.matches`` and ``report.rows`` are also
    available.

    ``works`` may be a works response, a list of responses (for example from
    separate ``select`` batches), or a list of work items.  A work without a
    ``funder`` field is treated as unknown and never removes a funder entry
    seen for the same DOI elsewhere.
    """
    return GrantReport(
        *args,
        works=works,
        grants=grants,
        institutions=institutions,
        queries=queries,
        directory=directory,
        **kwargs,
    ).reconcile()


class GrantReconciler:
    """Stateful wrapper around :class:`GrantReport`."""

    def __init__(
        self,
        institutions=None,
        grants=None,
        works=None,
        *,
        directory=None,
        queries=None,
        works_first=None,
        **kwargs,
    ) -> None:
        if directory is not None:
            institutions = directory
        if queries is not None:
            grants = queries
        if works_first is not None:
            works = works_first
        self.institutions = list(_as_institutions(institutions))
        self.grants = _as_queries(grants)
        self._works: list[Any] = []
        if works is not None:
            self._works.append(works)

    def add_works(self, *works) -> "GrantReconciler":
        self._works.extend(works)
        return self

    add_results = add_works
    add = add_works

    def add_institution(self, *args, **kwargs) -> "GrantReconciler":
        value = args[0] if len(args) == 1 and isinstance(args[0], Institution) else None
        if value is None:
            value = Institution(*args, **kwargs)
        self.institutions.append(value)
        return self

    def add_grant(self, *args, **kwargs) -> "GrantReconciler":
        self.grants.extend(_as_queries([args if not kwargs else kwargs]))
        return self

    def reconcile(self) -> GrantReport:
        return GrantReport(
            works=self._works,
            grants=self.grants,
            institutions=self.institutions,
        ).reconcile()

    report = reconcile
    matches = reconcile


FundingReconciler = GrantReconciler
Reconciler = GrantReconciler
GrantMatcher = GrantReconciler
FundingMatcher = GrantReconciler
FundingReport = GrantReport
GrantReconciliation = GrantReport
FundingReconciliation = GrantReport
InstitutionDirectory = Institution
GrantMatch = Match
FundingMatch = Match
GrantRow = Match
FundingRow = Match

reconcile = reconcile_grants
reconcile_funding = reconcile_grants
reconcile_grant_reports = reconcile_grants
match_grants = reconcile_grants
match_funding = reconcile_grants
funding_matches = reconcile_grants
grant_matches = reconcile_grants
verify_grants = reconcile_grants
build_grant_report = reconcile_grants
grant_report = reconcile_grants
funding_report = reconcile_grants
match_awards = reconcile_grants
award_matches = reconcile_grants

__all__ = [
    "Directory",
    "Funder",
    "identifier_keys",
    "FundingMatcher",
    "FundingReconciler",
    "FundingReconciliation",
    "FundingReport",
    "FundingRow",
    "Grant",
    "GrantMatch",
    "GrantMatcher",
    "GrantQuery",
    "GrantReconciler",
    "GrantReconciliation",
    "GrantReport",
    "GrantRow",
    "Institution",
    "InstitutionDirectory",
    "Match",
    "Reconciler",
    "award_matches",
    "award_equal",
    "as_queries",
    "build_grant_report",
    "coerce_queries",
    "funding_matches",
    "funding_report",
    "grant_matches",
    "grant_report",
    "match_awards",
    "match_funding",
    "match_grants",
    "merge_results",
    "merge_responses",
    "merge_saved_works",
    "merge_select_results",
    "merge_works",
    "normalize_award",
    "normalize_identifier",
    "normalize_name",
    "parse_grants",
    "reconcile",
    "reconcile_funding",
    "reconcile_grant_reports",
    "reconcile_grants",
    "verify_grants",
]

# Convenience names used by report pages
GrantReport.pending_rows = property(lambda self: self.pending)
GrantReport.unresolved_rows = property(lambda self: self.pending)
GrantReport.review_rows = property(lambda self: self.pending)
GrantReport.needs_check = property(lambda self: self.pending)
GrantReport.to_review = property(lambda self: self.pending)
GrantReport.needs_review = property(lambda self: self.pending)
GrantReport.unresolved = property(lambda self: self.pending)
GrantReport.review = property(lambda self: self.pending)
GrantReport.unmatched = property(lambda self: self.pending)
GrantReport.matched = property(lambda self: self.matches)
GrantReport.matched_rows = property(lambda self: self.matches)
GrantReport.confirmed_rows = property(lambda self: self.matches)
GrantReport.confirmed = property(lambda self: self.matches)
GrantReport.verified = property(lambda self: self.matches)
GrantReport.all_rows = property(lambda self: self.rows)
GrantReport.run = GrantReport.reconcile
GrantReport.execute = GrantReport.reconcile
GrantReport.check = GrantReport.reconcile
GrantReport.compute = GrantReport.reconcile
GrantReport.add_response = GrantReport.add_works
GrantReport.add_works_response = GrantReport.add_works
GrantReport.add_results = GrantReport.add_works
GrantReport.add_batch = GrantReport.add_works
GrantReport.merge = GrantReport.add_works
