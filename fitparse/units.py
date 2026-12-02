"""Evidence-aware speed unit handling and conversion auditing.

The :class:`~fitparse.processors.StandardUnitsDataProcessor` converts speed
values to km/h for reports, but a field name ending in ``_speed`` is not by
itself proof that the value is stored in m/s:

* standard profile speed fields (``speed``, ``enhanced_speed``, ...) are
  registered with units ``m/s`` and must be multiplied by :data:`MPS_TO_KMH_FACTOR`
  (``3.6``);
* professional / developer fields such as ``left_speed`` may be archived as
  already being in ``km/h`` -- they must be passed through unchanged;
* some devices store a group of speeds as arrays that contain exact missing
  values (the FIT invalid sentinel, parsed as ``None``).  Missing elements keep
  their original index and stay ``None``; they are never converted to ``0``;
* a speed-like name may be registered as a completely different measurement
  (for example ``wheel_speed`` registered as ``rpm``); such fields are left
  untouched;
* if only a speed-like field name is known and no source unit evidence exists,
  the original value is preserved together with an "unverified unit" audit
  status and no ``km/h`` label is attached.

Every decision produces a :class:`SpeedUnitAudit` that records the source
unit, whether a real transform was applied, the factor used, and the original
array element indices (including missing positions).  The audit is attached to
the processed :class:`~fitparse.records.FieldData` as ``unit_audit`` and
collected on the processor ledger.

The conversion entry points are idempotent for values that are already in
km/h (for example values produced by older scripts through a legitimate km/h
entry point): a km/h source is never multiplied a second time.
"""

from fitparse.utils import is_iterable


#: m/s -> km/h multiplier (60 * 60 / 1000)
MPS_TO_KMH_FACTOR = 60.0 * 60.0 / 1000.0

METERS_PER_SECOND = 'm/s'
KILOMETERS_PER_HOUR = 'km/h'

# Audit statuses -----------------------------------------------------------

#: Source unit was m/s and the value was really multiplied by 3.6.
SPEED_CONVERTED = 'converted'

#: Source unit was already km/h; the value was passed through unchanged.
SPEED_ALREADY_KMH = 'already_kmh'

#: The field looks like a speed by name but no source unit evidence exists.
#: The original value was preserved and no km/h label was attached.
SPEED_UNIT_UNVERIFIED = 'unit_unverified'

#: The field is registered with a unit that is not a speed unit
#: (e.g. ``rpm``, ``counts``, ``s``); it was left completely untouched.
SPEED_OTHER_UNIT = 'other_unit'

# Evidence sources ----------------------------------------------------------

EVIDENCE_DECLARATION = 'declaration'
EVIDENCE_FIELD_UNITS = 'field_units'
EVIDENCE_PROFILE = 'profile'

# Canonical units accepted by the speed converter.  Keys are lower-cased and
# whitespace-free where appropriate; the lookup is intentionally explicit so
# that ``m/s`` is never confused with milliseconds (``ms``).
_UNIT_CANONICAL = {
    METERS_PER_SECOND: METERS_PER_SECOND,
    'mps': METERS_PER_SECOND,
    'm / s': METERS_PER_SECOND,
    'm per s': METERS_PER_SECOND,
    'meter/s': METERS_PER_SECOND,
    'meters/s': METERS_PER_SECOND,
    'meter/second': METERS_PER_SECOND,
    'meters/second': METERS_PER_SECOND,
    'meter per second': METERS_PER_SECOND,
    'meters per second': METERS_PER_SECOND,
    'metre per second': METERS_PER_SECOND,
    'metres per second': METERS_PER_SECOND,
    'm·s⁻¹': METERS_PER_SECOND,
    'm.s-1': METERS_PER_SECOND,
    KILOMETERS_PER_HOUR: KILOMETERS_PER_HOUR,
    'kmh': KILOMETERS_PER_HOUR,
    'kph': KILOMETERS_PER_HOUR,
    'kmph': KILOMETERS_PER_HOUR,
    'km / h': KILOMETERS_PER_HOUR,
    'km per h': KILOMETERS_PER_HOUR,
    'kilometer/hour': KILOMETERS_PER_HOUR,
    'kilometers/hour': KILOMETERS_PER_HOUR,
    'kilometer per hour': KILOMETERS_PER_HOUR,
    'kilometers per hour': KILOMETERS_PER_HOUR,
    'kilometre per hour': KILOMETERS_PER_HOUR,
    'kilometres per hour': KILOMETERS_PER_HOUR,
}


