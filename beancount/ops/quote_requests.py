"""Plan the cheapest set of vendor quote requests covering missing prices.

The Beancount holdings determine, for each currency pair, the dates at which a
price is required (see :mod:`beancount.ops.lifetimes`).  Some of those prices
may already be booked as Price directives.  What remains is a set of *gaps*:
``(date, base, quote)`` triples for which a quote still has to be obtained
from a data vendor.

Vendors accept requests in different shapes:

* A *single-item* channel (``SINGLE``) sells one currency pair for one day per
  request and bills a flat fee per item.
* A *batch* channel (``BATCH``) covers up to a fixed number of consecutive
  calendar days for a fixed set of currency pairs in a single request, billed
  a flat fee per request.  A request lists currency pairs over a date span and
  the vendor delivers every day of that span for every listed pair.

A channel's availability is restricted by an acceptance window (inclusive at
both ends), the currency pairs it is allowed to provide, an explicit blacklist
of ``(date, currency pair)`` combinations it must never receive, and a list of
calendar dates on which the vendor is closed.  These restrictions apply to the
request itself, never to the outstanding gaps: a blacklisted combination is
illegal even when the ledger already carries an internal price for that day,
so existing price data must never be used to talk a vendor into accepting a
forbidden combination.

This module enumerates every legal request each channel can issue for the
outstanding gaps and solves the resulting weighted set-cover problem exactly
(branch and bound), returning the cheapest set of requests together with the
request covering each individual gap.  Solutions tied on total cost are broken
towards the vendors in the order in which the channels were provided.  Gaps
that no channel can cover are reported separately so they can be chased from
the original holding evidence.
"""

from __future__ import annotations

__copyright__ = "Copyright (C) 2026  Martin Blais"
__license__ = "GNU GPLv2"

import datetime
import enum
from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable
from typing import Optional
from typing import Sequence

from beancount.core import data
from beancount.ops import lifetimes

# A missing quote: (date, base currency, quote currency).
Gap = tuple[datetime.date, str, str]
CurrencyPair = tuple[str, str]


def _popcount(value: int) -> int:
    """Number of set bits, compatible with Python versions before 3.10."""
    return bin(value).count("1")


class ChannelType(enum.Enum):
    """The shape of the requests a channel accepts."""

    SINGLE = "single"
    BATCH = "batch"


@dataclass(frozen=True)
class VendorChannel:
    """A request channel operated by a data vendor.

    Attributes:
      vendor: The vendor identifier.
      name: The channel identifier, e.g. ``"V"`` or ``"S"``.
      kind: Whether the channel issues single-item or batch requests.
      fee: The flat fee charged for every request on this channel.
      max_days: The maximum number of consecutive calendar days a request may
        span (always 1 for a single-item channel).
      pairs: The currency pairs the channel is allowed to provide.
      window_start: Inclusive first date the channel accepts requests for, or
        None for no lower bound.
      window_end: Inclusive last date the channel accepts requests for, or
        None for no upper bound.
      blacklist: ``(date, (base, quote))`` combinations that must never appear
        in a request, including on days that are not outstanding gaps.
      closed_dates: Calendar dates on which the vendor is closed; no request
        span may include one of these dates.
    """

    vendor: str
    name: str
    kind: ChannelType
    fee: Decimal
    max_days: int
    pairs: frozenset[CurrencyPair]
    window_start: Optional[datetime.date] = None
    window_end: Optional[datetime.date] = None
    blacklist: frozenset[tuple[datetime.date, CurrencyPair]] = frozenset()
    closed_dates: frozenset[datetime.date] = frozenset()

    @classmethod
    def single(cls, vendor, name, fee, pairs, **kwargs):
        """Create a single-item channel selling one pair-day per request."""
        return cls(
            vendor, name, ChannelType.SINGLE, Decimal(fee), 1, frozenset(pairs), **kwargs
        )

    @classmethod
    def batch(cls, vendor, name, fee, max_days, pairs, **kwargs):
        """Create a batch channel spanning up to ``max_days`` consecutive days."""
        return cls(
            vendor,
            name,
            ChannelType.BATCH,
            Decimal(fee),
            max_days,
            frozenset(pairs),
            **kwargs,
        )


