from __future__ import annotations

import hashlib
import json
import logging
import pickle
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from twisted.internet.defer import Deferred

from scrapy import signals
from scrapy.exceptions import IgnoreRequest, NotConfigured
from scrapy.http import Request, Response
from scrapy.utils.defer import maybe_deferred_to_future
from scrapy.utils.response import response_from_dict

if TYPE_CHECKING:
    from collections.abc import Callable

    from scrapy.crawler import Crawler
    from scrapy.spiders import Spider


logger = logging.getLogger(__name__)

ENTRY_META = "entry"
PARSE_CONVENTION_META = "parse_convention"
SHARED_META = "shared_download"
TEXT_META = "shared_download_text"

# Set on a request, and on the response handed to it, when its outcome is
# reused from another entry or from a previous run.
_REUSED_META = "shared_download_reused"
# Set on redirects and retries triggered for an entry, so that they are not
# mistaken for fresh entry starts.
_INTERNAL_META = "shared_download_internal"

# Headers that a public GET may carry without making its response depend on
# the entry that sent it. Anything else disables sharing for that request.
_PUBLIC_HEADERS = frozenset(
    {
        b"accept",
        b"accept-encoding",
        b"accept-language",
        b"cache-control",
        b"connection",
        b"host",
        b"pragma",
        b"user-agent",
    }
)

# Request meta keys that do not change what the server returns, so they do not
# prevent sharing.
_IGNORED_META = frozenset(
    {
        ENTRY_META,
        PARSE_CONVENTION_META,
        SHARED_META,
        _REUSED_META,
        _INTERNAL_META,
        "dont_cache",
        "dont_filter",
        "dont_redirect",
        "dont_retry",
        "download_latency",
        "download_slot",
        "download_timeout",
        "is_start_request",
        "max_retry_times",
        "redirect_http_codes",
        "redirect_reasons",
        "redirect_ttl",
        "redirect_times",
        "redirect_urls",
        "retry_times",
        "skip_dupefilter_once",
    }
)


def _digest(value: Any) -> str:
    return hashlib.sha1(  # noqa: S324
        json.dumps(value, sort_keys=True, default=repr).encode()
    ).hexdigest()


def _entry_identity(request: Request) -> tuple[str, str] | None:
    entry = request.meta.get(ENTRY_META)
    if isinstance(entry, dict):
        issue, entry_id = entry.get("issue"), entry.get("id")
        if issue is not None and entry_id is not None:
            return str(issue), str(entry_id)
    issue = request.meta.get("issue")
    entry_id = request.meta.get("entry_id")
    if issue is not None and entry_id is not None:
        return str(issue), str(entry_id)
    return None


def _convention(request: Request) -> str:
    value = request.meta.get(PARSE_CONVENTION_META)
    return "" if value is None else str(value)


def _is_public(request: Request) -> bool:
    if request.method != "GET" or request.body or request.cookies:
        return False
    for name in request.headers:
        if name.lower() not in _PUBLIC_HEADERS:
            return False
    for key, value in request.meta.items():
        if key in _IGNORED_META:
            continue
        try:
            json.dumps(value, sort_keys=True)
        except (TypeError, ValueError):
            return False
    return True


def _attempt_key(request: Request) -> str | None:
    """Return a key for the actual download *request* would send, or ``None``
    when the request cannot be shared.

    Requests with the same public URL, method, headers and retry round share
    an attempt regardless of how many redirects led to them. Requests at
    different retry rounds stay separate, as a retry must ask the site again.
    """
    if not _is_public(request):
        return None
    headers = {
        name.decode("latin-1").lower(): [
            bytes(value).hex() for value in request.headers.getlist(name)
        ]
        for name in request.headers
        if name.lower() in _PUBLIC_HEADERS
    }
    return _digest(
        {
            "url": request.url,
            "method": request.method,
            "headers": headers,
            "retry_times": request.meta.get("retry_times", 0),
        }
    )


def _content_key(request: Request) -> str:
    """Key of the raw response body of the resource, independent of the parse
    convention, so every convention can assemble from the same download."""
    return _digest({"url": request.url, "method": request.method})


def _text_key(request: Request) -> str:
    """Key of the text assembled from a resource with a parse convention."""
    return _digest(
        {
            "url": request.url,
            "method": request.method,
            "convention": _convention(request),
        }
    )


