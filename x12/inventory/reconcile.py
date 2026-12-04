"""Constraint reconciliation for packaging quantities.

Given approved carton specifications, tickets, signed group aggregates,
cancellations and packaging switches, the reconciler keeps every assignment of
carton specifications to ticket keys that is still consistent.  A value is
reported only when it is identical across every surviving assignment.

Rules enforced here:

* Each ``(factory, item, version)`` key picks one carton specification shared by
  every ticket with that key ("co-versioned").
* Several approved specifications per version stay as candidates; evidence filters
  them.  Only the keys touched by the evidence are considered, never a whole
  batch.
* An :class:`AggregateObservation` constrains the sum of its members and never
  supplies a per-ticket count.  Assignments that hit the signed total by
  swapping values between factories all survive.
* A :class:`QuantityVoid` cancels one ticket's separately signed count.  The
  ticket's packaging quantity still participates in its group total, so a value
  jointly implied by that total is reportable.
* A signed switch offers one or two approved placements.  Each placement is
  solved separately, so "switch before" and "switch after" both remain
  replayable when both are approved.

All reported values trace back to parsed X12 segments: control numbers, segment
ids, segment positions and the raw element list are carried through untouched.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from typing import Iterable, Mapping, Sequence

from x12.inventory.evidence import AggregateObservation, QuantityVoid, Ticket
from x12.inventory.packing import ApprovedPackaging, CartonSpec, PackagingKey
from x12.inventory.switch import PackagingSwitch

Assignment = Mapping[PackagingKey, CartonSpec]


class ReconciliationError(ValueError):
    """Raised when input evidence cannot be reconciled."""


@dataclass(frozen=True)
class TicketAnswer:
    """Projected outcome for one ticket.

    ``version``, ``spec`` and ``pieces`` are ``None`` when they differ between
    surviving assignments.  A voided ticket shows its packaging quantity for
    audit but makes no per-ticket signed-count claim of its own.
    """

    ticket: Ticket
    version: str | None
    spec: CartonSpec | None
    quantity_pieces: int | None
    voided: bool = False
    evidence: tuple[str, ...] = ()

    @property
    def ticket_id(self) -> str:
        return self.ticket.ticket_id

    @property
    def pieces(self) -> int | None:
        """Substantiated per-ticket count, if one exists."""

        return self.quantity_pieces

    @property
    def resolved(self) -> bool:
        """True when version, spec and count are pinned by evidence."""

        return (
            self.version is not None
            and self.spec is not None
            and self.quantity_pieces is not None
        )

    def to_dict(self) -> dict:
        return {
            "ticket_id": self.ticket_id,
            "version": self.version,
            "spec": self.spec.to_dict() if self.spec else None,
            "quantity": self.ticket.quantity.to_dict(),
            "quantity_pieces": self.quantity_pieces,
            "pieces": self.pieces,
            "voided": self.voided,
            "resolved": self.resolved,
            "evidence": list(self.evidence),
            "group": self.ticket.group,
            "source": self.ticket.source.to_dict() if self.ticket.source else None,
        }


@dataclass(frozen=True)
class GroupAnswer:
    """Projected outcome for one signed settlement group.

    ``member_pieces`` holds a value only when every surviving assignment gives
    that member the same count.  ``outcomes`` keeps the distinct replayable
    member tuples, so a settled pair such as ``(20, 24)`` / ``(24, 20)`` is not
    collapsed into a per-member figure that would contradict the signed total.
    """

    group: str
    factory: str | None
    item: str | None
    pieces: int
    ticket_ids: tuple[str, ...]
    member_pieces: tuple[int | None, ...]
    outcomes: tuple[tuple[int | None, ...], ...] = ()

    @property
    def confirmed(self) -> bool:
        """True when the signed total is reached in every surviving assignment."""

        return bool(self.outcomes) and all(
            None not in outcome
            and sum(piece for piece in outcome if piece is not None) == self.pieces
            for outcome in self.outcomes
        )

    def ticket_pieces(self, ticket_id: str) -> int | None:
        try:
            return self.member_pieces[self.ticket_ids.index(ticket_id)]
        except ValueError:
            return None

    def to_dict(self) -> dict:
        return {
            "group": self.group,
            "factory": self.factory,
            "item": self.item,
            "pieces": self.pieces,
            "ticket_ids": list(self.ticket_ids),
            "member_pieces": list(self.member_pieces),
            "outcomes": [list(outcome) for outcome in self.outcomes],
            "confirmed": self.confirmed,
        }


@dataclass(frozen=True)
class Scenario:
    """One surviving switch placement and carton-spec assignment."""

    placement: bool | None
    tickets: tuple[Ticket, ...]
    assignment: tuple[tuple[PackagingKey, CartonSpec], ...]

    def spec_for(self, key: PackagingKey) -> CartonSpec | None:
        for candidate, spec in self.assignment:
            if candidate == key:
                return spec
        return None

    def ticket_for(self, ticket_id: str) -> Ticket | None:
        for ticket in self.tickets:
            if ticket.ticket_id == ticket_id:
                return ticket
        return None

    def match(
        self, ticket_id: str, factory: str, item: str
    ) -> Ticket | None:
        """Find the ticket variant for an id inside its factory/item stream."""

        for ticket in self.tickets:
            if (
                ticket.ticket_id == ticket_id
                and ticket.factory == factory
                and ticket.item == item
            ):
                return ticket
        return None

    def pieces(self, ticket_id: str, factory: str = "", item: str = "") -> int | None:
        ticket = self.match(ticket_id, factory, item) or self.ticket_for(ticket_id)
        if ticket is None:
            return None
        spec = self.spec_for(ticket.key)
        if spec is None:
            return None
        return ticket.quantity.as_pieces(spec)

    def version(self, ticket_id: str, factory: str = "", item: str = "") -> str | None:
        ticket = self.match(ticket_id, factory, item) or self.ticket_for(ticket_id)
        return ticket.version if ticket else None

    def to_dict(self) -> dict:
        return {
            "placement": (
                None
                if self.placement is None
                else "boundary_inclusive"
                if self.placement
                else "boundary_exclusive"
            ),
            "specs": {
                "|".join(key): spec.to_dict() for key, spec in self.assignment
            },
            "tickets": [ticket.to_dict() for ticket in self.tickets],
        }


@dataclass(frozen=True)
class Resolution:
    """Reconciled result for one evidence component."""

    tickets: tuple[TicketAnswer, ...] = ()
    groups: tuple[GroupAnswer, ...] = ()
    scenarios: tuple[Scenario, ...] = ()
    constraints: tuple[str, ...] = ()

    @property
    def assignments(self) -> int:
        """Number of surviving scenario assignments."""

        return len(self.scenarios)

    @property
    def confirmed(self) -> bool:
        return bool(self.tickets) and all(
            ticket.pieces is not None for ticket in self.tickets
        )

    def ticket(self, ticket_id: str) -> TicketAnswer | None:
        for ticket in self.tickets:
            if ticket.ticket_id == ticket_id:
                return ticket
        return None

    def group(self, group: str) -> GroupAnswer | None:
        for answer in self.groups:
            if answer.group == group:
                return answer
        return None

    def scenarios_with(self, ticket_id: str, pieces: int) -> tuple[Scenario, ...]:
        """Scenarios in which a ticket substantiates the given piece count."""

        return tuple(
            scenario
            for scenario in self.scenarios
            if scenario.pieces(ticket_id) == pieces
        )

    def to_dict(self) -> dict:
        return {
            "tickets": [ticket.to_dict() for ticket in self.tickets],
            "groups": [group.to_dict() for group in self.groups],
            "scenarios": [scenario.to_dict() for scenario in self.scenarios],
            "constraints": list(self.constraints),
            "confirmed": self.confirmed,
        }


class Reconciler:
    """Reconcile ticket evidence against approved packaging."""

    def __init__(
        self,
        packaging: ApprovedPackaging,
        *,
        switches: Iterable[PackagingSwitch] = (),
        aggregates: Iterable[AggregateObservation] = (),
        voids: Iterable[QuantityVoid] = (),
    ) -> None:
        if not isinstance(packaging, ApprovedPackaging):
            raise TypeError("packaging must be an ApprovedPackaging")
        self.packaging = packaging
        self.switches = tuple(switches)
        self.aggregates = tuple(aggregates)
        self.voids = tuple(voids)

    # -- input normalization -------------------------------------------------

    def _voided_ids(self) -> set[str]:
        return {void.ticket_id for void in self.voids}

    def _switch_for(self, factory: str, item: str) -> PackagingSwitch | None:
        for switch in self.switches:
            if switch.key_prefix == (factory, item):
                return switch
        return None

    @staticmethod
    def _boundary_position(
        switch: PackagingSwitch, stream: Sequence[Ticket]
    ) -> int | None:
        for index, ticket in enumerate(stream):
            if ticket.ticket_id == switch.boundary_ticket:
                return index
        return None

    def _apply_switch(
        self, stream: Sequence[Ticket], switch: PackagingSwitch, placement: bool
    ) -> list[Ticket]:
        """Apply one approved switch placement to a factory/item stream."""

        boundary = self._boundary_position(switch, stream)
        if boundary is None:
            return list(stream)

        applied: list[Ticket] = []
        for index, ticket in enumerate(stream):
            version = switch.version_at(index, boundary, placement)
            if not self.packaging.specs(ticket.factory, ticket.item, version):
                raise ReconciliationError(
                    f"switch version {version!r} is not approved for "
                    f"{ticket.factory!r}/{ticket.item!r}"
                )
            applied.append(ticket.with_version(version))
        return applied

    @staticmethod
    def _streams(
        tickets: Sequence[Ticket],
    ) -> dict[tuple[str, str], list[Ticket]]:
        streams: dict[tuple[str, str], list[Ticket]] = {}
        for ticket in tickets:
            streams.setdefault((ticket.factory, ticket.item), []).append(ticket)
        return streams

    def _placed_components(
        self, tickets: Sequence[Ticket]
    ) -> list[tuple[bool | None, tuple[Ticket, ...]]]:
        """Ticket lists for each approved switch placement.

        A factory/item with a signed switch yields one list per approved
        placement.  Streams without a switch contribute a single unchanged list.
        Components across streams are combined so a group aggregate is evaluated
        as a whole.
        """

        streams = self._streams(tickets)
        variants: dict[tuple[str, str], list[tuple[bool | None, list[Ticket]]]] = {}
        for prefix, stream in streams.items():
            switch = self._switch_for(*prefix)
            boundary = (
                None if switch is None else self._boundary_position(switch, stream)
            )
            if switch is None or boundary is None:
                variants[prefix] = [(None, list(stream))]
                continue
            variants[prefix] = [
                (placement, self._apply_switch(stream, switch, placement))
                for placement in switch.placements
            ]

        prefixes = list(variants.keys())
        components: list[tuple[bool | None, tuple[Ticket, ...]]] = []
        for combination in product(*(variants[prefix] for prefix in prefixes)):
            placement: bool | None = next(
                (value for value, _ in combination if value is not None), None
            )
            merged: list[Ticket] = []
            for _, part in combination:
                merged.extend(part)
            components.append((placement, tuple(merged)))
        return components

    # -- solving -------------------------------------------------------------

    def _candidates(self, key: PackagingKey) -> tuple[CartonSpec, ...]:
        specs = self.packaging.specs(*key)
        if not specs:
            raise ReconciliationError(
                f"no approved carton spec for {key[0]!r}/{key[1]!r}/{key[2]!r}"
            )
        return specs

    def _assignment_consistent(
        self, assignment: Assignment, tickets: Sequence[Ticket], voided: set[str]
    ) -> bool:
        for ticket in tickets:
            pieces = ticket.quantity.as_pieces(assignment[ticket.key])
            if (
                ticket.observed_pieces is not None
                and ticket.ticket_id not in voided
                and ticket.observed_pieces != pieces
            ):
                return False

        for aggregate in self.aggregates:
            members = [ticket for ticket in tickets if aggregate.contains(ticket)]
            if not members:
                continue
            total = sum(
                ticket.quantity.as_pieces(assignment[ticket.key])
                for ticket in members
            )
            if total != aggregate.pieces:
                return False
        return True

    def _solve(
        self,
        placement: bool | None,
        component: Sequence[Ticket],
        voided: set[str],
    ) -> list[Scenario]:
        keys: dict[PackagingKey, None] = {}
        for ticket in component:
            keys.setdefault(ticket.key, None)
        candidate_lists = [self._candidates(key) for key in keys]
        scenarios: list[Scenario] = []
        for combination in product(*candidate_lists):
            assignment = dict(zip(keys.keys(), combination))
            if self._assignment_consistent(assignment, component, voided):
                scenarios.append(
                    Scenario(
                        placement,
                        tuple(component),
                        tuple(sorted(assignment.items())),
                    )
                )
        return scenarios

    # -- projection ----------------------------------------------------------

    def _project_ticket(
        self, ticket: Ticket, scenarios: Sequence[Scenario], voided: set[str]
    ) -> TicketAnswer:
        matching = [
            scenario.match(ticket.ticket_id, ticket.factory, ticket.item) or ticket
            for scenario in scenarios
        ]
        versions = {copy.version for copy in matching}
        specs = {
            scenario.spec_for(copy.key) for scenario, copy in zip(scenarios, matching)
        }
        pieces = {
            scenario.pieces(ticket.ticket_id, ticket.factory, ticket.item)
            for scenario in scenarios
        }
        pinned_version = next(iter(versions)) if len(versions) == 1 else None
        pinned_spec = (
            next(iter(specs)) if len(specs) == 1 and None not in specs else None
        )
        pinned_pieces = (
            next(iter(pieces)) if len(pieces) == 1 and None not in pieces else None
        )
        evidence: list[str] = []
        if ticket.source is not None:
            source = ticket.source
            evidence.append(
                f"{source.segment_id}[{source.segment_index}]"
                f"@{source.control_number or '-'}"
            )
        if ticket.ticket_id in voided:
            evidence.append("signed per-ticket count voided")
        if pinned_spec is None:
            evidence.append("carton spec not pinned")
        if pinned_version is None:
            evidence.append("version not pinned")
        return TicketAnswer(
            ticket=ticket,
            version=pinned_version,
            spec=pinned_spec,
            quantity_pieces=pinned_pieces,
            voided=ticket.ticket_id in voided,
            evidence=tuple(evidence),
        )

    def _project_group(
        self,
        aggregate: AggregateObservation,
        source: Sequence[Ticket],
        scenarios: Sequence[Scenario],
    ) -> GroupAnswer:
        members = [ticket for ticket in source if aggregate.contains(ticket)]
        member_pieces: list[int | None] = []
        for member in members:
            values = {
                scenario.pieces(member.ticket_id, member.factory, member.item)
                for scenario in scenarios
            }
            if len(values) == 1 and None not in values:
                member_pieces.append(next(iter(values)))
            else:
                member_pieces.append(None)

        outcomes: dict[tuple[int | None, ...], None] = {}
        for scenario in scenarios:
            outcome = tuple(
                scenario.pieces(member.ticket_id, member.factory, member.item)
                for member in members
            )
            outcomes.setdefault(outcome, None)

        return GroupAnswer(
            group=aggregate.group,
            factory=aggregate.factory,
            item=aggregate.item,
            pieces=aggregate.pieces,
            ticket_ids=tuple(member.ticket_id for member in members),
            member_pieces=tuple(member_pieces),
            outcomes=tuple(outcomes.keys()),
        )

    def reconcile(self, tickets: Iterable[Ticket]) -> Resolution:
        """Reconcile one evidence component and project confirmed values."""

        source = list(tickets)
        if not source:
            return Resolution()

        voided = self._voided_ids()
        all_scenarios: list[Scenario] = []
        for placement, component in self._placed_components(source):
            all_scenarios.extend(self._solve(placement, component, voided))

        if not all_scenarios:
            return Resolution(
                tickets=tuple(
                    self._project_ticket(ticket, (), voided) for ticket in source
                ),
                constraints=("no consistent carton spec assignment",),
            )

        answers = tuple(
            self._project_ticket(ticket, all_scenarios, voided) for ticket in source
        )
        groups = tuple(
            self._project_group(aggregate, source, all_scenarios)
            for aggregate in self.aggregates
            if any(aggregate.contains(ticket) for ticket in source)
        )
        unresolved = [
            f"ticket {answer.ticket_id!r}: carton spec not pinned"
            for answer in answers
            if answer.spec is None
        ]
        return Resolution(
            tickets=answers,
            groups=groups,
            scenarios=tuple(all_scenarios),
            constraints=tuple(unresolved),
        )

    def reconcile_groups(
        self, tickets: Iterable[Ticket], group: str | None = None
    ) -> dict[str, Resolution]:
        """Reconcile each settlement group as an independent component."""

        buckets: dict[str, list[Ticket]] = {}
        for ticket in tickets:
            if group is not None and ticket.group != group:
                continue
            buckets.setdefault(ticket.group or "", []).append(ticket)
        return {name: self.reconcile(members) for name, members in buckets.items()}

    def candidates_for(
        self, tickets: Iterable[Ticket]
    ) -> dict[PackagingKey, tuple[CartonSpec, ...]]:
        """Surviving carton specs per key for the supplied tickets only."""

        resolution = self.reconcile(tickets)
        found: dict[PackagingKey, set[CartonSpec]] = {}
        for answer in resolution.tickets:
            if answer.spec is None:
                continue
            found.setdefault(answer.ticket.key, set()).add(answer.spec)
        return {key: tuple(sorted(specs)) for key, specs in found.items()}
