"""Provides the `pipefunc.sweep` module, for creating and managing parameter sweeps."""

from __future__ import annotations

from collections.abc import Collection, Hashable, Iterable, Mapping
from itertools import product
from typing import TYPE_CHECKING, Any

from pipefunc._utils import at_least_tuple, requires

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator, Sequence

    from pipefunc._pipeline._base import OUTPUT_TYPE, Pipeline

ExcludeSpec = Mapping[str, Collection[Any]]
"""A rule specification: parameter name to a finite collection of values."""

_UNSET = object()


class ExclusionRule:
    """A declarative rule that excludes combinations based on finite value sets.

    A combination is excluded when **all** parameters in the rule have a value
    in their corresponding set. Rules only use the final parameter values that
    are passed into the pipeline, so no arbitrary Python is involved.

    Parameters
    ----------
    params
        Mapping from parameter names to finite collections of forbidden values.
    **kwargs
        Additional parameter/value-set pairs, convenient for keyword usage.

    Examples
    --------
    >>> rule = ExclusionRule({"station": {"A"}, "day": {"wet"}})
    >>> rule.matches({"station": "A", "day": "wet", "method": "fast"})
    True
    >>> rule.matches({"station": "B", "day": "wet", "method": "fast"})
    False

    """

    def __init__(
        self,
        params: ExcludeSpec | None = None,
        **kwargs: Collection[Any],
    ) -> None:
        self.params: dict[str, Collection[Any]] = dict(params or {}, **kwargs)

    def matches(self, combination: Mapping[str, Any]) -> bool:
        """Return whether the combination is excluded by this rule."""
        return all(
            name in combination and _value_in(combination[name], values)
            for name, values in self.params.items()
        )

    def __repr__(self) -> str:
        """Return a readable representation of the rule."""
        return f"ExclusionRule({self.params!r})"


def _subset_constraints(
    rules: Sequence[Mapping[str, tuple[Any, ...]]],
    mask: int,
) -> dict[str, tuple[Any, ...]] | None:
    """Intersect the selected rules; return ``None`` if the intersection is empty."""
    constraints: dict[str, tuple[Any, ...]] = {}
    for index, rule in enumerate(rules):
        if not mask >> index & 1:
            continue
        for name, values in rule.items():
            if name in constraints:
                intersection = tuple(v for v in constraints[name] if _value_in(v, values))
                if not intersection:
                    return None
                constraints[name] = intersection
            else:
                constraints[name] = values
    return constraints


SweepRule = ExclusionRule
ExcludeRule = ExclusionRule
Rule = ExclusionRule

# Accepted spellings for rule specifications.
RuleSpec = ExclusionRule | Mapping[str, Collection[Any]]


def _value_in(value: Any, values: Iterable[Any]) -> bool:
    """Return whether ``value`` is in ``values``, supporting unhashable values."""
    try:
        return value in values  # type: ignore[operator]
    except (TypeError, ValueError):
        return any(value == candidate for candidate in values)


def _normalize_rule(
    rule: ExclusionRule | Mapping[str, Collection[Any]],
) -> dict[str, tuple[Any, ...]]:
    """Normalize a single rule to a dictionary of value tuples."""
    params: Mapping[str, Collection[Any]]
    if isinstance(rule, ExclusionRule):
        params = rule.params
    elif isinstance(rule, Mapping):
        params = rule
    else:
        msg = f"Invalid rule: {rule!r}"
        raise TypeError(msg)
    if not isinstance(params, Mapping):
        msg = f"Invalid rule: {rule!r}"
        raise TypeError(msg)
    normalized: dict[str, tuple[Any, ...]] = {}
    for name, values in params.items():
        if not isinstance(name, str):
            msg = f"Rule parameter names must be strings, got {name!r}"
            raise TypeError(msg)
        if callable(values):
            msg = (
                f"Rule values must be finite collections, got a callable for {name!r}. "
                "Use `exclude` or `derivers` for arbitrary Python."
            )
            raise TypeError(msg)
        if isinstance(values, str | bytes) or not isinstance(values, Iterable):
            normalized[name] = (values,)
        else:
            normalized[name] = tuple(values)
    return normalized


def _normalize_rules(
    rules: RuleSpec | Iterable[RuleSpec] | None,
) -> list[dict[str, tuple[Any, ...]]]:
    """Normalize any accepted rule specification to a list of rules."""
    if rules is None:
        return []
    if isinstance(rules, ExclusionRule | Mapping):
        rules = [rules]
    return [_normalize_rule(rule) for rule in rules]