@dataclass
class EntryRecord:
    """What one entry went through and produced.

    :attr:`visited_urls` lists the URLs requested for the entry, in order.
    :attr:`retries` describes each retry it went through. :attr:`text` is the
    text assembled for the entry, or ``None`` if it did not finish.
    :attr:`failure` describes why it did not finish. ``done`` is ``True`` once
    the entry has a final text or a failure.
    """

    issue: str
    id: str
    convention: str = ""
    visited_urls: list[str] = field(default_factory=list)
    retries: list[dict[str, Any]] = field(default_factory=list)
    text: str | None = None
    failure: dict[str, Any] | None = None
    content_url: str | None = None
    done: bool = False
    waiting_retry: bool = False

    def visit(self, url: str) -> None:
        if not self.visited_urls or self.visited_urls[-1] != url:
            self.visited_urls.append(url)

    def add_retry(self, url: str, status: int | None, reason: str, times: int) -> None:
        item = {"url": url, "status": status, "reason": reason, "times": times}
        if not self.retries or self.retries[-1] != item:
            self.retries.append(item)
        self.waiting_retry = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "issue": self.issue,
            "id": self.id,
            "convention": self.convention,
            "visited_urls": self.visited_urls,
            "retries": self.retries,
            "text": self.text,
            "failure": self.failure,
            "content_url": self.content_url,
            "done": self.done,
            "waiting_retry": self.waiting_retry,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EntryRecord:
        known = cls.__dataclass_fields__.keys()
        return cls(**{key: value for key, value in data.items() if key in known})


@dataclass(eq=False)
class _Attempt:
    waiters: list[Deferred[Any]] = field(default_factory=list, repr=False)


