"""
Physical quantity kinds and supplier-registered derivation rules.

A *kind* labels what a quantity physically represents, independently of
its dimensionality.  Several distinct kinds can share the same SI
dimension: signal frequency, rotational speed and radioactive activity
all simplify to ``s**-1``, but they are not interchangeable and must not
be merged into a single column.

Kinds are opt-in:

* the supplier registers :class:`Kind` objects, binds the units that
  express each kind with :meth:`Kind.bind_unit`, and registers the
  derivation rules that may produce or consume a kind with
  :meth:`Kind.register_rule`;
* a quantity explicitly declared with a kind carries it, element by
  element, through rescaling, indexing, reordering and permitted
  arithmetic;
* legacy quantities without a kind declaration are pending
  verification (:data:`PENDING`).  A kind is never guessed from a unit
  short name or symbol.

Unit conversions keep using the original dimensionality machinery.  A
rescale is only refused when it would move a kinded quantity into a unit
bound to a different, registered kind.
"""

import numpy as np

PENDING = None
"""Marker for elements that carry no registered kind (legacy data)."""


class Kind:
    """A supplier-registered physical quantity kind."""

    def __init__(self, name):
        self.name = name
        self._units = []

    def bind_unit(self, unit):
        """Register ``unit`` as an expression of this kind.

        The same unit may not express two kinds.  Generic units such as
        ``1/s`` are deliberately left unbound, so legacy quantities
        expressed in them stay pending and can be rescaled into any
        kind they were explicitly declared with.
        """
        kind_registry.bind_unit(self, unit)
        return unit

    def register_rule(self, op, specs, out_kind, name=None, inverse=None):
        """Register a derivation rule producing ``out_kind``.

        See :meth:`KindRegistry.register_rule` for the meaning of
        ``op`` and ``specs``.
        """
        return kind_registry.register_rule(
            op, specs, out_kind, name=name, inverse=inverse
        )

    def __reduce__(self):
        return (_restore_kind, (self.name,))

    def __repr__(self):
        return f'Kind({self.name!r})'

    def __str__(self):
        return self.name


def _restore_kind(name):
    return kind_registry.get(name)


class Rule:
    """A supplier-approved derivation between kinds."""

    def __init__(self, name, op, specs, out_kind, inverse=None):
        self.name = name
        self.op = op
        # Each spec is either a Kind (the operand must carry that kind)
        # or a unit quantity (the operand must be pending and share its
        # dimensionality, e.g. a sampling window expressed in seconds).
        self.specs = tuple(specs)
        self.out_kind = out_kind
        self.inverse = inverse

    def __repr__(self):
        return f'Rule({self.name!r}, {self.op!r} -> {self.out_kind})'


class KindRegistry:
    """Holds the registered kinds, unit bindings and derivation rules."""

    def __init__(self):
        self._kinds = {}
        self._unit_kinds = {}
        self._rules = {'*': [], '/': []}
        self._rule_by_name = {}

    def register_kind(self, kind):
        if kind.name in self._kinds:
            raise KeyError(f'kind {kind.name!r} is already registered')
        self._kinds[kind.name] = kind
        return kind

    def get(self, name):
        if isinstance(name, Kind):
            return name
        return self._kinds[name]

    def bind_unit(self, kind, unit):
        kind = self.get(kind)
        existing = self._unit_kinds.get(unit)
        if existing is not None and existing is not kind:
            raise KeyError(
                f'unit {unit!r} is already bound to kind {existing.name!r}'
            )
        self._unit_kinds[unit] = kind
        if unit not in kind._units:
            kind._units.append(unit)

    def kind_of_unit(self, unit):
        return self._unit_kinds.get(unit)

    def kind_of_dimensionality(self, dimensionality):
        """Return the kind bound to a dimensionality's base unit.

        Compound or unbound dimensionalities return :data:`PENDING`.
        Lookup here never assigns a kind implicitly; callers must only
        use it for validation and rescale guards.
        """
        for unit in dimensionality:
            kind = self._unit_kinds.get(unit)
            if kind is not None:
                return kind
        return PENDING

    def register_rule(self, op, specs, out_kind, name=None, inverse=None):
        if op not in self._rules:
            raise ValueError(f'unsupported derivation operation {op!r}')
        out_kind = self.get(out_kind)
        if name is None:
            name = _default_rule_name(op, specs, out_kind)
        if name in self._rule_by_name:
            raise KeyError(f'rule {name!r} is already registered')
        rule = Rule(name, op, tuple(specs), out_kind, inverse)
        self._rules[op].append(rule)
        self._rule_by_name[name] = rule
        return rule

    def rule(self, name):
        return self._rule_by_name.get(name)

    def inverse_of(self, rule):
        if rule.inverse is None:
            return None
        return self._rule_by_name.get(rule.inverse)

    def resolve(self, op, left_kind, right_kind, left, right):
        """Return the approved rule for an operand pair, if any."""
        for rule in self._rules.get(op, ()):
            if _matches(rule.specs[0], left_kind, left) and \
                    _matches(rule.specs[1], right_kind, right):
                return rule
        return None


