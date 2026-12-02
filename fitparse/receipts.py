"""Optional receipts for field and message data processing.

A receipt records what actually happened while a ``FieldData`` value was
cleaned by a :class:`fitparse.processors.FitFileDataProcessor`.  Receipts are
only collected when explicitly enabled; the traditional processing path keeps
its original behaviour.
"""

from collections import OrderedDict


class _StageName(str):
    """String stage name that also supports enum-like ``.value``/``.name``."""

    def __new__(cls, value, name=None):
        obj = str.__new__(cls, value)
        obj._value = value
        obj._name = name or value.upper()
        return obj

    @property
    def value(self):
        return self._value

    @property
    def name(self):
        return self._name


class ProcessingStage:
    """Names of the individual data-processing stages."""

    TYPE = _StageName('type', 'TYPE')
    FIELD = _StageName('field', 'FIELD')
    UNIT = _StageName('unit', 'UNIT')
    MESSAGE = _StageName('message', 'MESSAGE')
    COMPLETE = _StageName('complete', 'COMPLETE')

    ALL = (TYPE, FIELD, UNIT)


class ProcessingStatus:
    """Common receipt status values."""

    OK = 'ok'
    SUCCEEDED = 'succeeded'
    FAILED = 'failed'
    SKIPPED = 'skipped'
    NOT_COMPUTED = 'not_computed'
    COMPUTED = 'computed'


class StageResult:
    """Result of running (or skipping) one processing stage.

    ``stage`` is one of the :class:`ProcessingStage` names.  ``ran`` is false
    when no callback existed for the stage.  ``error`` contains the real
    exception raised by the callback, if any.
    """

    __slots__ = (
        'stage', 'method', 'ran', 'error', 'value', 'units', 'raw_value',
        'skipped',
    )

    def __init__(self, stage, method=None, ran=False, error=None, value=None,
                 units=None, raw_value=None, skipped=None):
        self.stage = stage
        self.method = method
        self.ran = ran
        self.error = error
        self.value = value
        self.units = units
        self.raw_value = raw_value
        self.skipped = (not ran) if skipped is None else skipped

    @property
    def succeeded(self):
        return self.error is None

    @property
    def ok(self):
        return self.succeeded

    @property
    def failed(self):
        return self.error is not None

    @property
    def exception(self):
        return self.error

    @property
    def reason(self):
        return None if self.error is None else str(self.error)

    @property
    def status(self):
        if self.error is not None:
            return ProcessingStatus.FAILED
        if not self.ran:
            return ProcessingStatus.SKIPPED
        return ProcessingStatus.SUCCEEDED

    def to_dict(self):
        return {
            'stage': self.stage,
            'method': self.method,
            'ran': self.ran,
            'status': self.status,
            'value': self.value,
            'units': self.units,
            'raw_value': self.raw_value,
            'error': None if self.error is None else str(self.error),
        }

    def __repr__(self):
        return '<StageResult: %s (%s)%s>' % (
            self.stage,
            self.status,
            '' if self.error is None else ' -- %s' % self.error,
        )


#: Backwards/forwards friendly aliases for stage result objects.
StageReceipt = StageResult
ProcessingStageResult = StageResult
ProcessingStageReceipt = StageResult


class ReceiptCollection:
    """A small ordered collection addressable by name or by position."""

    def __init__(self, items=None):
        self._items = list(items or ())
        self._by_name = OrderedDict()
        self._by_key = {}

        for item in self._items:
            for key in self._receipt_keys(item):
                self._by_key.setdefault(key, item)
                self._by_name.setdefault(key, item)

    @staticmethod
    def _receipt_keys(item):
        keys = []
        for attr in ('name', 'def_num'):
            value = getattr(item, attr, None)
            if value is not None:
                keys.append(value)
        field_data = getattr(item, 'field_data', None)
        if field_data is not None:
            for attr in ('name', 'def_num'):
                value = getattr(field_data, attr, None)
                if value is not None:
                    keys.append(value)
        return keys

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._items[key]
        return self._by_key[key]

    def __iter__(self):
        return iter(self._items)

    def __len__(self):
        return len(self._items)

    def __contains__(self, key):
        return key in self._by_key

    def get(self, key, default=None):
        if isinstance(key, int):
            try:
                return self._items[key]
            except IndexError:
                return default
        return self._by_key.get(key, default)

    def keys(self):
        return list(self._by_name.keys())

    def values(self):
        return list(self._items)

    def items(self):
        return list(self._by_name.items())

    def __repr__(self):
        return '<ReceiptCollection: %s>' % ', '.join(
            str(getattr(item, 'name', index))
            for index, item in enumerate(self._items)
        )


