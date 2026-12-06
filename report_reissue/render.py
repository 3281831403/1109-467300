"""Render the grouped report body and paginate it into signed pages.

Only Mako renders body lines.  The module produces the body text plus an
ownership vector that records, for each body line, the customer approved to
carry it.  Pagination then cuts that vector into pages and stamps each page
with the report footer.

A group split by a newly approved condition renders as two consecutive
segments of the same Mako group template.  Their concatenation is byte
identical to the unsplit group; the boundary simply means the next kept line
starts a new page.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Iterable
from typing import Optional

from mako.lookup import TemplateLookup

from .model import Customer
from .model import Manifest
from .model import Page
from .model import ReportParams

TEMPLATE_DIR = os.path.join(os.path.dirname(__file__), "templates")
_TEMPLATE_IMPORTS = [
    "from report_reissue.filters import trim_rows, drop_blank, mark_checked"
]


def _lookup() -> TemplateLookup:
    return TemplateLookup(
        directories=[TEMPLATE_DIR],
        imports=_TEMPLATE_IMPORTS,
        default_filters=["str"],
    )


def _template(lookup: Optional[TemplateLookup], name: str):
    return (lookup or _lookup()).get_template(name)


def render_raw_body(
    customers: Iterable[Customer],
    params: ReportParams,
    lookup: Optional[TemplateLookup] = None,
) -> str:
    """Render the unfiltered body: rows and separators only."""

    return _template(lookup, "body.mako").render(
        customers=list(customers), params=params
    )


def render_body(
    customers: Iterable[Customer],
    params: ReportParams,
    lookup: Optional[TemplateLookup] = None,
) -> str:
    """Render the body with the approved blank-line filter applied."""

    raw = render_raw_body(customers, params, lookup)
    return _template(lookup, "filtered_body.mako").render(
        raw=raw, mode=params.blank_filter
    )


def render_group(
    customer: Customer,
    params: ReportParams,
    lookup: Optional[TemplateLookup] = None,
) -> str:
    return _template(lookup, "group.mako").render(
        customer=customer, params=params
    )


def split_groups(
    customers: list[Customer], params: ReportParams
) -> list[tuple[Customer, int, int]]:
    """Return ``(customer, first_detail, last_detail)`` parts.

    A group split by the approved ``split_group`` / ``split_at`` condition is
    emitted as two consecutive parts.  Consecutive parts of the same customer
    are joined without a separator; the join is a page boundary.
    """

    parts = []
    at = params.split_at
    for customer in customers:
        count = len(customer.details)
        if customer.code == params.split_group and 0 < at < count:
            parts.append((customer, 0, at))
            parts.append((customer, at, count))
        else:
            parts.append((customer, 0, count))
    return parts


def _sliced(customer: Customer, first: int, last: int) -> Customer:
    return Customer(
        code=customer.code,
        name=customer.name,
        region=customer.region,
        amount=customer.amount,
        details=customer.details[first:last],
    )


@dataclass(frozen=True)
class _Line:
    text: str
    owner: Optional[str]
    page_break_before: bool = False


@dataclass(frozen=True)
class _Element:
    text: str
    kind: str
    prev_code: Optional[str] = None
    next_code: Optional[str] = None
    page_break: bool = False


def render_elements(
    customers: list[Customer],
    params: ReportParams,
    lookup: TemplateLookup,
) -> list[_Element]:
    parts = split_groups(customers, params)
    elements: list[_Element] = []
    for index, (customer, first, last) in enumerate(parts):
        whole = first == 0 and last == len(customer.details)
        part = customer if whole else _sliced(customer, first, last)
        rendered = _template(lookup, "group.mako").render(
            customer=part, params=params
        )
        elements.append(
            _Element(
                rendered,
                "group",
                customer.code,
                customer.code,
                page_break=not whole and first > 0,
            )
        )
        if index + 1 == len(parts):
            continue
        next_parts = parts[index + 1]
        next_customer = next_parts[0]
        if next_customer.code == customer.code:
            continue
        elements.append(
            _Element(
                _template(lookup, "separator.mako").render(
                    prev_code=customer.code,
                    next_code=next_customer.code,
                    params=params,
                ),
                "separator",
                customer.code,
                next_customer.code,
            )
        )
    return elements


def _element_lines(text: str) -> list[str]:
    """Split element text into body lines.

    Mako emits element text ending with a newline; that terminator is the
    last line's boundary, not an extra empty body line.
    """

    if text == "":
        return []
    if text.endswith("\n"):
        text = text[:-1]
    return text.split("\n")


def layout(
    customers: list[Customer],
    params: ReportParams,
    lookup: Optional[TemplateLookup] = None,
    sides: Optional[tuple[str, ...]] = None,
    elements: Optional[list[_Element]] = None,
) -> list[_Line]:
    """Lay out body lines with owners and explicit page boundaries."""

    if elements is None:
        elements = render_elements(customers, params, lookup or _lookup())
    if sides is None:
        sides = (params.separator_side,) * max(0, len(customers) - 1)
    if len(sides) != max(0, len(customers) - 1):
        raise ValueError(
            "expected %d separator sides, got %d"
            % (max(0, len(customers) - 1), len(sides))
        )
    lines: list[_Line] = []
    previous_customer: Optional[str] = None
    boundary = 0
    for element in elements:
        chunk = _element_lines(element.text)
        if not chunk:
            continue
        if element.kind == "separator":
            owner = (
                element.prev_code
                if sides[boundary] == "prev"
                else element.next_code
            )
            boundary += 1
        else:
            owner = element.prev_code
        break_before = element.page_break or (
            element.kind == "group"
            and previous_customer == element.prev_code
        )
        for position, text in enumerate(chunk):
            lines.append(
                _Line(
                    text,
                    owner,
                    page_break_before=(break_before and position == 0),
                )
            )
        if element.kind == "group":
            previous_customer = element.prev_code
        else:
            previous_customer = None
    return lines


def _keep(line: _Line, mode: str) -> bool:
    if mode in ("none", "trim_rows"):
        return True
    if mode in ("drop_blank", "both"):
        return bool(line.text.strip())
    raise ValueError("unknown blank filter %r" % mode)


def _filter_preserving_breaks(
    lines: list[_Line], mode: str
) -> list[_Line]:
    """Apply the blank-line filter while keeping any page boundary.

    When the first kept line of a filtered run carries a page break, the
    break is carried forward to the next kept line so the approved split
    still starts a new page section.
    """

    kept: list[_Line] = []
    pending_break = False
    for line in lines:
        pending_break = pending_break or line.page_break_before
        if not _keep(line, mode):
            continue
        kept.append(
            _Line(
                line.text,
                line.owner,
                page_break_before=pending_break,
            )
        )
        pending_break = False
    return kept


def paginate(
    lines: list[_Line], params: ReportParams
) -> list[list[_Line]]:
    size = params.page_size
    pages: list[list[_Line]] = []
    current: list[_Line] = []
    for line in lines:
        if line.page_break_before and current:
            pages.append(current)
            current = []
        if size and len(current) >= size:
            pages.append(current)
            current = []
        current.append(line)
    if current:
        pages.append(current)
    return pages


def page_footer(page_number: int, total_pages: int) -> str:
    return "-- page %d of %d\n" % (page_number, total_pages)


def build_manifest(
    customers: Iterable[Customer],
    params: ReportParams,
    lookup: Optional[TemplateLookup] = None,
    sides: Optional[tuple[str, ...]] = None,
    elements: Optional[list[_Element]] = None,
    body: Optional[str] = None,
) -> Manifest:
    customer_list = list(customers)
    if body is None:
        body = render_body(customer_list, params, lookup)
    lines = layout(customer_list, params, lookup, sides, elements)
    pages = build_pages(lines, params)
    return Manifest(
        pages=pages,
        body=body,
        params=params,
        customers=tuple(customer_list),
        ownership=tuple(
            owner or "" for page in pages for owner in page.owners
        ),
    )


def _original_customers(owners: list[Optional[str]]) -> tuple[str, ...]:
    seen: list[str] = []
    for owner in owners:
        if owner is not None and owner not in seen:
            seen.append(owner)
    return tuple(seen)


def _sample_lines(
    owners: list[Optional[str]], texts: list[str]
) -> tuple[tuple[str, int], ...]:
    return tuple(
        (owner, position)
        for position, owner in enumerate(owners, 1)
        if owner is not None
    )


def _checked_line(owners: list[Optional[str]]) -> Optional[int]:
    return next(
        (
            position
            for position, owner in enumerate(owners, 1)
            if owner is not None
        ),
        None,
    )


def build_pages(
    lines: list[_Line], params: ReportParams
) -> tuple[Page, ...]:
    """Paginate laid-out lines and stamp each page with its footer."""

    paginated = paginate(
        _filter_preserving_breaks(lines, params.blank_filter), params
    )
    total_pages = len(paginated)
    pages = []
    for index, page_lines in enumerate(paginated):
        page_number = index + 1
        page_break_before = page_lines[0].page_break_before
        texts = [line.text for line in page_lines]
        owners = [line.owner for line in page_lines]
        pages.append(
            Page(
                page_no=page_number,
                text="".join(text + "\n" for text in texts)
                + page_footer(page_number, total_pages),
                body_lines=tuple(texts),
                owners=tuple(owners),
                samples=_sample_lines(owners, texts),
                checked_line=_checked_line(owners),
                original_customers=_original_customers(owners),
                break_before=page_break_before,
            )
        )
    return tuple(pages)


def build_body_bytes(
    customers: Iterable[Customer],
    params: ReportParams,
    lookup: Optional[TemplateLookup] = None,
) -> bytes:
    """Exact bytes the report body renders to for the current parameters."""

    return render_body(customers, params, lookup).encode("utf-8")


__all__ = [
    "TEMPLATE_DIR",
    "build_body_bytes",
    "build_manifest",
    "build_pages",
    "layout",
    "page_footer",
    "paginate",
    "render_body",
    "render_elements",
    "render_group",
    "render_raw_body",
    "split_groups",
]
