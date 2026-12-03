"""End-to-end tests for antimeridian collection against a local GBIF stand-in."""

import threading
from contextlib import contextmanager
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
import requests

from pygbif.antimeridian import (
    BOUNDARY,
    HOLE_BOUNDARY,
    HOLE_INSIDE,
    INSIDE,
    OUTSIDE,
    SurveyCollector,
    assert_query_wkt,
    classify_point_in_survey,
    make_shards,
    parse_polygon_wkt,
    result_fingerprint,
    unwrap_polygon,
)


SURVEY_WKT = (
    "POLYGON((179 -10, 179 10, -179 10, -179 -10, 179 -10),"
    "(179.5 -5, -179.5 -5, -179.5 5, 179.5 5, 179.5 -5))"
)


def _survey_shards():
    return make_shards(parse_polygon_wkt(SURVEY_WKT), max_vertices=5)


def _record(key, lon, lat, **extra):
    out = {
        "key": key,
        "decimalLongitude": lon,
        "decimalLatitude": lat,
        "occurrenceID": "standin:{}".format(key),
        "scientificName": "Standin species {}".format(key),
        "datasetKey": "standin:survey",
        "basisOfRecord": "HUMAN_OBSERVATION",
        "country": "FJ",
    }
    out.update(extra)
    return out


# Search-visible records grouped by their hidden true position.
SEARCH_RECORDS = [
    _record(1001, 179.0, -3.0),
    _record(1002, 179.2, -7.0),
    _record(1003, 179.2, 0.0),
    _record(1101, 179.7, -7.0),
    _record(1102, 179.9, -7.0),
    _record(1103, 179.7, -9.0),
    _record(1201, 179.7, 7.0),
    _record(1202, 179.6, 6.0),
    _record(1301, -179.7, -7.0),
    _record(1302, -179.6, -9.0),
    _record(1303, -179.7, 7.0),
    _record(1401, -179.2, -7.0),
    _record(1402, -179.2, 0.0),
    _record(1403, -179.0, 0.0),
    _record(2001, 180.0, 7.0, placeholder_first=True),
    _record(5001, 179.2, 2.0),
    _record(5001, 179.2, -2.0),
    _record(6001, 179.5, 0.0),
    _record(6002, -179.5, 5.0, placeholder_first=True)
]

CANDIDATE_RECORDS = {
    4001: _record(4001, None, None),
    4002: _record(4002, 179.2, 0.0),
    4003: _record(4003, 178.0, 0.0),
    4004: _record(4004, 180.0, 0.0),
}


class QueryRejected(Exception):
    pass


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}
        self._payload = payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(
                "{} error for url".format(self.status_code)
            )

    def json(self):
        return self._payload