def _rules_match(
    rules: Sequence[Mapping[str, Iterable[Any]]],
    combination: Mapping[str, Any],
) -> bool:
    """Return whether any rule matches (a combination is excluded only once)."""
    return any(
        all(
            name in combination and _value_in(combination[name], values)
            for name, values in rule.items()
        )
        for rule in rules
    )


class _Group:
    """A group of linked sweep dimensions."""

    __slots__ = ("names", "seqs")

    def __init__(self, names: tuple[str, ...], seqs: tuple[Sequence[Any], ...]) -> None:
        self.names = names
        self.seqs = seqs

    def __len__(self) -> int:
        return len(self.seqs[0])

    def rows(self) -> Iterator[tuple[Any, ...]]:
        return zip(*self.seqs)


def _group_count(group: _Group, constraints: Mapping[str, tuple[Any, ...]]) -> int:
    """Count the rows in a group that satisfy the constraints."""
    checks = [(i, constraints[name]) for i, name in enumerate(group.names) if name in constraints]
    if not checks:
        return len(group)
    return sum(all(_value_in(row[i], values) for i, values in checks) for row in group.rows())


def _group_distribution(
    group: _Group,
    key_positions: Mapping[str, int],
    constraints: Mapping[str, tuple[Any, ...]],
    n_keys: int,
) -> dict[tuple[Any, ...], int]:
    """Count rows per projection onto the requested keys for one group."""
    local_positions = tuple(
        (i, key_positions[name]) for i, name in enumerate(group.names) if name in key_positions
    )
    checks = [(i, constraints[name]) for i, name in enumerate(group.names) if name in constraints]
    distribution: dict[tuple[Any, ...], int] = {}
    for row in group.rows():
        if not all(_value_in(row[i], values) for i, values in checks):
            continue
        key = [_UNSET] * n_keys
        for i, position in local_positions:
            key[position] = row[i]
        key_tuple = tuple(key)
        distribution[key_tuple] = distribution.get(key_tuple, 0) + 1
    return distribution


def _combine_distributions(
    distributions: list[dict[tuple[Any, ...], int]],
    n_keys: int,
    initial: Mapping[tuple[Any, ...], int] | None = None,
) -> dict[tuple[Any, ...], int]:
    """Combine independent group distributions into a projection table."""
    if initial is None:
        combined: dict[tuple[Any, ...], int] = {tuple([_UNSET] * n_keys): 1}
    else:
        combined = dict(initial)
    for distribution in distributions:
        new: dict[tuple[Any, ...], int] = {}
        for key, count in combined.items():
            for group_key, group_count in distribution.items():
                merged = tuple(
                    group_value if group_value is not _UNSET else key[i]
                    for i, group_value in enumerate(group_key)
                )
                new[merged] = new.get(merged, 0) + count * group_count
        combined = new
    assert all(value is not _UNSET for key in combined for value in key)
    return {key: value for key, value in combined.items() if value != 0}


def _combined_exclude(
    *func: Callable[[Mapping[str, Any]], bool] | None,
) -> Callable[[Mapping[str, Any]], bool] | None:
    """Combine multiple exclude functions into one."""
    funcs = [f for f in func if f is not None]
    if len(funcs) == 0:
        return None
    if len(funcs) == 1:
        return funcs[0]
    return lambda x: any(func(x) for func in funcs)


def _combine_dicts(*maybe_dict: dict[str, Any] | None) -> dict[str, Any] | None:
    """Combine multiple dictionaries into one."""
    dicts = [d for d in maybe_dict if d is not None]
    if len(dicts) == 0:
        return None
    if len(dicts) == 1:
        return dicts[0]
    # make sure no keys are repeated
    assert len(set().union(*dicts)) == sum(len(d) for d in dicts)
    return {k: v for d in dicts for k, v in d.items()}


