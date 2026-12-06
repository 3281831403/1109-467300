"""
Pinned versus derived unit entries and cross-ledger signature audits.

A *pinned* (explicitly signed) entry keeps the scale factor and dimensions it
was signed with, even when the base unit of the current edition changes. A
*derived* entry follows the current edition: a prefixed unit is always the
prefix factor times its base unit.

Old ledgers only record how many of the entries on a given name list were
pinned. A name that appears in several ledgers must carry the same signature
everywhere, so the ledger constraints are solved jointly. A query is only
settled when its answer is identical under every feasible joint assignment;
otherwise the common assignments are returned so the query can be verified
later without enumerating whole unit tables.
"""

import math
from dataclasses import dataclass, field, replace
from itertools import chain

from unyt._unit_lookup_table import unit_prefixes
from unyt.dimensions import dimensionless
from unyt.exceptions import SymbolNotFoundError
from unyt.unit_object import Unit

PINNED = "pinned"
DERIVED = "derived"
FROZEN = "frozen"


@dataclass(frozen=True)
class PinnedEntry:
    """A unit entry signed explicitly with a fixed scale factor and dimensions.

    Parameters
    ----------
    symbol : str
        The full (possibly prefixed) unit symbol.
    base_value : float
        The signed scale factor to SI units with the signed dimensions.
    dimensions : sympy expression
        The signed dimensions of the entry.
    """

    symbol: str
    base_value: float
    dimensions: object


@dataclass(frozen=True)
class ResolvedEntry:
    """An entry resolved against one particular joint signature assignment."""

    symbol: str
    base_value: float
    dimensions: object
    kind: str

    @property
    def is_pinned(self):
        return self.kind in (PINNED, FROZEN)


@dataclass(frozen=True)
class Ledger:
    """An old ledger constraint.

    Exactly ``pinned_count`` of the symbols listed in ``entries`` were pinned
    when the ledger was signed.
    """

    entries: tuple
    pinned_count: int
    name: str = ""

    def __post_init__(self):
        object.__setattr__(self, "entries", tuple(self.entries))
        if not 0 <= self.pinned_count <= len(self.entries):
            raise ValueError(
                "ledger %r asks for %d pinned entries but only lists %d"
                % (self.name or "<unnamed>", self.pinned_count, len(self.entries))
            )


@dataclass(frozen=True)
class Verdict:
    """Result of a query evaluated over every feasible joint assignment.

    ``accepted`` is ``True`` or ``False`` only when every feasible assignment
    agrees; otherwise it is ``None`` and both ``supporting`` and
    ``contradicting`` carry the assignments behind the open question.
    """

    accepted: object
    supporting: tuple
    contradicting: tuple
    factors: tuple = field(default_factory=tuple)
    note: str = ""

    @property
    def indeterminate(self):
        return self.accepted is None

    @property
    def assignments(self):
        return self.supporting + self.contradicting


@dataclass(frozen=True)
class BatchVerdict:
    """Aggregated verdict for a batch of expressions against one target unit."""

    target_dimensions: object
    accepted: object
    symbols: tuple

    @property
    def indeterminate(self):
        return self.accepted is None


