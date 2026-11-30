"""
Named-axis shape auditing.

The functions in this module implement broadcasting over *named* axes. Unlike
ordinary broadcasting, which aligns shapes from the right by dimension, named
broadcasting aligns axes by name. An axis that is absent from a source is
treated as having length 1, the same way ordinary broadcasting treats a
missing dimension.

The main entry point is :func:`audit_shapes`. It accepts a registry of data
sources, where every source may have more than one allowed physical-axis
layout, and one or more reports that use those sources. A source layout is
chosen once and shared by every report that uses the source. The result is
either a single confirmed set of report shapes and source layouts, two or more
candidate layouts (ambiguity), or a conflict explaining why no shared layout
exists.

Only shapes and axis registrations are inspected. No array data is read.

>>> from ndindex import audit_shapes
>>> sources = {
...     'P': {'shape': (2, 4),
...           'axes': [('batch', 'component'), ('station', 'component')]},
...     'Q': {'shape': (3, 4),
...           'axes': [('batch', 'component'), ('station', 'component')]},
... }
>>> reports = [
...     {'name': 'r1', 'sources': ['P', 'Q'],
...      'axes': ('batch', 'station', 'component')},
... ]
>>> result = audit_shapes(sources, reports)
>>> result.status
'ambiguous'
>>> result.candidate_shapes == (
...     {'r1': (2, 3, 4)},
...     {'r1': (3, 2, 4)},
... )
True
"""

from collections.abc import Mapping, Sequence
from itertools import product

from .shapetools import BroadcastError, asshape
from .ndindex import operator_index

__all__ = [
    'NamedShape', 'Source', 'Report', 'Solution', 'Conflict',
    'ShapeAuditResult', 'ShapeAudit', 'SourceLayout', 'ReportLayout',
    'audit_shapes', 'shape_audit', 'named_broadcast',
    'broadcast_named', 'broadcast_named_shapes', 'resolve_shapes',
    'broadcast_reports', 'NamedShapeError', 'BroadcastedShape',
    'broadcast_axis_names',
]


class NamedShapeError(ValueError):
    """Exception raised for invalid named-shape registrations."""


class BroadcastedShape(tuple):
    """
    A broadcasted shape that also records the axis order used.

    This behaves exactly like a tuple of integers, but also exposes `shape`,
    `axes`, and optional `assignments` attributes.
    """

    def __new__(cls, shape, axes=(), assignments=None):
        obj = tuple.__new__(cls, shape)
        obj._axes = tuple(axes)
        obj._assignments = assignments
        return obj

    @property
    def shape(self):
        return tuple(self)

    @property
    def axes(self):
        return self._axes

    @property
    def assignments(self):
        return self._assignments

    def __repr__(self):
        return repr(tuple(self))


def _name_ok(name):
    return name is None or isinstance(name, str)


def _normalize_axes(axes, ndim=None):
    if isinstance(axes, str):
        axes = (axes,)
    if isinstance(axes, Mapping):
        # A mapping from axis name to physical axis index is also accepted.
        by_axis = {}
        for name, axis in axes.items():
            if not _name_ok(name):
                raise TypeError(f"invalid axis name {name!r}")
            axis = operator_index(axis)
            if axis < 0:
                if ndim is None:
                    raise ValueError("negative physical axes require a known shape")
                if -axis > ndim:
                    raise ValueError(
                        f"negative physical axis {axis} is out of bounds for shape of dimension {ndim}")
                axis += ndim
            if ndim is not None and axis >= ndim:
                raise IndexError(f"axis {axis} is out of bounds for shape of dimension {ndim}")
            if axis in by_axis:
                raise NamedShapeError(
                    f"axis name {name!r} and {by_axis[axis]!r} both refer to physical axis {axis}")
            by_axis[axis] = name
        if ndim is None:
            ndim = max(by_axis, default=-1) + 1
        return tuple(by_axis.get(i) for i in range(ndim))

    if not isinstance(axes, Sequence):
        raise TypeError("axes must be a sequence of axis names")
    axes = tuple(axes)
    for name in axes:
        if not _name_ok(name):
            raise TypeError(f"invalid axis name {name!r}")
    if ndim is not None and len(axes) != ndim:
        raise NamedShapeError(f"expected {ndim} axis names, got {len(axes)}")
    if len(set(axes)) != len(axes):
        raise NamedShapeError(f"axis names must be unique within a named shape, got {axes}")
    return axes


def _looks_like_layout(value, ndim):
    """True if value is a single per-physical-axis sequence of names."""
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return False
    return len(value) == ndim and all(_name_ok(i) for i in value)


def _layout_to_mapping(layout, shape):
    if isinstance(layout, NamedShape):
        if tuple(layout.shape) != tuple(shape):
            raise NamedShapeError(
                f"alternative shape {layout.shape} does not match source shape {tuple(shape)}")
        layout = layout.axes
    return _normalize_axes(layout, len(shape))


