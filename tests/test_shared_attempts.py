from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from scrapy import Request, Spider, signals
from scrapy.core.downloader.handlers.base import BaseDownloadHandler
from scrapy.http import HtmlResponse, Response
from scrapy.utils.defer import _schedule_coro
from scrapy.utils.test import get_crawler
from tests.utils.decorators import coroutine_test

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from scrapy.crawler import Crawler


class ScriptedHandler(BaseDownloadHandler):
    """Answer ``http://scripted.invalid`` URLs from a script kept in a
    class-level variable, counting the actual downloads per URL.

    ``phases`` maps a path to a list of responses consumed one per download;
    the last entry repeats. A response is ``(status, location, body_key)``.
    """

    phases: dict[str, list[tuple[int, str | None, bytes]]] = {}
    bodies: dict[str, bytes] = {}
    counts: dict[str, int] = {}
    log: list[str] = []

    async def download_request(self, request: Request) -> Response:
        path = request.url.removeprefix("http://scripted.invalid")
        type(self).counts[path] = type(self).counts.get(path, 0) + 1
        type(self).log.append(path)
        phases = type(self).phases.get(path)
        if phases:
            index = min(type(self).counts[path] - 1, len(phases) - 1)
            status, location, body = phases[index]
        elif path in type(self).bodies:
            status, location, body = 200, None, type(self).bodies[path]
        else:
            status, location, body = 404, None, b""
        headers = {}
        if location is not None:
            headers["Location"] = location
        if status >= 300:
            return HtmlResponse(
                request.url, status=status, headers=headers, body=b"", encoding="utf-8"
            )
        return HtmlResponse(
            request.url,
            status=status,
            headers={"Content-Type": "text/html; charset=utf-8"},
            body=body,
            encoding="utf-8",
        )


class _Base(Spider):
    name = "shared"

    def __init__(self, entries: list[dict[str, Any]] | None = None, **kw: Any):
        super().__init__(**kw)
        self.entries = entries or []
        self.results: dict[str, Any] = {}

    async def start(self) -> AsyncIterator[Request]:
        for entry in self.entries:
            meta = {"entry": entry}
            if "convention" in entry:
                meta["parse_convention"] = entry["convention"]
            yield Request(entry["url"], meta=meta)


class IssueSpider(_Base):
    name = "shared_issue"

    def parse(self, response: Response) -> None:
        entry = response.meta["entry"]
        record = self.crawler.shared_attempts.query(entry["issue"], entry["id"])
        text = response.meta.get("shared_download_text", response.text)
        self.results[entry["id"]] = {
            "text": text,
            "record": record,
        }


class ConventionSpider(_Base):
    name = "shared_convention"

    def parse(self, response: Response) -> None:
        entry = response.meta["entry"]
        record = self.crawler.shared_attempts.query(entry["issue"], entry["id"])
        text = response.meta.get("shared_download_text", response.text)
        self.results[entry["id"]] = {"text": text, "record": record}

    def parse_upper(self, response: Response) -> str:
        return response.text.upper()

    parse_conventions = {"upper": parse_upper}


def _crawler(spider: type[Spider], **settings: Any) -> Crawler:
    return get_crawler(
        spider,
        {
            "SHARED_DOWNLOAD_ATTEMPTS": True,
            "HTTPCACHE_ENABLED": False,
            "REFERER_ENABLED": False,
            "REDIRECT_MAX_TIMES": 2,
            "RETRY_TIMES": 1,
            "DOWNLOAD_HANDLERS": {"http": ScriptedHandler},
            **settings,
        },
    )


MORNING = "<html><body><h1>早间通告</h1></body></html>".encode()
CORRECTION = "<html><body><h1>更正通告</h1></body></html>".encode()


def _reset() -> None:
    ScriptedHandler.phases = {
        "/a": [(302, "/x", b"")],
        "/b": [(302, "/relay", b"")],
        "/c": [(302, "/y", b"")],
        "/d": [(302, "/x", b"")],
        "/relay": [(302, "/x", b"")],
        "/x": [(200, None, b"")],
        "/y": [(200, None, MORNING)],
        "/z": [(200, None, CORRECTION)],
    }
    ScriptedHandler.bodies = {"/y": MORNING, "/z": CORRECTION}
    ScriptedHandler.counts = {}
    ScriptedHandler.log = []


@coroutine_test
async def test_content_shared_between_entries() -> None:
    _reset()
    ScriptedHandler.phases["/c"] = [(302, "/x", b"")]
    ScriptedHandler.phases["/x"] = [(200, None, MORNING)]
    ScriptedHandler.bodies["/x"] = MORNING
    entries = [
        {"issue": "I", "id": "C", "url": "http://scripted.invalid/c"},
        {"issue": "I", "id": "A", "url": "http://scripted.invalid/a"},
    ]
    crawler = _crawler(IssueSpider)
    await crawler.crawl_async(entries=entries)

    assert ScriptedHandler.counts.get("/x") == 1
    record_a = crawler.shared_attempts.query("I", "A")
    assert record_a is not None
    assert record_a.done
    assert record_a.text is not None
    assert "早间通告" in record_a.text
    assert record_a.visited_urls == [
        "http://scripted.invalid/a",
        "http://scripted.invalid/x",
    ]


