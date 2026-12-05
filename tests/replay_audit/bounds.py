"""Provable billing ranges and earliest-incompatibility witnesses.

The daily report only contains the logs actually sent and the per-round
totals, so the share of true failures caused by one import rule cannot be
identified exactly from report data alone.  These helpers state the provable
range, recover the exact share from the local archive, and - when a
report-changing endpoint output cannot be reproduced by any legal processing
time inside the archived licence intervals - return the earliest shared count
and alert originals that prove the incompatibility.
"""

from dataclasses import dataclass
from datetime import timedelta

from tests.replay_audit.engine import ReplayEngine, template_for
from tests.replay_audit.model import ArchiveEntry

MICROSECOND = timedelta(microseconds=1)


def archive_proportion(entries, group):
    """Exact share of archived true failures belonging to one hash group."""

    if not entries:
        raise ValueError("cannot compute a proportion without entries")
    attributed = sum(entry.group == group for entry in entries)
    return attributed / len(entries)


def report_proportion_interval(result, entries, group):
    """Provable proportion range from what the daily report can see.

    Delivered mails expose their group; suppressed originals do not.  If
    ``S`` originals were suppressed, between zero and all of them could belong
    to the queried import-rule group, giving the closed range below.  The
    exact archive proportion always lies inside it.
    """

    if not entries:
        raise ValueError("cannot compute a proportion without entries")
    delivered_for_group = sum(delivery.group == group for delivery in result.deliveries)
    suppressed_total = len(result.suppressions)
    total = len(entries)
    low = delivered_for_group / total
    high = (delivered_for_group + suppressed_total) / total
    exact = archive_proportion(entries, group)
    if not low - 1e-12 <= exact <= high + 1e-12:
        raise AssertionError("archive proportion escapes the provable range")
    return {
        "group": group,
        "total_failures": total,
        "delivered_for_group": delivered_for_group,
        "suppressed_total": suppressed_total,
        "low": low,
        "high": high,
        "exact_archive": exact,
    }


@dataclass(frozen=True)
class IncompatibilityWitness:
    """The first point at which every legal timing assignment disagrees."""

    index: int
    common_total: int
    common_delivered: int
    originals: list
    reason: str


def find_earliest_incompatibility(entries, intervals, claimed_decisions, config):
    """Greedily search for a legal processing-time assignment matching a claim.

    ``intervals`` maps ``entry_id`` to a ``(lo, hi)`` processing-time licence
    interval; assignments must stay non-decreasing in submission order.  The
    real :class:`logbook.LimitingHandlerMixin` rule is applied: a same-group
    record is suppressed exactly when its processing time is at or within
    ``record_delta`` of the group's last delivery.

    Returns ``None`` when a legal assignment reproduces the claim, otherwise
    the :class:`IncompatibilityWitness` at the first entry no assignment can
    satisfy.
    """

    limit = config.record_limit
    delta = config.record_delta
    if len(entries) != len(claimed_decisions):
        raise ValueError("one claimed decision is required per archived entry")
    delivered_counts = {}
    last_delivery = {}
    previous_time = None
    chosen_times = []

    for index, (entry, claimed_allow) in enumerate(zip(entries, claimed_decisions)):
        lo, hi = intervals[entry.entry_id]
        earliest = lo
        if previous_time is not None:
            earliest = max(earliest, previous_time)
        count = delivered_counts.get(entry.group, 0)
        window_end = None
        if entry.group in last_delivery:
            window_end = last_delivery[entry.group] + delta
        quota_open = count < limit

        if claimed_allow:
            if quota_open:
                feasible_time = earliest
            else:
                # Delivery requires strictly passing the open limiting window.
                feasible_time = max(earliest, window_end + MICROSECOND)
            allows = feasible_time <= hi
        else:
            if quota_open:
                # An unused quota always delivers; no legal time can suppress.
                feasible_time = earliest
                allows = False
            else:
                # Suppression requires staying inside the window.
                feasible_time = earliest
                allows = earliest <= hi and earliest <= window_end

        if not allows:
            return IncompatibilityWitness(
                index=index,
                common_total=index + 1,
                common_delivered=sum(delivered_counts.values()),
                originals=[item.entry_id for item in entries[: index + 1]],
                reason=(
                    f"no processing time in [{lo.isoformat()}, {hi.isoformat()}] "
                    f"can make entry {entry.entry_id} "
                    f"{'deliver' if claimed_allow else 'suppress'}; "
                    f"group window ends at "
                    f"{window_end.isoformat() if window_end else 'n/a'}"
                ),
            )

        chosen_times.append(feasible_time)
        previous_time = feasible_time
        if claimed_allow:
            delivered_counts[entry.group] = count + 1
            last_delivery[entry.group] = feasible_time

    concrete = [
        ArchiveEntry(
            entry_id=entry.entry_id,
            source=entry.source,
            channel=entry.channel,
            level=entry.level,
            filename=entry.filename,
            lineno=entry.lineno,
            message=entry.message,
            group=entry.group,
            occurred_at=entry.occurred_at,
            processing_at=chosen_times[index],
            flush_id=entry.flush_id,
        )
        for index, entry in enumerate(entries)
    ]
    replayed = ReplayEngine(config).run(concrete)
    replay_decisions = [decision[1] for decision in replayed.decisions]
    if replay_decisions != list(claimed_decisions):
        mismatch = next(
            index
            for index, (actual, claim) in enumerate(
                zip(replay_decisions, claimed_decisions)
            )
            if actual != claim
        )
        return IncompatibilityWitness(
            index=mismatch,
            common_total=mismatch + 1,
            common_delivered=sum(1 for value in claimed_decisions[:mismatch] if value),
            originals=[item.entry_id for item in entries[: mismatch + 1]],
            reason="greedy assignment rejected by the actual Logbook handler",
        )
    return None


def cross_report_views(result):
    """Build the by-template and by-vendor reports from one replay ledger.

    Both views must reuse the same delivery time and template selection, so a
    single second record audited in two reports cannot acquire two different
    delivery times or templates.
    """

    by_template = {}
    by_vendor = {}
    for delivery in result.deliveries:
        row = (delivery.processing_at, delivery.template)
        by_template[delivery.entry_id] = row
        by_vendor[delivery.entry_id] = row
    if by_template != by_vendor:
        raise AssertionError("reports diverged on delivery time or template")
    return {"by_template": by_template, "by_vendor": by_vendor}


def expected_templates(entries):
    """Template choice each archived original would receive if delivered."""

    return {entry.entry_id: template_for(entry.group) for entry in entries}
