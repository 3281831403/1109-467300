"""
Dependency-declared segmented (staged) validation for :class:`Schema`.

The classic :class:`formencode.schema.Schema` validates a whole dictionary
in one pass: pre validators, then one validator per field, then chained
validators.  This module adds an opt-in *segmented* mode for forms that are
filled in several shifts (or several partial submissions) where the rules
for later segments depend on values that only arrive later.

A :class:`StagedWorkstation` (the "work station" / 工位) drives the *existing*
steps of a Schema -- its ``pre_validators``, its ``fields`` and its
``chained_validators`` -- without changing the old Schema behaviour at all.
A step only participates in dependency wiring when it declares what it reads
and writes (via attributes such as ``reads``/``writes`` or
:func:`declare_dependencies`); the graph is topologically ordered, cycles are
reported with the concrete keys and both offending preprocessors, and every
converted temporary value is cached and reused while its actual input and its
declared dependencies are unchanged.

Three outcomes are kept strictly separate:

* a value is **committed** (a converted/cached result);
* a step is **pending** because a declared dependency has not arrived yet
  (the step raises :class:`DependencyWait`, e.g.
  ``DependencyWait('等待单位', missing=('unit',))``) -- this is *not* a
  validation failure;
* a step raised :class:`formencode.api.Invalid` on input that was actually
  present -- a genuine failure reported in ``report.errors``.

Built-in missing defaults (``validator.if_missing`` or
``Schema.if_key_missing``) are never materialised into the shared dependency
view during incremental segments; they are only applied by a final
(``finalize`` / ``complete=True``) pass that follows the ordinary Schema
missing-value rules.

Typical usage::

    workstation = StagedWorkstation(MaintenanceSchema())
    report = workstation.submit({'temperature': '32'})
    report.pending['temperature_c'].message          # '等待单位'
    report.values['temperature_c'] == '等待单位'      # Pending is a str subclass

    report = workstation.submit({'unit': 'F'})
    report.values['temperature_c']                   # 0.0  (32 Fahrenheit -> Celsius)

    # The same Schema still validates the completed table the ordinary way:
    MaintenanceSchema().to_python(complete_dict)

When staged mode is never enabled, ``Schema.to_python`` behaves exactly as
before; the dependency metadata attributes are inert to the old path.
"""

import heapq
import json

from .api import Invalid, NoDefault, Validator, is_validator

__all__ = [
    'DependencyWait',
    'DependencyCycleError',
    'Pending',
    'StepPlan',
    'DependencyPlan',
    'StagedReport',
    'StagedState',
    'StagedStep',
    'StagedWorkstation',
    'StagedSession',
    'Workstation',
    'SegmentedWorkstation',
    'SegmentedReport',
    'SegmentedSession',
    'declare_dependencies',
    'depends_on',
    'build_dependency_plan',
    'detect_dependency_cycles',
    'assert_dependency_order',
    'run_staged',
    'segmented_validate',
    'fingerprint_value',
]

PHASE_PRE = 'pre'
PHASE_FIELD = 'field'
PHASE_CHAINED = 'chained'

_PHASE_RANK = {
    PHASE_PRE: 0,
    PHASE_FIELD: 1,
    PHASE_CHAINED: 2,
}

_READ_ATTRS = (
    'staged_reads',
    'dependency_reads',
    'read_dependencies',
    'declared_reads',
    'depends_on',
    'requires',
    'reads',
)
_WRITE_ATTRS = (
    'staged_writes',
    'dependency_writes',
    'write_dependencies',
    'declared_writes',
    'produces',
    'provides',
    'writes',
)
_LABEL_ATTRS = ('staged_label', 'step_label', 'dependency_label')

_MISSING = object()