@dataclass(frozen=True)
class QuoteRequest:
    """One issuable request to a vendor channel.

    Attributes:
      vendor: The vendor receiving the request.
      channel: The channel identifier.
      kind: The channel's request shape.
      fee: The fee paid for this request.
      start: Inclusive first date of the request span.
      end: Inclusive last date of the request span.
      pairs: Currency pairs listed on the request, delivered for every day of
        the span.
      covers: The outstanding gaps actually covered by this request.
    """

    vendor: str
    channel: str
    kind: ChannelType
    fee: Decimal
    start: datetime.date
    end: datetime.date
    pairs: frozenset[CurrencyPair]
    covers: frozenset[Gap]


@dataclass(frozen=True)
class QuotePlan:
    """The cheapest acceptable set of quote requests.

    Attributes:
      requests: The requests to issue, in vendor order.
      coverage: Mapping from every covered gap to the request covering it.
      uncovered: Gaps that no channel can cover, to be chased manually.
      total_cost: The sum of the fees of the issued requests.
    """

    requests: tuple[QuoteRequest, ...]
    coverage: dict[Gap, QuoteRequest]
    uncovered: tuple[Gap, ...]
    total_cost: Decimal


def format_pair(pair: CurrencyPair) -> str:
    """Render a currency pair as ``"BASE/QUOTE"``."""
    base, quote = pair
    return f"{base}/{quote}"


def find_price_gaps(
    entries: Iterable[data.Directive],
    date_last: Optional[datetime.date] = None,
    weekdays_only: bool = False,
) -> list[Gap]:
    """Return the outstanding ``(date, base, quote)`` price gaps of a ledger.

    The holding lifetimes determine every day on which a currency pair needs a
    price; Price directives already present in the ledger are treated as
    booked and removed from the result.

    Args:
      entries: A list of directives.
      date_last: The last date of interest for still-open holding intervals.
        Defaults to the latest directive date.
      weekdays_only: Limit required prices to weekdays.
    Returns:
      A sorted list of missing quote triples.
    """
    entries = list(entries)
    if date_last is None:
        date_last = max((entry.date for entry in entries), default=None)
    if date_last is None:
        return []

    lifetimes_map = lifetimes.get_commodity_lifetimes(entries)
    required = set(lifetimes.required_daily_prices(lifetimes_map, date_last, weekdays_only))
    booked = {
        (entry.date, entry.currency, entry.amount.currency)
        for entry in entries
        if isinstance(entry, data.Price)
    }
    return sorted(required - booked)


def _pair_legal_over_span(
    channel: VendorChannel, pair: CurrencyPair, start: datetime.date, end: datetime.date
) -> bool:
    """Check that listing ``pair`` over ``[start, end]`` violates no rule.

    Every calendar day of the span is checked, including days that are not
    outstanding gaps or that already carry internal prices: a blacklisted or
    vendor-closed day makes the whole request illegal regardless.
    """
    if pair not in channel.pairs:
        return False
    day = start
    one_day = datetime.timedelta(days=1)
    while day <= end:
        if day in channel.closed_dates or (day, pair) in channel.blacklist:
            return False
        day += one_day
    return True


def _enumerate_single(channel: VendorChannel, gaps: frozenset[Gap]):
    requests = []
    for date, base, quote in sorted(gaps):
        pair = (base, quote)
        if channel.window_start is not None and date < channel.window_start:
            continue
        if channel.window_end is not None and date > channel.window_end:
            continue
        if not _pair_legal_over_span(channel, pair, date, date):
            continue
        requests.append(
            QuoteRequest(
                channel.vendor,
                channel.name,
                channel.kind,
                channel.fee,
                date,
                date,
                frozenset([pair]),
                frozenset([(date, base, quote)]),
            )
        )
    return requests