class UnitEdition:
    """One edition of a unit vocabulary.

    Parameters
    ----------
    bases : dict
        Mapping of base unit name to ``(base_value, dimensions)`` for the
        current edition.
    pins : list of PinnedEntry
        Entries that may be kept on their old signed definition.
    prefix_factors : dict
        Mapping of prefix symbol to factor. Defaults to the unyt SI prefixes.
    frozen : dict
        Mapping of symbol to ``(base_value, dimensions)`` for a historical
        vocabulary whose entries are fixed and must never change.
    """

    def __init__(self, bases=None, pins=None, prefix_factors=None, frozen=None):
        self.bases = dict(bases or {})
        self.pins = {entry.symbol: entry for entry in (pins or [])}
        self.prefix_factors = dict(
            prefix_factors
            if prefix_factors is not None
            else {k: v[0] for k, v in unit_prefixes.items()}
        )
        self.frozen = dict(frozen or {})

    def with_bases(self, **bases):
        """Return a copy of the edition with selected base units replaced."""
        new_bases = dict(self.bases)
        for symbol, definition in bases.items():
            base_value, dimensions = definition
            new_bases[symbol] = (float(base_value), dimensions)
        return UnitEdition(
            bases=new_bases,
            pins=list(self.pins.values()),
            prefix_factors=self.prefix_factors,
            frozen=self.frozen,
        )

    def _split_prefix(self, symbol):
        if symbol in self.bases:
            return "", symbol, 1.0
        for prefix in sorted(self.prefix_factors, key=len, reverse=True):
            root = symbol[len(prefix):]
            if symbol.startswith(prefix) and root in self.bases:
                return prefix, root, self.prefix_factors[prefix]
        raise SymbolNotFoundError(
            "The symbol '%s' does not exist in this edition." % symbol
        )

    def resolve(self, symbol, pinned_names=frozenset()):
        """Resolve a symbol under a given set of pinned names."""
        pinned_names = frozenset(pinned_names)
        if symbol in self.frozen:
            base_value, dimensions = self.frozen[symbol]
            return ResolvedEntry(symbol, float(base_value), dimensions, FROZEN)
        if symbol in pinned_names:
            if symbol not in self.pins:
                raise SymbolNotFoundError(
                    "No signed entry exists for the pinned symbol '%s'." % symbol
                )
            pin = self.pins[symbol]
            return ResolvedEntry(symbol, pin.base_value, pin.dimensions, PINNED)
        _, root, factor = self._split_prefix(symbol)
        base_value, dimensions = self.bases[root]
        return ResolvedEntry(symbol, factor * base_value, dimensions, DERIVED)


def edition_from_registry(registry):
    """Freeze a (possibly historical) unit registry into an edition.

    Every symbol present in the registry, including prefixed combinations that
    were looked up and cached earlier, is snapshotted. Later modifications of
    the registry cannot change queries made against the returned edition.
    """
    frozen = {
        symbol: (float(entry[0]), entry[1])
        for symbol, entry in registry.lut.items()
    }
    return UnitEdition(frozen=frozen)


class SignatureAudit:
    """Joint solver for the constraints carried by a set of ledgers."""

    def __init__(self, ledgers):
        self.ledgers = tuple(ledgers)
        self._assignments = None

    @property
    def names(self):
        return frozenset(chain.from_iterable(led.entries for led in self.ledgers))

    def feasible_assignments(self):
        """All feasible joint assignments, each a frozenset of pinned names."""
        if self._assignments is None:
            self._assignments = tuple(self._solve())
        return self._assignments

    def _solve(self):
        appearances = {name: 0 for name in self.names}
        for ledger in self.ledgers:
            for name in ledger.entries:
                appearances[name] += 1
        ordered = sorted(self.names, key=lambda name: (-appearances[name], name))

        assignments = []
        chosen = {}

        def partial_state_feasible():
            for ledger in self.ledgers:
                pinned = sum(
                    1 for name in ledger.entries if chosen.get(name) is True
                )
                undecided = sum(1 for name in ledger.entries if name not in chosen)
                if pinned > ledger.pinned_count:
                    return False
                if pinned + undecided < ledger.pinned_count:
                    return False
            return True

        def backtrack(index):
            if not partial_state_feasible():
                return
            if index == len(ordered):
                assignments.append(
                    frozenset(name for name in ordered if chosen[name])
                )
                return
            name = ordered[index]
            for is_pinned in (True, False):
                chosen[name] = is_pinned
                backtrack(index + 1)
            del chosen[name]

        backtrack(0)
        if not assignments:
            raise ValueError("the ledgers admit no consistent joint signature")
        return assignments


def product_entry(*entries):
    """Multiply resolved entries, combining scale factors and dimensions."""
    base_value = 1.0
    dimensions = dimensionless
    symbol_parts = []
    for entry in entries:
        base_value *= entry.base_value
        dimensions = dimensions * entry.dimensions
        symbol_parts.append(entry.symbol)
    return ResolvedEntry("*".join(symbol_parts), base_value, dimensions, DERIVED)