def normalize_speed_unit(unit):
    """Return the canonical speed unit for a registered unit string.

    Recognized m/s and km/h spellings (including the upper-case variants seen
    in real FIT developer field descriptions, e.g. ``'M/S'``) are mapped to
    ``'m/s'`` / ``'km/h'``.  ``None`` stays ``None``.  Any other unit is
    returned as its stripped original string so callers can tell a different
    measurement apart from a missing declaration.
    """
    if unit is None:
        return None
    if not isinstance(unit, str):
        return str(unit)
    stripped = unit.strip()
    return _UNIT_CANONICAL.get(stripped.lower(), stripped)


class SpeedElementAudit:
    """Audit information for one element of a (possibly array) speed value.

    Attributes:
        index: Original position of the element in the array (0-based).  For a
            scalar value this is ``0``.
        source_value: The value before the unit transform (after FIT
            scale/offset processing).
        value: The value after the unit transform, or the original value when
            no transform was applied.  Missing elements are ``None``.
        missing: ``True`` when the element was an exact FIT missing value
            (``None``); missing elements are never treated as zero.
    """

    __slots__ = ('index', 'source_value', 'value', 'missing')

    def __init__(self, index, source_value, value, missing=False):
        self.index = index
        self.source_value = source_value
        self.value = value
        self.missing = missing

    @property
    def is_missing(self):
        return self.missing

    def as_dict(self):
        return {
            'index': self.index,
            'source_value': self.source_value,
            'value': self.value,
            'missing': self.missing,
        }

    def __repr__(self):
        return '<SpeedElementAudit: #%s source=%r value=%r missing=%s>' % (
            self.index, self.source_value, self.value, self.missing,
        )


# Backwards/naming aliases for callers that prefer the "conversion" wording.
UnitElementAudit = SpeedElementAudit