class Sweep:
    """Create a sweep of a pipeline.

    Considering certain dimensions to be linked together (zipped) rather than
    forming a full Cartesian product. If 'dims' is not provided, a Cartesian
    product is formed.

    Parameters
    ----------
    items
        A dictionary where the key is the name of the dimension and the
        value is a sequence of values for that dimension.
    dims
        A list of tuples. Each tuple contains names of dimensions that are
        linked together. If not provided, a Cartesian product is formed.
    exclude
        A function that takes a dictionary of dimension values and returns
        True if the combination should be excluded from the sweep.
    constants
        A dictionary of constant values to be included in each combination.
    derivers
        A dictionary of functions to be applied to each
        dict. The dictionary keys are attribute names and the
        values are functions that take a dict as input and return
        a new attribute value. The keys might be a subset of the
        items keys, which means the values will be overwritten.
    rules
        One or more declarative exclusion rules. A rule is a mapping from
        parameter names to finite collections of forbidden values. A
        combination is excluded when all parameters in the rule are in their
        forbidden sets. Rules are evaluated on the final parameter values
        (after ``constants`` and ``derivers``), and several matching rules
        still exclude a combination only once. Unlike ``exclude`` and
        ``derivers``, rules require no arbitrary Python, which allows the
        projected counts in :meth:`Sweep.projected_counts` to be computed
        without enumerating the Cartesian product.

    Examples
    --------
    >>> items = {'a': [1, 2], 'b': [3, 4], 'c': [5, 6]}
    >>> Sweep(items)
    [{'a': 1, 'b': 3, 'c': 5}, {'a': 1, 'b': 3, 'c': 6}, {'a': 1, 'b': 4, 'c': 5}, {'a': 1, 'b': 4, 'c': 6},
     {'a': 2, 'b': 3, 'c': 5}, {'a': 2, 'b': 3, 'c': 6}, {'a': 2, 'b': 4, 'c': 5}, {'a': 2, 'b': 4, 'c': 6}]

    Which is equivalent to the following:

    >>> Sweep(items, dims=["a", "b", "c"]).list()
    >>> Sweep(items, dims=[("a",), ("b",), ("c",)]).list()

    Or zip together dimensions:

    >>> Sweep(items, dims=[('a', 'b'), ('c',)]).list()
    [{'a': 1, 'b': 3, 'c': 5}, {'a': 2, 'b': 4, 'c': 6}].list()

    Exclude combinations with declarative rules:

    >>> Sweep(items, rules=[{"a": {1}, "b": {3}}]).list()
    [{'a': 1, 'b': 4, 'c': 5}, {'a': 1, 'b': 4, 'c': 6}, {'a': 2, 'b': 3, 'c': 5},
     {'a': 2, 'b': 3, 'c': 6}, {'a': 2, 'b': 4, 'c': 5}, {'a': 2, 'b': 4, 'c': 6}]

    """

    def __init__(
        self,
        items: dict[str, Sequence[Any]],
        dims: list[str | tuple[str, ...]] | None = None,
        exclude: Callable[[Mapping[str, Any]], bool] | None = None,
        constants: Mapping[str, Any] | None = None,
        derivers: dict[str, Callable[[dict[str, Any]], Any]] | None = None,
        rules: RuleSpec | Iterable[RuleSpec] | None = None,
        *,
        exclude_rules: RuleSpec | Iterable[RuleSpec] | None = None,
    ) -> None:
        if rules is not None and exclude_rules is not None:
            msg = "Specify either `rules` or `exclude_rules`, not both."
            raise ValueError(msg)
        if exclude_rules is not None:
            rules = exclude_rules
        if rules is None and exclude is not None and not callable(exclude):
            # Convenience: a mapping or iterable of mappings is a rule set.
            rules = exclude  # type: ignore[assignment]
            exclude = None
        self.items = items
        self.dims = dims
        self.exclude = exclude
        self.constants = constants
        self.derivers = derivers
        self.rules = _normalize_rules(rules)

    def _excluded(self, combination: Mapping[str, Any]) -> bool:
        """Return whether ``combination`` is excluded by any rule or callback."""
        if self.rules and _rules_match(self.rules, combination):
            return True
        return self.exclude is not None and bool(self.exclude(combination))

    def _groups(self) -> list[_Group]:
        """Return the independent (possibly linked) groups of sweep dimensions."""
        if not self.items:
            return []
        if self.dims is None or set(self.dims) == self.items.keys():
            return [_Group((name,), (seq,)) for name, seq in self.items.items()]
        groups = []
        for dim_group in self.dims:
            names = at_least_tuple(dim_group)
            seqs = tuple(self.items[name] for name in names)
            _check_dim_lengths(seqs, names)
            groups.append(_Group(names, seqs))
        return groups

    def _analytic_rules(
        self,
        group_names: set[str],
    ) -> list[dict[str, tuple[Any, ...]]] | None:
        """Return rules constrained to the swept names, or ``None`` if all are excluded."""
        rules: list[dict[str, tuple[Any, ...]]] = []
        for rule in self.rules:
            constrained: dict[str, tuple[Any, ...]] = {}
            possible = True
            for name, values in rule.items():
                if name in group_names:
                    constrained[name] = values
                elif self.constants is not None and name in self.constants:
                    if not _value_in(self.constants[name], values):
                        possible = False
                        break
                else:
                    # The parameter never receives a value, so this rule cannot match.
                    possible = False
                    break
            if not possible:
                continue
            if not constrained:
                return None  # An unconstrained rule excludes every combination.
            rules.append(constrained)
        return rules

    def _key_positions(
        self,
        keys: tuple[str, ...],
        group_names: set[str],
    ) -> tuple[dict[str, int], dict[tuple[Any, ...], int] | None]:
        """Map projection keys to tuple positions and resolve constant keys.

        Returns ``({}, None)`` if a key is not part of the sweep; such
        parameters receive no values, so the projected count is empty.
        """
        n_keys = len(keys)
        key_positions: dict[str, int] = {}
        initial_key = [_UNSET] * n_keys
        for position, key in enumerate(keys):
            if key in key_positions:
                msg = f"Duplicate projection key: {key!r}"
                raise ValueError(msg)
            if key in group_names:
                key_positions[key] = position
            elif self.constants is not None and key in self.constants:
                initial_key[position] = self.constants[key]
            else:
                return {}, None
        return key_positions, {tuple(initial_key): 1}

    def _analytic_projected_counts(
        self,
        keys: tuple[str, ...],
    ) -> dict[tuple[Any, ...], int]:
        """Compute projected counts without enumerating the Cartesian product."""
        groups = self._groups()
        if not self.items:
            return {}
        group_names = {name for group in groups for name in group.names}
        rules = self._analytic_rules(group_names)
        if rules is None:
            return {}
        n_keys = len(keys)
        key_positions, initial = self._key_positions(keys, group_names)
        if initial is None:
            return {}
        totals: dict[tuple[Any, ...], int] = {}
        for mask in range(1 << len(rules)):
            sign = 1 if mask.bit_count() % 2 == 0 else -1
            constraints = _subset_constraints(rules, mask)
            if constraints is None:
                continue
            distributions: list[dict[tuple[Any, ...], int]] = []
            for group in groups:
                if any(name in constraints or name in key_positions for name in group.names):
                    distribution = _group_distribution(
                        group,
                        key_positions,
                        constraints,
                        n_keys,
                    )
                else:
                    distribution = {tuple([_UNSET] * n_keys): len(group)}
                distributions.append(distribution)
            combined = _combine_distributions(distributions, n_keys, initial)
            for key, count in combined.items():
                totals[key] = totals.get(key, 0) + sign * count
        return {key: count for key, count in totals.items() if count != 0}

    def _enumerated_projected_counts(
        self,
        keys: tuple[str, ...],
    ) -> dict[tuple[Any, ...], int]:
        """Compute projected counts by generating the sweep combinations."""
        counts: dict[tuple[Any, ...], int] = {}
        for combination in self.generate():
            key = tuple(combination[name] for name in keys)
            counts[key] = counts.get(key, 0) + 1
        return counts

    def projected_counts(self, keys: Iterable[str]) -> dict[tuple[Any, ...], int]:
        """Count sweep combinations projected onto ``keys``.

        This is the number of times each tuple of values for ``keys`` occurs in
        the sweep, after exclusion rules are applied. For rule-based sweeps
        without callable ``exclude``/``derivers`` the counts are computed
        analytically, so axes that are not in ``keys`` are never enumerated
        even when their Cartesian product is enormous.

        Parameters
        ----------
        keys
            The parameter names to project onto. The tuple order in the
            returned keys follows this order.

        Returns
        -------
            A dictionary mapping value tuples to occurrence counts.

        """
        if isinstance(keys, str):
            keys = (keys,)
        keys = tuple(keys)
        if self.exclude is not None or self.derivers is not None:
            return self._enumerated_projected_counts(keys)
        return self._analytic_projected_counts(keys)

    def count_projected(self, keys: Iterable[str]) -> dict[tuple[Any, ...], int]:
        """Alias for :meth:`projected_counts`."""
        return self.projected_counts(keys)

    def projection_counts(self, keys: Iterable[str]) -> dict[tuple[Any, ...], int]:
        """Alias for :meth:`projected_counts`."""
        return self.projected_counts(keys)

    def generate(self) -> Generator[dict[str, Any], None, None]:  # noqa: PLR0912
        """Generate the sweep combinations.

        Returns the same combinations as the `list` method, but as a generator.

        Yields
        ------
            A dictionary representing a specific combination of dimension values.

        """
        if not self.items:
            return  # If there are no items, return an empty generator

        if self.dims is None or set(self.dims) == self.items.keys():
            # Create the full Cartesian product if no dimensions are provided.
            names = self.items.keys()
            vals = self.items.values()
            for res in product(*vals):
                combination = dict(zip(names, res))
                if self.constants is not None:
                    for key, value in self.constants.items():
                        combination.setdefault(key, value)
                if self.derivers is not None:
                    for key, func in self.derivers.items():
                        combination[key] = func(combination)
                if not self._excluded(combination):
                    yield combination
        else:
            # Otherwise, create a product considering the provided dimensions.
            product_parts = []
            for dim_group in self.dims:
                dims = at_least_tuple(dim_group)
                dim_seqs = [self.items[dim] for dim in dims]
                _check_dim_lengths(dim_seqs, dims)
                product_parts.append([dict(zip(dims, res)) for res in zip(*dim_seqs)])
            for combo in product(*product_parts):
                combination = {k: v for item in combo for k, v in item.items()}
                if self.constants is not None:
                    for key, value in self.constants.items():
                        combination.setdefault(key, value)
                if self.derivers is not None:
                    for key, func in self.derivers.items():
                        combination[key] = func(combination)
                if not self._excluded(combination):
                    yield combination

    def __iter__(self) -> Iterator[dict[str, Any]]:
        """Return a generator of the sweep."""
        return self.generate()

    def list(self) -> list[dict[str, Any]]:
        """Return the sweep as a list."""
        return list(self.generate())

    def filtered_sweep(self, keys: Iterable[str]) -> Sweep:  # noqa: PLR0912
        """Return the sweep as a list, but only include the specified keys in each dictionary, and remove duplicates."""
        if self.derivers is not None:
            ordered_set: dict[tuple[Hashable, ...], None] = {}
            for combo in self.generate():
                filtered_combo = {k: combo[k] for k in keys}
                key = tuple(filtered_combo.values())
                try:
                    ordered_set[key] = None
                except TypeError:
                    msg = "All items must be hashable when using `derivers` and `filtered_sweep`."
                    raise TypeError(msg) from None
            new_items: dict[str, list[Hashable]] = {}
            for item in ordered_set:
                for k, v in zip(keys, item):
                    new_items.setdefault(k, []).append(v)
            return Sweep(
                items=new_items,  # type: ignore[arg-type]
                dims=[tuple(keys)],
            )

        if not any(k in self.items for k in keys):
            # Return an empty sweep with no dimensions if no items match the filter keys
            return Sweep({})

        dims: list[str | tuple[str, ...]]
        if self.dims is None or set(self.dims) == self.items.keys():
            dims = [k for k in self.items if k in keys]
        else:
            dims = []
            for dim_group in self.dims:
                if isinstance(dim_group, str) and dim_group in keys:
                    dims.append(dim_group)
                elif isinstance(dim_group, tuple):
                    _dims = tuple(k for k in dim_group if k in keys)
                    if _dims:
                        if len(_dims) == 1:
                            dims.append(_dims[0])
                        else:
                            dims.append(_dims)
        return Sweep(
            self.items,
            dims=dims,
            exclude=self.exclude,
            constants=self.constants,
            derivers=None,
            rules=self.rules,
        )

    def _analytic_total(self) -> int:
        """Count all non-excluded combinations analytically, if possible."""
        groups = self._groups()
        if not self.items:
            return 0
        group_names = {name for group in groups for name in group.names}
        rules = self._analytic_rules(group_names)
        if rules is None:
            return 0
        total = 0
        for mask in range(1 << len(rules)):
            sign = 1 if mask.bit_count() % 2 == 0 else -1
            constraints = _subset_constraints(rules, mask)
            if constraints is None:
                continue
            count = 1
            for group in groups:
                count *= _group_count(group, constraints)
            total += sign * count
        return total

    def __len__(self) -> int:
        """Return the number of unique combinations in the sweep."""
        if self.exclude is not None or self.derivers is not None:
            return len(self.list())
        if self.rules:
            return self._analytic_total()
        if self.dims is None or set(self.dims) == self.items.keys():
            # Full Cartesian product; simply multiply together lengths of each dimension
            total_length = 1
            for value in self.items.values():
                total_length *= len(value)
            return total_length
        # Otherwise, calculate lengths considering the provided dimensions.
        total_length = 1
        for dim_group in self.dims:
            dims = at_least_tuple(dim_group)
            group_length = len(self.items[dims[0]])
            total_length *= group_length
        return total_length

    def __add__(self, other: Sweep) -> MultiSweep:
        """Combine this Sweep with another one, creating a MultiSweep."""
        if not isinstance(other, Sweep):  # pragma: no cover
            msg = "Other object must be a `Sweep` or a `MultiSweep` instance."
            raise TypeError(msg)
        return MultiSweep(self, other)

    def combine(self, other: Sweep) -> MultiSweep:
        """Add another sweep to this MultiSweep."""
        return self + other

    def product(self, *others: Sweep) -> Sweep:
        """Create a Cartesian product of this Sweep with other Sweeps.

        Parameters
        ----------
        *others
            One or more Sweep objects to create a Cartesian product with.

        Returns
        -------
            A new Sweep object representing the Cartesian product of the sweeps.

        Examples
        --------
        >>> sweep1 = Sweep({'a': [1, 2], 'b': [3, 4]})
        >>> sweep2 = Sweep({'c': [5, 6]})
        >>> sweep3 = sweep1.product(sweep2)
        >>> sweep3.list()
        [{'a': 1, 'b': 3, 'c': 5}, {'a': 1, 'b': 3, 'c': 6},
         {'a': 1, 'b': 4, 'c': 5}, {'a': 1, 'b': 4, 'c': 6},
         {'a': 2, 'b': 3, 'c': 5}, {'a': 2, 'b': 3, 'c': 6},
         {'a': 2, 'b': 4, 'c': 5}, {'a': 2, 'b': 4, 'c': 6}]

        """
        items = self.items.copy()
        dims = self.dims.copy() if self.dims is not None else None

        for other in others:
            if not isinstance(other, Sweep):  # pragma: no cover
                msg = "All arguments must be Sweep instances."
                raise TypeError(msg)
            items.update(other.items)
            if dims is not None:
                if other.dims is not None:
                    dims.extend(other.dims)
                else:
                    dims.extend(list(other.items.keys()))

        all_sweeps = (self, *others)
        return Sweep(
            items,
            dims=dims,
            exclude=_combined_exclude(*(sweep.exclude for sweep in all_sweeps)),
            constants=_combine_dicts(*(sweep.constants for sweep in all_sweeps)),  # type: ignore[arg-type]
            derivers=_combine_dicts(*(sweep.derivers for sweep in all_sweeps)),  # type: ignore[arg-type]
            rules=[rule for sweep in all_sweeps for rule in sweep.rules],
        )

    def add_derivers(self, **derivers: Callable[[dict[str, Any]], Any]) -> Sweep:
        """Add derivers to the sweep, which are functions that modify the sweep items.

        Parameters
        ----------
        derivers
            A dictionary of functions to be applied to each
            dict. The dictionary keys are attribute names and the
            values are functions that take a dict as input and return
            a new attribute value. The keys might be a subset of the
            items keys, which means the values will be overwritten.

        Returns
        -------
            A new Sweep object with the added derivers.

        Examples
        --------
        >>> sweep = Sweep({'a': [1], 'b': [2, 3]})
        >>> sweep = sweep.add_derivers(c=lambda x: x['a'] + x['b'])
        >>> sweep.list()
        [{'a': 1, 'b': 2, 'c': 3}, {'a': 1, 'b': 3, 'c': 4}]

        """
        return Sweep(
            self.items,
            dims=self.dims,
            exclude=self.exclude,
            constants=self.constants,
            derivers=derivers,
            rules=self.rules,
        )