def _normalize_layouts(shape, layouts):
    shape = asshape(shape)
    ndim = len(shape)

    if isinstance(layouts, NamedShape):
        layouts = [layouts]
    elif isinstance(layouts, Mapping):
        layouts = [layouts]
    elif _looks_like_layout(layouts, ndim):
        layouts = [layouts]
    elif isinstance(layouts, Sequence) and not isinstance(layouts, (str, bytes)):
        layouts = list(layouts)
    else:
        raise TypeError("layouts must be a sequence of axis-name layouts")

    normalized = []
    for layout in layouts:
        if isinstance(layout, Source):
            raise TypeError("a Source cannot be used as an axis layout")
        if isinstance(layout, NamedShape):
            axes = _layout_to_mapping(layout, shape)
        elif isinstance(layout, Mapping):
            axes = _normalize_axes(layout, ndim)
        elif isinstance(layout, Sequence) and not isinstance(layout, (str, bytes)):
            axes = _normalize_axes(layout, ndim)
        else:
            raise TypeError(f"invalid axis layout {layout!r}")
        if axes not in normalized:
            normalized.append(axes)
    if not normalized:
        raise NamedShapeError(f"source with shape {shape} has no allowed axis layouts")
    return shape, tuple(normalized)


class NamedShape:
    """
    A shape together with a name for each physical axis.

    `NamedShape(shape, axes)` stores the shape and the axis-name tuple. The
    tuple is ordered by physical axis, so for `(2, 4)` and
    `('station', 'component')`, axis 0 is ``station`` and axis 1 is
    ``component``.

    A mapping of axis name to physical axis is also accepted.

    >>> from ndindex import NamedShape
    >>> NamedShape((2, 4), ('station', 'component')).mapping
    {'station': 2, 'component': 4}
    """

    __slots__ = ('_shape', '_axes')

    def __init__(self, shape, axes):
        self._shape = asshape(shape)
        self._axes = _normalize_axes(axes, len(self._shape))

    @property
    def shape(self):
        return self._shape

    @property
    def axes(self):
        return self._axes

    @property
    def mapping(self):
        return dict(zip(self._axes, self._shape))

    @property
    def args(self):
        return (self._shape, self._axes)

    def __len__(self):
        return len(self._shape)

    def __iter__(self):
        return iter(self._axes)

    def __getitem__(self, i):
        return (self._axes, self._shape)[i]

    def __repr__(self):
        return f"NamedShape({self._shape!r}, {self._axes!r})"

    def __eq__(self, other):
        if isinstance(other, NamedShape):
            return self.args == other.args
        try:
            return self.args == NamedShape(*other).args
        except (TypeError, ValueError):
            return NotImplemented

    def __hash__(self):
        return hash(self.args)

    def match(self, axes):
        """Return whether the physical axes are named exactly by `axes`."""
        return self._axes == _normalize_axes(axes, len(self._shape))