class SpeedUnitAudit:
    """Reconciliation record for one speed-like :class:`FieldData`.

    Attributes:
        field_name: Name of the field (e.g. ``'speed'``, ``'left_speed'``).
        def_num: FIT field definition number, when available.
        mesg_name / mesg_num: Owning message identity, stamped by the processor
            once the whole message has been processed.
        source_units: The unit evidence as registered on the field (exact
            string from the profile or developer field description), or an
            explicit declaration.  ``None`` means no source unit was known.
        target_units: The unit label carried by the field after processing.
        status: One of the ``SPEED_*`` status constants.
        transformed: ``True`` only when numeric values were actually multiplied.
        factor: The multiplier that was applied (``3.6`` for m/s -> km/h),
            otherwise ``None``.
        evidence: Where the source unit came from (``declaration``,
            ``field_units`` or ``profile``), or ``None`` when missing.
        elements: Tuple of :class:`SpeedElementAudit` in original array order.
        note: Optional human-readable detail.
    """

    __slots__ = (
        'field_name', 'def_num', 'mesg_name', 'mesg_num',
        'source_units', 'target_units', 'status', 'transformed', 'factor',
        'evidence', 'elements', 'note',
    )

    def __init__(self, field_name, source_units, target_units, status,
                 transformed, factor, evidence, elements,
                 def_num=None, mesg_name=None, mesg_num=None, note=None):
        self.field_name = field_name
        self.def_num = def_num
        self.mesg_name = mesg_name
        self.mesg_num = mesg_num
        self.source_units = source_units
        self.target_units = target_units
        self.status = status
        self.transformed = transformed
        self.factor = factor
        self.evidence = evidence
        self.elements = tuple(elements)
        self.note = note

    @property
    def converted(self):
        """Alias for :attr:`transformed`."""
        return self.transformed

    @property
    def was_transformed(self):
        """Alias for :attr:`transformed`."""
        return self.transformed

    @property
    def source_unit(self):
        """Singular alias for :attr:`source_units`."""
        return self.source_units

    @property
    def target_unit(self):
        """Singular alias for :attr:`target_units`."""
        return self.target_units

    @property
    def verified(self):
        """Whether a usable source-unit evidence was available."""
        return self.status != SPEED_UNIT_UNVERIFIED

    @property
    def element_indexes(self):
        """Original array indices of every element, in order."""
        return tuple(element.index for element in self.elements)

    @property
    def missing_indexes(self):
        """Original array indices of exact missing elements."""
        return tuple(element.index for element in self.elements if element.missing)

    def element_at(self, index):
        for element in self.elements:
            if element.index == index:
                return element
        return None

    def as_dict(self):
        return {
            'field_name': self.field_name,
            'def_num': self.def_num,
            'mesg_name': self.mesg_name,
            'mesg_num': self.mesg_num,
            'source_units': self.source_units,
            'target_units': self.target_units,
            'status': self.status,
            'transformed': self.transformed,
            'converted': self.transformed,
            'factor': self.factor,
            'evidence': self.evidence,
            'element_indexes': list(self.element_indexes),
            'missing_indexes': list(self.missing_indexes),
            'elements': [element.as_dict() for element in self.elements],
            'note': self.note,
        }

    def __repr__(self):
        return (
            '<SpeedUnitAudit: %s source_units=%r target_units=%r status=%s '
            'transformed=%s factor=%r indexes=%s missing=%s>'
        ) % (
            self.field_name, self.source_units, self.target_units, self.status,
            self.transformed, self.factor, self.element_indexes,
            self.missing_indexes,
        )


# Alias used by callers that think of these records as conversion logs.
UnitConversionAudit = SpeedUnitAudit
ConversionAudit = SpeedUnitAudit


def build_element_audits(value, factor):
    """Build per-element audits and the transformed value.

    Args:
        value: Scalar or iterable (tuple/list) of numeric values, possibly
            containing ``None`` missing entries.
        factor: Multiplier to apply to numeric elements, or ``None`` to keep
            values unchanged.

    Returns:
        A ``(new_value, elements)`` tuple.  For iterable input ``new_value`` is
        a tuple with the same length and ``None`` holes preserved at their
        original positions.
    """
    if is_iterable(value):
        new_values = []
        elements = []
        for index, item in enumerate(value):
            if item is None:
                new_values.append(None)
                elements.append(SpeedElementAudit(index, None, None, missing=True))
                continue
            new_value = item if factor is None else item * factor
            new_values.append(new_value)
            elements.append(SpeedElementAudit(index, item, new_value, missing=False))
        return tuple(new_values), tuple(elements)

    if value is None:
        return None, (SpeedElementAudit(0, None, None, missing=True),)

    new_value = value if factor is None else value * factor
    return new_value, (SpeedElementAudit(0, value, new_value, missing=False),)


def apply_speed_factor(value, factor=MPS_TO_KMH_FACTOR):
    """Multiply a speed scalar/array by ``factor`` preserving missing entries.

    ``None`` elements are left as ``None`` (they are exact missing values, not
    zero).  Returns ``(converted_value, element_audits)``.
    """
    return build_element_audits(value, factor)