class SharedAttempts:
    """Registry of entries of the same issue and of shared downloads.

    The crawler exposes an instance as :attr:`Crawler.shared_attempts` when
    :setting:`SHARED_DOWNLOAD_ATTEMPTS` is enabled.

    Requests belonging to entries of one issue that ask the site for the same
    public resource share a single download while it is in progress, and the
    text assembled from a resource is stored per parse convention so that
    later entries reuse it instead of downloading and parsing it again. Each
    entry keeps its own redirect limit and its own record of the URLs it
    visited, its retries, and its final text or failure reason.

    Records and assembled content are saved in the :ref:`job directory
    <job-dir>` when one is configured, so a cleanly stopped crawl can resume
    finished entries and queued retries. Sending again an entry that already
    has a record queries it instead of starting the entry anew.
    """

    def __init__(self, crawler: Crawler) -> None:
        self.crawler = crawler
        self.settings = crawler.settings
        if not self.settings.getbool("SHARED_DOWNLOAD_ATTEMPTS"):
            raise NotConfigured
        jobdir = self.settings["JOBDIR"]
        self.path: Path | None = (
            Path(jobdir, "shared_attempts.pickle") if jobdir else None
        )
        self.records: dict[tuple[str, str], EntryRecord] = {}
        self._attempts: dict[str, _Attempt] = {}
        self._shared: dict[str, tuple[dict[str, Any] | None, str | None]] = {}
        self._content: dict[str, dict[str, Any]] = {}
        self._text: dict[str, str] = {}
        self._load()

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> SharedAttempts:
        attempts = cls(crawler)
        crawler.signals.connect(attempts.spider_closed, signal=signals.spider_closed)
        return attempts

    def spider_closed(self, spider: Spider) -> None:
        self.save()

    # Persistence

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            with self.path.open("rb") as f:
                data = pickle.load(f)  # noqa: S301
        except Exception:
            logger.warning(
                f"Could not read shared download attempts from {self.path}.",
                exc_info=True,
                extra={"spider": self.crawler.spider},
            )
            return
        self.records = {
            tuple(key): EntryRecord.from_dict(value)
            for key, value in data.get("records", {}).items()
        }
        self._content = data.get("content", {})
        self._text = data.get("text", {})

    def save(self) -> None:
        if self.path is None:
            return
        try:
            with self.path.open("wb") as f:
                pickle.dump(
                    {
                        "records": {
                            key: record.to_dict()
                            for key, record in self.records.items()
                        },
                        "content": self._content,
                        "text": self._text,
                    },
                    f,
                    protocol=4,
                )
        except Exception:
            logger.warning(
                f"Could not store shared download attempts in {self.path}.",
                exc_info=True,
                extra={"spider": self.crawler.spider},
            )

    # Records

    def record(self, request: Request) -> EntryRecord | None:
        identity = _entry_identity(request)
        if identity is None:
            return None
        record = self.records.get(identity)
        if record is None:
            record = self.records[identity] = EntryRecord(
                issue=identity[0],
                id=identity[1],
                convention=_convention(request),
            )
        elif record.done:
            # Re-sending a finished entry queries its record; it does not
            # change what the entry went through.
            return record
        elif (
            record.waiting_retry
            and _attempt_key(request) is not None
            and not request.meta.get("retry_times")
            and not request.meta.get("redirect_times")
            and not request.meta.get("redirect_urls")
        ):
            # A fresh start of an entry that already has a retry queued is
            # going to be ignored; it did not reach the site.
            return record
        record.visit(request.url)
        return record

    def query(self, issue: str, entry_id: str) -> EntryRecord | None:
        """Return the record of the entry with *entry_id* in *issue*, if any.

        Use it to query the progress of an entry that was already sent, e.g.
        after resuming a crawl.
        """
        return self.records.get((str(issue), str(entry_id)))

    # Attempts

    def begin(self, key: str) -> _Attempt | None:
        """Return the attempt for *key*, creating it if needed.

        ``None`` means that the attempt was already in progress and the caller
        must wait for it.
        """
        attempt = self._attempts.get(key)
        if attempt is not None:
            return None
        attempt = self._attempts[key] = _Attempt()
        return attempt

    def shared(self, request: Request) -> tuple[Response | None, str | None] | None:
        """Return the outcome already produced for *request*'s attempt during
        this crawl, or ``None`` when it must still be downloaded."""
        key = _attempt_key(request)
        if key is None:
            return None
        stored = self._shared.get(key)
        if stored is None:
            return None
        data, error = stored
        return (response_from_dict(data) if data else None), error

    def store_shared(
        self, request: Request, response: Response | None, error: str | None
    ) -> None:
        key = _attempt_key(request)
        if key is not None:
            self._shared[key] = (
                response.to_dict() if response is not None else None,
                error,
            )

    def wait(self, key: str) -> Deferred[Any]:
        waiter: Deferred[Any] = Deferred()
        attempt = self._attempts.get(key)
        if attempt is None:
            waiter.callback(None)
        else:
            attempt.waiters.append(waiter)
        return waiter

    def release(
        self, key: str, outcome: tuple[Response | None, Exception | None]
    ) -> None:
        attempt = self._attempts.pop(key, None)
        if attempt is None:
            return
        for waiter in attempt.waiters:
            if not waiter.called:
                waiter.callback(outcome)
        attempt.waiters.clear()

    # Content and assembled text

    def content(self, request: Request) -> Response | None:
        stored = self._content.get(_content_key(request))
        if stored is None:
            return None
        return response_from_dict(stored)

    def store_content(self, request: Request, response: Response) -> None:
        self._content[_content_key(request)] = response.to_dict()

    def text(self, request: Request) -> str | None:
        return self._text.get(_text_key(request))

    def store_text(self, request: Request, text: str) -> None:
        self._text[_text_key(request)] = text