def _default_rule_name(op, specs, out_kind):
    parts = [spec.name if isinstance(spec, Kind) else str(spec.dimensionality)
             for spec in specs]
    return f'{op.join(parts)}->{out_kind.name}'


def _matches(spec, operand_kind, operand):
    if isinstance(spec, Kind):
        return operand_kind is spec
    if operand_kind is not PENDING:
        return False
    dimensionality = getattr(operand, '_dimensionality', None)
    return dimensionality is not None and dimensionality == spec._dimensionality


def kind_of(obj):
    """Return the explicit kind of a quantity or unit, else :data:`PENDING`."""
    kind = getattr(obj, '_kind', None)
    if kind is not None:
        return kind
    return kind_registry.kind_of_unit(obj)


kind_registry = KindRegistry()


# ufuncs that combine two operands through multiplication or division.
_UFUNC_OPERATIONS = {
    np.multiply: '*',
    np.cross: '*',
    np.divide: '/',
    np.true_divide: '/',
    np.floor_divide: '/',
}

# ufuncs whose result can never keep an operand kind.
_KIND_CLEARING_UFUNCS = {
    np.power, np.square, np.reciprocal, np.sqrt, np.log, np.log10,
    np.log2, np.log1p, np.exp, np.exp2, np.expm1,
}

_SCALING_UFUNCS = {
    np.fabs, np.absolute, np.conjugate, np.negative, np.positive,
    np.ones_like, np.rint, np.floor, np.fix, np.ceil, np.trunc,
}


def _is_dimensionless(obj):
    return not getattr(obj, '_dimensionality', None)


def _broadcast_kinds(quantity, shape):
    kinds = getattr(quantity, '_kinds', None)
    if kinds is None:
        return None
    return np.broadcast_to(kinds, shape).copy()


def _kind_arrays(objs, shape):
    arrays = [_broadcast_kinds(obj, shape) for obj in objs]
    if all(array is None for array in arrays):
        return None
    return [np.empty(shape, dtype=object) if array is None else array
            for array in arrays]


def resolve_ufunc(ufunc, objs, shape):
    """Resolve per-element ``(kinds, derivations)`` for a ufunc result.

    Returns ``(None, None)`` when no operand carries a kind, leaving the
    original dimensionality-only behaviour untouched.  Raises
    :class:`ValueError` when explicitly kinded elements are combined by
    an operation that cannot mix kinds (addition, subtraction,
    ordering).
    """
    op = _UFUNC_OPERATIONS.get(ufunc)
    if op is not None:
        return _resolve_combine(op, objs, shape)
    if ufunc in _KIND_CLEARING_UFUNCS:
        return None, None
    if ufunc in _SCALING_UFUNCS:
        return _resolve_passthrough(objs, shape, 'arithmetic')
    return _resolve_passthrough(objs, shape, 'arithmetic')


def _resolve_passthrough(objs, shape, derivation):
    arrays = _kind_arrays(objs, shape)
    if arrays is None:
        return None, None
    out_kinds = np.empty(shape, dtype=object)
    out_derivations = np.empty(shape, dtype=object)
    for index in np.ndindex(shape):
        explicit = []
        contaminated = False
        for obj, array in zip(objs, arrays):
            if array is None:
                continue
            kind = array[index]
            if kind is PENDING:
                # A dimensional legacy reading cannot be verified, so it
                # cannot silently confer a kind on the combined result.
                if getattr(obj, '_dimensionality', None):
                    contaminated = True
            elif kind not in explicit:
                explicit.append(kind)
        if contaminated:
            out_kinds[index] = PENDING
            out_derivations[index] = None
        elif len(explicit) > 1:
            names = ', '.join(kind.name for kind in explicit)
            raise ValueError(
                'cannot combine quantities of different kinds: ' + names
            )
        elif explicit:
            out_kinds[index] = explicit[0]
            out_derivations[index] = derivation
    return out_kinds, out_derivations


def _resolve_combine(op, objs, shape):
    arrays = _kind_arrays(objs, shape)
    if arrays is None:
        return None, None
    left, right = objs[0], objs[1]
    left_kinds, right_kinds = arrays
    out_kinds = np.empty(shape, dtype=object)
    out_derivations = np.empty(shape, dtype=object)
    for index in np.ndindex(shape):
        left_kind = left_kinds[index]
        right_kind = right_kinds[index]
        kind, rule_name = _resolve_element(
            op, left_kind, right_kind, left, right
        )
        out_kinds[index] = kind
        out_derivations[index] = rule_name
    return out_kinds, out_derivations