def speed_to_kmh(value, source_units=METERS_PER_SECOND):
    """Report-facing entry point: convert a speed value to km/h.

    This is the unit-aware entry point for report aggregation and for values
    handed over by older scripts.  The source unit is explicit evidence:

    * ``source_units='m/s'`` (or a recognized spelling) multiplies by 3.6;
    * ``source_units='km/h'`` returns ``value`` unchanged -- values already
      converted to legal km/h by old scripts are never multiplied twice;
    * arrays are converted element-wise and exact missing entries (``None``)
      are preserved at their original index.

    Raises:
        ValueError: if ``source_units`` is missing or is not a recognized
            speed unit.  The FIT parsing path does not raise; it records an
            unverified/other-unit audit instead.
    """
    canonical = normalize_speed_unit(source_units)
    if canonical == METERS_PER_SECOND:
        converted, _ = apply_speed_factor(value, MPS_TO_KMH_FACTOR)
        return converted
    if canonical == KILOMETERS_PER_HOUR:
        converted, _ = build_element_audits(value, None)
        return converted
    raise ValueError(
        'Cannot convert speed to km/h: unknown or missing source unit %r' % (source_units,)
    )


# Descriptive alias for the legacy km/h entry: explicitly identity.
def kmh_entry(value):
    """Return a value that is already a legal km/h value from a legacy entry."""
    converted, _ = build_element_audits(value, None)
    return converted