class MultiSweep(Sweep):
    """A class to concatenate multiple sweeps into one.

    Parameters
    ----------
    *sweeps
        Sweep objects to be concatenated together.

    Returns
    -------
        A MultiSweep object containing the concatenated sweeps.

    Examples
    --------
    >>> sweep1 = Sweep({'a': [1, 2], 'b': [3, 4]})
    >>> sweep2 = Sweep({'x': [5, 6], 'y': [7, 8]})
    >>> multi_sweep = MultiSweep(sweep1, sweep2)

    """

    def __init__(self, *sweeps: Sweep) -> None:
        super().__init__(items={})
        self.sweeps = list(sweeps)

    def generate(self) -> Generator[dict[str, Any], None, None]:
        """Generate the sweep combinations.

        Returns the same combinations as the `list` method, but as a generator.

        Yields
        ------
            A dictionary representing a specific combination of dimension values.

        """
        for sweep in self.sweeps:
            yield from sweep.generate()

    def __len__(self) -> int:
        """Return the number of unique combinations in the sweep."""
        return sum(len(sweep) for sweep in self.sweeps)

    def list(self) -> list[dict[str, Any]]:
        """Return the sweep as a list."""
        return list(self.generate())

    def filtered_sweep(self, keys: Iterable[str]) -> MultiSweep:
        """Return a new MultiSweep, but only include the specified keys in each dictionary, and remove duplicates."""
        filtered_sweeps = [sweep.filtered_sweep(keys) for sweep in self.sweeps]
        return MultiSweep(*filtered_sweeps)

    def projected_counts(self, keys: Iterable[str]) -> dict[tuple[Any, ...], int]:
        """Count combinations across all sweeps projected onto ``keys``."""
        keys = (keys,) if isinstance(keys, str) else tuple(keys)
        counts: dict[tuple[Any, ...], int] = {}
        for sweep in self.sweeps:
            for key, count in sweep.projected_counts(keys).items():
                counts[key] = counts.get(key, 0) + count
        return counts

    def __add__(self, other: Sweep) -> MultiSweep:
        """Add another sweep to this MultiSweep."""
        if not isinstance(other, Sweep):  # pragma: no cover
            msg = "Other object must be a `Sweep` or a `MultiSweep` instance."
            raise TypeError(msg)
        return self.combine(other)

    def combine(self, other: Sweep) -> MultiSweep:
        """Add another sweep to this `MultiSweep`."""
        if isinstance(other, MultiSweep):
            self.sweeps.extend(other.sweeps)
        else:
            self.sweeps.append(other)
        return self