@coroutine_test
async def test_conventions_have_own_text() -> None:
    _reset()
    entries = [
        {"issue": "I", "id": "plain", "url": "http://scripted.invalid/y"},
        {
            "issue": "I",
            "id": "upper",
            "url": "http://scripted.invalid/y",
            "convention": "upper",
        },
    ]
    crawler = _crawler(ConventionSpider)
    await crawler.crawl_async(entries=entries)
    assert isinstance(crawler.spider, ConventionSpider)
    assert crawler.spider.results["plain"]["text"] == MORNING.decode()
    assert crawler.spider.results["upper"]["text"] == MORNING.decode().upper()
    assert ScriptedHandler.counts.get("/y") == 1


@coroutine_test
async def test_redirect_limit_is_per_entry() -> None:
    _reset()
    ScriptedHandler.phases["/x"] = [(302, "/x", b"")]
    entries = [
        {"issue": "I", "id": "A", "url": "http://scripted.invalid/a"},
    ]
    crawler = _crawler(IssueSpider)
    await crawler.crawl_async(entries=entries)
    record = crawler.shared_attempts.query("I", "A")
    assert record is not None
    assert record.done
    assert record.failure is not None
    assert record.failure["reason"] == "max redirections reached"
    assert record.failure["location"] == "/x"


class ResumeSpider(_Base):
    name = "shared_resume"

    def __init__(self, entries=None, stop_after_retry=False, **kw):
        super().__init__(entries=entries, **kw)
        self.stop_after_retry = stop_after_retry

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        if spider.stop_after_retry:
            crawler.signals.connect(spider.on_scheduled, signals.request_scheduled)
        return spider

    def on_scheduled(self, request, spider):
        if request.meta.get("retry_times") and not getattr(self, "_stopping", False):
            # The retry has just been queued: stop cleanly before it is sent.
            self._stopping = True
            _schedule_coro(self.crawler.engine.close_spider_async(reason="shutdown"))

    def parse(self, response):
        entry = response.meta["entry"]
        record = self.crawler.shared_attempts.query(entry["issue"], entry["id"])
        text = response.meta.get("shared_download_text", response.text)
        self.results[entry["id"]] = {"text": text, "record": record}

    def errback(self, failure):
        request = failure.request
        entry = request.meta.get("entry") or {}
        record = self.crawler.shared_attempts.query(
            entry.get("issue", ""), entry.get("id", "")
        )
        self.results[entry.get("id", "?")] = {
            "failure": str(failure.value),
            "record": record,
        }


@coroutine_test
async def test_shared_503_and_single_retry() -> None:
    """C assembles the morning notice. A (one hop to /x) and B (two hops) both
    hit /x, which is 503 and is then retried once; the retry gets a 302 to /y.
    A follows it within its own redirect budget and reuses C's text; B exceeds
    its budget and records the failed location without reaching /y."""
    _reset()
    ScriptedHandler.phases["/c"] = [(302, "/y", b"")]
    ScriptedHandler.phases["/a"] = [(302, "/x", b"")]
    ScriptedHandler.phases["/b"] = [(302, "/relay", b"")]
    ScriptedHandler.phases["/relay"] = [(302, "/x", b"")]
    # The first /x download is 503; the single shared retry then gets a 302 to
    # /y.
    ScriptedHandler.phases["/x"] = [
        (503, None, b""),
        (302, "/y", b""),
    ]
    entries = [
        {"issue": "issue-1", "id": "C", "url": "http://scripted.invalid/c"},
        {"issue": "issue-1", "id": "A", "url": "http://scripted.invalid/a"},
        {"issue": "issue-1", "id": "B", "url": "http://scripted.invalid/b"},
    ]
    crawler = _crawler(IssueSpider)
    await crawler.crawl_async(entries=entries)

    record_c = crawler.shared_attempts.query("issue-1", "C")
    record_a = crawler.shared_attempts.query("issue-1", "A")
    record_b = crawler.shared_attempts.query("issue-1", "B")
    assert record_c is not None
    assert record_c.text
    assert "早间通告" in record_c.text
    assert record_a is not None
    assert record_a.done
    assert not record_a.failure
    assert record_a.text is not None
    assert "早间通告" in record_a.text
    assert record_b is not None
    assert record_b.done
    assert record_b.failure is not None
    assert record_b.failure["reason"] == "max redirections reached"
    assert record_b.failure["location"] == "/y"
    assert "http://scripted.invalid/y" not in record_b.visited_urls
    # Both entries saw the same 503 and the same single retry.
    assert record_a.retries
    assert record_b.retries
    assert record_a.retries[0]["status"] == 503
    assert record_a.retries[0]["times"] == 1
    assert record_b.retries[0]["status"] == 503
    # C's /y was downloaded and assembled once, and never again.
    assert ScriptedHandler.counts.get("/y") == 1
    # /x is downloaded once for the 503 and once for the single shared retry.
    assert ScriptedHandler.counts.get("/x") == 2