class Source:
    """
    A data source with one or more allowed physical-axis layouts.

    The physical shape is fixed. Each layout is a tuple of axis names ordered
    by physical axis. The same source may be used by several reports; exactly
    one of its layouts is selected for the whole audit.

    `Source('P', (2, 4), [('batch', 'component'),
    ('station', 'component')])` registers a source whose first axis may be
    interpreted either as ``batch`` or as ``station``.

    The following forms are also accepted:

    - ``Source('P', (2, 4), ('batch', 'component'))`` for a single layout.
    - ``Source('P', (2, 4), {'batch': 0, 'component': 1})`` for a single
      name-to-physical-axis mapping.
    - ``Source('P', (2, 4), [{'batch': 0, 'component': 1},
      {'station': 0, 'component': 1}])`` for several name-to-axis mappings.
    - ``Source('P', [NamedShape((2, 4), ('batch', 'component')),
      NamedShape((2, 4), ('station', 'component'))])`` when each alternative
      carries its own shape.
    """

    __slots__ = ('name', 'shape', 'layouts')

    def __init__(self, name, shape=None, layouts=None, *, axes=None,
                 alternatives=None, axis_names=None, allowed_axes=None,
                 allowed_layouts=None, axis_layouts=None, interpretations=None):
        if allowed_axes is not None:
            if layouts is not None:
                raise TypeError("specify only one of layouts and allowed_axes")
            layouts = allowed_axes
        if allowed_layouts is not None:
            if layouts is not None:
                raise TypeError("specify only one of layouts and allowed_layouts")
            layouts = allowed_layouts
        if axis_layouts is not None:
            if layouts is not None:
                raise TypeError("specify only one of layouts and axis_layouts")
            layouts = axis_layouts
        if interpretations is not None:
            if layouts is not None:
                raise TypeError("specify only one of layouts and interpretations")
            layouts = interpretations
        if isinstance(name, NamedShape) and shape is None and layouts is None:
            # Source(NamedShape(...)) is useful as an unnamed inline source.
            self.name = None
            self.shape = name.shape
            self.layouts = (name.axes,)
            return
        if (isinstance(name, Sequence) and not isinstance(name, (str, bytes))
                and layouts is None and shape is not None
                and isinstance(shape, Sequence)
                and not isinstance(shape, (str, bytes))
                and all(_name_ok(i) for i in shape)):
            # Source(shape, axes): an unnamed source.
            layouts = shape
            shape = name
            name = None
        elif (isinstance(name, Sequence) and not isinstance(name, (str, bytes))
              and shape is None and layouts is None
              and len(name) == 2
              and isinstance(name[0], Sequence)
              and not isinstance(name[0], (str, bytes))
              and isinstance(name[1], Sequence)
              and not isinstance(name[1], (str, bytes))):
            # Source((shape, axes)): an unnamed source.
            try:
                possible_shape = asshape(name[0])
            except (TypeError, ValueError):
                pass
            else:
                shape, layouts = possible_shape, name[1]
                name = None

        self.name = name
        if isinstance(shape, NamedShape) and layouts is None:
            layouts = shape.axes
            shape = shape.shape
        elif (layouts is None and isinstance(shape, Sequence)
              and not isinstance(shape, (str, bytes)) and len(shape) == 2
              and isinstance(shape[0], Sequence)
              and not isinstance(shape[0], (str, bytes))
              and isinstance(shape[1], Sequence)
              and not isinstance(shape[1], (str, bytes))):
            try:
                possible_shape = asshape(shape[0])
            except (TypeError, ValueError):
                pass
            else:
                layouts = shape[1]
                shape = possible_shape
        elif (layouts is None and isinstance(shape, Sequence)
              and not isinstance(shape, (str, bytes)) and shape
              and all(isinstance(i, NamedShape) for i in shape)):
            layouts = list(shape)
            shape = None
        if axis_names is not None:
            if layouts is not None:
                raise TypeError("specify only one of layouts and axis_names")
            layouts = axis_names
        if alternatives is not None:
            if layouts is not None:
                raise TypeError("specify only one of layouts and alternatives")
            layouts = alternatives

        if layouts is None and axes is not None:
            layouts = axes
        if layouts is None:
            raise TypeError("Source requires layouts or axes")

        # Allow Source('P', [NamedShape(...), NamedShape(...)]) for a source
        # whose alternatives each carry their own shape.
        if shape is None and isinstance(layouts, Sequence) and not isinstance(layouts, (str, bytes)):
            expanded = list(layouts)
            if expanded and all(isinstance(i, NamedShape) for i in expanded):
                shape = expanded[0].shape
                layouts = [i.axes for i in expanded]
            elif expanded and all(
                    isinstance(i, Sequence) and not isinstance(i, (str, bytes))
                    and len(i) == 2 and isinstance(i[0], Sequence)
                    and not isinstance(i[0], (str, bytes))
                    and isinstance(i[1], Sequence)
                    and not isinstance(i[1], (str, bytes))
                    for i in expanded):
                shape = expanded[0][0]
                layouts = [i[1] for i in expanded]

        if shape is None:
            raise TypeError("Source requires a physical shape")

        self.shape, self.layouts = _normalize_layouts(shape, layouts)

    @property
    def alternatives(self):
        return self.layouts

    def named_shapes(self):
        return tuple(NamedShape(self.shape, axes) for axes in self.layouts)

    def __len__(self):
        return len(self.layouts)

    def __repr__(self):
        return f"Source({self.name!r}, {self.shape!r}, {list(self.layouts)!r})"

    def __eq__(self, other):
        if not isinstance(other, Source):
            return NotImplemented
        return (self.name, self.shape, self.layouts) == (other.name, other.shape, other.layouts)

    def __hash__(self):
        return hash((self.name, self.shape, self.layouts))


def _normalize_lengths(shape, axes):
    if shape is None:
        return {}
    if isinstance(shape, Mapping):
        extra = set(shape) - set(axes)
        if extra:
            raise NamedShapeError(
                f"lengths specified for axes not in the output order: {tuple(sorted(map(str, extra)))}")
        return {name: operator_index(length) for name, length in shape.items()
                if length is not None}
    if not isinstance(shape, Sequence) or isinstance(shape, (str, bytes)):
        raise TypeError("report shape must be a sequence or a mapping")
    if len(shape) != len(axes):
        raise NamedShapeError(
            f"output shape has {len(shape)} dimensions but axes has {len(axes)}")
    required = {}
    for name, length in zip(axes, shape):
        if length is not None:
            required[name] = operator_index(length)
    return required