def _resolve_element(op, left_kind, right_kind, left, right):
    if left_kind is PENDING and right_kind is PENDING:
        return PENDING, None

    # Scaling an explicitly kinded quantity by a plain number.
    if op == '*':
        if left_kind is not PENDING and right_kind is PENDING \
                and _is_dimensionless(right):
            return left_kind, 'scale'
        if right_kind is not PENDING and left_kind is PENDING \
                and _is_dimensionless(left):
            return right_kind, 'scale'
    if op == '/' and left_kind is not PENDING and right_kind is PENDING \
            and _is_dimensionless(right):
        return left_kind, 'scale'

    rule = kind_registry.resolve(
        op, left_kind, right_kind, left, right
    )
    if rule is not None:
        return rule.out_kind, rule.name

    # No registered rule: the numeric result stands, but it is not
    # approved for any kinded column.
    return PENDING, None


def declare(quantity, kind, derivation='declared'):
    """Declare the kind of every element of a quantity.

    The quantity's units must either be unbound or already bound to the
    same kind; a kind is never inferred from the unit name.  Returns a
    new quantity carrying per-element kind and derivation metadata.
    """
    if kind is None:
        kind = PENDING
    else:
        kind = kind_registry.get(kind)
        bound = kind_registry.kind_of_dimensionality(quantity._dimensionality)
        if bound is not PENDING and bound is not kind:
            raise ValueError(
                f'units {quantity.dimensionality} are bound to kind '
                f'{bound.name!r}, cannot declare kind {kind.name!r}'
            )
    result = quantity.view(type(quantity))
    shape = quantity.shape
    result._kinds = np.broadcast_to(
        np.array(kind, dtype=object), shape
    ).copy()
    result._derivations = np.broadcast_to(
        np.array(derivation, dtype=object), shape
    ).copy()
    return result


class Admission:
    """Per-value outcome of offering a reading to a kinded column."""

    def __init__(self, index, accepted, reason=None, source=None):
        self.index = index
        self.accepted = accepted
        self.reason = reason
        self.source = source

    def __repr__(self):
        verdict = 'accepted' if self.accepted else f'rejected: {self.reason}'
        return f'Admission(index={self.index}, {verdict}, source={self.source!r})'


class Column:
    """A kinded table column admitting readings one value at a time.

    Rejected readings never remove readings previously admitted to the
    column, so a legacy value mixed into a batch cannot clear readings
    that were already legal.
    """

    def __init__(self, name, kind, units=None):
        self.name = name
        self.kind = kind_registry.get(kind)
        self.units = units
        self._values = []
        self._sources = []

    def admit(self, values, source=None):
        """Offer a scalar or array quantity; return per-value outcomes."""
        kinds = getattr(values, '_kinds', None)
        admissions = []
        for index in np.ndindex(values.shape):
            element_kind = kinds[index] if kinds is not None else PENDING
            reason = self._rejection_reason(values, index, element_kind)
            admission = Admission(index, reason is None, reason, source)
            admissions.append(admission)
            if reason is None:
                self._values.append(values[index])
                self._sources.append(source)
        return admissions

    def _rejection_reason(self, values, index, element_kind):
        if element_kind is PENDING:
            return ('source field is pending verification: it has no '
                    'registered kind and kinds are not guessed from units')
        if element_kind is not self.kind:
            return (f'source field kind {element_kind.name!r} cannot be '
                    f'moved into {self.name!r} of kind {self.kind.name!r}')
        target_units = self.units
        if target_units is not None:
            try:
                values[index].rescale(target_units)
            except ValueError:
                return (f'source field units {values[index].dimensionality} '
                        f'cannot be scaled to {target_units}')
        return None

    @property
    def data(self):
        if not self._values:
            return None
        scaled = [
            value.rescale(self.units) if self.units is not None else value
            for value in self._values
        ]
        units = self.units if self.units is not None \
            else scaled[0]._dimensionality
        result = type(self._values[0])(
            np.stack([np.asarray(value.magnitude) for value in scaled]),
            units
        )
        result._kinds = np.broadcast_to(
            np.array(self.kind, dtype=object), result.shape
        ).copy()
        result._derivations = np.broadcast_to(
            np.array('admitted', dtype=object), result.shape
        ).copy()
        return result

    def __len__(self):
        return len(self._values)


def audit(quantity):
    """Return per-element ``(kind, derivation)`` metadata for a quantity."""
    kinds = getattr(quantity, '_kinds', None)
    if kinds is None:
        return [(PENDING, None)] * quantity.size
    derivations = quantity._derivations
    return [(kinds[index], derivations[index])
            for index in np.ndindex(quantity.shape)]


def same_route(left, right):
    """True when two routes give identical numbers, units and kinds."""
    if left._dimensionality != right._dimensionality:
        return False
    if left.shape != right.shape:
        return False
    if not np.array_equal(
            left.rescale(right.units).magnitude, right.magnitude):
        return False
    left_kinds = getattr(left, '_kinds', None)
    right_kinds = getattr(right, '_kinds', None)
    if left_kinds is None and right_kinds is None:
        return True
    if left_kinds is None or right_kinds is None:
        return False
    return np.array_equal(left_kinds, right_kinds)