class FieldProcessingReceipt:
    """Processing receipt for a single :class:`~fitparse.records.FieldData`."""

    __slots__ = (
        'field_data', 'name', 'def_num', 'stages', 'value', 'result',
        'raw_value', 'units', 'error', 'failed_stage', 'last_stage',
    )

    def __init__(self, field_data=None, name=None, def_num=None, stages=None,
                 value=None, raw_value=None, units=None, error=None,
                 failed_stage=None, last_stage=None):
        stages = list(stages or ())
        self.field_data = field_data
        self.name = name if name is not None else getattr(field_data, 'name', None)
        self.def_num = (
            def_num if def_num is not None else getattr(field_data, 'def_num', None)
        )
        self.stages = stages
        self.value = value
        self.result = value
        self.raw_value = raw_value
        self.units = units
        self.error = error
        self.failed_stage = failed_stage
        self.last_stage = last_stage

    @property
    def stage(self):
        if self.error is not None:
            return self.failed_stage
        return ProcessingStage.COMPLETE

    @property
    def failure_stage(self):
        return self.failed_stage

    @property
    def stage_failed(self):
        return self.failed_stage

    @property
    def stage_failure(self):
        return self.failed_stage

    @property
    def exception(self):
        return self.error

    @property
    def error_cause(self):
        return self.error

    @property
    def cause(self):
        return self.error

    @property
    def actual_error(self):
        return self.error

    @property
    def reason(self):
        return None if self.error is None else str(self.error)

    @property
    def succeeded(self):
        return self.error is None

    @property
    def ok(self):
        return self.succeeded

    @property
    def failed(self):
        return self.error is not None

    @property
    def status(self):
        return ProcessingStatus.FAILED if self.failed else ProcessingStatus.SUCCEEDED

    @property
    def computed(self):
        return self.succeeded

    @property
    def is_computed(self):
        return self.computed

    @property
    def not_computed(self):
        return not self.computed

    @property
    def signable(self):
        return self.succeeded

    @property
    def can_sign(self):
        return self.signable

    @property
    def processing_error(self):
        return self.error

    @property
    def processing_result(self):
        return self.result

    @property
    def processing_succeeded(self):
        return self.succeeded

    @property
    def last_complete_value(self):
        return self.value

    @property
    def last_good_value(self):
        return self.value

    @property
    def last_completed_stage(self):
        return self.last_stage

    @property
    def processing_stage(self):
        return self.stage

    @property
    def completed_stages(self):
        return [stage.stage for stage in self.stages if stage.succeeded and stage.ran]

    @property
    def skipped_stages(self):
        return [stage.stage for stage in self.stages if stage.skipped]

    @property
    def attempted_stages(self):
        return [stage.stage for stage in self.stages if stage.ran]

    @property
    def stage_results(self):
        return {stage.stage: stage for stage in self.stages}

    @property
    def stage_receipts(self):
        return self.stage_results

    @property
    def receipt(self):
        return self

    def to_dict(self):
        return {
            'name': self.name,
            'def_num': self.def_num,
            'value': self.value,
            'raw_value': self.raw_value,
            'units': self.units,
            'stage': self.stage,
            'failed_stage': self.failed_stage,
            'status': self.status,
            'error': None if self.error is None else str(self.error),
            'stages': [stage.to_dict() for stage in self.stages],
        }

    def keys(self):
        return list(self.to_dict().keys())

    def get(self, key, default=None):
        return self.to_dict().get(key, default)

    def __getitem__(self, key):
        return self.to_dict()[key]

    def __contains__(self, key):
        return key in self.to_dict()

    def __repr__(self):
        return '<FieldProcessingReceipt: %s=%r at %s%s>' % (
            self.name,
            self.value,
            self.stage,
            '' if self.error is None else ' (%s)' % self.error,
        )


#: Friendly aliases for field receipts.
FieldReceipt = FieldProcessingReceipt
ProcessingFieldReceipt = FieldProcessingReceipt