def _enumerate_batch(channel: VendorChannel, gaps: frozenset[Gap]):
    one_day = datetime.timedelta(days=1)

    # Only gaps the channel may ever serve bound the calendar grid.
    eligible_gaps = set()
    for gap in gaps:
        date, base, quote = gap
        pair = (base, quote)
        if pair not in channel.pairs:
            continue
        if channel.window_start is not None and date < channel.window_start:
            continue
        if channel.window_end is not None and date > channel.window_end:
            continue
        eligible_gaps.add(gap)
    if not eligible_gaps:
        return []

    grid_start = min(gap[0] for gap in eligible_gaps)
    grid_end = max(gap[0] for gap in eligible_gaps)
    if channel.window_start is not None:
        grid_start = max(grid_start, channel.window_start)
    if channel.window_end is not None:
        grid_end = min(grid_end, channel.window_end)

    # Gaps indexed by date, for fast coverage computation.
    gaps_by_date: dict[datetime.date, list[Gap]] = {}
    for gap in eligible_gaps:
        gaps_by_date.setdefault(gap[0], []).append(gap)

    grid_dates = []
    day = grid_start
    while day <= grid_end:
        grid_dates.append(day)
        day += one_day

    requests = []
    for start in grid_dates:
        max_end = min(grid_end, start + datetime.timedelta(days=channel.max_days - 1))
        end = start
        while end <= max_end:
            # A pair may be listed on the request only if it is legal over the
            # whole span; the flat fee makes listing every such pair dominant.
            listed_pairs = set()
            covered = set()
            for pair in sorted(channel.pairs):
                if not _pair_legal_over_span(channel, pair, start, end):
                    continue
                day = start
                while day <= end:
                    for gap in gaps_by_date.get(day, ()):
                        if (gap[1], gap[2]) == pair:
                            listed_pairs.add(pair)
                            covered.add(gap)
                    day += one_day
            if covered:
                requests.append(
                    QuoteRequest(
                        channel.vendor,
                        channel.name,
                        channel.kind,
                        channel.fee,
                        start,
                        end,
                        frozenset(listed_pairs),
                        frozenset(covered),
                    )
                )
            end += one_day
    return requests


def enumerate_requests(
    channels: Sequence[VendorChannel], gaps: Iterable[Gap]
) -> list[QuoteRequest]:
    """Enumerate every legal, useful request the channels may issue.

    A request is useful only if it covers at least one outstanding gap.
    Channels are expanded in the given order, which also defines the vendor
    preference order used to break cost ties.

    Args:
      channels: The available vendor channels.
      gaps: The outstanding missing quotes.
    Returns:
      A deterministic list of candidate quote requests.
    """
    gap_set = frozenset(gaps)
    requests = []
    for channel in channels:
        if channel.kind == ChannelType.SINGLE:
            requests.extend(_enumerate_single(channel, gap_set))
        else:
            requests.extend(_enumerate_batch(channel, gap_set))
    return requests


def _vendor_order(channels: Sequence[VendorChannel]) -> list[str]:
    order = []
    for channel in channels:
        if channel.vendor not in order:
            order.append(channel.vendor)
    return order


def _preference_signature(
    slots: Sequence[int],
    col_indices: Sequence[int],
    requests: Sequence[QuoteRequest],
    vendor_order: Sequence[str],
) -> tuple:
    """Tie-break signature: prefer requests from earlier vendors.

    Counts requests per vendor in vendor order; a solution using more of the
    earliest differentiating vendor wins.  Request indices are the final
    deterministic tie breaker within a vendor.

    Args:
      slots: Selected column-slot indices inside the pruned column table.
      col_indices: Mapping from column slot to the request enumeration index.
      requests: The enumerated candidate requests.
      vendor_order: Vendors in preference order.
    """
    counts = [0] * len(vendor_order)
    request_indices = []
    for slot in slots:
        request_index = col_indices[slot]
        request_indices.append(request_index)
        counts[vendor_order.index(requests[request_index].vendor)] += 1
    # Negate counts so a plain lexicographic minimum prefers larger early counts.
    return (tuple(-count for count in counts), tuple(sorted(request_indices)))


