"""Occurrence collection over antimeridian shards."""

from __future__ import annotations

import hashlib
import importlib
import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .geometry import (
    BOUNDARY,
    HOLE_BOUNDARY,
    HOLE_INSIDE,
    INSIDE,
    OUTSIDE,
    classify_point_in_survey,
    make_shards,
    parse_polygon_wkt,
)


class CollectionError(RuntimeError):
    """Raised for local collection configuration errors."""


_BASEURL_MODULES = (
    "pygbif.gbifutils",
    "pygbif.occurrences.search",
    "pygbif.occurrences.get",
    "pygbif.occurrences.count",
)


@contextmanager
def use_baseurl(base_url: Optional[str]):
    """Temporarily point pygbif's HTTP helpers at a local stand-in service."""
    if not base_url:
        yield
        return
    if not base_url.endswith("/"):
        base_url += "/"
    modules = []
    previous = []
    for name in _BASEURL_MODULES:
        try:
            module = importlib.import_module(name)
        except ImportError:  # pragma: no cover - defensive
            continue
        modules.append(module)
        previous.append(getattr(module, "gbif_baseurl", None))
        module.gbif_baseurl = base_url
    try:
        yield
    finally:
        for module, old in zip(modules, previous):
            if old is not None:
                module.gbif_baseurl = old


def _normalize_lon(lon: float) -> float:
    out = (float(lon) + 180.0) % 360.0 - 180.0
    if abs(out + 180.0) < 1e-12:
        return -180.0
    return out


def _position_key(lon: float, lat: float) -> Tuple[float, float]:
    return (round(_normalize_lon(lon), 9), round(float(lat), 9))


@dataclass
class _Page:
    offset: int
    limit: int
    returned: int
    end_of_records: bool
    count: Optional[int] = None

    def as_dict(self) -> dict:
        out = {
            "offset": self.offset,
            "limit": self.limit,
            "returned": self.returned,
            "end_of_records": self.end_of_records,
        }
        if self.count is not None:
            out["count"] = self.count
        return out


@dataclass
class _ShardRun:
    shard: object
    next_offset: int = 0
    confirmed_pages: List[_Page] = field(default_factory=list)
    status: str = "not_started"
    records_received: int = 0
    unique_keys: set = field(default_factory=set)
    evidence_signatures: set = field(default_factory=set)


