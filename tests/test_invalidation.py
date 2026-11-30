# SPDX-FileCopyrightText: 2015 Eric Larson
#
# SPDX-License-Identifier: Apache-2.0

"""
Invalidation and concurrent stream tests.

These drive the adapter with in-process urllib3 responses so they do not
depend on a live HTTP server.
"""

from __future__ import annotations

import io
import time
from email.utils import formatdate

import pytest
from requests import Session
from requests.models import PreparedRequest
from urllib3 import HTTPResponse

from cachecontrol.adapter import CacheControlAdapter
from cachecontrol.cache import DictCache
from cachecontrol.controller import CacheController

A = "https://a.example"
B = "https://b.example"


class EofFile:
    """A file object that mimics http.client and reports EOF via ``fp=None``."""

    def __init__(self, data: bytes) -> None:
        self.fp = io.BytesIO(data)

    def read(self, amt: int | None = None) -> bytes:
        assert self.fp is not None
        data = self.fp.read(amt)
        if not data:
            self.fp = None
        return data

    def close(self) -> None:
        self.fp = None


def make_response(
    body: bytes,
    headers: dict[str, str] | None = None,
    status: int = 200,
) -> HTTPResponse:
    response_headers = {
        "Date": formatdate(time.time(), usegmt=True),
        "Cache-Control": "max-age=3600",
        "Content-Type": "text/plain",
        **(headers or {}),
    }
    return HTTPResponse(
        body=EofFile(body),  # type: ignore[arg-type]
        headers=response_headers,
        status=status,
        preload_content=False,
        decode_content=False,
    )


class FakeOrigin:
    """Serve scripted responses for an adapter, in-process."""

    def __init__(self) -> None:
        self.responses: list[tuple[str, str, HTTPResponse]] = []
        self.requests: list[tuple[str, str]] = []

    def add(
        self,
        method: str,
        url: str,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
        status: int = 200,
    ) -> None:
        self.responses.append((method, url, make_response(body, headers, status)))

    def __call__(self, request, **kwargs):
        self.requests.append((request.method, request.url))
        for index, (method, url, response) in enumerate(self.responses):
            if method == request.method and url == request.url:
                del self.responses[index]
                return response
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")


class FakeAdapter(CacheControlAdapter):
    def __init__(self, origin: FakeOrigin, cache=None) -> None:
        super().__init__(DictCache() if cache is None else cache)
        self.origin = origin

    def _transport(self, request, stream, timeout, verify, cert, proxies):
        return self.build_response(request, self.origin(request))


@pytest.fixture()
def origin():
    return FakeOrigin()


@pytest.fixture()
def session(origin):
    sess = Session()
    sess.mount("https://", FakeAdapter(origin))
    yield sess
    sess.close()


def test_streamed_write_after_publication_is_dropped(origin, session):
    origin.add("GET", A + "/catalog/fall.csv", b"old inventory line\n")

    streamed = session.get(A + "/catalog/fall.csv", stream=True)
    assert streamed.status_code == 200
    iterator = streamed.iter_content(4)

    first_chunk = next(iterator)
    assert first_chunk

    origin.add(
        "PUT",
        A + "/catalog/current",
        status=200,
        headers={
            "Content-Location": "/catalog/fall.csv",
            "Link": '</catalog/current>; rel="alternate"',
        },
    )
    assert session.put(A + "/catalog/current", data=b"new").ok

    # Finish consuming the old stream: it must not repopulate the cache.
    body = first_chunk + b"".join(iterator)
    assert body == b"old inventory line\n"

    # A third reader should go to the origin (the cache was invalidated).
    origin.add("GET", A + "/catalog/fall.csv", b"new inventory line\n")
    fresh = session.get(A + "/catalog/fall.csv")
    assert fresh.from_cache is False
    assert fresh.content == b"new inventory line\n"


def test_new_get_wins_over_late_old_write(origin, session):
    origin.add("GET", A + "/catalog/fall.csv", b"old\n")
    streamed = session.get(A + "/catalog/fall.csv", stream=True)
    chunks = streamed.iter_content(2)
    next(chunks)

    origin.add("GET", A + "/catalog/fall.csv", b"new\n")
    fresh = session.get(A + "/catalog/fall.csv")
    assert fresh.from_cache is False
    assert fresh.content == b"new\n"

    b"".join(chunks)
    third = session.get(A + "/catalog/fall.csv")
    assert third.from_cache is True
    assert third.content == b"new\n"