class Report:
    """
    One report that consumes a set of sources.

    `Report(name, sources, axes, shape=None)` gives the report name, the source
    names (or inline `Source` objects) it uses, the output axis order, and
    optionally the required length of each output axis. `shape` may be a tuple
    matching `axes`, or a mapping from axis name to required length.
    """

    __slots__ = ('name', 'source_names', 'inline_sources', 'axes', 'required')

    def __init__(self, name, sources=None, axes=None, shape=None, *,
                 output_axes=None, lengths=None, inputs=None,
                 output_order=None, axis_order=None, required_lengths=None,
                 axis_lengths=None, output_shape=None):
        if sources is None:
            sources = inputs
        if output_order is not None:
            if axes is not None:
                raise TypeError("specify only one of axes and output_order")
            axes = output_order
        if axis_order is not None:
            if axes is not None:
                raise TypeError("specify only one of axes and axis_order")
            axes = axis_order
        if required_lengths is not None:
            if shape is not None:
                raise TypeError("specify only one of shape and required_lengths")
            shape = required_lengths
        if axis_lengths is not None:
            if shape is not None:
                raise TypeError("specify only one of shape and axis_lengths")
            shape = axis_lengths
        if output_shape is not None:
            if shape is not None:
                raise TypeError("specify only one of shape and output_shape")
            shape = output_shape
        if sources is None:
            raise TypeError("Report requires sources")
        if output_axes is not None:
            if axes is not None:
                raise TypeError("specify only one of axes and output_axes")
            axes = output_axes
        if lengths is not None:
            if shape is not None:
                raise TypeError("specify only one of shape and lengths")
            shape = lengths

        self.name = name
        source_names = []
        inline = {}
        if isinstance(sources, (str, Source)):
            sources = [sources]
        for source in sources:
            if isinstance(source, Source):
                if source.name is None:
                    raise TypeError("inline source must have a name")
                source_names.append(source.name)
                inline[source.name] = source
            elif isinstance(source, NamedShape):
                raise TypeError("inline sources must be Source objects, not NamedShape")
            else:
                source_names.append(source)
        if len(set(source_names)) != len(source_names):
            raise NamedShapeError(f"report {name!r} uses a source more than once")
        self.source_names = tuple(source_names)
        self.inline_sources = inline

        if axes is None:
            if isinstance(shape, Mapping):
                axes = tuple(shape)
            else:
                raise TypeError("Report requires an output axis order")
        self.axes = _normalize_axes(axes)
        self.required = _normalize_lengths(shape, self.axes)

    @property
    def output_axes(self):
        return self.axes

    @property
    def shape(self):
        if all(axis in self.required for axis in self.axes):
            return tuple(self.required[axis] for axis in self.axes)
        return None

    def __repr__(self):
        return (f"Report({self.name!r}, {list(self.source_names)!r}, "
                f"{self.axes!r}, {self.required!r})")

    def __eq__(self, other):
        if not isinstance(other, Report):
            return NotImplemented
        return (self.name, self.source_names, self.inline_sources,
                self.axes, self.required) == (
                    other.name, other.source_names, other.inline_sources,
                    other.axes, other.required)

    def __hash__(self):
        return hash((self.name, self.source_names,
                     tuple(sorted(self.inline_sources)),
                     self.axes, tuple(sorted(self.required.items()))))


class Solution:
    """
    One globally consistent audit solution.

    `shapes` maps report names to propagated output shapes. `assignments`
    maps source names to the chosen physical-axis layout.
    """

    __slots__ = ('shapes', 'assignments')

    def __init__(self, shapes, assignments):
        self.shapes = dict(shapes)
        self.assignments = dict(assignments)

    def __repr__(self):
        return f"Solution({self.shapes!r}, {self.assignments!r})"

    def __eq__(self, other):
        if not isinstance(other, Solution):
            return NotImplemented
        return (self.shapes, self.assignments) == (other.shapes, other.assignments)

    def __hash__(self):
        return hash((tuple(sorted(self.shapes.items())),
                     tuple(sorted((k, tuple(v)) for k, v in self.assignments.items()))))


class Conflict:
    """
    A group of reports (and their original layout claims) that cannot be
    satisfied together.

    `reports` is the set of report names in the conflicting core. `claims`
    maps each report in the core to the layout choices that report allows.
    """

    __slots__ = ('reports', 'claims', 'pairs', 'reason')

    def __init__(self, reports, claims, pairs=(), reason=None):
        self.reports = tuple(reports)
        self.claims = dict(claims)
        self.pairs = tuple(pairs)
        self.reason = reason

    def __repr__(self):
        return f"Conflict({self.reports!r}, {self.claims!r})"

    def __eq__(self, other):
        if not isinstance(other, Conflict):
            return NotImplemented
        return (self.reports, self.claims, self.pairs, self.reason) == (
            other.reports, other.claims, other.pairs, other.reason)

    def __hash__(self):
        return hash((self.reports,
                     tuple((k, repr(v)) for k, v in sorted(self.claims.items())),
                     self.pairs, self.reason))