def _check_dim_lengths(seqs: Sequence[Sequence[Any]], dims: tuple[str, ...]) -> None:
    """Check that all sequences in a list have the same length."""
    seq_len = len(seqs[0])
    for seq, dim in zip(seqs, dims):
        if len(seq) != seq_len:
            msg = f"Dimension '{dim}' has a different length than the other dimensions."
            raise ValueError(msg)


def generate_sweep(
    items: dict[str, Sequence[Any]],
    dims: list[str | tuple[str, ...]] | None = None,
    exclude: Callable[[Mapping[str, Any]], bool] | None = None,
    constants: Mapping[str, Any] | None = None,
    derivers: dict[str, Callable[[dict[str, Any]], Any]] | None = None,
    rules: RuleSpec | Iterable[RuleSpec] | None = None,
) -> list[dict[str, Any]]:
    """Create a sweep of a pipeline.

    Considering certain dimensions to be linked together (zipped) rather than
    forming a full Cartesian product. If 'dims' is not provided, a Cartesian
    product is formed.

    Parameters
    ----------
    items
        A dictionary where the key is the name of the dimension and the
        value is a sequence of values for that dimension.
    dims
        A list of tuples. Each tuple contains names of dimensions that are
        linked together. If not provided, a Cartesian product is formed.
    exclude
        A function that takes a dictionary of dimension values and returns
        True if the combination should be excluded from the sweep.
    constants
        A dictionary with constant values that should be added to each
        combination.
    derivers
        A dictionary of functions to be applied to each
        dict. The dictionary keys are attribute names and the
        values are functions that take a dict as input and return
        a new attribute value. The keys might be a subset of the
        items keys, which means the values will be overwritten.
    rules
        Declarative exclusion rules. See :class:`Sweep` for details.

    Returns
    -------
        A list of dictionaries, each representing a specific combination
        of dimension values.

    Examples
    --------
    >>> items = {'a': [1, 2], 'b': [3, 4], 'c': [5, 6]}
    >>> generate_sweep(items)
    [{'a': 1, 'b': 3, 'c': 5}, {'a': 1, 'b': 3, 'c': 6}, {'a': 1, 'b': 4, 'c': 5}, {'a': 1, 'b': 4, 'c': 6},
     {'a': 2, 'b': 3, 'c': 5}, {'a': 2, 'b': 3, 'c': 6}, {'a': 2, 'b': 4, 'c': 5}, {'a': 2, 'b': 4, 'c': 6}]

    Which is equivalent to the following:

    >>> generate_sweep(items, dims=["a", "b", "c"])
    >>> generate_sweep(items, dims=[("a",), ("b",), ("c",)])

    Or zip together dimensions:

    >>> generate_sweep(items, dims=[('a', 'b'), ('c',)])
    [{'a': 1, 'b': 3, 'c': 5}, {'a': 2, 'b': 4, 'c': 6}]

    """
    return Sweep(items, dims, exclude, constants, derivers, rules).list()


