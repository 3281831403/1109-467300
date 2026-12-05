# Copyright (c) 2026. Offline diagnostic toolkit for page-billing audits.
"""Bounding engine.

At every report instant the engine enumerates the *worlds* (page-sharing
registrations) that all co-valid attestations allow at that same real moment.
A world fixes, per registered mapping, the group processes that hold its
physical page and the number of outside holders (one or two, per the
archive's declared range).

All share arithmetic is exact rational arithmetic: an observed per-mapping
PSS of ``1/N`` pages on one shared page forces exactly ``N`` holders. That
inverse-PSS relation is the page relation a bound can cite as a raw-sample
witness, instead of a bound produced purely by share rounding.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from dataclasses import field
from fractions import Fraction

from .lifecycle import LifecycleLedger
from .lifecycle import STABLE
from .schema import AuditInput
from .schema import Window


TOL = Fraction(1, 10**9)


@dataclass(frozen=True)
class MappingState:
    """One feasible state of one registered physical page at one instant."""

    key: str
    mapping: str
    holders: frozenset[str]
    total_holders: int
    branch: str = "observed"  # or "reclaim" / "new_page"

    @property
    def outsiders(self) -> int:
        return self.total_holders - len(self.holders)

    def group_share(self) -> Fraction:
        if not self.holders:
            return Fraction(0)
        return Fraction(len(self.holders), self.total_holders)


@dataclass
class World:
    instant: float
    states: dict[str, MappingState]
    alive: frozenset[str]
    branch_notes: dict[str, str] = field(default_factory=dict)

    def physical_pages(self) -> int:
        return sum(1 for state in self.states.values() if state.holders)

    def billed_share(self) -> Fraction:
        return sum(
            state.group_share() for state in self.states.values()
        )


@dataclass
class Bound:
    low: int
    high: int
    billed_low: Fraction
    billed_high: Fraction
    witnesses: list[str]
    rounding_only: bool
    branch_spread: dict[str, tuple[int, int]]
    feasible: bool
    has_evidence: bool


def round_share(value: Fraction, mode: str) -> int:
    if mode in ("floor", "none"):
        return value.numerator // value.denominator
    if mode == "ceil":
        return -((-value.numerator) // value.denominator)
    if mode == "half-up":
        whole = value.numerator // value.denominator
        if (value.numerator % value.denominator) * 2 >= value.denominator:
            return whole + 1
        return whole
    raise ValueError(f"unknown rounding mode {mode!r}")


class AuditEngine:
    def __init__(self, archive: AuditInput, ledger: LifecycleLedger | None = None):
        self.archive = archive
        self.ledger = ledger or LifecycleLedger.build(archive)

    # ------------------------------------------------------------------ #
    # Constraint gathering at one instant
    # ------------------------------------------------------------------ #
    def _alive(self, instant: float) -> frozenset[str]:
        return frozenset(
            proc.key
            for proc in self.archive.processes
            if proc.key in self.archive.group
            and proc.lifetime.contains(instant)
        )

    def _constraints_at(self, instant: float) -> dict[tuple[str, str], dict]:
        constraints: dict[tuple[str, str], dict] = {}
        for att in self.ledger.attestations_at(instant):
            slot = constraints.setdefault(
                (att.process, att.mapping),
                {"pss": [], "uss": [], "rounded": [], "samples": set()},
            )
            slot["samples"].add(att.sample_id)
            if "pss_pages" in att.counters:
                slot["pss"].append(
                    Fraction(att.counters["pss_pages"]).limit_denominator()
                )
            if "uss_pages" in att.counters and att.counters["uss_pages"]:
                slot["uss"].append(
                    Fraction(att.counters["uss_pages"]).limit_denominator()
                )
            if "page_rounded_pages" in att.counters:
                slot["rounded"].append(int(att.counters["page_rounded_pages"]))
        return constraints

    # ------------------------------------------------------------------ #
    # World enumeration
    # ------------------------------------------------------------------ #
    def worlds_at(self, instant: float) -> list[World]:
        alive = self._alive(instant)
        constraints = self._constraints_at(instant)
        entries: dict[str, dict] = {}
        for (process, mapping), slot in constraints.items():
            entry = entries.setdefault(
                mapping,
                {"holders": set(), "pss": [], "uss": [], "rounded": set()},
            )
            if process in alive:
                entry["holders"].add(process)
            entry["pss"].extend(slot["pss"])
            entry["uss"].extend(slot["uss"])
            entry["rounded"].update(slot["rounded"])

        options: dict[str, list[MappingState]] = {}
        for mapping, entry in entries.items():
            kind = self.archive.mapping_map[mapping].kind
            if kind == "private":
                # Each holder of a private mapping owns a distinct physical page.
                for process in sorted(entry["holders"]):
                    key = f"{mapping}@{process}"
                    options[key] = [
                        MappingState(
                            key, mapping, frozenset({process}), 1
                        )
                    ]
            else:
                options[mapping] = self._shared_options(mapping, entry)

        worlds: list[World] = []
        names = list(options)
        for combo in itertools.product(*(options[name] for name in names)):
            states = dict(zip(names, combo))
            if not self._registration_consistent(states, constraints):
                continue
            notes = {
                state.key: state.branch
                for state in states.values()
                if state.branch != "observed"
            }
            worlds.append(World(instant, states, alive, notes))
        if not worlds:
            return [World(instant, {}, alive)]
        return worlds

    def _shared_options(self, mapping: str, entry: dict) -> list[MappingState]:
        holders = frozenset(entry["holders"])
        emin = self.archive.external_sharers_min
        emax = self.archive.external_sharers_max
        prior_totals = {
            len(holders) + outsiders
            for outsiders in range(emin, emax + 1)
        }
        # Exact inverse PSS: a unit fraction 1/N pins the holder count.
        # Hard evidence overrides the declared outsider-range prior.
        pinned_totals = {
            value.denominator
            for value in entry["pss"]
            if value.numerator == 1
        }

        options: list[MappingState] = []
        rounded_only = bool(entry["rounded"]) and not entry["pss"]
        if rounded_only:
            # Page-precision archive: the rounded counter cannot separate
            # "shared mapping reclaimed" from "a whole new page appeared".
            options.append(
                MappingState(mapping, mapping, frozenset(), 0, "reclaim")
            )
        for total in sorted(prior_totals | pinned_totals):
            if not holders:
                if not rounded_only:
                    options.append(
                        MappingState(mapping, mapping, frozenset(), 0)
                    )
                continue
            in_prior = emin <= total - len(holders) <= emax
            if total >= len(holders) and total >= 1 and (
                in_prior or total in pinned_totals
            ):
                branch = "new_page" if rounded_only else "observed"
                options.append(
                    MappingState(mapping, mapping, holders, total, branch)
                )
        unique: dict[tuple, MappingState] = {}
        for state in options:
            unique.setdefault(
                (state.holders, state.total_holders, state.branch), state
            )
        return list(unique.values())

    def _registration_consistent(
        self,
        states: dict[str, MappingState],
        constraints: dict[tuple[str, str], dict],
    ) -> bool:
        # One registration must satisfy every holder's reading at once.
        for (process, mapping), slot in constraints.items():
            state = next(
                (item for item in states.values() if item.mapping == mapping
                 and process in item.holders),
                None,
            )
            if state is None:
                # PSS/USS prove a live holder and therefore contradict the
                # reclaim branch. A page-rounded counter alone does not: the
                # archive explicitly allows "being reclaimed" as one reading.
                if slot["pss"] or slot["uss"]:
                    return False
                continue
            for value in slot["pss"]:
                if abs(Fraction(1, state.total_holders) - value) > TOL:
                    return False
            for value in slot["uss"]:
                if value > 0 and state.total_holders != 1:
                    return False
        return True

    # ------------------------------------------------------------------ #
    # Bounds and verdicts
    # ------------------------------------------------------------------ #
    def bound_at(self, instant: float) -> Bound:
        worlds = self.worlds_at(instant)
        has_evidence = self._has_evidence(instant)
        feasible = [w for w in worlds if w.states or not has_evidence]
        if not feasible:
            return Bound(
                0, 0, Fraction(0), Fraction(0), [], True, {}, False, False
            )
        physical = [w.physical_pages() for w in feasible]
        billed = [w.billed_share() for w in feasible]
        witnesses = self._witnesses(instant)
        return Bound(
            low=min(physical),
            high=max(physical),
            billed_low=min(billed),
            billed_high=max(billed),
            witnesses=witnesses,
            rounding_only=has_evidence and not witnesses,
            branch_spread=self._branch_spread(feasible),
            feasible=True,
            has_evidence=has_evidence,
        )

    def _has_evidence(self, instant: float) -> bool:
        return bool(self.ledger.attestations_at(instant))

    def _witnesses(self, instant: float) -> list[str]:
        witnesses = []
        for att in self.ledger.attestations_at(instant):
            value = att.counters.get("pss_pages")
            if value is None:
                continue
            fraction = Fraction(value).limit_denominator()
            if fraction.numerator == 1 and fraction.denominator > 1:
                tag = "stable" if att.strength == STABLE else "instant"
                witnesses.append(
                    f"{att.sample_id} [{tag}]: {att.process}/{att.mapping} "
                    f"PSS=1/{fraction.denominator} -> exactly "
                    f"{fraction.denominator} holders of one physical page"
                )
        return sorted(set(witnesses))

    def _branch_spread(self, worlds: list[World]) -> dict[str, tuple[int, int]]:
        spread: dict[str, list[int]] = {}
        for world in worlds:
            pages = world.physical_pages()
            for branch in world.branch_notes.values():
                bucket = spread.setdefault(branch, [pages, pages])
                bucket[0] = min(bucket[0], pages)
                bucket[1] = max(bucket[1], pages)
        return {
            key: (values[0], values[1]) for key, values in spread.items()
        }

    def overage_verdict(self, bound: Bound) -> str:
        quota = self.archive.quota_pages
        if quota is None or not bound.feasible:
            return "no-quota"
        if round_share(bound.billed_low, self.archive.share_rounding) > quota:
            return "definite-overage"
        if round_share(bound.billed_high, self.archive.share_rounding) <= quota:
            return "definite-within-quota"
        return "uncertain"

    # ------------------------------------------------------------------ #
    # Segment-wide bounds (the covering attestation set is constant inside
    # each elementary segment, so its midpoint represents the whole slice)
    # ------------------------------------------------------------------ #
    def segment_bounds(self) -> list[dict]:
        rows = []
        for left, right in self.ledger.segments():
            midpoint = (left + right) / 2
            bound = self.bound_at(midpoint)
            rows.append(
                {
                    "window": Window(left, right),
                    "bound": bound,
                    "verdict": self.overage_verdict(bound),
                }
            )
        return rows