class DependencyWait(Invalid):
    """
    Raised by a dependency-declaring step when a required dependency is not
    available in the current segment.

    Unlike a real :class:`Invalid` failure, the staged workstation turns this
    into a :class:`Pending` entry (a reported "waiting" state) instead of an
    error.  It subclasses :class:`Invalid` so that an ordinary (non-staged)
    Schema pass still surfaces it as a validation error.
    """

    def __init__(self, message, missing=(), key=None, value=None, state=None,
                 reason='dependency'):
        super().__init__(message, value, state)
        self.missing = tuple(missing)
        self.wait_key = key
        self.reason = reason

    def __repr__(self):
        return '%s(%r, missing=%r)' % (
            type(self).__name__, self.msg, self.missing)


class DependencyCycleError(Exception):
    """
    Raised when the declared read/write graph has no orderable sequence.

    Attributes:
        cycles: list of cycles, each a list of step labels in cycle order.
        keys: the concrete dependency keys involved in the cycle(s).
        steps: the :class:`StepPlan` nodes that participate in the cycle(s).
    """

    def __init__(self, message, cycles=(), keys=(), steps=()):
        super().__init__(message)
        self.cycles = [list(cycle) for cycle in cycles]
        self.keys = tuple(sorted(set(keys)))
        self.steps = list(steps)


class Pending(str):
    """
    Marker value for a column that is waiting on missing dependencies.

    It is a ``str`` subclass carrying the wait message, so assertions like
    ``report.values['temperature_c'] == '等待单位'`` work while structured
    metadata (``missing``, ``key``, ``reason``) remains available.
    """

    def __new__(cls, message, *, missing=(), key=None, reason='dependency',
                step=None, default=None):
        marker = str.__new__(cls, message)
        marker.message = str(message)
        marker.missing = tuple(missing)
        marker.key = key
        marker.reason = reason
        marker.step = step
        marker.default = default
        return marker

    def __repr__(self):
        return 'Pending(%r, missing=%r, reason=%r)' % (
            self.message, self.missing, self.reason)


class StagedState:
    """
    Minimal state object handed to steps during a staged run.

    It mirrors the ``state`` conventions used by :class:`Schema`: ``key`` is
    the field currently being processed and ``full_dict`` is the view the
    step may read cross-field values from.
    """

    def __init__(self):
        self.key = None
        self.full_dict = {}


class StagedStep(Validator):
    """
    Convenience base class for steps that declare their staged dependencies.

    Subclasses set :attr:`staged_reads` / :attr:`staged_writes` (or the
    equivalent ``reads``/``writes`` attributes) and implement
    :meth:`to_python`.  :meth:`wait` raises :class:`DependencyWait`.
    """

    staged_reads = ()
    staged_writes = ()
    staged_label = None
    wait_message = None

    def wait(self, message=None, missing=(), key=None):
        raise DependencyWait(
            message if message is not None else (
                self.wait_message or '等待依赖'),
            missing=missing, key=key)


def _declared_names(validator, attr_names):
    for attr in attr_names:
        if not hasattr(validator, attr):
            continue
        value = getattr(validator, attr)
        if value is None or value is NoDefault:
            continue
        if isinstance(value, str):
            return (value,)
        try:
            names = tuple(value)
        except TypeError:
            continue
        return tuple(str(name) for name in names if name is not None)
    return ()


def _step_label(kind, index, validator, key=None):
    for attr in _LABEL_ATTRS:
        label = getattr(validator, attr, None)
        if label:
            return str(label)
    class_name = type(validator).__name__
    if key is not None:
        return '%s:%s (%s)' % (kind, key, class_name)
    return '%s[%d] (%s)' % (kind, index, class_name)


def _ensure_instance(validator):
    if isinstance(validator, type) and issubclass(validator, Validator):
        try:
            return validator()
        except TypeError:
            singleton = validator.singleton()
            if isinstance(singleton, Validator):
                return singleton
            return validator
    return validator


def fingerprint_value(value):
    """
    Return a stable, hashable fingerprint of a step input.

    Scalars keep their Python type so ``'32'`` and ``32`` never compare equal;
    containers are normalised through JSON with sorted keys.
    """
    if value is _MISSING:
        return ('<missing>',)
    if isinstance(value, bool):
        return ('bool', value)
    if isinstance(value, (str, int, float)) or value is None:
        return (type(value).__name__, value)
    try:
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=False,
                             default=_json_default)
        return ('json', encoded)
    except (TypeError, ValueError):
        return ('repr', repr(value))