@pytest.mark.parametrize("order", [("A", "B"), ("B", "A")])
@coroutine_test
async def test_whoever_reaches_x_first(order) -> None:
    _reset()
    ScriptedHandler.phases["/c"] = [(302, "/y", b"")]
    ScriptedHandler.phases["/a"] = [(302, "/x", b"")]
    ScriptedHandler.phases["/b"] = [(302, "/relay", b"")]
    ScriptedHandler.phases["/relay"] = [(302, "/x", b"")]
    ScriptedHandler.phases["/x"] = [(503, None, b""), (302, "/y", b"")]
    urls = {"A": "/a", "B": "/b", "C": "/c"}
    entries = [
        {"issue": "issue-1", "id": key, "url": "http://scripted.invalid" + urls[key]}
        for key in (*order, "C")
    ]
    crawler = _crawler(IssueSpider)
    await crawler.crawl_async(entries=entries)
    record_a = crawler.shared_attempts.query("issue-1", "A")
    record_b = crawler.shared_attempts.query("issue-1", "B")
    assert record_a is not None
    assert record_a.text
    assert "早间通告" in record_a.text
    assert record_b is not None
    assert record_b.failure is not None
    assert record_b.failure["reason"] == "max redirections reached"
    assert record_b.failure["location"] == "/y"
    assert ScriptedHandler.counts.get("/y") == 1
    assert ScriptedHandler.counts.get("/x") == 2


@coroutine_test
async def test_new_entry_gets_correction_and_others_keep_their_conclusion(
    tmp_path,
) -> None:
    _reset()
    jobdir = str(tmp_path / "job")
    ScriptedHandler.phases["/c"] = [(302, "/y", b"")]
    ScriptedHandler.phases["/a"] = [(302, "/x", b"")]
    ScriptedHandler.phases["/b"] = [(302, "/relay", b"")]
    ScriptedHandler.phases["/relay"] = [(302, "/x", b"")]
    ScriptedHandler.phases["/x"] = [(503, None, b""), (302, "/y", b"")]
    crawler = _crawler(IssueSpider, JOBDIR=jobdir)
    await crawler.crawl_async(
        entries=[
            {"issue": "issue-1", "id": "C", "url": "http://scripted.invalid/c"},
            {"issue": "issue-1", "id": "A", "url": "http://scripted.invalid/a"},
            {"issue": "issue-1", "id": "B", "url": "http://scripted.invalid/b"},
        ]
    )
    record_c = crawler.shared_attempts.query("issue-1", "C")
    record_a = crawler.shared_attempts.query("issue-1", "A")
    record_b = crawler.shared_attempts.query("issue-1", "B")

    # A new entry D reaches /x, which now redirects to /z (the correction).
    # A, B and C are sent again: they query their stored records.
    ScriptedHandler.phases["/x"] = [(302, "/z", b"")]
    ScriptedHandler.phases["/d"] = [(302, "/x", b"")]
    ScriptedHandler.counts = {}
    crawler = _crawler(IssueSpider, JOBDIR=jobdir)
    await crawler.crawl_async(
        entries=[
            {"issue": "issue-1", "id": "C", "url": "http://scripted.invalid/c"},
            {"issue": "issue-1", "id": "A", "url": "http://scripted.invalid/a"},
            {"issue": "issue-1", "id": "B", "url": "http://scripted.invalid/b"},
            {"issue": "issue-1", "id": "D", "url": "http://scripted.invalid/d"},
        ]
    )
    record_d = crawler.shared_attempts.query("issue-1", "D")
    assert record_d is not None
    assert record_d.done
    assert record_d.text is not None
    assert "更正通告" in record_d.text
    assert record_d.visited_urls == [
        "http://scripted.invalid/d",
        "http://scripted.invalid/x",
        "http://scripted.invalid/z",
    ]
    # A, B and C kept the conclusion they reached the first time.
    assert crawler.shared_attempts.query("issue-1", "C") == record_c
    assert crawler.shared_attempts.query("issue-1", "A") == record_a
    assert crawler.shared_attempts.query("issue-1", "B") == record_b
    assert record_c is not None
    assert record_c.text
    assert "早间通告" in record_c.text
    assert record_a is not None
    assert record_a.text
    assert "早间通告" in record_a.text
    assert record_b is not None
    assert record_b.failure is not None
    # A, B and C were not downloaded again.
    assert ScriptedHandler.counts == {"/d": 1, "/x": 1, "/z": 1}