class ReportReceipt:
    """A receipt for a named report whose result depends on some fields."""

    __slots__ = (
        'name', 'dependencies', 'field_receipts', 'failed_dependencies',
        'missing_dependencies', 'error', 'message_receipt',
    )

    def __init__(self, name, dependencies=None, field_receipts=None,
                 message_receipt=None):
        self.name = name
        self.dependencies = list(dependencies or ())
        self.field_receipts = field_receipts
        self.failed_dependencies = []
        self.missing_dependencies = []
        self.error = None
        self.message_receipt = message_receipt
        self._evaluate()

    def _evaluate(self):
        collection = self.field_receipts
        for dependency in self.dependencies:
            receipt = None
            if collection is not None:
                receipt = collection.get(dependency)
            if receipt is None:
                self.missing_dependencies.append(dependency)
            elif getattr(receipt, 'failed', False):
                self.failed_dependencies.append(dependency)
                if self.error is None:
                    self.error = getattr(receipt, 'error', None)

    @property
    def computed(self):
        return not (self.failed_dependencies or self.missing_dependencies)

    @property
    def is_computed(self):
        return self.computed

    @property
    def not_computed(self):
        return not self.computed

    @property
    def signable(self):
        return self.computed

    @property
    def can_sign(self):
        return self.signable

    @property
    def signed(self):
        return self.signable

    @property
    def is_signed(self):
        return self.signable

    @property
    def status(self):
        return (
            ProcessingStatus.COMPUTED if self.computed
            else ProcessingStatus.NOT_COMPUTED
        )

    @property
    def exception(self):
        return self.error

    @property
    def reason(self):
        return None if self.error is None else str(self.error)

    def to_dict(self):
        return {
            'name': self.name,
            'dependencies': list(self.dependencies),
            'computed': self.computed,
            'signable': self.signable,
            'failed_dependencies': list(self.failed_dependencies),
            'missing_dependencies': list(self.missing_dependencies),
            'status': self.status,
            'error': None if self.error is None else str(self.error),
        }

    def __repr__(self):
        return '<ReportReceipt: %s (%s)>' % (self.name, self.status)


#: Friendly aliases for report receipts.
ProcessingReport = ReportReceipt
ReportProcessingReceipt = ReportReceipt


class MessageProcessingReceipt:
    """Receipt for a whole :class:`~fitparse.records.DataMessage`."""

    __slots__ = (
        'message', 'name', 'mesg_num', 'field_receipts', 'fields', 'error',
        'stage_result', 'failed_stage', 'last_stage', 'dependencies',
        'reports', 'report_config',
    )

    def __init__(self, message=None, name=None, mesg_num=None,
                 field_receipts=None, error=None, stage_result=None,
                 failed_stage=None, last_stage=None, dependencies=None,
                 reports=None, report_config=None):
        self.message = message
        self.name = (
            name if name is not None
            else getattr(message, 'name', None)
        )
        self.mesg_num = (
            mesg_num if mesg_num is not None
            else getattr(message, 'mesg_num', None)
        )
        self.field_receipts = ReceiptCollection(field_receipts or ())
        self.fields = self.field_receipts
        self.error = error
        self.stage_result = stage_result
        self.failed_stage = failed_stage
        self.last_stage = last_stage
        self.dependencies = list(dependencies or ())
        self.report_config = report_config
        self.reports = ReceiptCollection(reports or ())

    @property
    def stage(self):
        if self.error is not None:
            return self.failed_stage or ProcessingStage.MESSAGE
        return ProcessingStage.COMPLETE

    @property
    def processing_stage(self):
        return self.stage

    @property
    def exception(self):
        return self.error

    @property
    def reason(self):
        return None if self.error is None else str(self.error)

    @property
    def succeeded(self):
        return self.error is None

    @property
    def ok(self):
        return self.succeeded

    @property
    def failed(self):
        return self.error is not None

    @property
    def status(self):
        if self.failed:
            return ProcessingStatus.FAILED
        if not self.computed:
            return ProcessingStatus.NOT_COMPUTED
        return ProcessingStatus.SUCCEEDED

    @property
    def computed(self):
        for dependency in self.dependencies:
            receipt = self.field_receipts.get(dependency)
            if receipt is None or getattr(receipt, 'failed', False):
                return False
        return self.error is None

    @property
    def is_computed(self):
        return self.computed

    @property
    def not_computed(self):
        return not self.computed

    @property
    def signable(self):
        return self.computed

    @property
    def can_sign(self):
        return self.signable

    @property
    def signed(self):
        return self.signable

    @property
    def is_signed(self):
        return self.signable

    @property
    def failed_fields(self):
        return [
            receipt for receipt in self.field_receipts
            if getattr(receipt, 'failed', False)
        ]

    @property
    def successful_fields(self):
        return [
            receipt for receipt in self.field_receipts
            if getattr(receipt, 'succeeded', False)
        ]

    def get(self, field_name, default=None):
        return self.field_receipts.get(field_name, default)

    def get_receipt(self, field_name=None):
        if field_name is None:
            return self
        return self.field_receipts.get(field_name)

    def get_report(self, report_name):
        return self.reports.get(report_name)

    def __getitem__(self, key):
        return self.field_receipts[key]

    def __iter__(self):
        return iter(self.field_receipts)

    def __len__(self):
        return len(self.field_receipts)

    def to_dict(self):
        return {
            'name': self.name,
            'mesg_num': self.mesg_num,
            'stage': self.stage,
            'status': self.status,
            'computed': self.computed,
            'signable': self.signable,
            'error': None if self.error is None else str(self.error),
            'fields': [receipt.to_dict() for receipt in self.field_receipts],
            'reports': [report.to_dict() for report in self.reports],
        }

    def keys(self):
        return list(self.to_dict().keys())

    def get_value(self, key, default=None):
        return self.to_dict().get(key, default)

    def __getitem__(self, key):
        if key in self.field_receipts:
            return self.field_receipts[key]
        return self.to_dict()[key]

    def __contains__(self, key):
        if key in self.field_receipts:
            return True
        return key in self.to_dict()

    def __repr__(self):
        return '<MessageProcessingReceipt: %s -- %s fields, %s>' % (
            self.name,
            len(self.field_receipts),
            self.status,
        )