def _json_default(obj):
    return repr(obj)


class StepPlan:
    """One scheduled step (a pre validator, a field validator or a chained one)."""

    __slots__ = ('step_id', 'kind', 'index', 'key', 'validator', 'label',
                 'reads', 'writes', 'phase_rank', 'wait_message')

    def __init__(self, step_id, kind, index, key, validator, label,
                 reads, writes, wait_message=None):
        self.step_id = step_id
        self.kind = kind
        self.index = index
        self.key = key
        self.validator = validator
        self.label = label
        self.reads = reads
        self.writes = writes
        self.phase_rank = _PHASE_RANK[kind]
        self.wait_message = wait_message

    def primary_key(self):
        if self.kind == PHASE_FIELD:
            return self.key
        if self.writes:
            return self.writes[0]
        return self.step_id

    def __repr__(self):
        return '<StepPlan %s reads=%r writes=%r>' % (
            self.label, self.reads, self.writes)


class DependencyPlan:
    """
    The ordered execution plan for a Schema plus any detected cycles.

    ``order`` is a list of step ids in dependency order (incomplete when
    cycles prevent a full ordering); ``cycles`` lists the cycles as step-id
    chains; ``cycle_keys`` lists the concrete keys connecting cyclic steps.
    """

    def __init__(self, steps, order, cycles, cycle_keys, edges,
                 schema_name=None):
        self.steps = steps
        self.by_id = {step.step_id: step for step in steps}
        self.order = order
        self.cycles = cycles
        self.cycle_keys = cycle_keys
        self.edges = edges
        self.schema_name = schema_name

    def ordered_steps(self):
        return [self.by_id[step_id] for step_id in self.order]

    def cycle_error(self):
        message = format_cycle_error(self)
        cyclic_ids = {step_id for cycle in self.cycles for step_id in cycle}
        cyclic_steps = [step for step in self.steps
                        if step.step_id in cyclic_ids]
        return DependencyCycleError(
            message,
            cycles=[[self.by_id[sid].label for sid in cycle]
                    for cycle in self.cycles],
            keys=self.cycle_keys,
            steps=cyclic_steps)

    def __bool__(self):
        return not self.cycles