class SharedAttemptsMiddleware:
    """Downloader middleware implementing :setting:`SHARED_DOWNLOAD_ATTEMPTS`."""

    def __init__(self, crawler: Crawler) -> None:
        self.crawler = crawler
        self.settings = crawler.settings
        self.attempts: SharedAttempts = crawler.shared_attempts
        self.max_redirect_times: int = self.settings.getint("REDIRECT_MAX_TIMES")
        self.redirect_http_codes: set[int] = {
            int(code) for code in self.settings.getlist("REDIRECT_HTTP_CODES")
        }
        self.retry_http_codes: set[int] = {
            int(code) for code in self.settings.getlist("RETRY_HTTP_CODES")
        }
        self.retry_times: int = self.settings.getint("RETRY_TIMES")

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> SharedAttemptsMiddleware:
        if not crawler.settings.getbool("SHARED_DOWNLOAD_ATTEMPTS"):
            raise NotConfigured
        return cls(crawler)

    # Request side

    async def process_request(
        self, request: Request, spider: Spider | None = None
    ) -> Response | None:
        attempts = self.attempts
        record = attempts.record(request)

        if (
            record is not None
            and (record.done or record.waiting_retry)
            and self._is_fresh_entry_start(request)
        ):
            # The entry already has a record, possibly with a retry queued from
            # an earlier run: query it instead of starting it anew.
            request.meta[_INTERNAL_META] = True
            raise IgnoreRequest(
                f"Entry {record.id!r} of issue {record.issue!r} already has a record"
            )

        if record is None:
            return None

        # Reuse the final content already downloaded for this URL. If the text
        # was assembled with this entry's parse convention, reuse it as is;
        # otherwise assemble it from the stored body below.
        text = attempts.text(request)
        content = attempts.content(request)
        if content is not None:
            request.meta[_REUSED_META] = True
            response = content.replace(request=request)
            response.meta[_REUSED_META] = True
            if text is not None:
                response.meta[TEXT_META] = text
                record.text = text
                record.content_url = response.url
                record.done = True
                record.waiting_retry = False
            return response

        key = _attempt_key(request)
        if key is None:
            return None

        shared = attempts.shared(request)
        if shared is not None:
            shared_response, error = shared
            request.meta[_REUSED_META] = True
            if error is not None:
                raise IgnoreRequest(error)
            assert shared_response is not None
            clone = shared_response.replace(request=request)
            clone.meta[_REUSED_META] = True
            return clone

        if attempts.begin(key) is None:
            # Another entry downloads this resource right now: wait for its
            # raw outcome and reuse it instead of downloading it again.
            outcome = await maybe_deferred_to_future(attempts.wait(key))
            if outcome is None:
                return None
            waited_response, exception = outcome
            if exception is not None:
                request.meta[_REUSED_META] = True
                raise self._clone_exception(exception)
            assert waited_response is not None
            request.meta[_REUSED_META] = True
            waited_clone: Response = waited_response.replace(request=request)
            waited_clone.meta[_REUSED_META] = True
            return waited_clone
        return None

    def _is_fresh_entry_start(self, request: Request) -> bool:
        if request.meta.get(_INTERNAL_META):
            return False
        if request.meta.get("retry_times"):
            return False
        if request.meta.get("redirect_times"):
            return False
        return not request.meta.get("redirect_urls")

    # Response side

    async def process_response(
        self, request: Request, response: Response, spider: Spider | None = None
    ) -> Response:
        attempts = self.attempts
        reused = bool(request.meta.get(_REUSED_META))
        record = attempts.record(request)

        if record is not None:
            # Each entry records what this response means for it, even when the
            # response itself was reused from another entry's download.
            self._record_outcome(request, response, record)

        key = _attempt_key(request)
        if key is not None and not reused:
            attempts.release(key, (response, None))
            attempts.store_shared(request, response, None)

        if record is not None and not reused:
            self._store_final(request, response, record, spider)
        elif (
            record is not None
            and reused
            and not record.done
            and 200 <= response.status < 300
        ):
            # The response came from another entry's download; assemble the
            # text for this entry's parse convention from it.
            text = self._assemble(spider, request, response)
            if text is not None:
                response.request = response.request or request
                response.meta[TEXT_META] = text
                record.text = text
                record.content_url = response.url
                record.done = True
                record.waiting_retry = False
        # A redirect or a retry built from this request must download on its
        # own, even if this response was reused.
        request.meta.pop(_REUSED_META, None)
        return response

    async def process_exception(
        self, request: Request, exception: Exception, spider: Spider | None = None
    ) -> None:
        attempts = self.attempts
        reused = bool(request.meta.get(_REUSED_META))
        if reused:
            return
        record = attempts.record(request)
        key = _attempt_key(request)
        if key is not None:
            attempts.release(key, (None, self._clone_exception(exception)))
            attempts.store_shared(request, None, exception.__class__.__name__)
        if (
            record is not None
            and not record.done
            and not request.meta.get(_INTERNAL_META)
        ):
            # Ignoring a re-sent entry because it already has a record is not a
            # failure of that entry; a queued retry, if any, is still pending.
            if isinstance(exception, IgnoreRequest):
                self._mark_failure(record, request, "ignored", None)
            elif not self._will_retry_exception(request):
                self._mark_failure(record, request, exception.__class__.__name__, None)
        return

    # Outcome bookkeeping

    def _record_outcome(
        self, request: Request, response: Response, record: EntryRecord
    ) -> None:
        status = response.status
        location = response.headers.get("Location")

        if status in self.redirect_http_codes and location is not None:
            if request.meta.get("dont_redirect"):
                return
            ttl = request.meta.get("redirect_ttl", self.max_redirect_times)
            redirects = request.meta.get("redirect_times", 0) + 1
            if not ttl or redirects > self.max_redirect_times:
                self._mark_failure(
                    record,
                    request,
                    "max redirections reached",
                    status,
                    location=location.decode("latin-1"),
                )
            return

        if status in self.retry_http_codes and not request.meta.get("dont_retry"):
            retry_times = request.meta.get("retry_times", 0)
            max_retry_times = request.meta.get("max_retry_times", self.retry_times)
            if retry_times < max_retry_times:
                record.add_retry(request.url, status, "retry", retry_times + 1)
                return

        if not 200 <= status < 300:
            self._mark_failure(record, request, "http error", status)

    def _store_final(
        self,
        request: Request,
        response: Response,
        record: EntryRecord,
        spider: Spider | None,
    ) -> None:
        if not 200 <= response.status < 300:
            return
        if "Location" in response.headers and (
            response.status in self.redirect_http_codes
        ):
            return
        text = self._assemble(spider, request, response)
        if text is None:
            return
        self.attempts.store_content(request, response)
        self.attempts.store_text(request, text)
        if response.request is None:
            response.request = request
        if response.request is not None:
            response.meta[TEXT_META] = text
        record.text = text
        record.content_url = response.url
        record.done = True
        record.waiting_retry = False

    def _mark_failure(
        self,
        record: EntryRecord,
        request: Request,
        reason: str,
        status: int | None,
        *,
        location: str | None = None,
    ) -> None:
        if record.done:
            return
        failure: dict[str, Any] = {
            "url": request.url,
            "status": status,
            "reason": reason,
        }
        if location is not None:
            failure["location"] = location
        record.failure = failure
        record.done = True
        record.waiting_retry = False

    def _will_retry_exception(self, request: Request) -> bool:
        if request.meta.get("dont_retry"):
            return False
        retry_times = int(request.meta.get("retry_times", 0))
        max_retry_times = int(request.meta.get("max_retry_times", self.retry_times))
        return retry_times < max_retry_times

    def _assemble(
        self, spider: Spider | None, request: Request, response: Response
    ) -> str | None:
        spider = spider or self.crawler.spider
        convention = request.meta.get(PARSE_CONVENTION_META)
        parsers = getattr(spider, "parse_conventions", None) or {}
        parser: Callable[[Response], Any] | None = (
            parsers.get(convention) if convention is not None else None
        )
        if parser is not None:
            if getattr(parser, "__self__", None) is None and hasattr(
                parser, "__name__"
            ):
                parser = getattr(spider, parser.__name__, parser)
            return str(parser(response))
        try:
            return response.text
        except AttributeError:
            return None

    @staticmethod
    def _clone_exception(exception: Exception) -> Exception:
        try:
            clone = exception.__class__(*exception.args)
        except Exception:  # pragma: no cover - unusual exception classes
            return exception
        for attr in ("request", "response"):
            if hasattr(exception, attr):
                setattr(clone, attr, getattr(exception, attr))
        return clone


class SharedAttemptsSpiderMiddleware:
    """Spider middleware that lets entries of the same issue coexist.

    Entry requests are marked as not to be filtered out, so that two entries
    asking for the same URL both start; their downloads are coalesced later by
    :class:`SharedAttemptsMiddleware`.
    """

    def __init__(self, crawler: Crawler) -> None:
        self.crawler = crawler

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> SharedAttemptsSpiderMiddleware:
        if not crawler.settings.getbool("SHARED_DOWNLOAD_ATTEMPTS"):
            raise NotConfigured
        return cls(crawler)

    async def process_start(self, start: Any) -> Any:
        async for item in start:
            if isinstance(item, Request) and _entry_identity(item) is not None:
                item.dont_filter = True
            yield item
