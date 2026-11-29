"""Source and data locations for JMESPath evaluation errors.

The classes in this module are intentionally small and dependency free.
They are only used when location tracking is enabled through
``jmespath.Options``.
"""


def _escape_pointer_token(token):
    return str(token).replace('~', '~0').replace('/', '~1')


def append_pointer(pointer, token):
    if pointer is None:
        pointer = ''
    return pointer + '/' + _escape_pointer_token(token)


class SourceRange(tuple):
    """A half-open range in the original JMESPath expression.

    This is a ``(start, end)`` tuple so it can be unpacked and indexed,
    but it also provides ``start``/``end`` attributes and compares
    conveniently with lists and dictionaries.
    """

    __slots__ = ()

    def __new__(cls, start, end):
        return tuple.__new__(cls, (start, end))

    @property
    def start(self):
        return self[0]

    @property
    def end(self):
        return self[1]

    def to_dict(self):
        return {'start': self.start, 'end': self.end}

    def __getitem__(self, index):
        if isinstance(index, str):
            if index in ('start', 'begin', 'from'):
                return self.start
            if index in ('end', 'stop', 'to'):
                return self.end
            raise KeyError(index)
        return tuple.__getitem__(self, index)

    def __eq__(self, other):
        if isinstance(other, (tuple, list)):
            return tuple(self) == tuple(other)
        if isinstance(other, slice):
            return self.start == other.start and self.end == other.stop
        if isinstance(other, dict):
            start = other.get('start', other.get('begin', other.get('from')))
            end = other.get('end', other.get('stop', other.get('to')))
            return self.start == start and self.end == end
        if isinstance(other, str):
            return repr(self) == other or '%s:%s' % self == other
        return NotImplemented

    def __ne__(self, other):
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    def __hash__(self):
        return tuple.__hash__(self)

    def __repr__(self):
        return '[%s,%s)' % (self.start, self.end)


class ValueLocation(object):
    """The origin of a value used by an evaluation.

    Values read from the input document have a JSON Pointer.  Values
    that come from a JMESPath literal have a source range and no
    pointer.
    """

    def __init__(self, pointer=None, source_range=None, kind=None):
        self.pointer = pointer
        self.source_range = source_range
        self.kind = kind or ('literal' if source_range is not None
                             else 'data')

    @property
    def range(self):
        return self.source_range

    @property
    def data_pointer(self):
        return self.pointer

    @property
    def literal_range(self):
        if self.kind == 'literal':
            return self.source_range
        return None

    @property
    def start(self):
        if self.source_range is not None:
            return self.source_range.start

    @property
    def end(self):
        if self.source_range is not None:
            return self.source_range.end

    def to_dict(self):
        result = {'pointer': self.pointer,
                  'kind': self.kind}
        if self.source_range is not None:
            result['source_range'] = self.source_range.to_dict()
            result['start'] = self.source_range.start
            result['end'] = self.source_range.end
        return result

    def __getitem__(self, key):
        if key in ('pointer', 'data_pointer', 'json_pointer', 'path'):
            return self.pointer
        if key in ('range', 'source_range', 'literal_range'):
            return self.source_range
        if key in ('start', 'begin', 'from'):
            return self.start
        if key in ('end', 'stop', 'to'):
            return self.end
        if key == 'kind':
            return self.kind
        raise KeyError(key)

    def __eq__(self, other):
        if isinstance(other, ValueLocation):
            return (self.pointer == other.pointer and
                    self.source_range == other.source_range)
        if isinstance(other, str):
            if self.pointer is not None:
                return self.pointer == other
            return repr(self.source_range) == other
        if isinstance(other, (tuple, list, dict, slice)):
            if self.source_range is not None:
                return self.source_range == other
            if isinstance(other, dict):
                return (other.get('pointer') == self.pointer)
            return False
        if other is None:
            return self.pointer is None and self.source_range is None
        return NotImplemented

    def __ne__(self, other):
        result = self.__eq__(other)
        if result is NotImplemented:
            return result
        return not result

    def __repr__(self):
        if self.pointer is not None:
            return 'ValueLocation(pointer=%r)' % self.pointer
        return 'ValueLocation(range=%r)' % (self.source_range,)