class ShapeAuditResult:
    """
    The result of :func:`audit_shapes`.

    `status` is ``'confirmed'``, ``'ambiguous'``, or ``'conflict'``.
    For a confirmed audit, `shapes` and `assignments` contain the unique
    answer. For an ambiguous audit, `candidate_shapes` and
    `candidate_assignments` contain all enumerated possibilities. For a
    conflict, `conflicts` contains one or more `Conflict` objects.
    """

    __slots__ = ('status', 'solutions', 'conflicts')

    def __init__(self, status, solutions, conflicts=()):
        self.status = status
        self.solutions = tuple(solutions)
        self.conflicts = tuple(conflicts)

    @property
    def confirmed(self):
        return self.status == 'confirmed'

    @property
    def ambiguous(self):
        return self.status == 'ambiguous'

    @property
    def inconsistent(self):
        return self.status == 'conflict'

    @property
    def conflict(self):
        return self.status == 'conflict'

    @property
    def ok(self):
        return self.confirmed

    @property
    def shapes(self):
        if self.confirmed:
            return self.solutions[0].shapes
        return None

    @property
    def assignments(self):
        if self.confirmed:
            return self.solutions[0].assignments
        return None

    @property
    def confirmed_shapes(self):
        return self.shapes

    @property
    def axis_assignments(self):
        return self.assignments

    @property
    def candidate_shapes(self):
        return tuple(solution.shapes for solution in self.solutions)

    @property
    def candidate_assignments(self):
        return tuple(solution.assignments for solution in self.solutions)

    @property
    def candidates(self):
        return self.solutions

    @property
    def alternatives(self):
        return self.solutions

    def __bool__(self):
        return self.confirmed

    def __repr__(self):
        if self.confirmed:
            return f"ShapeAuditResult('confirmed', {self.shapes!r}, {self.assignments!r})"
        return f"ShapeAuditResult({self.status!r}, {self.solutions!r}, {self.conflicts!r})"

    def __eq__(self, other):
        if not isinstance(other, ShapeAuditResult):
            return NotImplemented
        return (self.status, self.solutions, self.conflicts) == (
            other.status, other.solutions, other.conflicts)

    def __hash__(self):
        return hash((self.status, self.solutions, self.conflicts))

    def __getitem__(self, key):
        if key in ('status', 'solutions', 'conflicts', 'shapes', 'assignments',
                   'candidate_shapes', 'candidate_assignments'):
            return getattr(self, key)
        shapes = self.shapes
        if shapes is not None and key in shapes:
            return shapes[key]
        raise KeyError(key)

    def to_dict(self):
        result = {
            'status': self.status,
            'shapes': self.shapes,
            'assignments': self.assignments,
            'solutions': [
                {'shapes': s.shapes, 'assignments': s.assignments}
                for s in self.solutions
            ],
            'conflicts': [
                {'reports': c.reports, 'claims': c.claims,
                 'pairs': c.pairs, 'reason': c.reason}
                for c in self.conflicts
            ],
        }
        return result


def _normalize_source_spec(name, spec):
    if isinstance(spec, Source):
        if spec.name is None:
            return Source(name, spec.shape, spec.layouts)
        if spec.name != name:
            return Source(name, spec.shape, spec.layouts)
        return spec
    if isinstance(spec, NamedShape):
        return Source(name, spec.shape, [spec.axes])
    if isinstance(spec, Mapping):
        shape = spec.get('shape')
        if shape is None and 'dims' in spec:
            shape = spec['dims']
        layouts = spec.get('layouts', spec.get('axes', spec.get('axis_names',
                    spec.get('alternatives', spec.get('allowed_axes',
                    spec.get('allowed_layouts'))))))
        if shape is None and layouts is not None:
            return Source(name, layouts=layouts)
        return Source(name, shape, layouts)
    if isinstance(spec, Sequence) and not isinstance(spec, (str, bytes)):
        # (shape, layouts), a (shape, axes) pair, or a sequence of
        # (shape, axes) alternatives.
        if len(spec) == 2:
            first, second = spec
            if isinstance(first, Sequence) and not isinstance(first, (str, bytes)) \
                    and isinstance(second, Sequence) and not isinstance(second, (str, bytes)):
                try:
                    asshape(first)
                except (TypeError, ValueError):
                    pass
                else:
                    return Source(name, first, second)
        return Source(name, layouts=spec)
    raise TypeError(f"invalid source specification for {name!r}: {spec!r}")


def _normalize_sources(sources):
    if isinstance(sources, Mapping):
        result = {}
        for name, spec in sources.items():
            result[name] = _normalize_source_spec(name, spec)
        return result
    if isinstance(sources, Source):
        sources = [sources]
    result = {}
    for spec in sources:
        if isinstance(spec, Mapping):
            name = spec.get('name', spec.get('source'))
            if name is None:
                raise TypeError("source entries in a sequence must have a name")
            result[name] = _normalize_source_spec(name, spec)
            continue
        if (isinstance(spec, Sequence) and not isinstance(spec, (str, bytes))
                and len(spec) == 3 and isinstance(spec[0], str)):
            name = spec[0]
            result[name] = Source(name, spec[1], spec[2])
            continue
        if not isinstance(spec, Source):
            raise TypeError("sources must be a mapping or a sequence of Source objects")
        if spec.name is None:
            raise TypeError("sources in the registry must have names")
        if spec.name in result:
            raise NamedShapeError(f"duplicate source {spec.name!r}")
        result[spec.name] = spec
    return result