def count_sweep(
    output_name: str,
    sweep: list[dict[str, Any]] | Sweep,
    pipeline: Pipeline,
    *,
    use_pandas: bool = False,
) -> dict[str | tuple[str, ...], dict[tuple[Any, ...], int]]:
    """Count the number of times each argument combination is used.

    Useful for determining which functions to execute first or which
    functions to cache.

    Parameters
    ----------
    output_name
        The name of the output to count the argument combinations for.
    sweep
        A list of dictionaries, each representing a values for which
        the function is called. Or a Sweep object. When the Sweep uses
        declarative exclusion rules (and no callable ``exclude`` or
        ``derivers``), the counts are projected analytically without
        enumerating the full Cartesian product.
    pipeline
        The pipeline to count the argument combinations for.
    use_pandas
        Whether to use pandas to create the counts. Note that this is
        slower than the default method for sweeps <≈ 1e6. Ignored for the
        analytic rule-based path.

    Returns
    -------
        A dictionary where the keys are the names of the arguments and the
        values are dictionaries where the keys are the argument combinations
        and the values are the number of times that combination is used.

    """
    if isinstance(sweep, Sweep):
        return _count_sweep_object(output_name, sweep, pipeline, use_pandas=use_pandas)
    assert isinstance(sweep, Iterable)
    counts: dict[OUTPUT_TYPE, dict[tuple[Any, ...], int]] = {}
    deps = pipeline.func_dependencies(output_name)
    for _output_name in deps:
        arg_combination = pipeline.root_args(_output_name)
        assert isinstance(arg_combination, tuple)
        if use_pandas:
            requires("pandas", reason="count_sweep", extras="pandas")
            import pandas as pd

            df = pd.DataFrame(list(sweep))
            cols = list(arg_combination)
            counts[_output_name] = df[cols].groupby(cols).size().to_dict()  # type: ignore[assignment]
        else:
            _cnt: dict[tuple[Any, ...], int] = {}
            for combo in sweep:
                key = tuple(combo[arg] for arg in arg_combination)
                _cnt[key] = _cnt.get(key, 0) + 1
            counts[_output_name] = _cnt
    return dict(counts)


