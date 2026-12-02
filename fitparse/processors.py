import datetime

from fitparse.units import (
    SpeedUnitRegistry,
    SpeedUnitAudit,
    MPS_TO_KMH_FACTOR,
)
from fitparse.utils import scrub_method_name, is_iterable

# Datetimes (uint32) represent seconds since this UTC_REFERENCE
UTC_REFERENCE = 631065600  # timestamp for UTC 00:00 Dec 31 1989


class FitFileDataProcessor:
    # TODO: Document API
    # Functions that will be called to do the processing:
    #def run_type_processor(field_data)
    #def run_field_processor(field_data)
    #def run_unit_processor(field_data)
    #def run_message_processor(data_message)

    # By default, the above functions call these functions if they exist:
    #def process_type_<type_name> (field_data)
    #def process_field_<field_name> (field_data) -- can be unknown_DD but NOT recommended
    #def process_units_<unit_name> (field_data)
    #def process_message_<mesg_name / mesg_type_num> (data_message)

    # Used to memoize scrubbed method names
    _scrubbed_method_names = {}

    def _scrub_method_name(self, method_name):
        """Scrubs a method name, returning result from local cache if available.

        This method wraps fitparse.utils.scrub_method_name and memoizes results,
        as scrubbing a method name is expensive.

        Args:
            method_name: Method name to scrub.

        Returns:
            Scrubbed method name.
        """
        if method_name not in self._scrubbed_method_names:
            self._scrubbed_method_names[method_name] = (
                scrub_method_name(method_name))

        return self._scrubbed_method_names[method_name]

    def run_type_processor(self, field_data):
        self._run_processor(self._scrub_method_name(
            'process_type_%s' % field_data.type.name), field_data)

    def run_field_processor(self, field_data):
        self._run_processor(self._scrub_method_name(
            'process_field_%s' % field_data.name), field_data)

    def run_unit_processor(self, field_data):
        if field_data.units:
            self._run_processor(self._scrub_method_name(
                'process_units_%s' % field_data.units), field_data)

    def run_message_processor(self, data_message):
        self._run_processor(self._scrub_method_name(
            'process_message_%s' % data_message.def_mesg.name), data_message)

    def _run_processor(self, processor_name, data):
        try:
            getattr(self, processor_name)(data)
        except AttributeError:
            pass

    def process_type_bool(self, field_data):
        if field_data.value is not None:
            field_data.value = bool(field_data.value)

    def process_type_date_time(self, field_data):
        value = field_data.value
        if value is not None and value >= 0x10000000:
            field_data.value = datetime.datetime.fromtimestamp(timestamp=(UTC_REFERENCE + value), tz=datetime.timezone.utc).replace(tzinfo=None)
            field_data.units = None  # Units were 's', set to None

    def process_type_local_date_time(self, field_data):
        if field_data.value is not None:
            # NOTE: This value was created on the device using it's local timezone.
            #       Unless we know that timezone, this value won't be correct. However, if we
            #       assume UTC, at least it'll be consistent.
            field_data.value = datetime.datetime.fromtimestamp(timestamp=(UTC_REFERENCE + field_data.value), tz=datetime.timezone.utc).replace(tzinfo=None)
            field_data.units = None

    def process_type_localtime_into_day(self, field_data):
        if field_data.value is not None:
            # NOTE: Values larger or equal to 86400 should not be possible.
            #       Additionally, if the value is exactly 86400, it will lead to an error when trying to
            #       create the time with datetime.time(24, 0 , 0).
            #
            #       E.g. Garmin does add "sleep_time": 86400 to its fit files,
            #       which causes an error if not properly handled.
            if field_data.value >= 86400:
                field_data.value = datetime.time.max
            else:
                m, s = divmod(field_data.value, 60)
                h, m = divmod(m, 60)
                field_data.value = datetime.time(h, m, s)
            field_data.units = None