class StandInService:
    """A tiny GBIF-compatible occurrence service.

    It enforces the entry contract: hole-free ``POLYGON`` only, at most five
    closed coordinates, and no antimeridian crossing.  ``requests.get`` is
    intercepted in-process so the real pygbif URL/parameter construction and
    response validation still run.
    """

    BASE_URL = "http://standin.local:9999/v1/"

    def __init__(
        self,
        fail_once_wkt=None,
        fail_once_offset=None,
        overlap=False,
        fail_once_candidate=None,
    ):
        self.fail_once_wkt = fail_once_wkt
        self.fail_once_offset = fail_once_offset
        self.overlap = overlap
        self.fail_once_candidate = fail_once_candidate
        self.lock = threading.Lock()
        self.visits = {}
        self.log = []
        self.rejected = []
        self.requests_seen = []

    # -------------------------------------------------------- validation

    def _validate(self, geometry):
        if not geometry:
            raise QueryRejected("missing geometry")
        poly = parse_polygon_wkt(geometry)
        if poly.holes:
            raise QueryRejected("holes are not accepted at the entry")
        if len(poly.outer) + 1 > 5:
            raise QueryRejected(
                "at most 5 closed coordinates are accepted, got {}".format(
                    len(poly.outer) + 1
                )
            )
        ring = unwrap_polygon(poly).outer
        minx = min(p[0] for p in ring)
        maxx = max(p[0] for p in ring)
        for k in range(-2, 3):
            meridian = 180.0 + 360.0 * k
            if minx + 1e-9 < meridian < maxx - 1e-9:
                raise QueryRejected("query crosses the antimeridian")
        return poly

    def _matches(self, poly, record):
        lon = record["decimalLongitude"]
        lat = record["decimalLatitude"]
        if lon is None:
            # A placeholder still belongs to the shard of its hidden point.
            lon = record.get("_true_lon")
            lat = record.get("_true_lat")
        kind = classify_point_in_survey(lon, lat, poly)
        return kind in (INSIDE, BOUNDARY)

    # ---------------------------------------------------------- responses

    def _search(self, params):
        geometry = params.get("geometry")
        poly = self._validate(geometry)
        offset = int(params.get("offset") or 0)
        limit = int(params.get("limit") or 2)
        self.log.append(("search", geometry, offset))

        if (
            self.fail_once_wkt == geometry
            and self.fail_once_offset == offset
        ):
            self.fail_once_wkt = None
            raise RuntimeError("injected first-read failure")

        matches = [r for r in SEARCH_RECORDS if self._matches(poly, r)]
        count = len(matches)
        start = offset
        if self.overlap and offset > 0:
            start = offset - 1
        page = matches[start : start + limit]
        results = []
        for record in page:
            item = dict(record)
            item.pop("placeholder_first", None)
            item.pop("_true_lon", None)
            item.pop("_true_lat", None)
            with self.lock:
                seen = self.visits.get(item["key"], 0)
                self.visits[item["key"]] = seen + 1
            if record.get("placeholder_first") and seen == 0:
                item["decimalLongitude"] = None
                item["decimalLatitude"] = None
            results.append(item)
        end = offset + limit >= count
        return {
            "offset": offset,
            "limit": limit,
            "count": count,
            "endOfRecords": end,
            "results": results,
        }

    def _get(self, key):
        self.log.append(("get", key))
        if self.fail_once_candidate == key:
            self.fail_once_candidate = None
            raise RuntimeError("injected candidate read failure")
        if key not in CANDIDATE_RECORDS:
            raise KeyError("candidate not found")
        return dict(CANDIDATE_RECORDS[key])

    @property
    def base_url(self):
        return self.BASE_URL

    def handle(self, url, params):
        parsed = urlparse(url)
        path = parsed.path
        query = dict(params or {})
        self.requests_seen.append((path, dict(query)))
        try:
            if path == "/v1/occurrence/search":
                return FakeResponse(200, self._search(query))
            if path.startswith("/v1/occurrence/"):
                key = int(path.rsplit("/", 1)[1])
                return FakeResponse(200, self._get(key))
            return FakeResponse(404, {"error": "not found"})
        except QueryRejected as exc:
            self.rejected.append(str(exc))
            return FakeResponse(400, {"error": str(exc)})
        except RuntimeError as exc:
            return FakeResponse(503, {"error": str(exc)})
        except KeyError as exc:
            return FakeResponse(404, {"error": str(exc)})

    @contextmanager
    def active(self):
        def fake_get(url, params=None, headers=None, **kwargs):
            service_url = self.base_url.rstrip("/")
            if not str(url).startswith(service_url):
                raise AssertionError("unexpected outbound url: {}".format(url))
            return self.handle(str(url), params)

        with patch("requests.get", side_effect=fake_get):
            yield self

    def start(self):
        return self

    def stop(self):
        pass


@pytest.fixture
def service():
    svc = StandInService()
    with svc.active():
        yield svc


# --------------------------------------------------------------- geometry


def test_unwrap_treats_180_and_minus_180_as_same_meridian():
    poly = parse_polygon_wkt(SURVEY_WKT)
    assert poly.outer == [(179.0, -10.0), (179.0, 10.0), (-179.0, 10.0), (-179.0, -10.0)]
    unwrapped = unwrap_polygon(poly)
    assert unwrapped.outer == [(181.0, -10.0), (181.0, 10.0), (179.0, 10.0), (179.0, -10.0)]
    assert unwrapped.holes == [[(179.5, 5.0), (180.5, 5.0), (180.5, -5.0), (179.5, -5.0)]]


def test_classification_accepts_outer_boundary_and_interior_only():
    poly = parse_polygon_wkt(SURVEY_WKT)
    assert classify_point_in_survey(179.0, -3.0, poly) == BOUNDARY
    assert classify_point_in_survey(-179.0, 3.0, poly) == BOUNDARY
    assert classify_point_in_survey(179.9, 7.0, poly) == INSIDE
    assert classify_point_in_survey(-179.9, 7.0, poly) == INSIDE
    assert classify_point_in_survey(179.5, 0.0, poly) == HOLE_BOUNDARY
    assert classify_point_in_survey(180.0, 0.0, poly) == HOLE_INSIDE
    assert classify_point_in_survey(178.0, 0.0, poly) == OUTSIDE


