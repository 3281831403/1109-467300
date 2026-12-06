"""Summarize per-axis dimension coverage from cross-section receipts.

This module implements a small accounting engine for "slice dimension
summaries": a batch of samples each need a set of axes (e.g. ``X``, ``Y``
and ``Z``) covered by measurement receipts, and the ledger works out which
samples can be shown complete from the actually deliverable evidence.

The model follows a few house rules:

* A receipt is a *stamped* quantity over the axes that actually
  participated in the measurement.  A combined receipt (say an ``XY``
  cross-section of ``6 m**2``) is adopted as a whole: it covers both
  participating axes, but individual edge lengths are never reverse
  derived from an area.
* Each sample takes part in any given axis only once: when receipts are
  multiplied into a delivered quantity their axis sets must be disjoint,
  and coverage of an axis is counted at most once per sample.
* Each actual incoming receipt is credited to at most one sample in any
  scheme, so a single shared receipt can never make two samples complete
  at the same time.
* A receipt whose product number is blurred has *pending attribution*: it
  carries several candidate samples.  The ledger enumerates every
  attribution that maximizes the number of covered axes in the batch and
  only reports the conclusions (completeness, delivered values, missing
  axes) that agree across all of those deliverable schemes.  Whatever is
  still undecided is kept as a set of evidenced attributions for review.
* Same-source transcriptions of one measurement are kept while at least
  one validly signed copy remains: voiding a single copy does not make
  the measurement disappear.  A zero value is a real measurement with
  units, not missing data.
* Voiding a receipt never destroys it; a voided ticket can be reopened
  along its original receipt and takes part in summaries again.
"""

from itertools import combinations, product

import numpy as np

from unyt.exceptions import UnitConversionError

__all__ = [
    "BatchSummary",
    "SampleVerdict",
    "Scheme",
    "SliceLedger",
    "SampleSummary",
]


def _check_quantity(quantity):
    if not (hasattr(quantity, "units") and hasattr(quantity, "in_base")):
        raise TypeError(
            "quantity must be a unyt quantity (carry units), "
            "got {!r}".format(quantity)
        )
    return quantity


def _quantities_equal(first, second):
    """Compare two quantities by value after unit conversion."""
    if first is None or second is None:
        return first is None and second is None
    try:
        second = second.to(first.units)
    except UnitConversionError:
        return False
    return bool(
        np.allclose(
            np.asarray(first.value, dtype=float),
            np.asarray(second.value, dtype=float),
            rtol=1e-12,
            atol=0.0,
        )
    )


class _Receipt(object):
    """One incoming measurement ticket kept by the ledger."""

    __slots__ = ("receipt_id", "axes", "quantity", "candidates", "source", "voided")

    def __init__(self, receipt_id, axes, quantity, candidates, source):
        self.receipt_id = receipt_id
        self.axes = axes
        self.quantity = quantity
        self.candidates = candidates
        self.source = source
        self.voided = False


class _Group(object):
    """One actual incoming item: a receipt or a same-source copy set."""

    __slots__ = ("key", "axes", "quantity", "candidates")

    def __init__(self, key):
        self.key = key
        self.axes = None
        self.quantity = None
        self.candidates = frozenset()


class SampleSummary(object):
    """How one sample stands in a single deliverable scheme.

    Attributes
    ----------
    covered_axes : frozenset
        Required axes covered by credited receipts (each axis once).
    missing_axes : frozenset
        Required axes with no covering receipt.
    complete : bool
        True when every required axis is covered.
    delivered : unyt_quantity or None
        The largest deliverable stamped quantity: the product of a
        combination of credited receipts with pairwise disjoint axes
        covering the most axes.  ``None`` when nothing is credited.
    components : tuple of str
        Receipt (or source) keys multiplied into ``delivered``.
    edge_values : dict
        Per covered axis, the quantity of a single-axis receipt when one
        exists, else ``None``: edges are never reverse derived from a
        stamped combined quantity such as an area.
    """

    __slots__ = (
        "covered_axes",
        "missing_axes",
        "complete",
        "delivered",
        "components",
        "edge_values",
    )

    def __init__(self, covered_axes, missing_axes, delivered, components, edge_values):
        self.covered_axes = covered_axes
        self.missing_axes = missing_axes
        self.complete = not missing_axes
        self.delivered = delivered
        self.components = components
        self.edge_values = edge_values

    def __repr__(self):
        return (
            "SampleSummary(covered={}, missing={}, complete={}, delivered={})".format(
                sorted(self.covered_axes),
                sorted(self.missing_axes),
                self.complete,
                self.delivered,
            )
        )