_REPORT_SOURCE_KEYS = ('sources', 'inputs', 'tables', 'uses', 'requires')
_REPORT_AXIS_KEYS = ('axes', 'output_axes', 'order', 'output', 'axis_order')
_REPORT_SHAPE_KEYS = ('shape', 'lengths', 'output_shape', 'dims', 'sizes')


def _report_spec_from_mapping(spec, index):
    name = spec.get('name', spec.get('report', f'report{index}'))
    sources = next((spec[key] for key in _REPORT_SOURCE_KEYS if key in spec), None)
    axes = next((spec[key] for key in _REPORT_AXIS_KEYS if key in spec), None)
    shape = next((spec[key] for key in _REPORT_SHAPE_KEYS if key in spec), None)
    return Report(name, sources, axes, shape)


def _is_report_spec_mapping(obj):
    return isinstance(obj, Mapping) and any(
        key in obj for key in _REPORT_SOURCE_KEYS + _REPORT_AXIS_KEYS)


def _normalize_report_spec(spec, index):
    if isinstance(spec, Report):
        return spec
    if isinstance(spec, Mapping):
        return _report_spec_from_mapping(spec, index)
    if isinstance(spec, Sequence) and not isinstance(spec, (str, bytes)):
        spec = tuple(spec)
        if len(spec) == 4:
            if isinstance(spec[0], str):
                return Report(spec[0], spec[1], spec[2], spec[3])
            return Report(f'report{index}', spec[0], spec[1], spec[2])
        if len(spec) == 3:
            if isinstance(spec[0], str):
                return Report(spec[0], spec[1], spec[2])
            return Report(f'report{index}', spec[0], spec[1])
        if len(spec) == 2:
            return Report(f'report{index}', spec[0], spec[1])
    raise TypeError(f"invalid report specification: {spec!r}")


def _is_source_registry(obj):
    if isinstance(obj, Mapping):
        return not ({'reports', 'sources', 'axes', 'output_axes', 'order',
                     'shape', 'lengths'} & set(obj))
    return (isinstance(obj, Sequence) and not isinstance(obj, (str, bytes))
            and bool(obj) and all(isinstance(i, Source) for i in obj))


def _is_report_list(obj):
    if isinstance(obj, Report):
        return True
    return (isinstance(obj, Sequence) and not isinstance(obj, (str, bytes))
            and all(isinstance(i, (Report, Mapping, tuple, list)) for i in obj))


def _normalize_audit_args(args, kwargs):
    sources = kwargs.pop('sources', None)
    reports = kwargs.pop('reports', None)
    if kwargs:
        raise TypeError(f"unexpected keyword arguments: {sorted(kwargs)}")

    if len(args) == 1:
        arg = args[0]
        if isinstance(arg, Source):
            if sources is not None:
                raise TypeError("specify sources only once")
            sources = arg
        elif isinstance(arg, Mapping) and 'reports' in arg:
            sources = sources if sources is not None else arg.get('sources')
            reports = reports if reports is not None else arg['reports']
        elif sources is not None:
            if reports is not None:
                raise TypeError("specify reports only once")
            if _is_source_registry(arg) and not _is_report_list(arg):
                raise TypeError("specify sources only once")
            reports = arg
        elif _is_source_registry(arg) and not _is_report_list(arg):
            sources = arg
        else:
            reports = arg
    elif len(args) == 2:
        if sources is not None or reports is not None:
            raise TypeError("specify sources and reports only once")
        first, second = args
        if _is_source_registry(first) and not _is_source_registry(second):
            sources, reports = first, second
        elif _is_source_registry(second) and not _is_source_registry(first):
            sources, reports = second, first
        else:
            # Default order is (sources, reports). Empty sequences are allowed
            # on either side and resolve to this default.
            sources, reports = first, second
    elif len(args) > 2:
        raise TypeError("audit_shapes accepts at most two positional arguments")

    if sources is None:
        sources = {}
    if reports is None:
        raise TypeError("audit_shapes requires reports")

    if isinstance(reports, Report):
        reports = [reports]
    elif isinstance(reports, Mapping):
        if _is_report_spec_mapping(reports):
            reports = [reports]
        else:
            expanded = []
            for name, spec in reports.items():
                if isinstance(spec, Mapping) and 'name' not in spec:
                    spec = dict(spec, name=name)
                elif isinstance(spec, (tuple, list)):
                    spec = (name,) + tuple(spec)
                else:
                    raise TypeError(
                        f"invalid report specification for {name!r}: {spec!r}")
                expanded.append(spec)
            reports = expanded
    elif not isinstance(reports, Sequence) or isinstance(reports, (str, bytes)):
        raise TypeError("reports must be a sequence of report specifications")

    return _normalize_sources(sources), [
        _normalize_report_spec(report, i) for i, report in enumerate(reports)
    ]