def test_shards_are_hole_free_dateline_safe_and_at_most_five_vertices():
    shards = _survey_shards()
    assert len(shards) == 6
    for shard in shards:
        assert_query_wkt(shard.query_wkt, max_vertices=5)
        assert len(parse_polygon_wkt(shard.query_wkt).outer) + 1 <= 5
    # The two sides of the dateline are represented separately.
    assert any("180 -5" in s.query_wkt for s in shards)
    assert any("-180 -10" in s.query_wkt for s in shards)


def test_query_contract_rejects_holes_dateline_crossing_and_six_vertices():
    with pytest.raises(ValueError, match="holes"):
        assert_query_wkt(
            "POLYGON((179 -10, 179 10, -179 10, -179 -10, 179 -10),"
            "(179.5 -5, -179.5 -5, -179.5 5, 179.5 5, 179.5 -5))"
        )
    with pytest.raises(ValueError, match="antimeridian"):
        assert_query_wkt("POLYGON((179 -10, 179 10, -179 10, -179 -10, 179 -10))")
    with pytest.raises(ValueError, match="maximum"):
        assert_query_wkt(
            "POLYGON((179 -10, 179 0, 179 10, -179 10, -179 -10, 179 -10))"
        )


def test_stand_in_rejects_invalid_entry_queries(service):
    import requests

    bad = [
        "POLYGON((179 -10, 179 10, -179 10, -179 -10, 179 -10))",
        "POLYGON((179 -10, 179 10, -179 10, -179 -10, 179 -10),"
        "(179.5 -5, -179.5 -5, -179.5 5, 179.5 5, 179.5 -5))",
        "POLYGON((179 -10, 179 0, 179 10, -179 10, -179 -10, 179 -10))",
    ]
    for wkt in bad:
        response = requests.get(
            service.base_url + "occurrence/search",
            params={"geometry": wkt, "limit": 2},
        )
        assert response.status_code == 400
    assert len(service.rejected) == 3


# ------------------------------------------------------------ integration


def _collect(service):
    collector = SurveyCollector(
        SURVEY_WKT,
        page_size=2,
        max_vertices=5,
        candidate_keys=[4001, 4002, 4003, 4004],
        base_url=service.base_url,
        search_kwargs={"timeout": 10},
    )
    return collector.run().report()


def test_baseline_collection_merges_dateline_id_and_reviews_holes(service):
    report = _collect(service)

    accepted_keys = {item["occurrence_key"] for item in report["occurrences"]}
    review_keys = {item["occurrence_key"] for item in report["review"]}

    # Dateline ID appears in two shards: placeholder first, center second.
    assert 2001 in accepted_keys
    evidence_2001 = report["location_evidence"]["2001"]
    shard_ids = {ev["shard_id"] for ev in evidence_2001 if ev["source"] == "occurrence_search"}
    assert {"S03", "S05"} <= shard_ids
    assert any(not ev["has_center"] for ev in evidence_2001)
    assert any(ev["has_center"] for ev in evidence_2001)

    # Boundary and interior records are final; hole records are not.
    for key in (1001, 1002, 1003, 2001):
        assert key in accepted_keys
    for key in (6001, 6002):
        assert key in review_keys
        assert next(
            r for r in report["review"] if r["occurrence_key"] == key
        )["reason"] == "on_hole_boundary"

    # Same numeric key with two exclusive actual coordinates is only review.
    assert 5001 not in accepted_keys
    conflict = next(r for r in report["review"] if r["occurrence_key"] == 5001)
    assert conflict["reason"] == "conflicting_actual_positions"
    assert len(conflict["positions"]) == 2

    # Candidate without a center, candidate inside the hole, outside survey.
    assert 4001 in review_keys
    assert 4004 in review_keys
    assert 4003 in review_keys

    # Accepted positions obey the final spatial rule.
    for item in report["occurrences"]:
        assert item["classification"] in (INSIDE, BOUNDARY)
        assert classify_point_in_survey(
            item["decimalLongitude"], item["decimalLatitude"], parse_polygon_wkt(SURVEY_WKT)
        ) in (INSIDE, BOUNDARY)

    # Adjacent pages may repeat an item; it must collapse to one final
    # occurrence while both reads stay visible in the evidence.
    overlap_service = StandInService(overlap=True)
    with overlap_service.active():
        overlap_report = _collect(overlap_service)
    assert 1402 in {item["occurrence_key"] for item in overlap_report["occurrences"]}
    overlap_pages = {
        ev["page_offset"]
        for ev in overlap_report["location_evidence"]["1402"]
        if ev["source"] == "occurrence_search"
    }
    assert {0, 2} <= overlap_pages
    assert sum(
        item["occurrence_key"] == 1402
        for item in overlap_report["occurrences"]
    ) == 1

    for shard in report["shards"]:
        assert shard["status"] == "complete"
        for page in shard["confirmed_pages"]:
            assert page["returned"] <= 2
            assert page["offset"] < page["count"]
            assert page["offset"] + page["returned"] <= page["count"]

    assert report["counts"]["accepted_occurrences"] == len(report["occurrences"])
    assert report["query_wkt"]