class StandardUnitsDataProcessor(FitFileDataProcessor):
    """Convert standard FIT units to the report's standard units.

    Speed handling is evidence-driven (see :mod:`fitparse.units`): a speed
    field is converted m/s -> km/h only when its registered/declared source
    unit is actually m/s.  Fields already registered or archived as km/h are
    passed through, speed-like fields without unit evidence keep their
    original value and an unverified status, and fields registered as other
    measurements are left alone.  Array values keep exact missing (``None``)
    elements at their original indices.

    Every speed decision is recorded as a :class:`~fitparse.units.SpeedUnitAudit`
    on ``field_data.unit_audit`` and in the processor ledger
    (:attr:`unit_audits`).  Pass ``speed_units`` (or ``declared_speed_units``)
    as a ``{field_name: source_unit}`` mapping to supply archival unit evidence
    for professional/developer fields that the FIT file does not describe,
    e.g. ``StandardUnitsDataProcessor(speed_units={'left_speed': 'km/h'})``.
    """

    def __init__(self, speed_units=None, declared_speed_units=None,
                 speed_registry=None, **kwargs):
        super().__init__(**kwargs)
        if speed_registry is not None:
            self.speed_registry = speed_registry
        else:
            declared_units = speed_units if speed_units is not None else declared_speed_units
            self.speed_registry = SpeedUnitRegistry(declared_units=declared_units)
        # Reconciliation ledger of SpeedUnitAudit records, in processing order.
        self.unit_audit_records = []

    # The ledger is exposed under several names so report/audit code can use
    # whichever wording it prefers; all aliases share the same list.
    @property
    def unit_audits(self):
        return self.unit_audit_records

    @property
    def audit_records(self):
        return self.unit_audit_records

    @property
    def speed_audits(self):
        return self.unit_audit_records

    @property
    def conversion_records(self):
        return self.unit_audit_records

    @property
    def conversion_log(self):
        return self.unit_audit_records

    @property
    def audit_log(self):
        return self.unit_audit_records

    @property
    def unit_conversions(self):
        return self.unit_audit_records

    def clear_unit_audits(self):
        """Empty the reconciliation ledger (e.g. between report runs)."""
        self.unit_audit_records.clear()

    def unit_audits_for(self, field_name=None, mesg_name=None, status=None):
        """Return audit records matching the given filters.

        All filters are optional; ``field_name`` matches exactly,
        ``mesg_name`` matches the owning message name, and ``status`` matches
        a :data:`~fitparse.units.SPEED_*` status constant.
        """
        records = self.unit_audit_records
        if field_name is not None:
            records = [audit for audit in records if audit.field_name == field_name]
        if mesg_name is not None:
            records = [audit for audit in records if audit.mesg_name == mesg_name]
        if status is not None:
            records = [audit for audit in records if audit.status == status]
        return list(records)

    # Convenience aliases for ledger queries.
    audits_for = unit_audits_for

    def get_unit_audit(self, field_name):
        """Return the latest audit for ``field_name``, or ``None``."""
        matches = self.unit_audits_for(field_name=field_name)
        return matches[-1] if matches else None

    def get_audit(self, field_name):
        return self.get_unit_audit(field_name)

    def run_field_processor(self, field_data):
        """
        Route speed-like fields through :meth:`process_field_speed`.

        The literal standard ``speed`` field reaches this method both via the
        ``*_speed`` style routing here and via the generic
        ``process_field_<name>`` dispatch (the method is named
        ``process_field_speed``); the registry decides the actual transform
        from unit evidence rather than the field name alone.
        All other fields use the default processor dispatch.
        """
        if self.speed_registry.is_speed_like(field_data):
            self.process_field_speed(field_data)
        else:
            super().run_field_processor(field_data)

    def run_message_processor(self, data_message):
        # Stamp the owning message identity on audits created for this message's
        # fields; field processing happens before the message hook runs.
        for field_data in data_message.fields:
            audit = getattr(field_data, 'unit_audit', None)
            if isinstance(audit, SpeedUnitAudit) and audit.mesg_name is None:
                audit.mesg_name = data_message.name
                audit.mesg_num = data_message.mesg_num
        super().run_message_processor(data_message)

    def process_field_distance(self, field_data):
        if field_data.value is not None:
            field_data.value /= 1000.0
        field_data.units = 'km'

    def process_field_speed(self, field_data):
        """Convert a speed field to km/h based on its source-unit evidence.

        This is the single speed entry point used by the pipeline.  The
        :class:`~fitparse.units.SpeedUnitRegistry` applies the policy:
        registered/declared m/s values are multiplied by 3.6 (array elements
        and missing positions preserved), km/h values pass through,
        unit-less speed-like fields are kept with an unverified status, and
        fields registered as other measurements are untouched.

        Returns the :class:`~fitparse.units.SpeedUnitAudit` and attaches it to
        ``field_data.unit_audit`` and the processor ledger.
        """
        audit = self.speed_registry.handle(field_data)
        field_data.unit_audit = audit
        self.unit_audit_records.append(audit)
        return audit

    def process_units_semicircles(self, field_data):
        if field_data.value is not None:
            field_data.value *= 180.0 / (2 ** 31)
        field_data.units = 'deg'

    # -- Backwards-compatible low-level helpers --------------------------------

    @staticmethod
    def speed_mps_to_kmh(value):
        """Legacy unconditional m/s -> km/h transform (missing-safe).

        Retained for callers that previously used the inline conversion; the
        pipeline no longer calls this for every ``*_speed`` name because the
        source unit must be verified first.
        """
        factor = MPS_TO_KMH_FACTOR
        if is_iterable(value):
            return tuple(None if item is None else item * factor for item in value)
        if value is None:
            return None
        return value * factor