def _count_sweep_object(
    output_name: str,
    sweep: Sweep,
    pipeline: Pipeline,
    *,
    use_pandas: bool,
) -> dict[OUTPUT_TYPE, dict[tuple[Any, ...], int]]:
    """Count a Sweep, using analytic projections when possible."""
    if isinstance(sweep, MultiSweep):
        return _merge_counts(
            _count_sweep_object(output_name, sub, pipeline, use_pandas=use_pandas)
            for sub in sweep.sweeps
        )
    analytic = sweep.exclude is None and sweep.derivers is None
    counts: dict[OUTPUT_TYPE, dict[tuple[Any, ...], int]] = {}
    deps = pipeline.func_dependencies(output_name)
    for _output_name in deps:
        arg_combination = pipeline.root_args(_output_name)
        assert isinstance(arg_combination, tuple)
        if analytic:
            counts[_output_name] = sweep.projected_counts(arg_combination)
        elif use_pandas:
            requires("pandas", reason="count_sweep", extras="pandas")
            import pandas as pd

            df = pd.DataFrame(sweep.list())
            cols = list(arg_combination)
            counts[_output_name] = df[cols].groupby(cols).size().to_dict()  # type: ignore[assignment]
        else:
            _cnt: dict[tuple[Any, ...], int] = {}
            for combo in sweep.generate():
                key = tuple(combo[arg] for arg in arg_combination)
                _cnt[key] = _cnt.get(key, 0) + 1
            counts[_output_name] = _cnt
    return counts