def _resolve_spec(edition, spec, assignment):
    """Resolve a symbol or a product of symbols (given as a tuple or list)."""
    if isinstance(spec, (tuple, list)):
        return product_entry(
            *(edition.resolve(part, assignment) for part in spec)
        )
    return edition.resolve(spec, assignment)


def _as_target_unit(target):
    if isinstance(target, Unit):
        return target
    return Unit(target)


def _verdict(evaluation):
    supporting = tuple(
        assignment for assignment, accepted in evaluation if accepted
    )
    contradicting = tuple(
        assignment for assignment, accepted in evaluation if not accepted
    )
    if supporting and contradicting:
        accepted = None
    else:
        accepted = bool(supporting)
    return Verdict(accepted, supporting, contradicting)


def check_ratio_and_dimension(edition, audit, spec, ratio, dimensions):
    """Check whether a scale factor and dimensions can coexist for a spec.

    The pair is accepted only if it matches the resolved entry under every
    feasible joint assignment. A bare numeric match never suffices: the
    dimensions must match as well.
    """
    ratio = float(ratio)
    evaluation = []
    for assignment in audit.feasible_assignments():
        entry = _resolve_spec(edition, spec, assignment)
        matches = (
            math.isclose(entry.base_value, ratio, rel_tol=1e-12, abs_tol=1e-12)
            and entry.dimensions == dimensions
        )
        evaluation.append((assignment, matches))
    verdict = _verdict(evaluation)
    if verdict.indeterminate:
        verdict = replace(
            verdict,
            note="the pair holds under some joint signatures but not all",
        )
    return verdict


def check_batch_conversion(edition, audit, specs, target):
    """Check whether every spec can be converted to the target unit.

    Conversion is accepted for an assignment only when the resolved
    dimensions equal the target dimensions, so equal bare numbers with
    different dimensions are never accepted.
    """
    target_unit = _as_target_unit(target)
    target_dimensions = target_unit.dimensions
    target_value = target_unit.base_value

    results = {}
    for spec in specs:
        label = spec if isinstance(spec, str) else tuple(spec)
        evaluation = []
        factors = []
        for assignment in audit.feasible_assignments():
            entry = _resolve_spec(edition, spec, assignment)
            convertible = entry.dimensions == target_dimensions
            evaluation.append((assignment, convertible))
            factor = entry.base_value / target_value if convertible else None
            factors.append((assignment, factor))
        verdict = _verdict(evaluation)
        results[label] = replace(
            verdict,
            factors=tuple(factors),
            note="target dimensions %r" % str(target_dimensions),
        )

    if all(verdict.accepted for verdict in results.values()):
        accepted = True
    elif any(verdict.accepted is False for verdict in results.values()):
        accepted = False
    else:
        accepted = None
    return BatchVerdict(target_dimensions, accepted, tuple(results.items()))


def settle(edition, audit, specs):
    """Split specs into settled entries and entries still pending review.

    A spec is settled when it resolves to the same scale factor and
    dimensions under every feasible joint assignment. Pending specs (the
    ones whose dimensions may still vary) are returned separately with one
    ``ResolvedEntry`` per assignment rather than being guessed.
    """
    settled = {}
    pending = {}
    for spec in specs:
        label = spec if isinstance(spec, str) else tuple(spec)
        resolutions = {
            _resolve_spec(edition, spec, assignment)
            for assignment in audit.feasible_assignments()
        }
        if len(resolutions) == 1:
            settled[label] = resolutions.pop()
        else:
            pending[label] = tuple(
                sorted(
                    resolutions,
                    key=lambda entry: (str(entry.dimensions), entry.base_value),
                )
            )
    return settled, pending


def adjudicate(audit, predicate):
    """Run a custom predicate over every feasible joint assignment."""
    evaluation = [
        (assignment, bool(predicate(assignment)))
        for assignment in audit.feasible_assignments()
    ]
    return _verdict(evaluation)