def test_stale_redirect_hop_is_reacquired(origin, session):
    origin.add(
        "GET",
        A + "/catalog/current",
        status=301,
        headers={"Location": "/catalog/summer.csv"},
    )
    origin.add("GET", A + "/catalog/summer.csv", b"old body\n")

    old = session.get(A + "/catalog/current", stream=False)
    assert old.content == b"old body\n"

    # A cached redirect is served, but its Location is stale.
    origin.add(
        "PUT",
        A + "/catalog/current",
        status=200,
        headers={"Content-Location": "/catalog/fall.csv"},
    )
    origin.add(
        "GET",
        A + "/catalog/current",
        status=301,
        headers={"Location": "/catalog/fall.csv"},
    )
    origin.add("GET", A + "/catalog/fall.csv", b"new body\n")
    assert session.put(A + "/catalog/current", data=b"new").ok

    resp = session.get(A + "/catalog/current")
    assert resp.content == b"new body\n"
    assert resp.history[0].status_code == 301
    assert resp.history[0].headers["Location"] == "/catalog/fall.csv"


def test_write_on_failed_publication_is_kept(origin, session):
    origin.add("GET", A + "/catalog/fall.csv", b"old\n")
    streamed = session.get(A + "/catalog/fall.csv", stream=True)
    chunks = streamed.iter_content(2)
    next(chunks)

    origin.add("PUT", A + "/catalog/current", status=500)
    assert not session.put(A + "/catalog/current", data=b"new").ok

    b"".join(chunks)
    cached = session.get(A + "/catalog/fall.csv")
    assert cached.from_cache is True
    assert cached.content == b"old\n"


def test_other_zone_same_path_is_untouched(origin, session):
    origin.add("GET", B + "/catalog/fall.csv", b"zone b\n")
    zone_b = session.get(B + "/catalog/fall.csv")
    assert zone_b.from_cache is False

    origin.add("GET", A + "/catalog/fall.csv", b"zone a\n")
    assert session.get(A + "/catalog/fall.csv").content == b"zone a\n"

    origin.add(
        "PUT",
        A + "/catalog/current",
        status=200,
        headers={"Content-Location": "/catalog/fall.csv"},
    )
    assert session.put(A + "/catalog/current", data=b"new").ok

    again = session.get(B + "/catalog/fall.csv")
    assert again.from_cache is True
    assert again.content == b"zone b\n"


def test_only_redirect_received_before_publication(origin, session):
    # Prime the cache with the September directory and its body.
    origin.add(
        "GET",
        A + "/catalog/current",
        status=301,
        headers={"Location": "/catalog/autumn.csv"},
    )
    origin.add("GET", A + "/catalog/autumn.csv", b"old body\n")
    assert session.get(A + "/catalog/current").content == b"old body\n"

    # A reader gets only the old redirect. The origin is about to publish a
    # new edition, so its next hop has not yet been requested.
    in_flight = session.get(A + "/catalog/current", allow_redirects=False)
    assert in_flight.from_cache
    assert in_flight.headers["Location"] == "/catalog/autumn.csv"
    next_hop = in_flight.next
    assert next_hop is not None
    assert next_hop.url == A + "/catalog/autumn.csv"

    origin.add(
        "PUT",
        A + "/catalog/current",
        status=200,
        headers={"Content-Location": "/catalog/winter.csv"},
    )
    origin.add(
        "GET",
        A + "/catalog/current",
        status=301,
        headers={"Location": "/catalog/winter.csv"},
    )
    assert session.put(A + "/catalog/current", data=b"new").ok

    # The directory was revoked, so the next hop is re-resolved.
    origin.add("GET", A + "/catalog/winter.csv", b"new body\n")
    assert session.send(next_hop).content == b"new body\n"


def test_stale_304_cannot_overwrite_newer_entry(origin):
    cache = DictCache()
    controller = CacheController(cache)

    def request_for(url):
        request = PreparedRequest()
        request.prepare(method="GET", url=url)
        return request

    url = A + "/x"
    old_request = request_for(url)
    old_token = controller.begin_request()
    old = make_response(b"old\n", {"ETag": '"v1"', "Cache-Control": "max-age=0"})
    controller.cache_response(old_request, old, body=b"old\n", token=old_token)

    # The entry is invalidated by publication.
    put = PreparedRequest()
    put.prepare(method="PUT", url=A + "/c")
    controller.invalidate(put, make_response(b"", {"Content-Location": "/x"}))

    # A newer reader stores the replacement.
    new_request = request_for(url)
    new_token = controller.begin_request()
    new = make_response(b"new\n", {"ETag": '"v2"'})
    controller.cache_response(new_request, new, body=b"new\n", token=new_token)

    # Now the old revalidation's 304 arrives. It must not write the old
    # headers or body back over the newer entry.
    not_modified = make_response(
        b"", {"ETag": '"v1"', "Cache-Control": "max-age=3600"}, status=304
    )
    controller.update_cached_response(old_request, not_modified, token=old_token)

    cached = controller.cached_request(request_for(url))
    assert cached is not False
    assert cached.read() == b"new\n"
    assert cached.headers["ETag"] == '"v2"'