def test_single_shard_failure_then_resume_only_unconfirmed_page(service):
    shards = _survey_shards()
    failing = next(s for s in shards if "180 -5" in s.query_wkt)
    service.fail_once_wkt = failing.query_wkt
    service.fail_once_offset = 2

    collector = SurveyCollector(
        SURVEY_WKT,
        page_size=2,
        max_vertices=5,
        candidate_keys=[4001, 4002, 4003, 4004],
        base_url=service.base_url,
        search_kwargs={"timeout": 10},
    )
    collector.run()
    before = collector.report()

    # The failed shard stopped at its unconfirmed page; every other shard kept
    # going to completion.
    failed_state = next(s for s in before["shards"] if s["id"] == failing.id)
    assert failed_state["status"] == "pending"
    assert failed_state["next_offset"] == 2
    assert len(failed_state["confirmed_pages"]) == 1
    assert all(
        s["status"] == "complete"
        for s in before["shards"]
        if s["id"] != failing.id
    )
    assert before["failures"]
    assert before["failures"][0]["shard_id"] == failing.id
    assert before["failures"][0]["offset"] == 2

    # Only the one unconfirmed page is requested on resume.
    service.log.clear()
    collector.resume()
    after = collector.report()
    resumed_requests = [
        entry for entry in service.log if entry[0] == "search"
    ]
    # S02 has three matching records.  The unconfirmed page at offset 2
    # returns the third record with endOfRecords=true, so exactly one search
    # request is needed on resume.
    assert resumed_requests[0][1] == failing.query_wkt
    assert [entry[2] for entry in resumed_requests] == [2]
    assert all(entry[1] == failing.query_wkt for entry in resumed_requests)
    assert after["shards"] == before["shards"] or all(
        s["status"] == "complete" for s in after["shards"]
    )
    after_keys = {item["occurrence_key"] for item in after["occurrences"]}
    before_keys = {item["occurrence_key"] for item in before["occurrences"]}
    # The missing page held 1103, S02's third record.
    assert after_keys - before_keys == {1103}
    assert after["query_wkt"] == before["query_wkt"]


def test_resumed_result_and_sources_match_uninterrupted_run():
    baseline_service = StandInService()
    with baseline_service.active():
        baseline = _collect(baseline_service)

    shards = _survey_shards()
    failing = next(s for s in shards if "180 -5" in s.query_wkt)
    fault_service = StandInService(
        fail_once_wkt=failing.query_wkt, fail_once_offset=2
    )
    with fault_service.active():
        collector = SurveyCollector(
            SURVEY_WKT,
            page_size=2,
            max_vertices=5,
            candidate_keys=[4001, 4002, 4003, 4004],
            base_url=fault_service.base_url,
            search_kwargs={"timeout": 10},
        )
        collector.run().resume()
        recovered = collector.report()

    assert result_fingerprint(baseline) == result_fingerprint(recovered)
    assert baseline["occurrences"] == recovered["occurrences"]
    assert baseline["location_evidence"] == recovered["location_evidence"]
    assert baseline["query_wkt"] == recovered["query_wkt"]
    assert recovered["failures"]


def test_candidate_fetch_failure_is_reviewed_then_resumed_without_duplicates():
    service = StandInService(fail_once_candidate=4001)
    with service.active():
        collector = SurveyCollector(
            SURVEY_WKT,
            page_size=2,
            max_vertices=5,
            candidate_keys=[4001, 4002, 4003, 4004],
            base_url=service.base_url,
            search_kwargs={"timeout": 10},
        )
        collector.run()
        before = collector.report()
        assert any(
            item["occurrence_key"] == 4001
            and item["reason"] == "candidate_lookup_failed"
            for item in before["review"]
        )

        service.log.clear()
        collector.resume()
        after = collector.report()

    assert [entry[1] for entry in service.log if entry[0] == "get"] == [4001]
    assert all(
        item["reason"] != "candidate_lookup_failed"
        for item in after["review"]
    )
    assert 4001 in {
        item["occurrence_key"]
        for item in after["review"]
    }
    candidate_evidence = [
        ev
        for ev in after["location_evidence"]["4001"]
        if ev["source"] == "candidate_get"
    ]
    assert len(candidate_evidence) == 1