def _merge_counts(
    counts_iter: Iterable[dict[OUTPUT_TYPE, dict[tuple[Any, ...], int]]],
) -> dict[OUTPUT_TYPE, dict[tuple[Any, ...], int]]:
    """Sum count dictionaries from multiple sweeps."""
    merged: dict[OUTPUT_TYPE, dict[tuple[Any, ...], int]] = {}
    for counts in counts_iter:
        for name, partial in counts.items():
            target = merged.setdefault(name, {})
            for key, count in partial.items():
                target[key] = target.get(key, 0) + count
    return merged


def set_cache_for_sweep(
    output_name: str,
    pipeline: Pipeline,
    sweep: list[dict[str, Any]] | Sweep,
    min_executions: int = 2,
    *,
    verbose: bool = False,
) -> None:
    """Set the cache for a sweep of a pipeline."""
    # Disable for the output node
    pipeline[output_name].cache = False  # type: ignore[union-attr]
    cnt = count_sweep(output_name, sweep, pipeline)
    max_executions = {k: max(v.values(), default=0) for k, v in cnt.items()}
    for _output_name, n in max_executions.items():
        enable_cache = n >= min_executions
        func = pipeline[_output_name]
        if verbose:
            print(f"Setting cache for '{_output_name}' to {enable_cache} (n={n})")
        func.cache = enable_cache  # type: ignore[union-attr]