#: Common aliases for the whole-message receipt.
ProcessingReceipt = MessageProcessingReceipt
MessageReceipt = MessageProcessingReceipt
DataProcessingReceipt = MessageProcessingReceipt
Receipt = MessageProcessingReceipt


class ReportConfig:
    """Declarative configuration for message processing reports.

    ``reports`` maps a report name to an iterable of field names.  The
    optional ``message_dependencies`` mapping declares fields which a
    message-level callback needs before it can run.
    """

    __slots__ = ('reports', 'message_dependencies')

    def __init__(self, reports=None, message_dependencies=None):
        self.reports = OrderedDict()
        for name, dependencies in (reports or {}).items():
            self.reports[name] = _dependency_names(dependencies)
        self.message_dependencies = OrderedDict()
        for name, dependencies in (message_dependencies or {}).items():
            self.message_dependencies[name] = _dependency_names(dependencies)

    def reports_for(self, message_name=None, method_name=None):
        return OrderedDict(self.reports)

    def dependencies_for(self, message_name=None, method_name=None):
        for key in (method_name, message_name, '*'):
            if key in self.message_dependencies:
                return list(self.message_dependencies[key])
        return []


def _dependency_names(value):
    """Normalize a dependency declaration to a list of field names."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        for key in ('dependencies', 'depends_on', 'requires', 'fields',
                    'required_fields', 'dependency_fields'):
            if key in value:
                return _dependency_names(value[key])
        return [key for key, enabled in value.items() if enabled]
    if isinstance(value, (list, tuple, set, frozenset)):
        names = []
        for item in value:
            names.extend(_dependency_names(item))
        return names
    for attr in ('dependencies', 'depends_on', 'requires', 'fields',
                 'required_fields', 'dependency_fields'):
        if hasattr(value, attr):
            return _dependency_names(getattr(value, attr))
    return [value]


def _looks_like_dependency_value(value):
    if value is None or isinstance(value, (str, list, tuple, set, frozenset)):
        return True
    if isinstance(value, dict):
        return any(
            key in value
            for key in ('dependencies', 'depends_on', 'requires', 'fields',
                        'required_fields', 'dependency_fields')
        )
    return any(
        hasattr(value, attr)
        for attr in ('dependencies', 'depends_on', 'requires', 'fields',
                     'required_fields', 'dependency_fields')
    )


def _report_spec_name(spec, default=None):
    for attr in ('name', 'report', 'label', 'report_name'):
        if isinstance(spec, dict) and attr in spec:
            return spec[attr]
        if hasattr(spec, attr):
            return getattr(spec, attr)
    return default


def _parse_report_config(config, message_name=None, method_name=None):
    """Return ``(reports, message_dependencies)`` from a config value."""
    reports = OrderedDict()
    message_dependencies = []

    if config is None:
        return reports, message_dependencies

    if isinstance(config, ReportConfig):
        reports.update(config.reports_for(message_name, method_name))
        message_dependencies.extend(
            config.dependencies_for(message_name, method_name)
        )
        return reports, message_dependencies

    if isinstance(config, dict):
        # A full configuration document.
        if ('reports' in config) or ('message_dependencies' in config):
            reports.update(_parse_report_config(
                config.get('reports'), message_name, method_name,
            )[0])
            message_dependencies.extend(_dependency_names(
                config.get('message_dependencies')
            ))
            return reports, message_dependencies

        # Message-specific section, keyed by message name or method name.
        for key in (method_name, message_name, '*'):
            if key in config:
                nested_reports, nested_dependencies = _parse_report_config(
                    config[key], message_name, method_name,
                )
                reports.update(nested_reports)
                message_dependencies.extend(nested_dependencies)
                return reports, message_dependencies

        for name, value in config.items():
            if _looks_like_dependency_value(value):
                reports[name] = _dependency_names(value)
            elif isinstance(value, dict):
                # A single report described by a mapping.
                spec_name = _report_spec_name(value, default=name)
                reports[spec_name] = _dependency_names(value)
            else:
                spec_name = _report_spec_name(value, default=name)
                reports[spec_name] = _dependency_names(value)
        return reports, message_dependencies

    if isinstance(config, (list, tuple, set, frozenset)):
        for item in config:
            if isinstance(item, str):
                message_dependencies.append(item)
            else:
                name = _report_spec_name(item)
                if name is None:
                    name = 'report_%d' % (len(reports) + 1)
                reports[name] = _dependency_names(item)
        return reports, message_dependencies

    spec_name = _report_spec_name(config)
    if spec_name is None:
        spec_name = method_name or message_name or 'message'
    reports[spec_name] = _dependency_names(config)
    return reports, message_dependencies


def resolve_receipt_config(processor, message_name=None, method_name=None):
    """Collect report and message requirements from a processor.

    Several conventional spellings are accepted so that processors can
    declare their receipt configuration without subclassing anything new.
    """
    reports = OrderedDict()
    message_dependencies = []

    report_attributes = (
        'report_config', 'reports', 'report_dependencies',
        'receipt_config', 'reporting_config',
    )
    message_attributes = (
        'message_dependencies', 'message_processor_dependencies',
        'message_requires', 'message_dependency_fields',
    )

    for attribute in report_attributes:
        config = getattr(processor, attribute, None)
        if config is None:
            continue
        parsed_reports, parsed_dependencies = _parse_report_config(
            config, message_name, method_name,
        )
        reports.update(parsed_reports)
        message_dependencies.extend(parsed_dependencies)

    for attribute in message_attributes:
        config = getattr(processor, attribute, None)
        if config is None:
            continue
        if isinstance(config, dict):
            for key in (method_name, message_name, '*'):
                if key in config:
                    message_dependencies.extend(_dependency_names(config[key]))
                    break
        elif isinstance(config, ReportConfig):
            message_dependencies.extend(
                config.dependencies_for(message_name, method_name)
            )
        else:
            message_dependencies.extend(_dependency_names(config))

    method = getattr(processor, method_name, None) if method_name else None
    if method is not None:
        for attribute in ('dependencies', 'depends_on', 'requires',
                          'required_fields', 'dependency_fields'):
            config = getattr(method, attribute, None)
            if config is not None:
                message_dependencies.extend(_dependency_names(config))

        report_config = getattr(method, 'report_config', None)
        if report_config is not None:
            parsed_reports, parsed_dependencies = _parse_report_config(
                report_config, message_name, method_name,
            )
            reports.update(parsed_reports)
            message_dependencies.extend(parsed_dependencies)

    return reports, list(OrderedDict.fromkeys(message_dependencies))


def depends_on(*field_names):
    """Method decorator declaring fields required by a message callback."""
    def decorator(func):
        func.dependencies = list(field_names)
        func.depends_on = list(field_names)
        func.required_fields = list(field_names)
        return func
    return decorator


def build_reports(reports, field_receipts, message_receipt=None):
    """Build :class:`ReportReceipt` objects for a message receipt."""
    return [
        ReportReceipt(
            name=name,
            dependencies=dependencies,
            field_receipts=field_receipts,
            message_receipt=message_receipt,
        )
        for name, dependencies in reports.items()
    ]


class ProcessingReportConfig(ReportConfig):
    pass


#: Friendly aliases for the report configuration object.
ReceiptConfig = ReportConfig
ReceiptReportConfig = ReportConfig
