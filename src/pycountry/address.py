"""Structured address resolution on top of the pycountry catalogues.

This module is an *additive* layer for rows that are already split into
``country``, ``admin1`` (first-level subdivision) and ``admin2``
(subordinate locality) fields, such as warehouse-intake / logistics rows.

It deliberately does **not** change :meth:`Countries.search_fuzzy` or
:meth:`Subdivisions.search_fuzzy`; those remain full-text searches.  Here a
literal is only accepted in the field in which it was supplied and only if it
is an approved spelling:

* an exact code (ISO 3166-1 or ISO 3166-2),
* the original catalogue name,
* a registered old / former name, or
* an accent-stripped variant of any of the above.

The resolver only returns chains that satisfy every supplied field and walk
from the country down through parent links to the terminal subdivision.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Iterable, Mapping, Sequence

import pycountry

# ---------------------------------------------------------------------------
# Match kinds
# ---------------------------------------------------------------------------


class MatchKind(IntEnum):
    """How a literal matched a catalogue entry.

    Higher values are better.  Scores maximize, in order, the number of
    exact-code, original-name, old-name and accent-stripped matches.
    """

    ACCENT_ALIAS = 1
    OLD_NAME = 2
    NAME = 3
    EXACT_CODE = 4


_PRIORITY = (
    MatchKind.EXACT_CODE,
    MatchKind.NAME,
    MatchKind.OLD_NAME,
    MatchKind.ACCENT_ALIAS,
)

_FIELD_KEYS = {
    "country": ("country", "country_code", "country_name", "nation"),
    "admin1": (
        "admin1",
        "admin_1",
        "state",
        "province",
        "region",
        "first_level",
    ),
    "admin2": (
        "admin2",
        "admin_2",
        "city",
        "town",
        "district",
        "locality",
        "second_level",
    ),
}

# Extra entry fields that may carry approved old names for a country or
# subdivision.  They are consulted in addition to the alias registry.
_OLD_NAME_FIELDS = (
    "old_name",
    "old_names",
    "former_name",
    "former_names",
    "common_name",
    "common_names",
    "alias",
    "aliases",
    "alt_name",
    "alt_names",
)


# ---------------------------------------------------------------------------
# Alias registry
# ---------------------------------------------------------------------------

_ALIASES: dict[str, dict[str, list[str]]] = {}


def register_alias(code: str, alias: str, kind: str = "old_name") -> None:
    """Register an approved alias for a country or subdivision.

    ``kind`` is ``"old_name"`` for an approved former name or
    ``"accent_alias"`` for a spelling that is only approved after accents are
    stripped.  Aliases can also be supplied as extra entry fields such as
    ``old_name``.
    """

    if kind not in ("old_name", "accent_alias"):
        raise ValueError("kind must be 'old_name' or 'accent_alias'")
    if not isinstance(alias, str):
        raise TypeError("alias must be a string")
    bucket = _ALIASES.setdefault(_norm(code), {}).setdefault(kind, [])
    if alias not in bucket:
        bucket.append(alias)


def register_old_name(code: str, alias: str) -> None:
    """Register an approved old / former name."""

    register_alias(code, alias, kind="old_name")


def register_accent_alias(code: str, alias: str) -> None:
    """Register an alias matched only with accents stripped."""

    register_alias(code, alias, kind="accent_alias")


add_alias = register_alias
add_old_name = register_old_name
add_accent_alias = register_accent_alias


def clear_aliases() -> None:
    """Remove every registered alias (mainly for tests)."""

    _ALIASES.clear()


def _aliases_for(code: str, extra: Iterable[str] = ()) -> dict[str, list[str]]:
    bucket = _ALIASES.get(_norm(code), {})
    result = {kind: list(values) for kind, values in bucket.items()}
    for alias in extra:
        result.setdefault("old_name", []).append(alias)
    return result


def _merge_aliases(
    left: dict[str, list[str]], right: dict[str, list[str]]
) -> dict[str, list[str]]:
    result = {kind: list(values) for kind, values in left.items()}
    for kind, values in right.items():
        bucket = result.setdefault(kind, [])
        for value in values:
            if value not in bucket:
                bucket.append(value)
    return result


# ---------------------------------------------------------------------------
# Normalisation helpers
# ---------------------------------------------------------------------------


def _norm(value: Any) -> str:
    return str(value).strip().lower()


def _strip(value: Any) -> str:
    return pycountry.remove_accents(str(value)).strip().lower()


def _parts(value: Any) -> list[str]:
    """Split a catalogue name field into individual approved names."""

    if value is None:
        return []
    raw = list(value) if isinstance(value, (list, tuple, set)) else [value]
    result: list[str] = []
    for item in raw:
        for piece in str(item).split(";"):
            text = piece.strip()
            if text:
                result.append(text)
    return result


def _parent_code(obj: Any) -> str | None:
    return obj._fields.get("parent_code")


def _code_of(obj: Any) -> str:
    return obj._fields["code"]


def _country_code_of(obj: Any) -> str:
    code = obj._fields.get("country_code")
    if code:
        return code
    return _code_of(obj).split("-")[0]


def _is_country(obj: Any) -> bool:
    return "alpha_2" in obj._fields


def _original_names(obj: Any) -> list[str]:
    names = _parts(obj._fields.get("name"))
    if _is_country(obj):
        names += _parts(obj._fields.get("official_name"))
        names += _parts(obj._fields.get("common_name"))
    return names


def _extra_old_names(obj: Any) -> list[str]:
    result: list[str] = []
    for key in _OLD_NAME_FIELDS:
        result += _parts(obj._fields.get(key))
    return result


def _aliases_for_object(
    obj: Any, key: str, alias_source: Any
) -> dict[str, list[str]]:
    extra = _extra_old_names(obj)
    if alias_source is None:
        return _aliases_for(key, extra)
    return alias_source._alias_lookup(obj, key)


def _name_kind(
    obj: Any,
    literal: str,
    alias_source: Any = None,
) -> MatchKind | None:
    """Return the best approved match kind for a literal, or ``None``."""

    literal_norm = _norm(literal)
    literal_strip = _strip(literal)

    keys = []
    code = obj._fields.get("code")
    if code:
        keys.append(code)
    for key in ("alpha_2", "alpha_3"):
        value = obj._fields.get(key)
        if value:
            keys.append(value)

    aliases: dict[str, list[str]] = {}
    for key in keys:
        aliases = _merge_aliases(
            aliases, _aliases_for_object(obj, key, alias_source)
        )

    originals = _original_names(obj)
    old_names = list(aliases.get("old_name", []))
    accent_names = list(aliases.get("accent_alias", []))

    if any(_norm(name) == literal_norm for name in originals):
        return MatchKind.NAME
    if any(_norm(name) == literal_norm for name in old_names):
        return MatchKind.OLD_NAME
    if any(
        _strip(name) == literal_strip
        for name in originals + old_names + accent_names
    ):
        return MatchKind.ACCENT_ALIAS
    return None


def _path_codes(resolver: "AddressResolver", sub: Any) -> tuple[str, ...]:
    return tuple(_code_of(item) for item in resolver.path(sub))


# ---------------------------------------------------------------------------
# Candidate lookup
# ---------------------------------------------------------------------------


def _country_code_matches(db: Any, literal: str) -> list[Any]:
    literal_norm = _norm(literal)
    result = []
    for country in db:
        for key in ("alpha_2", "alpha_3", "numeric"):
            value = country._fields.get(key)
            if value is not None and _norm(value) == literal_norm:
                result.append(country)
                break
    return result


def _country_name_matches(
    db: Any, literal: str, alias_source: Any = None
) -> list[tuple[Any, MatchKind]]:
    result = []
    for country in db:
        kind = _name_kind(country, literal, alias_source)
        if kind is not None:
            result.append((country, kind))
    return result


def _subdivision_code_matches(db: Any, literal: str) -> list[Any]:
    literal_norm = _norm(literal)
    return [sub for sub in db if _norm(_code_of(sub)) == literal_norm]


def _subdivision_name_matches(
    db: Any,
    literal: str,
    predicate: Any,
    alias_source: Any = None,
) -> list[tuple[Any, MatchKind]]:
    result = []
    for sub in db:
        if not predicate(sub):
            continue
        kind = _name_kind(sub, literal, alias_source)
        if kind is not None:
            result.append((sub, kind))
    return result


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


@dataclass
class Conflict:
    """A rejected literal or an inconsistent combination of literals."""

    level: str | None
    reason: str
    fields: dict[str, str | None] = field(default_factory=dict)
    codes: dict[str, str] = field(default_factory=dict)
    rows: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "reason": self.reason,
            "fields": dict(self.fields),
            "codes": dict(self.codes),
            "rows": list(self.rows),
        }

    def __str__(self) -> str:
        where = f"row {self.rows}" if self.rows else self.level or "input"
        return f"{where}: {self.reason} ({self.fields} / {self.codes})"


def _score_of(matches: Mapping[str, MatchKind]) -> tuple[int, int, int, int]:
    counts = Counter(matches.values())
    return tuple(counts[kind] for kind in _PRIORITY)  # type: ignore[return-value]


@dataclass
class AddressChain:
    """A country and a walkable root-to-terminal subdivision path."""

    country_code: str
    country: Any
    subdivisions: tuple[Any, ...] = ()
    matches: dict[str, MatchKind] = field(default_factory=dict)

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(_code_of(sub) for sub in self.subdivisions)

    @property
    def admin1_code(self) -> str | None:
        return self.codes[0] if self.codes else None

    @property
    def admin2_code(self) -> str | None:
        return self.codes[1] if len(self.codes) > 1 else None

    @property
    def terminal_code(self) -> str:
        return self.codes[-1] if self.codes else self.country_code

    @property
    def terminal(self) -> Any:
        return self.subdivisions[-1] if self.subdivisions else None

    def score(self) -> tuple[int, int, int, int]:
        return _score_of(self.matches)

    def to_dict(self) -> dict[str, Any]:
        return {
            "country_code": self.country_code,
            "codes": list(self.codes),
            "matches": {name: kind.name for name, kind in self.matches.items()},
            "score": list(self.score()),
        }

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, AddressChain):
            return NotImplemented
        return (
            self.country_code == other.country_code
            and self.codes == other.codes
        )

    def __hash__(self) -> int:
        return hash((self.country_code, self.codes))

    def __repr__(self) -> str:
        matches = {name: kind.name for name, kind in self.matches.items()}
        return (
            f"AddressChain(country_code={self.country_code!r}, "
            f"codes={self.codes!r}, matches={matches!r})"
        )

    def __str__(self) -> str:
        return " > ".join(self.codes) if self.codes else self.country_code


def _sort_key(chain: AddressChain) -> tuple:
    return (
        tuple(-int(kind) for kind in chain.matches.values()),
        chain.country_code,
        chain.codes,
    )


def _distinguishing_level(chains: Sequence[AddressChain]) -> str | None:
    """Deepest level at which the tied chains still differ."""

    if len(chains) < 2:
        return None
    if len({chain.country_code for chain in chains}) > 1:
        return "country"
    paths = [chain.codes for chain in chains]
    for index in range(max(len(path) for path in paths)):
        values = {path[index] if index < len(path) else None for path in paths}
        if len(values) > 1:
            if index == 0:
                return "admin1"
            if index == 1:
                return "admin2"
            return f"admin{index + 1}"
    return None


@dataclass
class AddressResolution:
    """Result of resolving a single structured address row."""

    country: str | None
    admin1: str | None
    admin2: str | None
    candidates: list[AddressChain] = field(default_factory=list)
    chains: list[AddressChain] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)

    @property
    def feasible(self) -> bool:
        return bool(self.candidates)

    @property
    def best(self) -> list[AddressChain]:
        return self.chains

    @property
    def tied(self) -> bool:
        return len(self.chains) > 1

    @property
    def chain(self) -> AddressChain | None:
        """The single best chain, or ``None`` when the result is tied."""

        return self.chains[0] if len(self.chains) == 1 else None

    @property
    def distinguishing_level(self) -> str | None:
        return _distinguishing_level(self.chains)

    def score(self) -> tuple[int, int, int, int]:
        return self.chains[0].score() if self.chains else (0, 0, 0, 0)

    def to_dict(self) -> dict[str, Any]:
        return {
            "country": self.country,
            "admin1": self.admin1,
            "admin2": self.admin2,
            "feasible": self.feasible,
            "chains": [chain.to_dict() for chain in self.chains],
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
            "distinguishing_level": self.distinguishing_level,
        }

    def __repr__(self) -> str:
        return (
            "AddressResolution("
            f"country={self.country!r}, admin1={self.admin1!r}, "
            f"admin2={self.admin2!r}, chains={self.chains!r}, "
            f"conflicts={self.conflicts!r})"
        )


# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------


class AddressResolver:
    """Resolve structured rows against an (extended) local dictionary.

    By default the live :data:`pycountry.countries` and
    :data:`pycountry.subdivisions` databases are used, so entries added with
    :meth:`pycountry.db.Database.add_entry` are visible immediately.  Custom
    databases and a private alias registry can be injected.
    """

    def __init__(
        self,
        countries: Any | None = None,
        subdivisions: Any | None = None,
        aliases: dict[str, dict[str, list[str]]] | None = None,
    ) -> None:
        self._countries = (
            countries if countries is not None else pycountry.countries
        )
        self._subdivisions = (
            subdivisions if subdivisions is not None else pycountry.subdivisions
        )
        self._aliases = aliases

    @property
    def countries(self) -> Any:
        return self._countries

    @property
    def subdivisions(self) -> Any:
        return self._subdivisions

    def add_alias(self, code: str, alias: str, kind: str = "old_name") -> None:
        if self._aliases is None:
            register_alias(code, alias, kind)
            return
        if kind not in ("old_name", "accent_alias"):
            raise ValueError("kind must be 'old_name' or 'accent_alias'")
        if not isinstance(alias, str):
            raise TypeError("alias must be a string")
        bucket = self._aliases.setdefault(_norm(code), {}).setdefault(kind, [])
        if alias not in bucket:
            bucket.append(alias)

    def _alias_lookup(self, obj: Any, key: str) -> dict[str, list[str]]:
        extra = _extra_old_names(obj)
        if self._aliases is None:
            return _aliases_for(key, extra)
        bucket = self._aliases.get(_norm(key), {})
        result = {kind: list(values) for kind, values in bucket.items()}
        for alias in extra:
            result.setdefault("old_name", []).append(alias)
        return result

    def path(self, sub: Any) -> tuple[Any, ...]:
        """Return the root-to-``sub`` parent path (cycle safe)."""

        result = []
        seen = set()
        current = sub
        while current is not None:
            code = _code_of(current)
            if code in seen:
                break
            seen.add(code)
            result.append(current)
            parent_code = _parent_code(current)
            current = (
                self._subdivisions.get(code=parent_code)
                if parent_code
                else None
            )
        return tuple(reversed(result))

    def _country_for(self, country_code: str) -> Any:
        country = self._countries.get(alpha_2=country_code)
        if country is None:
            country = self._countries.get(alpha_3=country_code)
        return country

    def resolve(
        self,
        country: str | None = None,
        admin1: str | None = None,
        admin2: str | None = None,
        *,
        admin_1: str | None = None,
        admin_2: str | None = None,
        state: str | None = None,
        city: str | None = None,
        row: Any = None,
    ) -> AddressResolution:
        if row is not None:
            country, admin1, admin2 = _coerce_row(row)
        if admin1 is None and admin_1 is not None:
            admin1 = admin_1
        if admin1 is None and state is not None:
            admin1 = state
        if admin2 is None and admin_2 is not None:
            admin2 = admin_2
        if admin2 is None and city is not None:
            admin2 = city
        return _resolve(self, country, admin1, admin2)

    resolve_address = resolve
    lookup_address = resolve

    def resolve_row(self, row: Any) -> AddressResolution:
        return self.resolve(*_coerce_row(row))

    def resolve_deliveries(
        self,
        rows: Sequence[Any],
        same_country: Any = None,
        distinct_terminal: Any = None,
    ) -> DeliveryResolution:
        return _resolve_deliveries(self, rows, same_country, distinct_terminal)

    resolve_batch = resolve_deliveries
    resolve_delivery_rows = resolve_deliveries


# ---------------------------------------------------------------------------
# Single-row resolution
# ---------------------------------------------------------------------------


def _conflict_fields(
    country: str | None, admin1: str | None, admin2: str | None
) -> dict[str, str | None]:
    return {"country": country, "admin1": admin1, "admin2": admin2}


def _valid_codes(
    country_kinds: Mapping[str, MatchKind],
    admin1_candidates: Mapping[str, tuple[Any, MatchKind]],
    admin2_candidates: Mapping[str, tuple[Any, MatchKind]],
) -> dict[str, str]:
    codes = {}
    for code in country_kinds:
        codes[f"country_valid_{code}"] = code
    for code in admin1_candidates:
        codes[f"admin1_valid_{code}"] = code
    for code in admin2_candidates:
        codes[f"admin2_valid_{code}"] = code
    return codes


def _resolve(
    resolver: AddressResolver,
    country: str | None,
    admin1: str | None,
    admin2: str | None,
) -> AddressResolution:
    fields = _conflict_fields(country, admin1, admin2)
    if country is None and admin1 is None and admin2 is None:
        raise ValueError("at least one of country, admin1, admin2 is required")

    conflicts: list[Conflict] = []
    saw_invalid = False

    # -- country ---------------------------------------------------------
    country_matches: dict[str, MatchKind] = {}
    if country is not None:
        for item in _country_code_matches(resolver.countries, country):
            alpha_2 = item._fields["alpha_2"]
            country_matches.setdefault(alpha_2, MatchKind.EXACT_CODE)
        if not country_matches:
            for item, kind in _country_name_matches(
                resolver.countries, country, resolver
            ):
                alpha_2 = item._fields["alpha_2"]
                if alpha_2 not in country_matches:
                    country_matches[alpha_2] = kind
        if not country_matches:
            saw_invalid = True
            conflicts.append(
                Conflict(
                    level="country",
                    reason="no approved country code or name matched",
                    fields=dict(fields),
                )
            )

    # -- admin1 ----------------------------------------------------------
    admin1_candidates: dict[str, tuple[Any, MatchKind]] = {}
    if admin1 is not None:
        admin1_candidates, conflict = _first_level_candidates(
            resolver, admin1, country_matches, fields
        )
        if conflict is not None:
            saw_invalid = True
            conflicts.append(conflict)

    # -- admin2 ----------------------------------------------------------
    admin2_candidates: dict[str, tuple[Any, MatchKind]] = {}
    if admin2 is not None:
        admin2_candidates, conflict = _second_level_candidates(
            resolver,
            admin2,
            country_matches,
            admin1_candidates,
            fields,
        )
        if conflict is not None:
            saw_invalid = True
            conflicts.append(conflict)

    chains: list[AddressChain] = []
    if not saw_invalid:
        chains = _build_chains(
            resolver,
            country_matches=country_matches,
            admin1_candidates=admin1_candidates,
            admin2_candidates=admin2_candidates,
            country_given=country is not None,
            admin1_given=admin1 is not None,
            admin2_given=admin2 is not None,
        )
        if not chains:
            conflicts.append(
                Conflict(
                    level=None,
                    reason=(
                        "no walkable parent-child chain satisfies every "
                        "supplied field"
                    ),
                    fields=dict(fields),
                    codes=_valid_codes(
                        country_matches,
                        admin1_candidates,
                        admin2_candidates,
                    ),
                )
            )

    # Never hide a field just because another field already failed.  Report
    # the valid codes that were found for the remaining fields alongside the
    # conflicting literal.
    valid = _valid_codes(country_matches, admin1_candidates, admin2_candidates)
    for conflict in conflicts:
        for key, value in valid.items():
            conflict.codes.setdefault(key, value)

    best: list[AddressChain] = []
    if chains:
        chains.sort(key=_sort_key)
        top = max(chain.score() for chain in chains)
        best = [chain for chain in chains if chain.score() == top]

    return AddressResolution(
        country=country,
        admin1=admin1,
        admin2=admin2,
        candidates=chains,
        chains=best,
        conflicts=conflicts,
    )


def _first_level_candidates(
    resolver: AddressResolver,
    literal: str,
    country_matches: Mapping[str, MatchKind],
    fields: Mapping[str, str | None],
) -> tuple[dict[str, tuple[Any, MatchKind]], Conflict | None]:
    exact = _subdivision_code_matches(resolver.subdivisions, literal)
    if exact:
        match = exact[0]
        if _parent_code(match) is not None:
            return {}, Conflict(
                level="admin1",
                reason=(
                    "exact subdivision code is not a first-level subdivision"
                ),
                fields=dict(fields),
                codes={"admin1": literal, "admin1_level": "subordinate"},
            )
        if country_matches and _country_code_of(match) not in country_matches:
            return {}, Conflict(
                level="admin1",
                reason=(
                    "exact first-level subdivision code is incompatible "
                    "with the known country"
                ),
                fields=dict(fields),
                codes={
                    "country": fields.get("country") or "",
                    "admin1": literal,
                    "admin1_country": _country_code_of(match),
                },
            )
        return {_code_of(match): (match, MatchKind.EXACT_CODE)}, None

    matches = _subdivision_name_matches(
        resolver.subdivisions,
        literal,
        lambda sub: _parent_code(sub) is None,
        resolver,
    )
    result: dict[str, tuple[Any, MatchKind]] = {}
    for item, kind in matches:
        if country_matches and _country_code_of(item) not in country_matches:
            continue
        result.setdefault(_code_of(item), (item, kind))
    if not result:
        return {}, Conflict(
            level="admin1",
            reason="no approved first-level subdivision matched",
            fields=dict(fields),
            codes={"country": fields.get("country") or ""},
        )
    return result, None


def _second_level_candidates(
    resolver: AddressResolver,
    literal: str,
    country_matches: Mapping[str, MatchKind],
    admin1_candidates: Mapping[str, tuple[Any, MatchKind]],
    fields: Mapping[str, str | None],
) -> tuple[dict[str, tuple[Any, MatchKind]], Conflict | None]:
    exact = _subdivision_code_matches(resolver.subdivisions, literal)
    if exact:
        match = exact[0]
        if _parent_code(match) is None:
            return {}, Conflict(
                level="admin2",
                reason=("exact subdivision code is not a subordinate locality"),
                fields=dict(fields),
                codes={"admin2": literal, "admin2_level": "first-level"},
            )
        problems = []
        if country_matches and _country_code_of(match) not in country_matches:
            problems.append("country")
        if admin1_candidates and not any(
            root_code in _path_codes(resolver, match)
            for root_code in admin1_candidates
        ):
            problems.append("admin1")
        if problems:
            return {}, Conflict(
                level="admin2",
                reason=(
                    "exact subdivision code is incompatible with the "
                    "known " + " and ".join(problems)
                ),
                fields=dict(fields),
                codes={
                    "country": fields.get("country") or "",
                    "admin1": fields.get("admin1") or "",
                    "admin2": literal,
                    "admin2_country": _country_code_of(match),
                },
            )
        return {_code_of(match): (match, MatchKind.EXACT_CODE)}, None

    matches = _subdivision_name_matches(
        resolver.subdivisions,
        literal,
        lambda sub: _parent_code(sub) is not None,
        resolver,
    )
    result: dict[str, tuple[Any, MatchKind]] = {}
    for item, kind in matches:
        if country_matches and _country_code_of(item) not in country_matches:
            continue
        if admin1_candidates and not any(
            root_code in _path_codes(resolver, item)
            for root_code in admin1_candidates
        ):
            continue
        result.setdefault(_code_of(item), (item, kind))
    if not result:
        return {}, Conflict(
            level="admin2",
            reason="no approved subordinate locality matched",
            fields=dict(fields),
            codes={
                "country": fields.get("country") or "",
                "admin1": fields.get("admin1") or "",
            },
        )
    return result, None


def _build_chains(
    resolver: AddressResolver,
    country_matches: Mapping[str, MatchKind],
    admin1_candidates: Mapping[str, tuple[Any, MatchKind]],
    admin2_candidates: Mapping[str, tuple[Any, MatchKind]],
    country_given: bool,
    admin1_given: bool,
    admin2_given: bool,
) -> list[AddressChain]:
    if not admin1_given and not admin2_given:
        # A country-only row: every approved country interpretation is a
        # real chain (an empty subdivision path).
        return [
            AddressChain(
                country_code=country_code,
                country=resolver._country_for(country_code),
                subdivisions=(),
                matches={"country": kind},
            )
            for country_code, kind in country_matches.items()
        ]

    if admin2_given:
        terminals: list[tuple[Any, MatchKind]] = list(
            admin2_candidates.values()
        )
    else:
        terminals = list(admin1_candidates.values())

    chains: list[AddressChain] = []
    seen: set[tuple[str, tuple[str, ...]]] = set()

    for terminal, terminal_kind in terminals:
        path = resolver.path(terminal)
        # Every node must belong to the terminal's country.
        if any(
            _country_code_of(node) != _country_code_of(terminal)
            for node in path
        ):
            continue
        chain_country = _country_code_of(terminal)

        if country_given:
            if chain_country not in country_matches:
                continue
            country_kind = country_matches[chain_country]
        else:
            country_kind = None

        codes = tuple(_code_of(node) for node in path)

        if admin1_given:
            if not path:
                continue
            root_code = codes[0]
            if root_code not in admin1_candidates:
                continue
            admin1_kind = admin1_candidates[root_code][1]
        else:
            admin1_kind = None

        if admin2_given:
            if terminal is None or codes[-1] not in admin2_candidates:
                continue
            admin2_kind = admin2_candidates[codes[-1]][1]
        else:
            admin2_kind = None

        matches: dict[str, MatchKind] = {}
        if country_kind is not None:
            matches["country"] = country_kind
        if admin1_kind is not None:
            matches["admin1"] = admin1_kind
        if admin2_kind is not None:
            matches["admin2"] = admin2_kind

        key = (chain_country, codes)
        if key in seen:
            continue
        seen.add(key)

        chains.append(
            AddressChain(
                country_code=chain_country,
                country=resolver._country_for(chain_country),
                subdivisions=path,
                matches=matches,
            )
        )

    return chains


# ---------------------------------------------------------------------------
# Row helpers / module-level convenience API
# ---------------------------------------------------------------------------


def _field_value(row: Any, names: Sequence[str]) -> str | None:
    for name in names:
        if isinstance(row, Mapping):
            if name in row and row[name] is not None:
                return str(row[name])
        else:
            value = getattr(row, name, None)
            if value is not None:
                return str(value)
    return None


def _coerce_row(
    row: Any,
) -> tuple[str | None, str | None, str | None]:
    if isinstance(row, (tuple, list)):
        if len(row) == 3:
            return row[0], row[1], row[2]
        if len(row) == 2:
            return row[0], row[1], None
        if len(row) == 1:
            return row[0], None, None
        raise ValueError("row sequence must have 1 to 3 items")
    return (
        _field_value(row, _FIELD_KEYS["country"]),
        _field_value(row, _FIELD_KEYS["admin1"]),
        _field_value(row, _FIELD_KEYS["admin2"]),
    )


@dataclass
class AddressRow:
    country: str | None = None
    admin1: str | None = None
    admin2: str | None = None


_DEFAULT_RESOLVER = AddressResolver()


def resolve_address(
    country: str | None = None,
    admin1: str | None = None,
    admin2: str | None = None,
    *,
    admin_1: str | None = None,
    admin_2: str | None = None,
    state: str | None = None,
    city: str | None = None,
    row: Any = None,
) -> AddressResolution:
    """Resolve one structured address row using the live databases."""

    return _DEFAULT_RESOLVER.resolve(
        country,
        admin1,
        admin2,
        admin_1=admin_1,
        admin_2=admin_2,
        state=state,
        city=city,
        row=row,
    )


resolve = resolve_address
lookup_address = resolve_address


def resolve_row(row: Any) -> AddressResolution:
    """Resolve a mapping / object / sequence with up to three fields."""

    return _DEFAULT_RESOLVER.resolve_row(row)


# ---------------------------------------------------------------------------
# Batch / delivery resolution
# ---------------------------------------------------------------------------


@dataclass
class RowOutcome:
    resolution: AddressResolution
    options: list[AddressChain] = field(default_factory=list)

    @property
    def unique(self) -> AddressChain | None:
        return self.options[0] if len(self.options) == 1 else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "resolution": self.resolution.to_dict(),
            "options": [chain.to_dict() for chain in self.options],
            "unique": (
                self.options[0].to_dict() if self.unique is not None else None
            ),
        }


@dataclass
class DeliveryResolution:
    """Result of resolving several delivery rows under constraints."""

    rows: list[RowOutcome] = field(default_factory=list)
    optimal_assignments: list[tuple[AddressChain, ...]] = field(
        default_factory=list
    )
    score: tuple[int, int, int, int] = (0, 0, 0, 0)
    conflicts: list[Conflict] = field(default_factory=list)

    @property
    def feasible(self) -> bool:
        return bool(self.optimal_assignments)

    @property
    def tied(self) -> bool:
        return len(self.optimal_assignments) > 1

    @property
    def row_options(self) -> list[list[AddressChain]]:
        return [outcome.options for outcome in self.rows]

    @property
    def unique_chains(self) -> list[AddressChain | None]:
        return [outcome.unique for outcome in self.rows]

    def to_dict(self) -> dict[str, Any]:
        return {
            "feasible": self.feasible,
            "score": list(self.score),
            "rows": [outcome.to_dict() for outcome in self.rows],
            "optimal_assignments": [
                [chain.to_dict() for chain in assignment]
                for assignment in self.optimal_assignments
            ],
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
        }

    def __repr__(self) -> str:
        return (
            "DeliveryResolution("
            f"feasible={self.feasible}, score={self.score}, "
            f"assignments={self.optimal_assignments!r}, "
            f"conflicts={self.conflicts!r})"
        )


def _normalise_groups(spec: Any, label: str) -> list[list[int]]:
    if spec is None:
        return []
    if isinstance(spec, Mapping):
        if label in spec:
            return _normalise_groups(spec[label], label)
        groups = []
        for key, value in spec.items():
            if isinstance(value, (list, tuple, set, frozenset)):
                if value and all(
                    isinstance(item, (list, tuple, set, frozenset))
                    for item in value
                ):
                    groups.extend(
                        [int(part) for part in item] for item in value
                    )
                else:
                    groups.append([int(item) for item in value])
            elif isinstance(value, int):
                groups.append([value])
            else:
                raise TypeError(
                    f"unsupported constraint value for {key!r}: {value!r}"
                )
        return [sorted(group) for group in groups if group]
    if isinstance(spec, int):
        return [[spec]]
    if isinstance(spec, str):
        return [[int(part) for part in spec.replace(",", " ").split()]]
    groups: list[list[int]] = []
    loose: list[int] = []
    for item in spec:
        if isinstance(item, int):
            loose.append(item)
        elif isinstance(item, (tuple, list, set, frozenset)):
            groups.append([int(value) for value in item])
        else:
            raise TypeError(f"unsupported constraint item: {item!r}")
    if loose:
        groups.append(loose)
    return [sorted(group) for group in groups if group]


def _constraints_ok(
    assignment: Mapping[int, AddressChain],
    same_groups: Sequence[Sequence[int]],
    distinct_groups: Sequence[Sequence[int]],
) -> bool:
    for group in same_groups:
        countries = {
            assignment[index].country_code
            for index in group
            if index in assignment
        }
        if len(countries) > 1:
            return False
    for group in distinct_groups:
        terminals = [
            assignment[index].terminal_code
            for index in group
            if index in assignment
        ]
        if len(terminals) != len(set(terminals)):
            return False
    return True


def _assignments(
    options: Sequence[Sequence[AddressChain]],
    same_groups: Sequence[Sequence[int]],
    distinct_groups: Sequence[Sequence[int]],
) -> list[tuple[AddressChain, ...]]:
    rows = list(range(len(options)))
    order = sorted(rows, key=lambda index: len(options[index]))
    results: list[tuple[AddressChain, ...]] = []

    def walk(position: int, assignment: dict[int, AddressChain]) -> None:
        if position == len(order):
            results.append(tuple(assignment[index] for index in rows))
            return
        index = order[position]
        for chain in options[index]:
            assignment[index] = chain
            if _constraints_ok(assignment, same_groups, distinct_groups):
                walk(position + 1, assignment)
        assignment.pop(index, None)

    walk(0, {})
    return results


def _assignment_score(
    assignment: Sequence[AddressChain],
) -> tuple[int, int, int, int]:
    counts: Counter[MatchKind] = Counter()
    for chain in assignment:
        counts.update(chain.matches.values())
    return tuple(counts[kind] for kind in _PRIORITY)  # type: ignore[return-value]


def _resolve_deliveries(
    resolver: AddressResolver,
    rows: Sequence[Any],
    same_country: Any = None,
    distinct_terminal: Any = None,
) -> DeliveryResolution:
    resolved = [resolver.resolve_row(row) for row in rows]
    same_groups = _normalise_groups(same_country, "same_country")
    distinct_groups = _normalise_groups(distinct_terminal, "distinct_terminal")

    conflicts: list[Conflict] = []
    for index, resolution in enumerate(resolved):
        for conflict in resolution.conflicts:
            conflicts.append(
                Conflict(
                    level=conflict.level,
                    reason=conflict.reason,
                    fields=conflict.fields,
                    codes=conflict.codes,
                    rows=(index,),
                )
            )

    options = [resolution.candidates for resolution in resolved]
    if any(not value for value in options):
        conflicts.append(
            Conflict(
                level=None,
                reason="at least one delivery row has no feasible chain",
                fields={
                    f"row{index}_{name}": value
                    for index, row in enumerate(rows)
                    for name, value in zip(
                        ("country", "admin1", "admin2"), _coerce_row(row)
                    )
                },
                codes={
                    f"row{index}_candidates": ",".join(
                        chain.terminal_code for chain in resolution.candidates
                    )
                    for index, resolution in enumerate(resolved)
                },
                rows=tuple(range(len(resolved))),
            )
        )
        return DeliveryResolution(
            rows=[RowOutcome(resolution=resolution) for resolution in resolved],
            conflicts=conflicts,
        )

    assignments = _assignments(options, same_groups, distinct_groups)
    if not assignments:
        conflicts.extend(
            _batch_conflicts(resolved, same_groups, distinct_groups)
        )
        return DeliveryResolution(
            rows=[RowOutcome(resolution=resolution) for resolution in resolved],
            conflicts=conflicts,
        )

    scores = [_assignment_score(item) for item in assignments]
    best_score = max(scores)
    optimal = [
        assignment
        for assignment, score in zip(assignments, scores)
        if score == best_score
    ]

    outcomes = []
    for index, resolution in enumerate(resolved):
        used = sorted(
            {assignment[index] for assignment in optimal},
            key=_sort_key,
        )
        outcomes.append(RowOutcome(resolution=resolution, options=used))

    return DeliveryResolution(
        rows=outcomes,
        optimal_assignments=optimal,
        score=best_score,
        conflicts=conflicts,
    )


def _batch_conflicts(
    resolved: Sequence[AddressResolution],
    same_groups: Sequence[Sequence[int]],
    distinct_groups: Sequence[Sequence[int]],
) -> list[Conflict]:
    conflicts: list[Conflict] = []

    def fields_for() -> dict[str, str | None]:
        result: dict[str, str | None] = {}
        for index, resolution in enumerate(resolved):
            result[f"row{index}_country"] = resolution.country
            result[f"row{index}_admin1"] = resolution.admin1
            result[f"row{index}_admin2"] = resolution.admin2
        return result

    def codes_for() -> dict[str, str]:
        return {
            f"row{index}_countries": ",".join(
                sorted({chain.country_code for chain in resolution.candidates})
            )
            for index, resolution in enumerate(resolved)
        } | {
            f"row{index}_terminals": ",".join(
                sorted({chain.terminal_code for chain in resolution.candidates})
            )
            for index, resolution in enumerate(resolved)
        }

    for group in same_groups:
        common: set[str] | None = None
        for index in group:
            countries = {
                chain.country_code for chain in resolved[index].candidates
            }
            common = countries if common is None else common & countries
        if not common:
            conflicts.append(
                Conflict(
                    level="same_country",
                    reason=(
                        "rows must share a country but have no common "
                        "feasible country"
                    ),
                    fields=fields_for(),
                    codes=codes_for(),
                    rows=tuple(group),
                )
            )

    for group in distinct_groups:
        terminal_sets = [
            {chain.terminal_code for chain in resolved[index].candidates}
            for index in group
        ]
        if not _has_transversal(terminal_sets):
            conflicts.append(
                Conflict(
                    level="distinct_terminal",
                    reason=(
                        "rows must have distinct terminal subdivisions "
                        "but the feasible terminal codes overlap"
                    ),
                    fields=fields_for(),
                    codes=codes_for(),
                    rows=tuple(group),
                )
            )

    if not conflicts:
        conflicts.append(
            Conflict(
                level=None,
                reason=(
                    "no combination of row chains satisfies the declared "
                    "same-country and distinct-terminal constraints"
                ),
                fields=fields_for(),
                codes=codes_for(),
                rows=tuple(range(len(resolved))),
            )
        )
    return conflicts


def _has_transversal(sets: Sequence[set[str]]) -> bool:
    """Whether ``sets`` admits a selection of pairwise distinct values."""

    matched: dict[str, int] = {}

    def augment(index: int, visited: set[str]) -> bool:
        for value in sets[index]:
            if value in visited:
                continue
            visited.add(value)
            if value not in matched or augment(matched[value], visited):
                matched[value] = index
                return True
        return False

    for index in range(len(sets)):
        if not augment(index, set()):
            return False
    return True


def resolve_deliveries(
    rows: Sequence[Any],
    same_country: Any = None,
    distinct_terminal: Any = None,
) -> DeliveryResolution:
    """Resolve several delivery rows under receiving-table constraints."""

    return _DEFAULT_RESOLVER.resolve_deliveries(
        rows, same_country, distinct_terminal
    )


resolve_batch = resolve_deliveries
resolve_delivery_rows = resolve_deliveries