class Scheme(object):
    """One optimal attribution of receipts to samples.

    Attributes
    ----------
    attribution : dict
        Maps each receipt (or same-source group) key to the sample it is
        credited to in this scheme.
    samples : dict
        Maps each sample id to its :class:`SampleSummary`.
    """

    __slots__ = ("attribution", "samples")

    def __init__(self, attribution, samples):
        self.attribution = attribution
        self.samples = samples

    @property
    def covered_axis_count(self):
        return sum(len(summary.covered_axes) for summary in self.samples.values())

    def __repr__(self):
        return "Scheme(attribution={!r})".format(self.attribution)


class SampleVerdict(object):
    """What can be reported about one sample across all optimal schemes.

    Attributes
    ----------
    complete : bool or None
        ``True``/``False`` when every deliverable scheme agrees, else
        ``None`` (still undecided).
    missing_axes : frozenset or None
        The missing axes when every scheme agrees on them, else ``None``.
    delivered : unyt_quantity or None
        The delivered quantity when every scheme agrees on it, else
        ``None``.
    delivered_options : tuple
        The distinct delivered quantities appearing in any scheme, kept
        for review while the attribution is undecided.
    """

    __slots__ = ("sample_id", "complete", "missing_axes", "delivered", "delivered_options")

    def __init__(
        self, sample_id, complete, missing_axes, delivered, delivered_options
    ):
        self.sample_id = sample_id
        self.complete = complete
        self.missing_axes = missing_axes
        self.delivered = delivered
        self.delivered_options = delivered_options

    def __repr__(self):
        return "SampleVerdict({!r}, complete={}, missing={}, delivered={})".format(
            self.sample_id, self.complete, self.missing_axes, self.delivered
        )


class BatchSummary(object):
    """The whole-ticket result of :meth:`SliceLedger.summarize`.

    Only conclusions that hold in every deliverable scheme (one that
    covers the most axes with the actually available receipts) are
    reported as fact; everything else stays visible through
    :attr:`schemes` and :attr:`pending_attributions` for review.
    """

    __slots__ = ("schemes", "covered_axis_count", "_groups")

    def __init__(self, schemes, groups, covered_axis_count):
        self.schemes = schemes
        self.covered_axis_count = covered_axis_count
        self._groups = groups

    @property
    def complete_count(self):
        """Number of complete samples, or ``None`` if it varies by scheme."""
        counts = set()
        for scheme in self.schemes:
            counts.add(sum(1 for s in scheme.samples.values() if s.complete))
        if len(counts) == 1:
            return counts.pop()
        return None

    @property
    def complete_samples(self):
        """Samples complete in every deliverable scheme."""
        return self._select(lambda s: s.complete)

    @property
    def incomplete_samples(self):
        """Samples incomplete in every deliverable scheme."""
        return self._select(lambda s: not s.complete)

    @property
    def undecided_samples(self):
        """Samples whose completeness differs between schemes."""
        decided = self.complete_samples | self.incomplete_samples
        sample_ids = set()
        for scheme in self.schemes:
            sample_ids.update(scheme.samples)
        return frozenset(sample_ids - decided)

    @property
    def pending_attributions(self):
        """Evidenced candidate owners for each not-yet-decided receipt.

        Maps a receipt (or same-source group) key to the frozenset of
        samples it may still be credited to.  These are the attributions
        to keep on file for review.
        """
        pending = {}
        for key, group in self._groups.items():
            if len(group.candidates) > 1:
                pending[key] = group.candidates
        return pending

    def sample(self, sample_id):
        """Return the :class:`SampleVerdict` for one sample."""
        completes = set()
        missings = set()
        delivered_options = []
        for scheme in self.schemes:
            summary = scheme.samples[sample_id]
            completes.add(summary.complete)
            missings.add(summary.missing_axes)
            if not any(
                _quantities_equal(summary.delivered, option)
                for option in delivered_options
            ):
                delivered_options.append(summary.delivered)
        complete = completes.pop() if len(completes) == 1 else None
        missing_axes = missings.pop() if len(missings) == 1 else None
        delivered = delivered_options[0] if len(delivered_options) == 1 else None
        return SampleVerdict(
            sample_id, complete, missing_axes, delivered, tuple(delivered_options)
        )

    def _select(self, predicate):
        selected = None
        for scheme in self.schemes:
            current = frozenset(
                sid for sid, s in scheme.samples.items() if predicate(s)
            )
            if selected is None:
                selected = current
            elif selected != current:
                return frozenset()
        return selected if selected is not None else frozenset()

    def __repr__(self):
        return "BatchSummary(schemes={}, covered_axes={})".format(
            len(self.schemes), self.covered_axis_count
        )