def build_dependency_plan(schema):
    """
    Inspect ``schema`` and build its declared read/write dependency plan.

    The graph is derived solely from dependency declarations on the existing
    ``pre_validators``, ``fields`` and ``chained_validators``; the order of
    keys in any submitted dictionary never influences it.
    """
    schema_name = schema.__name__ if isinstance(schema, type) \
        else type(schema).__name__

    steps = []

    pre_validators = list(getattr(schema, 'pre_validators', []) or [])
    for index, raw_validator in enumerate(pre_validators):
        validator = _ensure_instance(raw_validator)
        reads = _declared_names(validator, _READ_ATTRS)
        writes = _declared_names(validator, _WRITE_ATTRS)
        wait_message = getattr(validator, 'wait_message', None)
        label = _step_label(PHASE_PRE, index, validator)
        steps.append(StepPlan(
            'pre:%d' % index, PHASE_PRE, index, None, validator, label,
            reads, writes, wait_message))

    fields = dict(getattr(schema, 'fields', {}) or {})
    declared_order = list(getattr(schema, 'order', None) or [])
    field_names = declared_order + [name for name in fields if name not in
                                   declared_order]
    for index, name in enumerate(field_names):
        raw_validator = fields[name]
        if not is_validator(raw_validator):
            continue
        validator = _ensure_instance(raw_validator)
        extra_reads = _declared_names(validator, _READ_ATTRS)
        reads = tuple(dict.fromkeys(
            dep for dep in extra_reads if dep != name))
        declared_writes = _declared_names(validator, _WRITE_ATTRS)
        writes = tuple(dict.fromkeys((name,) + declared_writes))
        wait_message = getattr(validator, 'wait_message', None)
        label = _step_label(PHASE_FIELD, index, validator, key=name)
        steps.append(StepPlan(
            'field:%s' % name, PHASE_FIELD, index, name, validator, label,
            reads, writes, wait_message))

    chained_validators = list(getattr(schema, 'chained_validators', []) or [])
    for index, raw_validator in enumerate(chained_validators):
        validator = _ensure_instance(raw_validator)
        reads = _declared_names(validator, _READ_ATTRS)
        writes = _declared_names(validator, _WRITE_ATTRS)
        wait_message = getattr(validator, 'wait_message', None)
        label = _step_label(PHASE_CHAINED, index, validator)
        steps.append(StepPlan(
            'chained:%d' % index, PHASE_CHAINED, index, None, validator,
            label, reads, writes, wait_message))

    raw_producers = {}
    python_producers = {}
    for step in steps:
        if step.kind == PHASE_PRE:
            for key in step.writes:
                raw_producers.setdefault(key, []).append(step.step_id)
                python_producers.setdefault(key, []).append(step.step_id)
        elif step.kind == PHASE_FIELD:
            python_producers.setdefault(step.key, []).append(step.step_id)
        else:
            for key in step.writes:
                python_producers.setdefault(key, []).append(step.step_id)

    adjacency = {step.step_id: [] for step in steps}
    indegree = {step.step_id: 0 for step in steps}
    edge_keys = {}
    edges = []

    def add_edge(producer_id, consumer_id, key):
        if producer_id == consumer_id:
            return
        edges.append((producer_id, consumer_id, key))
        adjacency[producer_id].append(consumer_id)
        indegree[consumer_id] += 1
        edge_keys.setdefault((producer_id, consumer_id), set()).add(key)

    for step in steps:
        producer_map = python_producers if step.kind == PHASE_CHAINED \
            else raw_producers
        for key in step.reads:
            for producer_id in producer_map.get(key, ()):
                add_edge(producer_id, step.step_id, key)

    ready = [(step.phase_rank, step.index, step.step_id)
             for step in steps if indegree[step.step_id] == 0]
    heapq.heapify(ready)
    order_ids = []
    while ready:
        _rank, _index, step_id = heapq.heappop(ready)
        order_ids.append(step_id)
        for consumer_id in adjacency[step_id]:
            indegree[consumer_id] -= 1
            if indegree[consumer_id] == 0:
                consumer = next(s for s in steps if s.step_id == consumer_id)
                heapq.heappush(
                    ready,
                    (consumer.phase_rank, consumer.index, consumer.step_id))

    cycles, cycle_keys = _extract_cycles(steps, adjacency, edge_keys,
                                          set(order_ids))
    return DependencyPlan(steps, order_ids, cycles, cycle_keys, edges,
                         schema_name=schema_name)


def _extract_cycles(steps, adjacency, edge_keys, ordered_set):
    """Find cyclic SCCs (Tarjan) and turn each into a concrete label chain."""
    index_counter = [0]
    indices = {}
    lowlink = {}
    on_stack = set()
    stack = []
    components = []

    def strongconnect(node):
        indices[node] = index_counter[0]
        lowlink[node] = index_counter[0]
        index_counter[0] += 1
        stack.append(node)
        on_stack.add(node)
        for nxt in adjacency[node]:
            if nxt not in indices:
                strongconnect(nxt)
                lowlink[node] = min(lowlink[node], lowlink[nxt])
            elif nxt in on_stack:
                lowlink[node] = min(lowlink[node], indices[nxt])
        if lowlink[node] == indices[node]:
            component = []
            while True:
                member = stack.pop()
                on_stack.discard(member)
                component.append(member)
                if member == node:
                    break
            components.append(component)

    for step in steps:
        if step.step_id not in indices:
            strongconnect(step.step_id)

    cycles = []
    cycle_keys = set()
    for members in components:
        member_set = set(members)
        internal_edges = [(producer, consumer)
                          for producer in members
                          for consumer in adjacency[producer]
                          if consumer in member_set]
        has_self_loop = any(producer == consumer
                            for producer, consumer in internal_edges)
        if len(members) == 1 and not has_self_loop:
            continue
        chain = _cycle_chain(members, adjacency)
        cycles.append(chain if chain is not None else members)
        for producer_id, consumer_id in internal_edges:
            cycle_keys.update(
                edge_keys.get((producer_id, consumer_id), set()))

    return cycles, tuple(sorted(cycle_keys))