class SpeedUnitRegistry:
    """Resolve the source-unit evidence and apply the speed policy.

    The registry combines three layers of evidence, in priority order:

    1. ``declared_units``: an explicit archival/onboarding mapping such as
       ``{'left_speed': 'km/h'}`` supplied by the report integration;
    2. the units registered on the :class:`FieldData` itself (the FIT profile
       field or the developer ``field_description`` units string);
    3. built-in knowledge of standard profile speed fields, which are m/s.

    Name suffixes (``_speed``) only make a field *eligible* for this handling;
    they never trigger a conversion without unit evidence.

    Args:
        declared_units: Optional mapping of field name to its archived source
            unit.  Lookup is case-insensitive as a fallback.
    """

    #: Standard FIT profile speed fields, all registered as m/s in profile.py.
    STANDARD_MPS_FIELDS = frozenset((
        'speed',
        'enhanced_speed',
        'speed_1s',
        'vertical_speed',
        'ball_speed',
        'max_ball_speed',
        'avg_ball_speed',
        'avg_speed',
        'max_speed',
        'enhanced_avg_speed',
        'enhanced_max_speed',
        'avg_pos_vertical_speed',
        'avg_neg_vertical_speed',
        'max_pos_vertical_speed',
        'max_neg_vertical_speed',
        'wind_speed',
        'virtual_partner_speed',
        'speed_high_alert',
        'speed_low_alert',
        'custom_target_speed_low',
        'custom_target_speed_high',
    ))

    def __init__(self, declared_units=None):
        self._declared_units = {}
        self._declared_canonical = {}
        self._declared_lower = {}
        for field_name, units in (declared_units or {}).items():
            self.declare_units(field_name, units)

    def declare_units(self, field_name, units):
        """Record an archived source unit for a professional/speed field."""
        self._declared_units[field_name] = units
        canonical = normalize_speed_unit(units)
        self._declared_canonical[field_name] = canonical
        self._declared_lower[field_name.lower()] = (field_name, canonical)

    # Short alias matching the verb used in task descriptions.
    declare = declare_units

    def is_speed_like(self, field_data):
        """Return True if the field should go through speed unit handling."""
        name = getattr(field_data, 'name', None)
        if not name:
            return False
        if name in self._declared_canonical or name.lower() in self._declared_lower:
            return True
        if name in self.STANDARD_MPS_FIELDS:
            return True
        return name.lower().endswith('_speed')

    def _resolve_evidence(self, field_data):
        """Return ``(canonical_unit, evidence_source, raw_unit)``."""
        name = field_data.name

        if name in self._declared_canonical:
            return (
                self._declared_canonical[name],
                EVIDENCE_DECLARATION,
                self._declared_units[name],
            )
        lowered = name.lower()
        if lowered in self._declared_lower:
            original_name, canonical = self._declared_lower[lowered]
            return canonical, EVIDENCE_DECLARATION, self._declared_units[original_name]

        registered_units = getattr(field_data, 'units', None)
        if registered_units:
            return normalize_speed_unit(registered_units), EVIDENCE_FIELD_UNITS, registered_units

        if name in self.STANDARD_MPS_FIELDS:
            return METERS_PER_SECOND, EVIDENCE_PROFILE, METERS_PER_SECOND

        return None, None, None

    def handle(self, field_data):
        """Apply the speed unit policy to one FieldData and return its audit.

        Mutates ``field_data.value`` (element-wise, missing-safe) and
        ``field_data.units`` according to the resolved evidence.
        """
        name = field_data.name
        try:
            def_num = field_data.def_num
        except Exception:
            def_num = None

        canonical_unit, evidence, source_units = self._resolve_evidence(field_data)
        value = field_data.value

        if canonical_unit == METERS_PER_SECOND:
            new_value, elements = build_element_audits(value, MPS_TO_KMH_FACTOR)
            field_data.value = new_value
            field_data.units = KILOMETERS_PER_HOUR
            audit = SpeedUnitAudit(
                field_name=name,
                def_num=def_num,
                source_units=source_units,
                target_units=field_data.units,
                status=SPEED_CONVERTED,
                transformed=True,
                factor=MPS_TO_KMH_FACTOR,
                evidence=evidence,
                elements=elements,
                note='m/s -> km/h (x3.6)',
            )
            return audit

        if canonical_unit == KILOMETERS_PER_HOUR:
            # Already km/h (archived declaration or registered units): keep the
            # value exactly as-is and never multiply a second time.
            _, elements = build_element_audits(value, None)
            field_data.units = KILOMETERS_PER_HOUR
            audit = SpeedUnitAudit(
                field_name=name,
                def_num=def_num,
                source_units=source_units,
                target_units=field_data.units,
                status=SPEED_ALREADY_KMH,
                transformed=False,
                factor=None,
                evidence=evidence,
                elements=elements,
                note='source unit already km/h; value preserved',
            )
            return audit

        if canonical_unit is None:
            # No source-unit evidence: preserve the raw value, keep the units
            # untouched (do not label it km/h), and flag the missing evidence.
            _, elements = build_element_audits(value, None)
            audit = SpeedUnitAudit(
                field_name=name,
                def_num=def_num,
                source_units=source_units,
                target_units=getattr(field_data, 'units', None),
                status=SPEED_UNIT_UNVERIFIED,
                transformed=False,
                factor=None,
                evidence=None,
                elements=elements,
                note='speed-like field without source unit evidence; value preserved',
            )
            return audit

        # Registered as some other measurement (rpm, counts, percent, ...):
        # do not touch the value or its unit label.
        _, elements = build_element_audits(value, None)
        audit = SpeedUnitAudit(
            field_name=name,
            def_num=def_num,
            source_units=source_units,
            target_units=getattr(field_data, 'units', None),
            status=SPEED_OTHER_UNIT,
            transformed=False,
            factor=None,
            evidence=evidence,
            elements=elements,
            note='field registered as %r, not a m/s/km/h speed measurement; left unchanged'
                % (source_units,),
        )
        return audit

    # Verb aliases for callers that prefer process/convert wording.
    process = handle
    convert = handle


# Convenience functional wrapper using a default registry.  Processor instances
# own their own registry so declarations can be configured per report.
_DEFAULT_REGISTRY = SpeedUnitRegistry()


def audit_speed_field(field_data, registry=None):
    """Apply speed handling to ``field_data`` and return the :class:`SpeedUnitAudit`.

    Uses a shared default :class:`SpeedUnitRegistry` unless one is provided.
    """
    return (registry or _DEFAULT_REGISTRY).handle(field_data)