def _report_matches(report, layouts, source_registry):
    lengths = {}
    for source_name in report.source_names:
        source = source_registry[source_name]
        layout = layouts[source_name]
        if len(layout) != len(source.shape):  # pragma: no cover
            raise NamedShapeError("layout does not match source shape")
        for name, length in zip(layout, source.shape):
            lengths.setdefault(name, []).append(length)

    for name, values in lengths.items():
        if name not in report.axes and any(v != 1 for v in values):
            return None

    # A report output axis must be supplied by at least one chosen source
    # layout. A source that does not carry that axis contributes length 1.
    if any(axis not in lengths for axis in report.axes):
        return None

    shape = []
    for axis in report.axes:
        result = 1
        for value in lengths[axis]:
            if value == 1:
                continue
            if result == 1:
                result = value
            elif value != result:
                return None
        required = report.required.get(axis)
        if required is not None and result != required:
            return None
        shape.append(result)
    return tuple(shape)


def _register_report_sources(sources, report):
    for name, inline in report.inline_sources.items():
        if name in sources:
            existing = sources[name]
            if existing.shape != inline.shape or existing.layouts != inline.layouts:
                raise NamedShapeError(
                    f"inline definition of source {name!r} does not match the registry")
        else:
            sources[name] = inline


def _report_choices(report, sources):
    domains = [sources[name].layouts for name in report.source_names]
    choices = []
    if not domains:
        shape = _report_matches(report, {}, sources)
        if shape is not None:
            choices.append({})
        return choices
    for combo in product(*domains):
        layouts = dict(zip(report.source_names, combo))
        if _report_matches(report, layouts, sources) is not None:
            choices.append(layouts)
    return choices


def _enumerate_solutions(sources, reports, max_solutions=1000):
    choices = {report: _report_choices(report, sources) for report in reports}
    if any(not c for c in choices.values()):
        return [], choices

    used = []
    for report in reports:
        for name in report.source_names:
            if name not in used:
                used.append(name)

    if not used:
        shapes = {report.name: _report_matches(report, {}, sources)
                  for report in reports}
        return [Solution(shapes, {})], choices

    reports_by_source = {name: [] for name in used}
    for report in reports:
        for name in report.source_names:
            reports_by_source[name].append(report)

    order = sorted(used, key=lambda name: (len(sources[name].layouts),
                                            -len(reports_by_source[name]), name))

    solutions = []
    assignment = {}

    def search(i):
        if len(solutions) >= max_solutions:
            return
        if i == len(order):
            shapes = {}
            for report in reports:
                shape = _report_matches(report, assignment, sources)
                shapes[report.name] = shape
            solutions.append(Solution(shapes, dict(assignment)))
            return

        name = order[i]
        for layout in sources[name].layouts:
            assignment[name] = layout
            valid = True
            for report in reports_by_source[name]:
                if all(n in assignment for n in report.source_names):
                    if _report_matches(report, assignment, sources) is None:
                        valid = False
                        break
            if valid:
                search(i + 1)
            del assignment[name]
            if len(solutions) >= max_solutions:
                return

    search(0)
    return solutions, choices


def _has_solution(sources, reports):
    solutions, _ = _enumerate_solutions(sources, reports, max_solutions=1)
    return bool(solutions)


def _conflict(sources, reports, choices):
    impossible = [report.name for report in reports if not choices[report]]
    if impossible:
        claims = {report.name: () for report in reports
                  if report.name in impossible}
        return Conflict(impossible, claims,
                        reason="a report has no valid layout on its own")

    core = list(reports)
    changed = True
    while changed:
        changed = False
        for report in list(core):
            trial = [r for r in core if r is not report]
            if trial and not _has_solution(sources, trial):
                core = trial
                changed = True
                break

    claims = {report.name: tuple(choices[report]) for report in core}
    pairs = []
    for i, first in enumerate(core):
        for second in core[i+1:]:
            for one in choices[first]:
                for two in choices[second]:
                    common = set(one) & set(two)
                    if any(one[name] != two[name] for name in common):
                        pairs.append((first.name, second.name, one, two))
                        break
                else:
                    continue
                break

    return Conflict([report.name for report in core], claims, pairs,
                    reason="no single source-layout assignment satisfies all reports")