class TrackedValue(object):
    """A value together with the location of itself and its children."""

    __slots__ = ('value', 'location', 'children')

    def __init__(self, value, location=None, children=None):
        self.value = value
        self.location = location or ValueLocation()
        self.children = children

    @classmethod
    def from_data(cls, value, pointer=''):
        if isinstance(value, list):
            children = [
                cls.from_data(element, append_pointer(pointer, index))
                for index, element in enumerate(value)
            ]
            return cls(value, ValueLocation(pointer=pointer), children)
        if isinstance(value, dict):
            children = {}
            for key, element in value.items():
                children[key] = cls.from_data(
                    element, append_pointer(pointer, key))
            return cls(value, ValueLocation(pointer=pointer), children)
        return cls(value, ValueLocation(pointer=pointer))

    @classmethod
    def from_literal(cls, value, source_range):
        location = ValueLocation(source_range=source_range, kind='literal')
        if isinstance(value, list):
            children = [cls.from_literal(element, source_range)
                        for element in value]
            return cls(value, location, children)
        if isinstance(value, dict):
            children = {
                key: cls.from_literal(element, source_range)
                for key, element in value.items()
            }
            return cls(value, location, children)
        return cls(value, location)

    @classmethod
    def generated(cls, value):
        if isinstance(value, list):
            children = [cls.generated(element) for element in value]
            return cls(value, ValueLocation(), children)
        if isinstance(value, dict):
            children = {
                key: cls.generated(element)
                for key, element in value.items()
            }
            return cls(value, ValueLocation(), children)
        return cls(value, ValueLocation())

    def child_at(self, index):
        if self.children is None:
            return None
        try:
            return self.children[index]
        except (IndexError, KeyError, TypeError):
            return None

    def unwrap(self):
        return self.value


class TrackingExpression(object):
    def __init__(self, expression, interpreter):
        self.expression = expression
        self.interpreter = interpreter
        self.last_tracked = None
        self.last_error = None
        self._set_error_location = None

    def set_error_location(self, error):
        if self._set_error_location is not None:
            error.set_location(self._set_error_location(error))

    def visit(self, node, value, *args, **kwargs):
        if isinstance(value, TrackedValue):
            tracked = value
        else:
            # Built-in functions evaluate exprefs against plain values.
            # When the value is one of the elements of a tracked array,
            # use that element's origin.  Otherwise provenance is not
            # available on this path.
            tracked = self.interpreter.find_tracked_value(value)
            if tracked is None:
                tracked = TrackedValue.generated(value)
        try:
            result = self.interpreter.visit(node, tracked)
        except Exception as error:
            self.last_error = error
            raise
        self.last_tracked = result
        return result.value


LOCATION_KEYS = (
    'function_name', 'call_range', 'argument_range', 'argument_index',
    'element_index', 'data_pointer', 'source_range',
)


def normalize_location(info):
    """Return a location payload with every public key present.

    Keeping the shape stable makes it easy for callers to check a
    single key instead of guarding each access.
    """
    normalized = LocationInfo()
    for key in LOCATION_KEYS:
        normalized[key] = info.get(key)
    normalized['function_range'] = normalized['call_range']
    normalized['argument'] = normalized['argument_range']
    normalized['literal_range'] = normalized['source_range']
    normalized['pointer'] = normalized['data_pointer']
    if normalized['data_pointer'] is not None:
        normalized['source'] = normalized['data_pointer']
    else:
        normalized['source'] = normalized['source_range']
    return normalized


class LocationInfo(dict):
    """A dictionary-like view of all location information on an error."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name)

    def to_dict(self):
        result = dict(self)
        for key, value in list(result.items()):
            if hasattr(value, 'to_dict'):
                result[key] = value.to_dict()
        return result