def _cycle_chain(members, adjacency):
    member_set = set(members)
    start = members[0]
    chain = [start]
    current = start
    while True:
        nxt = next((consumer for consumer in adjacency[current]
                    if consumer in member_set and consumer not in chain),
                   None)
        if nxt is None:
            if start in adjacency[current]:
                return chain
            return None
        chain.append(nxt)
        current = nxt
        if len(chain) > len(members):
            return None


def detect_dependency_cycles(schema):
    """Return the cycles (as step-id chains) declared by ``schema``."""
    return build_dependency_plan(schema).cycles


def assert_dependency_order(schema):
    """
    Build the plan and raise :class:`DependencyCycleError` if no order exists.

    Returns the :class:`DependencyPlan` otherwise.
    """
    plan = build_dependency_plan(schema)
    if plan.cycles:
        raise plan.cycle_error()
    return plan


def format_cycle_error(plan):
    lines = [
        'Dependency cycle detected in staged Schema %r: no orderable '
        'sequence exists.' % plan.schema_name,
        'Involved dependency keys: %s'
        % (', '.join(plan.cycle_keys) or '<none>')]
    for cycle_index, chain in enumerate(plan.cycles, 1):
        lines.append('Cycle %d:' % cycle_index)
        for step_id in chain:
            step = plan.by_id[step_id]
            lines.append(
                '  - %s [kind=%s] reads=%r writes=%r'
                % (step.label, step.kind, list(step.reads),
                   list(step.writes)))
        lines.append('  order: %s' % ' -> '.join(
            plan.by_id[step_id].label for step_id in chain))
    return '\n'.join(lines)


class StagedReport:
    """
    Result of one :meth:`StagedWorkstation.submit` segment.

    Attributes:
        values: committed output view, with :class:`Pending` markers injected
            for columns that are still waiting.
        pending: mapping of report key -> :class:`Pending`.
        errors: mapping of report key -> :class:`Invalid` (real failures).
        inputs: snapshot of the merged raw inputs after this submission.
        executed: step ids whose validator was evaluated this run.
        cached: step ids reused from cache this run.
        cache_hits/cache_misses: counters for this run.
    """

    def __init__(self, workstation):
        self.workstation = workstation
        self.values = {}
        self.pending = {}
        self.errors = {}
        self.inputs = dict(workstation.inputs)
        self.executed = []
        self.cached = []
        self.cache_hits = 0
        self.cache_misses = 0

    @property
    def status(self):
        if self.errors:
            return 'invalid'
        if self.pending:
            return 'pending'
        return 'complete'

    @property
    def is_complete(self):
        return not self.pending and not self.errors

    @property
    def is_valid(self):
        return self.is_complete

    def __bool__(self):
        return self.is_valid

    def __getitem__(self, key):
        return self.values[key]

    def get(self, key, default=None):
        return self.values.get(key, default)

    def __contains__(self, key):
        return key in self.values

    def raise_for_errors(self):
        if not self.errors:
            return
        from .schema import format_compound_error
        raise Invalid(format_compound_error(self.errors), None, None,
                      error_dict=dict(self.errors))

    def unpack_errors(self):
        return {key: (exc.unpack_errors() if hasattr(exc, 'unpack_errors')
                      else str(exc))
                for key, exc in self.errors.items()}

    def to_dict(self):
        plain_values = {}
        for key, value in self.values.items():
            plain_values[key] = value.message if isinstance(value, Pending) \
                else value
        return {
            'status': self.status,
            'values': plain_values,
            'pending': {key: {'message': marker.message,
                             'missing': list(marker.missing),
                             'reason': marker.reason}
                        for key, marker in self.pending.items()},
            'errors': self.unpack_errors(),
        }

    def __repr__(self):
        return '<StagedReport status=%s pending=%d errors=%d>' % (
            self.status, len(self.pending), len(self.errors))