def solve_requests(channels: Sequence[VendorChannel], gaps: Iterable[Gap]) -> QuotePlan:
    """Select the minimum-cost requests covering every coverable gap.

    Solves the weighted set-cover problem exactly with branch and bound.
    Equal-cost solutions are resolved towards the vendors in channel order.

    Args:
      channels: The available vendor channels.
      gaps: The outstanding missing quotes.
    Returns:
      A QuotePlan with the selected requests, per-gap coverage and the gaps no
      channel can cover.
    """
    gap_list = sorted(gaps)
    gap_index = {gap: i for i, gap in enumerate(gap_list)}
    requests = enumerate_requests(channels, gap_list)
    vendor_order = _vendor_order(channels)

    # Build one column per distinct coverage set, keeping the cheapest request
    # (earlier vendor wins on an equal fee, as enumeration follows channel order).
    columns: dict[int, tuple[Decimal, int]] = {}
    for req_index, request in enumerate(requests):
        mask = 0
        for gap in request.covers:
            mask |= 1 << gap_index[gap]
        if mask == 0:
            continue
        incumbent = columns.get(mask)
        if (
            incumbent is None
            or request.fee < incumbent[0]
            or (request.fee == incumbent[0] and req_index < incumbent[1])
        ):
            columns[mask] = (request.fee, req_index)

    # Drop columns dominated by a cheaper-or-equal superset column.
    masks = sorted(columns, key=lambda m: (columns[m][0], -_popcount(m)))
    kept_masks = []
    for mask in masks:
        fee, _ = columns[mask]
        dominated = False
        for other in kept_masks:
            other_fee = columns[other][0]
            if other & mask == mask and other != mask and other_fee <= fee:
                dominated = True
                break
        if not dominated:
            kept_masks.append(mask)

    coverable_mask = 0
    for mask in kept_masks:
        coverable_mask |= mask
    uncovered = tuple(
        gap for i, gap in enumerate(gap_list) if not (coverable_mask >> i) & 1
    )
    target_mask = coverable_mask

    # Columns touching the remaining target, ordered by vendor enumeration.
    column_items = sorted(
        ((mask,) + columns[mask] for mask in kept_masks if mask & target_mask),
        key=lambda item: item[2],
    )
    col_masks = [item[0] for item in column_items]
    col_fees = [item[1] for item in column_items]
    col_indices = [item[2] for item in column_items]

    # Greedy seed solution so branch and bound starts with a tight bound.
    best_indices: Optional[list[int]] = None
    best_cost: Optional[Decimal] = None
    covered = 0
    pending = list(range(len(col_masks)))
    while pending and covered != target_mask:
        choice = min(
            pending,
            key=lambda j: (
                col_fees[j] / max(1, _popcount(col_masks[j] & ~covered)),
                col_indices[j],
            ),
        )
        pending.remove(choice)
        if col_masks[choice] & ~covered:
            selected = [choice] if best_indices is None else best_indices + [choice]
            best_indices = selected
            best_cost = (
                col_fees[choice] if best_cost is None else best_cost + col_fees[choice]
            )
            covered |= col_masks[choice]
    if covered != target_mask:
        best_indices = None
        best_cost = None

    candidates_per_gap = [
        [j for j, mask in enumerate(col_masks) if (mask >> i) & 1]
        for i in range(len(gap_list))
    ]
    # Any solution covering gap i must pay at least the cheapest of its
    # candidate columns; taking the maximum over open gaps is admissible.
    min_fee_per_gap = [
        min((col_fees[j] for j in candidates), default=Decimal(0))
        for candidates in candidates_per_gap
    ]

    def lower_bound(remaining: int) -> Decimal:
        bound = Decimal(0)
        for i in range(len(gap_list)):
            if (remaining >> i) & 1 and min_fee_per_gap[i] > bound:
                bound = min_fee_per_gap[i]
        return bound

    def search(remaining: int, spent: Decimal, selected: list[int]) -> None:
        nonlocal best_indices, best_cost
        if remaining == 0:
            signature = _preference_signature(selected, col_indices, requests, vendor_order)
            if (
                best_cost is None
                or spent < best_cost
                or (
                    spent == best_cost
                    and signature
                    < _preference_signature(
                        best_indices, col_indices, requests, vendor_order
                    )
                )
            ):
                best_cost = spent
                best_indices = list(selected)
            return
        if best_cost is not None and spent + lower_bound(remaining) > best_cost:
            return

        # Branch on the open gap with the fewest feasible columns.
        gap_i = min(
            (i for i in range(len(gap_list)) if (remaining >> i) & 1),
            key=lambda i: len(candidates_per_gap[i]),
        )
        choices = [j for j in candidates_per_gap[gap_i] if col_masks[j] & remaining]
        choices.sort(
            key=lambda j: (
                col_fees[j] / max(1, _popcount(col_masks[j] & remaining)),
                col_indices[j],
            )
        )
        for choice in choices:
            selected.append(choice)
            search(
                remaining & ~col_masks[choice],
                spent + col_fees[choice],
                selected,
            )
            selected.pop()

    if target_mask:
        search(target_mask, Decimal(0), [])

    selected_requests = []
    coverage = {}
    total_cost = Decimal(0)
    if best_indices is not None:
        chosen = sorted(col_indices[j] for j in best_indices)
        for req_index in chosen:
            request = requests[req_index]
            selected_requests.append(request)
            total_cost += request.fee
            for gap in request.covers:
                if gap in gap_index and (coverable_mask >> gap_index[gap]) & 1:
                    coverage.setdefault(gap, request)
    selected_requests.sort(
        key=lambda request: (
            vendor_order.index(request.vendor),
            request.start,
            request.end,
            request.channel,
        )
    )
    return QuotePlan(
        tuple(selected_requests),
        coverage,
        uncovered,
        total_cost,
    )


