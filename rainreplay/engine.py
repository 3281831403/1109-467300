"""Minute-stepped routing engine.

Semantics (from the task statement):

* water is injected at rain sources at ``rain_minute`` and travels along the
  frozen original edges, each edge carrying a D-infinity real flow proportion
  and a positive integer minute travel time;
* at a monitoring port, all fragments arriving in the same minute are ordered
  by the original source duty rank and accepted against the port's per-minute
  total capacity. The accepted part is signed at this port for the first time
  (a source fragment is recorded at exactly its first accepting port);
* the unaccepted remainder is split by the outgoing edge proportions and
  continues along the original outgoing edges;
* fragments reaching an ``outlet`` node have left the modeled graph and are the
  water that actually reaches the output chart;
* the simulation is deterministic and conserves volume.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Dict, List, Optional

from .model import Graph, SourceInput, clean_volume


@dataclasses.dataclass
class Signing:
    sign_id: str
    issuance: str
    minute: int
    port_id: str
    source_id: str
    duty_rank: int
    amount: float
    parcel_id: str
    lineage: List[str]
    capacity: float
    cap_used_before: float
    cap_used_after: float
    order: int

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class Handover:
    handover_id: str
    issuance: str
    edge_id: str
    from_node: str
    to_node: str
    source_id: str
    parcel_id: str
    parent_parcel_id: str
    lineage: List[str]
    volume: float
    proportion: float
    depart_minute: int
    travel_minutes: int
    arrive_minute: int
    order: int
    proportion_source: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class OutletReach:
    issuance: str
    minute: int
    outlet_id: str
    node_id: str
    source_id: str
    amount: float
    parcel_id: str
    lineage: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class SimulationResult:
    issuance: str
    label: str
    graph_hash: str
    horizon_minute: int
    events: List[Dict[str, Any]]
    signings: List[Signing]
    handovers: List[Handover]
    outlets: List[OutletReach]
    source_amounts: Dict[str, float]
    conservation: Dict[str, float]

    def signing_rows(self) -> List[Dict[str, Any]]:
        return [item.to_dict() for item in self.signings]

    def handover_rows(self) -> List[Dict[str, Any]]:
        return [item.to_dict() for item in self.handovers]

    def outlet_rows(self) -> List[Dict[str, Any]]:
        return [item.to_dict() for item in self.outlets]

    def snapshot(self) -> Dict[str, Any]:
        return {
            "issuance": self.issuance,
            "label": self.label,
            "graph_sha256": self.graph_hash,
            "horizon_minute": self.horizon_minute,
            "source_amounts": self.source_amounts,
            "conservation": self.conservation,
            "signings": self.signing_rows(),
            "handovers": self.handover_rows(),
            "outlets": self.outlet_rows(),
            "events": self.events,
        }


class _Parcel:
    __slots__ = ("parcel_id", "root_source", "duty_rank", "volume", "lineage", "seq")

    def __init__(self, parcel_id: str, root_source: str, duty_rank: int,
                 volume: float, lineage: List[str], seq: int) -> None:
        self.parcel_id = parcel_id
        self.root_source = root_source
        self.duty_rank = duty_rank
        self.volume = volume
        self.lineage = lineage
        self.seq = seq

    def as_arrival(self) -> Dict[str, Any]:
        return {
            "parcel_id": self.parcel_id,
            "source_id": self.root_source,
            "amount": clean_volume(self.volume),
            "lineage": list(self.lineage),
        }


def simulate(graph: Graph,
             sources: List[SourceInput],
             issuance: str,
             label: str = "",
             max_minute: int = 100000) -> SimulationResult:
    graph.validate()
    graph_hash = graph.content_hash()

    events: List[Dict[str, Any]] = []
    signings: List[Signing] = []
    handovers: List[Handover] = []
    outlets: List[OutletReach] = []

    event_seq = 0
    parcel_seq = 0
    signing_counter = 0
    handover_counter = 0

    arrivals: Dict[int, List[Dict[str, Any]]] = {}
    source_amounts: Dict[str, float] = {}

    def add_event(minute: int, event_type: str, **payload: Any) -> Dict[str, Any]:
        nonlocal event_seq
        event_seq += 1
        event = {
            "seq": event_seq,
            "issuance": issuance,
            "minute": minute,
            "type": event_type,
            **payload,
        }
        events.append(event)
        return event

    def schedule_arrival(minute: int, node_id: str, parcel: _Parcel) -> None:
        arrivals.setdefault(minute, []).append({"node_id": node_id, "parcel": parcel})

    ordered_sources = sorted(
        sources,
        key=lambda item: (item.rain_minute, natural_rank_key(item.source_id), item.source_id),
    )
    for source in ordered_sources:
        rank = source.duty_rank if source.duty_rank is not None else graph.duty_rank(source.source_id)
        amount = float(source.amount)
        source_amounts[source.source_id] = clean_volume(amount)
        add_event(
            source.rain_minute,
            "source_inject",
            source_id=source.source_id,
            amount=clean_volume(amount),
            rain_minute=source.rain_minute,
            duty_rank=rank,
            page_id=source.page_id,
            page_sha256=source.page_sha256,
        )
        if amount > 1e-12:
            parcel_seq += 1
            root = _Parcel(
                parcel_id=f"P-{source.source_id}-0",
                root_source=source.source_id,
                duty_rank=rank,
                volume=amount,
                lineage=[],
                seq=parcel_seq,
            )
            schedule_arrival(source.rain_minute, source.source_id, root)

    horizon = max((source.rain_minute for source in sources), default=0)
    current_minute = 0

    while True:
        due = arrivals.pop(current_minute, None)
        if not due:
            future = [minute for minute in arrivals if minute >= current_minute]
            if not future:
                break
            current_minute = min(future)
            continue

        horizon = max(horizon, current_minute)
        minute = current_minute

        by_node: Dict[str, List[_Parcel]] = {}
        for item in due:
            by_node.setdefault(item["node_id"], []).append(item["parcel"])

        for node_id in sorted(by_node):
            node = graph.node(node_id)
            parcels = by_node[node_id]

            add_event(
                minute,
                "node_arrival",
                node_id=node_id,
                kind=node.kind,
                arrivals=[parcel.as_arrival() for parcel in parcels],
            )

            forwarded_parcels: List[_Parcel] = []

            if node.kind == "port":
                ordered_parcels = sorted(parcels, key=lambda parcel: (parcel.duty_rank, parcel.seq))
                capacity = float(node.capacity_per_minute or 0.0)
                used = 0.0
                arriving_summary = [parcel.as_arrival() for parcel in ordered_parcels]
                accepted_summary: List[Dict[str, Any]] = []
                forwarded_summary: List[Dict[str, Any]] = []

                for parcel in ordered_parcels:
                    if parcel.volume <= 1e-12:
                        continue
                    room = capacity - used
                    take = min(parcel.volume, room) if room > 1e-12 else 0.0
                    if take > 1e-12:
                        signing_counter += 1
                        sign_id = f"{issuance}-SIGN-{signing_counter:04d}"
                        before = used
                        parcel.volume -= take
                        used += take
                        signing = Signing(
                            sign_id=sign_id,
                            issuance=issuance,
                            minute=minute,
                            port_id=node_id,
                            source_id=parcel.root_source,
                            duty_rank=parcel.duty_rank,
                            amount=clean_volume(take),
                            parcel_id=parcel.parcel_id,
                            lineage=list(parcel.lineage),
                            capacity=clean_volume(capacity),
                            cap_used_before=clean_volume(before),
                            cap_used_after=clean_volume(used),
                            order=signing_counter,
                        )
                        signings.append(signing)
                        add_event(
                            minute,
                            "port_sign",
                            sign_id=sign_id,
                            port_id=node_id,
                            source_id=parcel.root_source,
                            duty_rank=parcel.duty_rank,
                            amount=clean_volume(take),
                            parcel_id=parcel.parcel_id,
                            lineage=list(parcel.lineage),
                            capacity=clean_volume(capacity),
                            cap_used_before=clean_volume(before),
                            cap_used_after=clean_volume(used),
                        )
                        accepted_summary.append(
                            {"source_id": parcel.root_source, "parcel_id": parcel.parcel_id,
                             "amount": clean_volume(take), "sign_id": sign_id}
                        )
                    if parcel.volume > 1e-12:
                        forwarded_parcels.append(parcel)
                        forwarded_summary.append(parcel.as_arrival())

                add_event(
                    minute,
                    "port_batch",
                    port_id=node_id,
                    capacity=clean_volume(capacity),
                    cap_used=clean_volume(used),
                    arriving=arriving_summary,
                    accepted=accepted_summary,
                    forwarded=forwarded_summary,
                )

            elif node.kind == "outlet":
                for parcel in parcels:
                    if parcel.volume <= 1e-12:
                        continue
                    reach = OutletReach(
                        issuance=issuance,
                        minute=minute,
                        outlet_id=node_id,
                        node_id=node_id,
                        source_id=parcel.root_source,
                        amount=clean_volume(parcel.volume),
                        parcel_id=parcel.parcel_id,
                        lineage=list(parcel.lineage),
                    )
                    outlets.append(reach)
                    add_event(
                        minute,
                        "outlet_reach",
                        outlet_id=node_id,
                        node_id=node_id,
                        source_id=parcel.root_source,
                        amount=clean_volume(parcel.volume),
                        parcel_id=parcel.parcel_id,
                        lineage=list(parcel.lineage),
                    )
                continue

            else:
                forwarded_parcels = [parcel for parcel in parcels if parcel.volume > 1e-12]

            outgoing_edges = graph.outgoing(node_id)
            if forwarded_parcels and not outgoing_edges:
                raise ValueError(
                    f"node {node_id!r} has unaccepted/remaining water but no outgoing original edges"
                )

            for parcel in forwarded_parcels:
                for edge in outgoing_edges:
                    child_volume = parcel.volume * float(edge.proportion)
                    if child_volume <= 1e-12:
                        continue
                    handover_counter += 1
                    handover_id = f"{issuance}-HAND-{handover_counter:04d}"
                    parcel_seq += 1
                    child = _Parcel(
                        parcel_id=f"{parcel.parcel_id}>{edge.edge_id}",
                        root_source=parcel.root_source,
                        duty_rank=parcel.duty_rank,
                        volume=child_volume,
                        lineage=parcel.lineage + [edge.edge_id],
                        seq=parcel_seq,
                    )
                    arrive_minute = minute + edge.minutes
                    handover = Handover(
                        handover_id=handover_id,
                        issuance=issuance,
                        edge_id=edge.edge_id,
                        from_node=node_id,
                        to_node=edge.dst,
                        source_id=parcel.root_source,
                        parcel_id=child.parcel_id,
                        parent_parcel_id=parcel.parcel_id,
                        lineage=list(child.lineage),
                        volume=clean_volume(child_volume),
                        proportion=float(edge.proportion),
                        depart_minute=minute,
                        travel_minutes=edge.minutes,
                        arrive_minute=arrive_minute,
                        order=handover_counter,
                        proportion_source=edge.proportion_source,
                    )
                    handovers.append(handover)
                    add_event(
                        minute,
                        "handover",
                        handover_id=handover_id,
                        edge_id=edge.edge_id,
                        from_node=node_id,
                        to_node=edge.dst,
                        source_id=parcel.root_source,
                        parcel_id=child.parcel_id,
                        parent_parcel_id=parcel.parcel_id,
                        lineage=list(child.lineage),
                        amount=clean_volume(child_volume),
                        proportion=float(edge.proportion),
                        depart_minute=minute,
                        travel_minutes=edge.minutes,
                        arrive_minute=arrive_minute,
                        proportion_source=edge.proportion_source,
                    )
                    schedule_arrival(arrive_minute, edge.dst, child)

        future = [minute for minute in arrivals if minute > current_minute]
        if not future:
            break
        current_minute = min(future)

    injected_total = sum(float(amount) for amount in source_amounts.values())
    signed_total = sum(signing.amount for signing in signings)
    outlet_total = sum(reach.amount for reach in outlets)
    residual = injected_total - signed_total - outlet_total
    conservation = {
        "injected": clean_volume(injected_total),
        "first_received": clean_volume(signed_total),
        "outlet_plotted": clean_volume(outlet_total),
        "unaccounted": clean_volume(residual),
        "tolerance": 1e-7,
    }
    if abs(residual) > max(1e-7, 1e-6 * max(1.0, injected_total)):
        raise RuntimeError(f"volume conservation failed for issuance {issuance}: {conservation}")

    add_event(horizon, "simulation_end", conservation=conservation)

    return SimulationResult(
        issuance=issuance,
        label=label,
        graph_hash=graph_hash,
        horizon_minute=horizon,
        events=events,
        signings=signings,
        handovers=handovers,
        outlets=outlets,
        source_amounts=source_amounts,
        conservation=conservation,
    )


def natural_rank_key(source_id: str):
    from .model import natural_sort_key

    return natural_sort_key(source_id)


def state_at_minute(result: SimulationResult, minute: int) -> List[Dict[str, Any]]:
    """Classify every source's water at checkpoint ``minute``.

    Buckets (after processing minute ``minute``):

    * ``signed_amount``     — already first-received at a port (已首收);
    * ``in_transit_amount`` — currently travelling on an original edge (在途);
    * ``outlet_amount``     — reached a terminal outlet / output chart (实际出图);
    * ``uninjected_amount``— rain minute is later than the checkpoint.
    """
    rows: Dict[str, Dict[str, Any]] = {}

    def row(source_id: str) -> Dict[str, Any]:
        if source_id not in rows:
            rows[source_id] = {
                "source_id": source_id,
                "effective_amount": result.source_amounts.get(source_id, 0.0),
                "signed_amount": 0.0,
                "in_transit_amount": 0.0,
                "outlet_amount": 0.0,
                "uninjected_amount": 0.0,
            }
        return rows[source_id]

    for source_id, amount in result.source_amounts.items():
        row(source_id)

    for signing in result.signings:
        if signing.minute <= minute:
            item = row(signing.source_id)
            item["signed_amount"] += signing.amount

    for reach in result.outlets:
        if reach.minute <= minute:
            item = row(reach.source_id)
            item["outlet_amount"] += reach.amount

    for handover in result.handovers:
        if handover.depart_minute <= minute < handover.arrive_minute:
            item = row(handover.source_id)
            item["in_transit_amount"] += handover.volume

    for event in result.events:
        if event["type"] == "source_inject" and event["minute"] > minute:
            item = row(event["source_id"])
            item["uninjected_amount"] += float(event["amount"])

    output = []
    for source_id in sorted(rows, key=lambda sid: natural_rank_key(sid)):
        item = rows[source_id]
        for key in ("signed_amount", "in_transit_amount", "outlet_amount", "uninjected_amount"):
            item[key] = clean_volume(item[key])
        accounted = (
            item["signed_amount"]
            + item["in_transit_amount"]
            + item["outlet_amount"]
            + item["uninjected_amount"]
        )
        item["residual_amount"] = clean_volume(item["effective_amount"] - accounted)
        output.append(item)
    return output