class SurveyCollector:
    """Collect GBIF occurrences for a dateline-crossing survey.

    :param survey_wkt: ``POLYGON`` WKT for the outer ring plus optional holes.
    :param page_size: requested page size for each shard.
    :param max_vertices: service limit on closed WKT coordinates (default 5).
    :param candidate_keys: numeric GBIF keys to fetch through
        ``occurrences.get`` in addition to the spatial search.
    :param base_url: optional GBIF-compatible base URL, normally a local
        stand-in.  pygbif is pointed at it only while ``run``/``resume`` run.
    :param search_kwargs: extra keyword arguments passed to
        ``occurrences.search`` (e.g. ``timeout``).
    """

    def __init__(
        self,
        survey_wkt: str,
        page_size: int = 2,
        max_vertices: int = 5,
        candidate_keys: Optional[Iterable[int]] = None,
        base_url: Optional[str] = None,
        search_kwargs: Optional[dict] = None,
    ):
        if page_size < 1:
            raise CollectionError("page_size must be positive")
        self.survey_wkt = survey_wkt
        self.polygon = parse_polygon_wkt(survey_wkt)
        self.shards = make_shards(self.polygon, max_vertices=max_vertices)
        if not self.shards:
            raise CollectionError("survey produced no search shards")
        self.page_size = page_size
        self.max_vertices = max_vertices
        self.candidate_keys = sorted({int(k) for k in (candidate_keys or [])})
        self.base_url = base_url
        self.search_kwargs = dict(search_kwargs or {})

        self._states = [_ShardRun(shard=shard) for shard in self.shards]
        self._evidence: Dict[int, List[dict]] = {}
        self._record_meta: Dict[int, dict] = {}
        self._failures: List[dict] = []
        self._recoveries: List[dict] = []
        self._candidate_failures: Dict[int, str] = {}

    # ------------------------------------------------------------------
    # pygbif access

    def _search(self, shard, offset: int, limit: int) -> dict:
        from pygbif import occurrences

        return occurrences.search(
            geometry=shard.query_wkt,
            limit=limit,
            offset=offset,
            **self.search_kwargs
        )

    def _get(self, key: int) -> dict:
        from pygbif import occurrences

        return occurrences.get(key=key, **self.search_kwargs)

    # ------------------------------------------------------------------
    # ingest

    def _evidence_for(
        self, record: dict, state: _ShardRun, page: _Page
    ) -> dict:
        key = int(record["key"])
        raw_lon = record.get("decimalLongitude")
        raw_lat = record.get("decimalLatitude")
        has_center = raw_lon is not None and raw_lat is not None
        return {
            "occurrence_key": key,
            "source": "occurrence_search",
            "shard_id": state.shard.id,
            "query_wkt": state.shard.query_wkt,
            "page_offset": page.offset,
            "page_limit": page.limit,
            "page_returned": page.returned,
            "has_center": has_center,
            "decimalLongitude": raw_lon,
            "decimalLatitude": raw_lat,
            "occurrenceID": record.get("occurrenceID")
            or "{}:{}".format(record.get("datasetKey", "standin"), key),
            "scientificName": record.get("scientificName"),
            "datasetKey": record.get("datasetKey"),
        }

    def _merge_meta(self, record: dict) -> None:
        key = int(record["key"])
        current = self._record_meta.setdefault(key, {})
        for name in (
            "scientificName",
            "datasetKey",
            "basisOfRecord",
            "country",
            "occurrenceID",
        ):
            if current.get(name) is None and record.get(name) is not None:
                current[name] = record[name]

    def _add_evidence(self, state: _ShardRun, evidence: dict) -> None:
        key = evidence["occurrence_key"]
        lon = evidence.get("decimalLongitude")
        lat = evidence.get("decimalLatitude")
        position = (
            _position_key(lon, lat)
            if evidence["has_center"]
            else ("placeholder",)
        )
        signature = (
            evidence["source"],
            evidence["shard_id"],
            evidence["source"] == "occurrence_search"
            and evidence["page_offset"],
            evidence["has_center"],
            position,
        )
        # Adjacent pages may repeat an item.  Keep one identical observation
        # per shard, but preserve placeholder -> center transitions.
        if signature in state.evidence_signatures:
            return
        state.evidence_signatures.add(signature)
        state.unique_keys.add(key)
        self._evidence.setdefault(key, []).append(evidence)

    def _ingest_page(self, state: _ShardRun, page: _Page, results: Sequence[dict]):
        for record in results:
            try:
                key = int(record["key"])
            except (KeyError, TypeError, ValueError):
                raise CollectionError("search result without a numeric occurrence key")
            state.records_received += 1
            evidence = self._evidence_for(record, state, page)
            self._add_evidence(state, evidence)
            self._merge_meta(record)

    # ------------------------------------------------------------------
    # paging

    def _record_failure(self, state: _ShardRun, offset: int, exc: Exception) -> None:
        self._failures.append(
            {
                "shard_id": state.shard.id,
                "query_wkt": state.shard.query_wkt,
                "offset": offset,
                "limit": self.page_size,
                "error": type(exc).__name__,
                "message": str(exc),
            }
        )

    def _drain_shard(self, state: _ShardRun) -> None:
        if state.status == "complete":
            return
        state.status = "running"
        while True:
            offset = state.next_offset
            try:
                response = self._search(state.shard, offset, self.page_size)
            except Exception as exc:  # noqa: BLE001 - continue other shards
                state.status = "pending"
                self._record_failure(state, offset, exc)
                return
            results = response.get("results") or []
            end = bool(response.get("endOfRecords"))
            count = response.get("count")
            page = _Page(
                offset=offset,
                limit=self.page_size,
                returned=len(results),
                end_of_records=end,
                count=count if isinstance(count, int) else None,
            )
            self._ingest_page(state, page, results)
            state.confirmed_pages.append(page)
            state.next_offset = offset + self.page_size
            if end:
                state.status = "complete"
                return
            if not results:
                state.status = "complete"
                return
            if page.count is not None and state.next_offset >= page.count:
                state.status = "complete"
                return

    def _load_candidates(self) -> None:
        """Fetch candidate keys that have not been read successfully yet.

        Successful candidate reads are not fetched again on resume; only keys
        that previously failed are retried.  Candidate evidence is replaced in
        place so repeated attempts cannot duplicate it.
        """
        for key in self.candidate_keys:
            if key not in self._candidate_failures and any(
                ev["source"] == "candidate_get"
                for ev in self._evidence.get(key, [])
            ):
                continue
            try:
                record = self._get(key)
            except Exception as exc:  # noqa: BLE001
                self._candidate_failures[key] = "{}: {}".format(
                    type(exc).__name__, exc
                )
                continue
            self._candidate_failures.pop(key, None)
            if "decimalLongitude" not in record:
                record = dict(record)
                record.setdefault("key", key)
            evidence = {
                "occurrence_key": key,
                "source": "candidate_get",
                "shard_id": None,
                "query_wkt": None,
                "page_offset": None,
                "page_limit": None,
                "page_returned": None,
                "has_center": record.get("decimalLongitude") is not None
                and record.get("decimalLatitude") is not None,
                "decimalLongitude": record.get("decimalLongitude"),
                "decimalLatitude": record.get("decimalLatitude"),
                "occurrenceID": record.get("occurrenceID")
                or "{}:{}".format(record.get("datasetKey", "standin"), key),
                "scientificName": record.get("scientificName"),
                "datasetKey": record.get("datasetKey"),
            }
            kept = [
                ev
                for ev in self._evidence.get(key, [])
                if ev["source"] != "candidate_get"
            ]
            self._evidence[key] = kept + [evidence]
            self._merge_meta(record)

    # ------------------------------------------------------------------
    # public run/resume/report

    def run(self) -> "SurveyCollector":
        with use_baseurl(self.base_url):
            for state in self._states:
                if state.status == "complete":
                    continue
                self._drain_shard(state)
            self._load_candidates()
        return self

    def resume(self) -> "SurveyCollector":
        """Retry only shards' unconfirmed pages.

        Confirmed pages are never refetched; ``next_offset`` already points at
        the first page that failed.
        """
        with use_baseurl(self.base_url):
            for state in self._states:
                if state.status == "pending":
                    pending_offset = state.next_offset
                    before = len(self._failures)
                    self._drain_shard(state)
                    if len(self._failures) == before:
                        self._recoveries.append(
                            {
                                "shard_id": state.shard.id,
                                "offset": pending_offset,
                            }
                        )
            self._load_candidates()
        return self

    def _sorted_evidence(self, key: int) -> List[dict]:
        def sort_key(ev):
            return (
                0 if ev["source"] == "occurrence_search" else 1,
                ev.get("shard_id") or "",
                ev.get("page_offset") if ev.get("page_offset") is not None else -1,
                1 if ev.get("has_center") else 0,
                str(ev.get("decimalLongitude")),
                str(ev.get("decimalLatitude")),
                str(ev.get("occurrenceID")),
            )

        return sorted(self._evidence.get(key, []), key=sort_key)

    def _assess(self) -> Tuple[List[dict], List[dict]]:
        accepted: List[dict] = []
        review: List[dict] = []
        keys = set(self._evidence) | set(self._candidate_failures)
        for key in sorted(keys):
            evidence = self._sorted_evidence(key)
            positions = []
            for ev in evidence:
                if ev.get("has_center"):
                    positions.append(
                        _position_key(
                            ev["decimalLongitude"], ev["decimalLatitude"]
                        )
                    )
            positions = sorted(set(positions))
            base = {
                "occurrence_key": key,
                "evidence": evidence,
                **self._record_meta.get(key, {}),
            }
            if key in self._candidate_failures and not positions:
                review.append(
                    {
                        **base,
                        "reason": "candidate_lookup_failed",
                        "detail": self._candidate_failures[key],
                    }
                )
                continue
            if not positions:
                reason = "no_center"
                if any(
                    ev["source"] == "candidate_get" for ev in evidence
                ) and not any(
                    ev["source"] == "occurrence_search" for ev in evidence
                ):
                    reason = "candidate_without_center"
                review.append({**base, "reason": reason})
                continue
            if len(positions) > 1:
                review.append(
                    {
                        **base,
                        "reason": "conflicting_actual_positions",
                        "positions": [list(p) for p in positions],
                    }
                )
                continue
            lon, lat = positions[0]
            classification = classify_point_in_survey(
                lon, lat, self.polygon
            )
            item = {
                **base,
                "position": [lon, lat],
                "decimalLongitude": lon,
                "decimalLatitude": lat,
                "classification": classification,
            }
            if classification in (INSIDE, BOUNDARY):
                accepted.append(item)
            else:
                reason = {
                    OUTSIDE: "outside_survey",
                    HOLE_INSIDE: "inside_hole",
                    HOLE_BOUNDARY: "on_hole_boundary",
                }.get(classification, classification)
                review.append({**item, "reason": reason})
        return accepted, review

    def report(self) -> dict:
        accepted, review = self._assess()
        shard_reports = []
        for state in self._states:
            shard_reports.append(
                {
                    "id": state.shard.id,
                    "query_wkt": state.shard.query_wkt,
                    "bounds": list(state.shard.bounds),
                    "area": state.shard.area,
                    "status": state.status,
                    "next_offset": state.next_offset,
                    "confirmed_pages": [p.as_dict() for p in state.confirmed_pages],
                    "records_received": state.records_received,
                    "unique_keys": len(state.unique_keys),
                }
            )
        evidence_all = {
            str(key): self._sorted_evidence(key)
            for key in sorted(self._evidence)
        }
        return {
            "survey_wkt": self.survey_wkt,
            "max_vertices": self.max_vertices,
            "page_size": self.page_size,
            "query_wkt": [
                {"shard_id": state.shard.id, "wkt": state.shard.query_wkt}
                for state in self._states
            ],
            "shards": shard_reports,
            "occurrences": accepted,
            "review": review,
            "location_evidence": evidence_all,
            "candidate_keys": list(self.candidate_keys),
            "failures": list(self._failures),
            "recoveries": list(self._recoveries),
            "counts": {
                "shards": len(self.shards),
                "accepted_occurrences": len(accepted),
                "review": len(review),
                "evidence_keys": len(evidence_all),
            },
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.report(), ensure_ascii=False, indent=indent)


def result_fingerprint(report: dict) -> str:
    """Stable digest of query WKTs, progress, results and evidence.

    Transient failure/recovery bookkeeping is deliberately excluded, so a
    resumed run can be compared with an uninterrupted run.
    """
    progress = [
        {
            "id": shard["id"],
            "status": shard["status"],
            "next_offset": shard["next_offset"],
            "confirmed_pages": shard["confirmed_pages"],
        }
        for shard in report["shards"]
    ]
    payload = {
        "survey_wkt": report["survey_wkt"],
        "query_wkt": report["query_wkt"],
        "progress": progress,
        "occurrences": report["occurrences"],
        "review": report["review"],
        "location_evidence": report["location_evidence"],
    }
    blob = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()