def plan_quote_requests(
    entries: Iterable[data.Directive],
    channels: Sequence[VendorChannel],
    date_last: Optional[datetime.date] = None,
    weekdays_only: bool = False,
) -> QuotePlan:
    """Compute the cheapest quote-request plan for a ledger's missing prices.

    Args:
      entries: A list of directives.
      channels: The available vendor channels, in vendor preference order.
      date_last: Last date of interest for open holding intervals.
      weekdays_only: Limit required prices to weekdays.
    Returns:
      The minimum-cost QuotePlan.
    """
    gaps = find_price_gaps(entries, date_last, weekdays_only)
    return solve_requests(channels, gaps)


def format_plan(plan: QuotePlan) -> str:
    """Render a quote plan as a human-readable request sheet."""
    lines = [f"Total cost: {plan.total_cost:.2f}", "Requests:"]
    if not plan.requests:
        lines.append("  (none)")
    for request in plan.requests:
        pairs = ",".join(sorted(format_pair(pair) for pair in request.pairs))
        span = request.start.isoformat()
        if request.end != request.start:
            span = f"{request.start.isoformat()}..{request.end.isoformat()}"
        lines.append(
            f"  {request.vendor} {request.channel} {request.kind.value} "
            f"{span} pairs={pairs} fee={request.fee:.2f} "
            f"covers={len(request.covers)}"
        )
    lines.append("Coverage:")
    if not plan.coverage:
        lines.append("  (none)")
    for gap in sorted(plan.coverage):
        date, base, quote = gap
        request = plan.coverage[gap]
        lines.append(
            f"  {date.isoformat()} {base}/{quote} -> {request.vendor}/{request.channel}"
        )
    lines.append("Uncovered:")
    if not plan.uncovered:
        lines.append("  (none)")
    for date, base, quote in plan.uncovered:
        lines.append(f"  {date.isoformat()} {base}/{quote}")
    return "\n".join(lines)