class _CacheEntry:
    __slots__ = ('signature', 'status', 'output', 'error', 'wait')

    def __init__(self, signature, status, output=None, error=None, wait=None):
        self.signature = signature
        self.status = status
        self.output = output
        self.error = error
        self.wait = wait


class StagedWorkstation:
    """
    Stateful segmented validator for one Schema / one maintenance record.

    Feed it partial dictionaries (one per shift) with :meth:`submit`; the
    workstation merges inputs, orders declared steps, reuses cached converted
    values whose inputs and dependencies are unchanged, and returns a
    :class:`StagedReport` separating pending dependencies from real errors.

    The Schema itself is never modified; ordinary ``Schema.to_python`` calls
    keep using the original code path.
    """

    def __init__(self, schema, *, raise_on_cycle=True):
        self.schema = schema
        self.plan = build_dependency_plan(schema)
        if raise_on_cycle and self.plan.cycles:
            raise self.plan.cycle_error()
        self.inputs = {}
        self.pre_outputs = {}
        self.field_values = {}
        self.chained_values = {}
        self.py_view = {}
        self._cache = {}
        self.total_cache_hits = 0
        self.total_cache_misses = 0
        self.state = StagedState()
        self.last_report = None

    def submit(self, data=None, *, final=False):
        """
        Merge one segment's raw input and run the dependency plan.

        ``final=True`` (also available as :meth:`finalize`) applies the
        ordinary Schema missing-default rules instead of withholding
        built-in defaults for keys that have never been supplied.
        """
        if self.plan.cycles:
            raise self.plan.cycle_error()
        if data is not None:
            if not hasattr(data, 'items'):
                raise Invalid(
                    'The input must be dict-like (not a %s: %r)'
                    % (type(data).__name__, data), data, self.state)
            for key, value in data.items():
                self.inputs[key] = value

        report = StagedReport(self)
        for step_id in self.plan.order:
            step = self.plan.by_id[step_id]
            self._run_step(step, report, final=final)

        self._inject_pending_values(report)
        report.cache_hits = len(report.cached)
        report.cache_misses = len(report.executed)
        self.last_report = report
        return report

    def finalize(self, data=None):
        """Run a final segment with ordinary missing-default semantics."""
        return self.submit(data, final=True)

    def raw_view(self):
        """Raw-layer view: submitted inputs overlaid with pre outputs."""
        view = dict(self.inputs)
        view.update(self.pre_outputs)
        return view

    def snapshot(self):
        """Return a copy of the committed Python-layer values."""
        return dict(self.py_view)

    def cache_info(self):
        return {
            'entries': len(self._cache),
            'hits': self.total_cache_hits,
            'misses': self.total_cache_misses,
        }

    def _signature(self, step, *, final=False):
        raw = self.raw_view()
        parts = [('step', step.step_id),
                 ('mode', 'final' if final else 'segment')]
        if step.kind == PHASE_FIELD:
            parts.append(('self', fingerprint_value(
                raw.get(step.key, _MISSING))))
            for key in step.reads:
                parts.append(('read', key, fingerprint_value(
                    raw.get(key, _MISSING))))
        elif step.kind == PHASE_PRE:
            if step.reads:
                for key in step.reads:
                    parts.append(('read', key, fingerprint_value(
                        raw.get(key, _MISSING))))
            else:
                parts.append(('view', fingerprint_value(raw)))
        else:
            if step.reads:
                for key in step.reads:
                    parts.append(('read', key, fingerprint_value(
                        self.py_view.get(key, _MISSING))))
            else:
                parts.append(('view', fingerprint_value(self.py_view)))
        return tuple(parts)

    def _run_step(self, step, report, *, final):
        signature = self._signature(step, final=final)
        entry = self._cache.get(step.step_id)
        if entry is not None and entry.signature == signature:
            report.cached.append(step.step_id)
            self.total_cache_hits += 1
            self._restore_entry(step, entry, report)
            return

        report.executed.append(step.step_id)
        self.total_cache_misses += 1

        if step.kind == PHASE_FIELD and step.key not in self.raw_view():
            cached = self._missing_field(step, report, final)
            if cached is not None:
                cached.signature = signature
                self._cache[step.step_id] = cached
            return

        try:
            output = self._invoke(step)
        except DependencyWait as wait:
            self._cache[step.step_id] = _CacheEntry(
                signature, 'pending', wait=wait)
            self._record_pending(step, report, wait)
            return
        except Invalid as exc:
            self._cache[step.step_id] = _CacheEntry(
                signature, 'error', error=exc)
            self._record_error(step, report, exc)
            return

        self._cache[step.step_id] = _CacheEntry(
            signature, 'ok', output=output)
        self._commit_output(step, output)

    def _invoke(self, step):
        self.state.key = step.key if step.kind == PHASE_FIELD else step.label
        if step.kind == PHASE_PRE:
            view = self.raw_view()
            self.state.full_dict = view
            return step.validator.to_python(view, self.state)
        if step.kind == PHASE_FIELD:
            view = self.raw_view()
            self.state.full_dict = view
            return step.validator.to_python(view[step.key], self.state)
        view = dict(self.py_view)
        self.state.full_dict = view
        return step.validator.to_python(view, self.state)

    def _missing_field(self, step, report, final):
        validator = step.validator
        try:
            if_missing = validator.if_missing
        except AttributeError:
            if_missing = NoDefault
        schema_default = getattr(self.schema, 'if_key_missing', NoDefault)
        ignore_missing = getattr(self.schema, 'ignore_key_missing', False)

        if not final:
            if if_missing is not NoDefault:
                message = step.wait_message or \
                    '内置默认值 %r 暂不填入，等待依赖齐全' % (if_missing,)
                marker = Pending(message, missing=(step.key,), key=step.key,
                                reason='default', step=step.label,
                                default=if_missing)
                report.pending[step.key] = marker
                wait = DependencyWait(message, missing=(step.key,),
                                     key=step.key, reason='default')
                return _CacheEntry(_MISSING_SIG, 'pending', wait=wait)
            if schema_default is not NoDefault:
                message = 'Schema 默认值 %r 暂不填入，等待依赖齐全' % (
                    schema_default,)
                marker = Pending(message, missing=(step.key,), key=step.key,
                                reason='default', step=step.label,
                                default=schema_default)
                report.pending[step.key] = marker
                wait = DependencyWait(message, missing=(step.key,),
                                     key=step.key, reason='default')
                return _CacheEntry(_MISSING_SIG, 'pending', wait=wait)
            if ignore_missing:
                return _CacheEntry(_MISSING_SIG, 'skipped')
            message = self._missing_message(step)
            marker = Pending(message, missing=(step.key,), key=step.key,
                            reason='input', step=step.label)
            report.pending[step.key] = marker
            wait = DependencyWait(message, missing=(step.key,), key=step.key,
                                 reason='input')
            return _CacheEntry(_MISSING_SIG, 'pending', wait=wait)

        if if_missing is not NoDefault:
            self.field_values[step.key] = if_missing
            self.py_view[step.key] = if_missing
            return _CacheEntry(_MISSING_SIG, 'ok', output=if_missing)
        if ignore_missing:
            return _CacheEntry(_MISSING_SIG, 'skipped')
        if schema_default is not NoDefault:
            try:
                value = validator.to_python(schema_default, self.state)
            except Invalid as exc:
                self._record_error(step, report, exc)
                return _CacheEntry(_MISSING_SIG, 'error', error=exc)
            self.field_values[step.key] = value
            self.py_view[step.key] = value
            return _CacheEntry(_MISSING_SIG, 'ok', output=value)
        message = self._missing_message(step)
        error = Invalid(message, None, self.state)
        self._record_error(step, report, error)
        return _CacheEntry(_MISSING_SIG, 'error', error=error)

    def _missing_message(self, step):
        validator = step.validator
        try:
            return validator.message('missing', self.state)
        except (KeyError, AttributeError):
            try:
                return self.schema.message('missingValue', self.state)
            except (KeyError, AttributeError):
                return 'Missing value: %s' % step.key

    def _commit_output(self, step, output):
        if step.kind == PHASE_FIELD:
            self.field_values[step.key] = output
            self.py_view[step.key] = output
            return
        if not isinstance(output, dict):
            if step.writes:
                self.py_view[step.writes[0]] = output
            return
        if step.kind == PHASE_PRE:
            produced = step.writes
            if produced:
                for key in produced:
                    if key in output:
                        self.pre_outputs[key] = output[key]
                        self.py_view[key] = output[key]
            else:
                self.pre_outputs.update(output)
        else:
            self.chained_values.update(output)
            produced = step.writes or tuple(output.keys())
            for key in produced:
                if key in output:
                    self.py_view[key] = output[key]

    def _record_pending(self, step, report, wait):
        key = wait.wait_key or step.primary_key()
        marker = Pending(str(wait.msg), missing=wait.missing, key=key,
                         reason=getattr(wait, 'reason', 'dependency'),
                         step=step.label)
        report.pending[key] = marker

    def _record_error(self, step, report, exc):
        key = step.key if step.kind == PHASE_FIELD else step.primary_key()
        report.errors[key] = exc

    def _restore_entry(self, step, entry, report):
        if entry.status == 'ok':
            self._commit_output(step, entry.output)
        elif entry.status == 'pending' and entry.wait is not None:
            self._record_pending(step, report, entry.wait)
        elif entry.status == 'error' and entry.error is not None:
            self._record_error(step, report, entry.error)

    def _inject_pending_values(self, report):
        values = dict(self.py_view)
        for key, marker in report.pending.items():
            values[key] = marker
        report.values = values

    def __repr__(self):
        schema_name = getattr(self.schema, '__name__', None) or \
            type(self.schema).__name__
        return '<StagedWorkstation %s steps=%d cycles=%d>' % (
            schema_name, len(self.plan.steps), len(self.plan.cycles))