def audit_shapes(*args, **kwargs):
    """
    Audit report shapes and source axis layouts together.

    The two main inputs are a source registry and a sequence of reports.

    A source registry may be a mapping ``{name: source_spec}`` or a sequence
    of `Source` objects. A source spec may be a `Source`, a
    `NamedShape`, a mapping with keys ``shape`` and ``layouts`` (or ``axes`` /
    ``axis_names`` / ``alternatives``), or a ``(shape, layouts)`` pair.

    A report may be a `Report`, a mapping, or a tuple. Mapping keys are
    ``name``, ``sources`` (or ``inputs`` / ``tables``), ``axes`` (or
    ``output_axes`` / ``order``), and ``shape`` (or ``lengths`` /
    ``output_shape``). A report shape may be a tuple aligned with the output
    axes, or a mapping from axis name to required length.

    Returns a `ShapeAuditResult`. The audit is confirmed only when exactly one
    global layout assignment exists. Multiple assignments, even if they
    produce identical report shapes, are reported as ambiguous. If no
    assignment exists, a conflicting core of reports and their original layout
    claims is returned.

    >>> from ndindex import audit_shapes
    >>> sources = {
    ...     'Q': {'shape': (3, 4),
    ...           'axes': [('batch', 'component'), ('station', 'component')]},
    ...     'table': {'shape': (2,), 'axes': ('station',)},
    ... }
    >>> reports = [
    ...     {'name': 'r2', 'sources': ['Q', 'table'],
    ...      'axes': ('batch', 'station', 'component'), 'shape': (None, 2, 4)},
    ... ]
    >>> result = audit_shapes(sources, reports)
    >>> result.status
    'confirmed'
    >>> result.shapes
    {'r2': (3, 2, 4)}
    >>> result.assignments['Q']
    ('batch', 'component')
    """
    sources, reports = _normalize_audit_args(list(args), dict(kwargs))
    seen = set()
    for report in reports:
        if report.name in seen:
            raise NamedShapeError(f"duplicate report name {report.name!r}")
        seen.add(report.name)
        _register_report_sources(sources, report)

    for report in reports:
        for name in report.source_names:
            if name not in sources:
                raise NamedShapeError(f"report {report.name!r} uses unknown source {name!r}")

    solutions, choices = _enumerate_solutions(sources, reports)

    if not solutions:
        conflicts = (_conflict(sources, reports, choices),)
        return ShapeAuditResult('conflict', (), conflicts)
    if len(solutions) == 1:
        return ShapeAuditResult('confirmed', solutions)
    return ShapeAuditResult('ambiguous', solutions)


ShapeAudit = ShapeAuditResult
SourceLayout = Source
ReportLayout = Report


def shape_audit(*args, **kwargs):
    """Alias for :func:`audit_shapes`."""
    return audit_shapes(*args, **kwargs)


def resolve_shapes(*args, **kwargs):
    """Alias for :func:`audit_shapes`."""
    return audit_shapes(*args, **kwargs)


def broadcast_reports(*args, **kwargs):
    """Alias for :func:`audit_shapes`."""
    return audit_shapes(*args, **kwargs)


def named_broadcast(*args, **kwargs):
    """Alias for :func:`audit_shapes`."""
    return audit_shapes(*args, **kwargs)


def broadcast_named(*args, **kwargs):
    """Alias for :func:`audit_shapes`."""
    return audit_shapes(*args, **kwargs)


def broadcast_named_shapes(*args, **kwargs):
    """Alias for :func:`audit_shapes`."""
    return audit_shapes(*args, **kwargs)


def broadcast_axis_names(shape, *others):
    """
    Broadcast one or more named shapes by axis name.

    Each argument may be a `NamedShape`, a ``(shape, axes)`` pair, or a
    mapping from axis name to length. The result is a `BroadcastedShape`,
    which is a tuple subclass, so it can be used anywhere an ordinary shape
    tuple can.

    Axis order in the result is the order in which axis names are first seen.

    >>> from ndindex import broadcast_axis_names
    >>> broadcast_axis_names(((2, 1), ('batch', 'component')),
    ...                      ((3, 4), ('station', 'component')))
    (2, 3, 4)
    """
    named = [_coerce_named(shape)]
    for other in others:
        named.append(_coerce_named(other))

    mappings = [item.mapping if isinstance(item, NamedShape) else dict(item)
                for item in named]
    order = []
    # Merge from right to left, like ordinary broadcasting, so the axes of
    # the rightmost named shape keep their relative position.
    for mapping in reversed(mappings):
        new = [name for name in mapping if name not in order]
        order[:0] = new

    shape = []
    for name in order:
        length = 1
        for mapping in mappings:
            value = mapping.get(name, 1)
            if value == 1:
                continue
            if length == 1:
                length = value
            elif value != length:
                raise BroadcastError(0, (length,), 1, (value,))
        shape.append(length)
    return BroadcastedShape(shape, tuple(order))


def _coerce_named(value):
    if isinstance(value, NamedShape):
        return value
    if isinstance(value, Mapping):
        return {name: operator_index(length) for name, length in value.items()}
    if (isinstance(value, Sequence) and not isinstance(value, (str, bytes))
            and len(value) == 2):
        shape, axes = value
        if not isinstance(shape, Sequence) or isinstance(shape, (str, bytes)):
            raise TypeError("a named shape requires a shape and axes")
        return NamedShape(shape, axes)
    raise TypeError("expected a NamedShape or a (shape, axes) pair")