@coroutine_test
async def test_resume_persists_records_and_reuses_content(tmp_path) -> None:
    _reset()
    jobdir = str(tmp_path / "job")
    # C assembles the morning notice from /c -> /y.
    crawler = _crawler(IssueSpider, JOBDIR=jobdir)
    await crawler.crawl_async(
        entries=[{"issue": "issue-1", "id": "C", "url": "http://scripted.invalid/c"}]
    )
    assert ScriptedHandler.counts.get("/y") == 1

    # A and B reach /x, which is 503 and is retried once within the same run,
    # so both entries have a retry on record and then fail; the state is saved.
    ScriptedHandler.counts = {}
    ScriptedHandler.log = []
    ScriptedHandler.phases["/a"] = [(302, "/x", b"")]
    ScriptedHandler.phases["/b"] = [(302, "/relay", b"")]
    ScriptedHandler.phases["/relay"] = [(302, "/x", b"")]
    ScriptedHandler.phases["/x"] = [(503, None, b"")]
    crawler = _crawler(IssueSpider, JOBDIR=jobdir)
    await crawler.crawl_async(
        entries=[
            {"issue": "issue-1", "id": "A", "url": "http://scripted.invalid/a"},
            {"issue": "issue-1", "id": "B", "url": "http://scripted.invalid/b"},
        ]
    )
    record_a = crawler.shared_attempts.query("issue-1", "A")
    assert record_a is not None
    assert record_a.retries

    # Resume: /x now redirects to /y. Re-sending A and B queries their stored
    # records instead of restarting them, so /x is not requested again. A new
    # entry D, which has no record, follows /d -> /x -> /z and assembles the
    # correction notice.
    ScriptedHandler.phases["/x"] = [(302, "/z", b"")]
    ScriptedHandler.phases["/d"] = [(302, "/x", b"")]
    ScriptedHandler.counts = {}
    ScriptedHandler.log = []
    crawler = _crawler(IssueSpider, JOBDIR=jobdir)
    await crawler.crawl_async(
        entries=[
            {"issue": "issue-1", "id": "A", "url": "http://scripted.invalid/a"},
            {"issue": "issue-1", "id": "B", "url": "http://scripted.invalid/b"},
            {"issue": "issue-1", "id": "D", "url": "http://scripted.invalid/d"},
        ]
    )
    record_d = crawler.shared_attempts.query("issue-1", "D")
    assert record_d is not None
    assert record_d.done
    assert record_d.text is not None
    assert "更正通告" in record_d.text
    # A and B kept their earlier conclusion; their records are unchanged.
    assert crawler.shared_attempts.query("issue-1", "A") == record_a
    # /y was not downloaded again: A never restarted.
    assert ScriptedHandler.counts.get("/y", 0) == 0


@coroutine_test
async def test_resume_processes_queued_retry(tmp_path) -> None:
    _reset()
    jobdir = str(tmp_path / "job")
    # A reaches /x, which is 503, so a retry is queued. Stop cleanly while the
    # retry is still queued, before it is sent.
    ScriptedHandler.phases["/a"] = [(302, "/x", b"")]
    ScriptedHandler.phases["/x"] = [(503, None, b"")]
    crawler = _crawler(ResumeSpider, JOBDIR=jobdir)
    await crawler.crawl_async(
        entries=[{"issue": "issue-1", "id": "A", "url": "http://scripted.invalid/a"}],
        stop_after_retry=True,
    )
    saved = crawler.shared_attempts.query("issue-1", "A")
    assert saved is not None
    assert not saved.done
    assert saved.waiting_retry
    assert saved.retries

    # Resume: the queued retry reaches /x, which now redirects to /y. The
    # re-sent A entry queries its record instead of downloading /a again.
    ScriptedHandler.phases["/x"] = [(302, "/y", b"")]
    ScriptedHandler.counts = {}
    ScriptedHandler.log = []
    crawler = _crawler(ResumeSpider, JOBDIR=jobdir)
    await crawler.crawl_async(
        entries=[{"issue": "issue-1", "id": "A", "url": "http://scripted.invalid/a"}]
    )
    record = crawler.shared_attempts.query("issue-1", "A")
    assert record is not None
    assert record.done
    assert record.failure is None
    assert record.text is not None
    assert "早间通告" in record.text
    assert ScriptedHandler.log == ["/x", "/y"]
    # The re-sent start was ignored, so it did not add a visit.
    assert record.visited_urls == [
        "http://scripted.invalid/a",
        "http://scripted.invalid/x",
        "http://scripted.invalid/y",
    ]