_MISSING_SIG = ('missing-field',)


StagedSession = StagedWorkstation
Workstation = StagedWorkstation
SegmentedWorkstation = StagedWorkstation
SegmentedSession = StagedWorkstation
SegmentedReport = StagedReport


def declare_dependencies(validator, *, reads=(), writes=(), label=None,
                         wait_message=None):
    """
    Attach declared read/write dependency metadata to an existing step.

    Returns the validator so it can be used inline in a Schema class body::

        temperature = declare_dependencies(
            TemperatureConverter(), reads=('unit',),
            writes=('temperature_c',))
    """
    if reads:
        validator.staged_reads = tuple(reads)
    if writes:
        validator.staged_writes = tuple(writes)
    if label is not None:
        validator.staged_label = label
    if wait_message is not None:
        validator.wait_message = wait_message
    return validator


def depends_on(*keys, writes=(), label=None, wait_message=None):
    """
    Decorator/helper declaring the read dependencies of a validator step.

    Works on validator instances and validator classes::

        @depends_on('unit')
        class TemperatureField(Validator):
            ...

        temperature = depends_on('unit')(TemperatureConverter())
    """
    def decorate(obj):
        if isinstance(obj, type) and issubclass(obj, Validator):
            if keys:
                obj.staged_reads = tuple(keys)
            if writes:
                obj.staged_writes = tuple(writes)
            if label is not None:
                obj.staged_label = label
            if wait_message is not None:
                obj.wait_message = wait_message
            return obj
        return declare_dependencies(
            obj, reads=keys, writes=writes, label=label,
            wait_message=wait_message)
    return decorate


def run_staged(schema, submissions=(), *, raise_on_cycle=True, final=False):
    """
    Run a sequence of partial submissions through a :class:`StagedWorkstation`
    and return the final :class:`StagedReport`.
    """
    workstation = StagedWorkstation(
        schema, raise_on_cycle=raise_on_cycle)
    report = None
    for submission in submissions:
        report = workstation.submit(submission, final=final)
    if report is None:
        report = workstation.submit({}, final=final)
    return report


segmented_validate = run_staged