class SliceLedger(object):
    """A ledger of measurement receipts for a batch of samples.

    Parameters
    ----------
    samples : mapping
        Maps each sample id to the axes it must account for, e.g.
        ``{"sample-1": "XYZ"}``.
    """

    def __init__(self, samples):
        self._required = {
            sample_id: frozenset(axes) for sample_id, axes in samples.items()
        }
        if not self._required:
            raise ValueError("a ledger needs at least one sample")
        self._receipts = {}
        self.history = []

    def add_receipt(self, receipt_id, axes, quantity, samples, source=None):
        """File an incoming measurement receipt.

        Parameters
        ----------
        receipt_id : str
            Unique key for this ticket.
        axes : iterable of str
            The axes that actually participated in the measurement
            (``"XY"`` for a stamped cross-section).  A combined receipt is
            only ever adopted as a whole.
        quantity : unyt_quantity
            The stamped value with its units.  Zero is a valid actual
            measurement.
        samples : iterable of str
            Candidate owners.  A single sample means the attribution is
            settled; several samples mark the attribution as pending.
        source : str, optional
            Key shared by same-source transcriptions of one actual
            incoming item.  The item stays on file while at least one
            copy remains unvoided.
        """
        if receipt_id in self._receipts:
            raise ValueError("duplicate receipt id {!r}".format(receipt_id))
        axes = frozenset(axes)
        if not axes:
            raise ValueError("a receipt must involve at least one axis")
        candidates = frozenset(samples)
        if not candidates:
            raise ValueError("a receipt must name at least one candidate sample")
        unknown = candidates - set(self._required)
        if unknown:
            raise ValueError("unknown sample(s): {}".format(sorted(unknown)))
        allowed = frozenset().union(
            *(self._required[sample_id] for sample_id in candidates)
        )
        if not axes <= allowed:
            raise ValueError(
                "axes {} are not required by any candidate sample".format(
                    sorted(axes - allowed)
                )
            )
        _check_quantity(quantity)
        self._receipts[receipt_id] = _Receipt(
            receipt_id, axes, quantity, candidates, source
        )
        self.history.append(("add", receipt_id, sorted(candidates)))

    def confirm(self, receipt_id, sample_id):
        """Settle a pending attribution: the receipt belongs to one sample."""
        receipt = self._get(receipt_id)
        if sample_id not in receipt.candidates:
            raise ValueError(
                "sample {!r} is not a candidate of receipt {!r}".format(
                    sample_id, receipt_id
                )
            )
        for other in self._same_source(receipt):
            other.candidates = frozenset([sample_id])
        self.history.append(("confirm", receipt_id, sample_id))

    def void(self, receipt_id):
        """Void one ticket.  The measurement survives in any valid copy."""
        receipt = self._get(receipt_id)
        receipt.voided = True
        self.history.append(("void", receipt_id, None))

    def reopen(self, receipt_id):
        """Reopen a voided ticket along its original receipt."""
        receipt = self._get(receipt_id)
        receipt.voided = False
        self.history.append(("reopen", receipt_id, None))

    def summarize(self):
        """Work out the batch summary from the deliverable evidence.

        Every attribution of pending receipts that maximizes the number
        of covered axes in the batch is enumerated, and the returned
        :class:`BatchSummary` only reports what all of those schemes
        agree on.
        """
        groups = self._effective_groups()
        fixed = {}
        pending_keys = []
        for key in sorted(groups):
            candidates = groups[key].candidates
            if len(candidates) == 1:
                fixed[key] = next(iter(candidates))
            else:
                pending_keys.append(key)
        choices = [
            sorted(groups[key].candidates) + [None] for key in pending_keys
        ]
        best_schemes = []
        best_score = -1
        for combo in product(*choices):
            attribution = dict(fixed)
            for key, owner in zip(pending_keys, combo):
                if owner is not None:
                    attribution[key] = owner
            scheme = self._build_scheme(groups, attribution)
            score = scheme.covered_axis_count
            if score > best_score:
                best_score = score
                best_schemes = [scheme]
            elif score == best_score:
                best_schemes.append(scheme)
        return BatchSummary(tuple(best_schemes), groups, best_score)

    def _get(self, receipt_id):
        try:
            return self._receipts[receipt_id]
        except KeyError:
            raise ValueError("unknown receipt {!r}".format(receipt_id))

    def _same_source(self, receipt):
        return [
            other
            for other in self._receipts.values()
            if other.source is not None and other.source == receipt.source
        ] or [receipt]

    def _effective_groups(self):
        """Collapse receipts into actual incoming items.

        Same-source transcriptions share one group; the group stays
        effective while at least one copy is unvoided, so voiding a
        single copy never makes the measurement disappear.
        """
        groups = {}
        order = []
        for receipt in self._receipts.values():
            if receipt.voided:
                continue
            key = receipt.source if receipt.source is not None else receipt.receipt_id
            group = groups.get(key)
            if group is None:
                group = groups[key] = _Group(key)
                order.append(key)
            if group.axes is None:
                group.axes = receipt.axes
                group.quantity = receipt.quantity
            else:
                if group.axes != receipt.axes:
                    raise ValueError(
                        "conflicting transcriptions of {!r}: axes differ".format(key)
                    )
                if not _quantities_equal(group.quantity, receipt.quantity):
                    raise ValueError(
                        "conflicting transcriptions of {!r}: values differ".format(key)
                    )
            group.candidates = group.candidates | receipt.candidates
        return {key: groups[key] for key in sorted(order)}

    def _build_scheme(self, groups, attribution):
        credited = {sample_id: [] for sample_id in self._required}
        for key, owner in attribution.items():
            credited[owner].append(key)
        summaries = {}
        for sample_id, required in self._required.items():
            receipts = [(key, groups[key]) for key in sorted(credited[sample_id])]
            if receipts:
                covered = frozenset().union(
                    *(group.axes for _, group in receipts)
                ) & required
            else:
                covered = frozenset()
            missing = required - covered
            delivered, components = _best_delivery(receipts)
            edge_values = {}
            for axis in sorted(covered):
                edge_values[axis] = None
                for _, group in receipts:
                    if group.axes == frozenset([axis]):
                        edge_values[axis] = group.quantity
                        break
            summaries[sample_id] = SampleSummary(
                covered, missing, delivered, components, edge_values
            )
        return Scheme(attribution, summaries)


def _best_delivery(receipts):
    """Pick the deliverable quantity from a sample's credited receipts.

    Returns the product of the combination of receipts with pairwise
    disjoint axes (each axis takes part only once) that covers the most
    axes.  Ties are broken by the larger magnitude in base units.  A
    combined receipt is used as stamped; edges are never derived from it.
    """
    best_key = None
    best_quantity = None
    best_components = ()
    for size in range(1, len(receipts) + 1):
        for combo in combinations(receipts, size):
            axes = frozenset().union(*(group.axes for _, group in combo))
            if sum(len(group.axes) for _, group in combo) != len(axes):
                continue
            quantity = None
            for _, group in combo:
                if quantity is None:
                    quantity = group.quantity
                else:
                    quantity = quantity * group.quantity
            base = quantity.in_base()
            sort_key = (len(axes), str(base.units), float(base.value))
            if best_key is None or sort_key > best_key:
                best_key = sort_key
                best_quantity = quantity
                best_components = tuple(key for key, _ in combo)
    return best_quantity, best_components
