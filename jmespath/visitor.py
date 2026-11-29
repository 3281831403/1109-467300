import operator

from jmespath import exceptions
from jmespath import functions
from jmespath import locations
from jmespath.compat import string_type
from numbers import Number


def _equals(x, y):
    if _is_special_number_case(x, y):
        return False
    else:
        return x == y


def _is_special_number_case(x, y):
    # We need to special case comparing 0 or 1 to
    # True/False.  While normally comparing any
    # integer other than 0/1 to True/False will always
    # return False.  However 0/1 have this:
    # >>> 0 == True
    # False
    # >>> 0 == False
    # True
    # >>> 1 == True
    # True
    # >>> 1 == False
    # False
    #
    # Also need to consider that:
    # >>> 0 in [True, False]
    # True
    if _is_actual_number(x) and x in (0, 1):
        return isinstance(y, bool)
    elif _is_actual_number(y) and y in (0, 1):
        return isinstance(x, bool)


def _is_comparable(x):
    # The spec doesn't officially support string types yet,
    # but enough people are relying on this behavior that
    # it's been added back.  This should eventually become
    # part of the official spec.
    return _is_actual_number(x) or isinstance(x, string_type)


def _is_actual_number(x):
    # We need to handle python's quirkiness with booleans,
    # specifically:
    #
    # >>> isinstance(False, int)
    # True
    # >>> isinstance(True, int)
    # True
    if isinstance(x, bool):
        return False
    return isinstance(x, Number)


class Options(object):
    """Options to control how a JMESPath function is evaluated."""
    def __init__(self, dict_cls=None, custom_functions=None,
                 track_locations=False, **kwargs):
        #: The class to use when creating a dict.  The interpreter
        #  may create dictionaries during the evaluation of a JMESPath
        #  expression.  For example, a multi-select hash will
        #  create a dictionary.  By default we use a dict() type.
        #  You can set this value to change what dict type is used.
        #  The most common reason you would change this is if you
        #  want to set a collections.OrderedDict so that you can
        #  have predictable key ordering.
        self.dict_cls = dict_cls
        self.custom_functions = custom_functions
        #: When true, evaluation errors carry the source ranges and
        #  the JSON Pointer of the value that failed validation.
        aliases = (
            'with_locations', 'include_locations', 'track_location',
            'locations', 'track_source', 'track_provenance', 'with_location',
            'include_location', 'location', 'locate', 'track', 'with_source',
            'include_source', 'location_info', 'with_location_info',
            'detailed_errors', 'track_errors', 'include_error_locations',
            'with_error_locations', 'with_provenance', 'provenance',
        )
        for alias in aliases:
            if alias in kwargs:
                track_locations = kwargs.pop(alias)
        self.track_locations = track_locations

    @property
    def with_locations(self):
        return self.track_locations

    @property
    def include_locations(self):
        return self.track_locations


class _Expression(object):
    def __init__(self, expression, interpreter):
        self.expression = expression
        self.interpreter = interpreter

    def visit(self, node, *args, **kwargs):
        return self.interpreter.visit(node, *args, **kwargs)


class Visitor(object):
    def __init__(self):
        self._method_cache = {}

    def visit(self, node, *args, **kwargs):
        node_type = node['type']
        method = self._method_cache.get(node_type)
        if method is None:
            method = getattr(
                self, 'visit_%s' % node['type'], self.default_visit)
            self._method_cache[node_type] = method
        return method(node, *args, **kwargs)

    def default_visit(self, node, *args, **kwargs):
        raise NotImplementedError("default_visit")


class TreeInterpreter(Visitor):
    COMPARATOR_FUNC = {
        'eq': _equals,
        'ne': lambda x, y: not _equals(x, y),
        'lt': operator.lt,
        'gt': operator.gt,
        'lte': operator.le,
        'gte': operator.ge
    }
    _EQUALITY_OPS = ['eq', 'ne']
    MAP_TYPE = dict

    def __init__(self, options=None):
        super(TreeInterpreter, self).__init__()
        self._dict_cls = self.MAP_TYPE
        if options is None:
            options = Options()
        self._options = options
        if options.dict_cls is not None:
            self._dict_cls = self._options.dict_cls
        if options.custom_functions is not None:
            self._functions = self._options.custom_functions
        else:
            self._functions = functions.Functions()

    def default_visit(self, node, *args, **kwargs):
        raise NotImplementedError(node['type'])

    def visit_subexpression(self, node, value):
        result = value
        for node in node['children']:
            result = self.visit(node, result)
        return result

    def visit_field(self, node, value):
        try:
            return value.get(node['value'])
        except AttributeError:
            return None

    def visit_comparator(self, node, value):
        # Common case: comparator is == or !=
        comparator_func = self.COMPARATOR_FUNC[node['value']]
        if node['value'] in self._EQUALITY_OPS:
            return comparator_func(
                self.visit(node['children'][0], value),
                self.visit(node['children'][1], value)
            )
        else:
            # Ordering operators are only valid for numbers.
            # Evaluating any other type with a comparison operator
            # will yield a None value.
            left = self.visit(node['children'][0], value)
            right = self.visit(node['children'][1], value)
            num_types = (int, float)
            if not (_is_comparable(left) and
                    _is_comparable(right)):
                return None
            return comparator_func(left, right)

    def visit_current(self, node, value):
        return value

    def visit_expref(self, node, value):
        return _Expression(node['children'][0], self)

    def visit_function_expression(self, node, value):
        resolved_args = []
        for child in node['children']:
            current = self.visit(child, value)
            resolved_args.append(current)
        return self._functions.call_function(node['value'], resolved_args)

    def visit_filter_projection(self, node, value):
        base = self.visit(node['children'][0], value)
        if not isinstance(base, list):
            return None
        comparator_node = node['children'][2]
        collected = []
        for element in base:
            if self._is_true(self.visit(comparator_node, element)):
                current = self.visit(node['children'][1], element)
                if current is not None:
                    collected.append(current)
        return collected

    def visit_flatten(self, node, value):
        base = self.visit(node['children'][0], value)
        if not isinstance(base, list):
            # Can't flatten the object if it's not a list.
            return None
        merged_list = []
        for element in base:
            if isinstance(element, list):
                merged_list.extend(element)
            else:
                merged_list.append(element)
        return merged_list

    def visit_identity(self, node, value):
        return value

    def visit_index(self, node, value):
        # Even though we can index strings, we don't
        # want to support that.
        if not isinstance(value, list):
            return None
        try:
            return value[node['value']]
        except IndexError:
            return None

    def visit_index_expression(self, node, value):
        result = value
        for node in node['children']:
            result = self.visit(node, result)
        return result

    def visit_slice(self, node, value):
        if not isinstance(value, list):
            return None
        s = slice(*node['children'])
        return value[s]

    def visit_key_val_pair(self, node, value):
        return self.visit(node['children'][0], value)

    def visit_literal(self, node, value):
        return node['value']

    def visit_multi_select_dict(self, node, value):
        if value is None:
            return None
        collected = self._dict_cls()
        for child in node['children']:
            collected[child['value']] = self.visit(child, value)
        return collected

    def visit_multi_select_list(self, node, value):
        if value is None:
            return None
        collected = []
        for child in node['children']:
            collected.append(self.visit(child, value))
        return collected

    def visit_or_expression(self, node, value):
        matched = self.visit(node['children'][0], value)
        if self._is_false(matched):
            matched = self.visit(node['children'][1], value)
        return matched

    def visit_and_expression(self, node, value):
        matched = self.visit(node['children'][0], value)
        if self._is_false(matched):
            return matched
        return self.visit(node['children'][1], value)

    def visit_not_expression(self, node, value):
        original_result = self.visit(node['children'][0], value)
        if _is_actual_number(original_result) and original_result == 0:
            # Special case for 0, !0 should be false, not true.
            # 0 is not a special cased integer in jmespath.
            return False
        return not original_result

    def visit_pipe(self, node, value):
        result = value
        for node in node['children']:
            result = self.visit(node, result)
        return result

    def visit_projection(self, node, value):
        base = self.visit(node['children'][0], value)
        if not isinstance(base, list):
            return None
        collected = []
        for element in base:
            current = self.visit(node['children'][1], element)
            if current is not None:
                collected.append(current)
        return collected

    def visit_value_projection(self, node, value):
        base = self.visit(node['children'][0], value)
        try:
            base = base.values()
        except AttributeError:
            return None
        collected = []
        for element in base:
            current = self.visit(node['children'][1], element)
            if current is not None:
                collected.append(current)
        return collected

    def _is_false(self, value):
        # This looks weird, but we're explicitly using equality checks
        # because the truth/false values are different between
        # python and jmespath.
        return (value == '' or value == [] or value == {} or value is None or
                value is False)

    def _is_true(self, value):
        return not self._is_false(value)


class TrackingInterpreter(TreeInterpreter):
    """A tree interpreter that retains the origin of evaluated values.

    This interpreter is only used when location tracking is enabled.
    It carries source ranges and JSON Pointers alongside values so a
    type error can report where the failing value came from without
    re-evaluating the expression.
    """

    def __init__(self, options=None, expression=None):
        super(TrackingInterpreter, self).__init__(options)
        self._expression = expression
        self._element_origins = {}

    def find_tracked_value(self, value):
        # Built-in functions evaluate exprefs with plain Python values.
        # Map those values back to the tracked element they came from
        # during the current function call.
        try:
            return self._element_origins.get(id(value))
        except TypeError:
            return None

    def visit(self, node, value):
        if not isinstance(value, locations.TrackedValue):
            if isinstance(value, locations.TrackingExpression):
                return value
            value = locations.TrackedValue.from_data(value)
        return super(TrackingInterpreter, self).visit(node, value)

    @staticmethod
    def _unwrap(value):
        if isinstance(value, locations.TrackedValue):
            return value.value
        return value

    def resolve_tracked(self, value):
        if isinstance(value, locations.TrackedValue):
            return value
        return locations.TrackedValue.from_data(value)

    @staticmethod
    def _source_range(node):
        start = getattr(node, 'source_start', None)
        end = getattr(node, 'source_end', None)
        if start is None or end is None:
            return None
        return locations.SourceRange(start, end)

    def _children(self, tracked):
        if tracked.children is not None:
            return tracked.children
        value = tracked.value
        if isinstance(value, list):
            return [locations.TrackedValue.generated(element)
                    for element in value]
        if isinstance(value, dict):
            return {key: locations.TrackedValue.generated(element)
                    for key, element in value.items()}
        return None

    def _child(self, tracked, token):
        child = tracked.child_at(token)
        if child is not None:
            return child
        value = tracked.value
        if isinstance(value, dict):
            raw = value.get(token)
        elif isinstance(value, list) and isinstance(token, int):
            try:
                raw = value[token]
            except IndexError:
                raw = None
        else:
            raw = None
        pointer = tracked.location.pointer
        if pointer is not None:
            return locations.TrackedValue.from_data(
                raw, locations.append_pointer(pointer, token))
        return locations.TrackedValue.generated(raw)

    def _synthetic(self, value, children=None):
        return locations.TrackedValue(value, locations.ValueLocation(), children)

    def visit_current(self, node, value):
        return value

    def visit_identity(self, node, value):
        return value

    def visit_field(self, node, value):
        raw = value.value
        if not isinstance(raw, dict):
            return locations.TrackedValue.generated(None)
        return self._child(value, node['value'])

    def visit_subexpression(self, node, value):
        result = value
        for child in node['children']:
            result = self.visit(child, result)
        return result

    def visit_index_expression(self, node, value):
        result = value
        for child in node['children']:
            result = self.visit(child, result)
        return result

    def visit_pipe(self, node, value):
        result = value
        for child in node['children']:
            result = self.visit(child, result)
        return result

    def visit_index(self, node, value):
        raw = value.value
        if not isinstance(raw, list):
            return locations.TrackedValue.generated(None)
        index = node['value']
        if index < 0:
            index += len(raw)
        if index < 0 or index >= len(raw):
            return locations.TrackedValue.generated(None)
        return self._child(value, index)

    def visit_slice(self, node, value):
        raw = value.value
        if not isinstance(raw, list):
            return locations.TrackedValue.generated(None)
        selected = list(range(len(raw)))[slice(*node['children'])]
        children = [self._child(value, index) for index in selected]
        return self._synthetic([child.value for child in children], children)

    def visit_literal(self, node, value):
        source_range = self._source_range(node)
        if source_range is None:
            return locations.TrackedValue.generated(node['value'])
        return locations.TrackedValue.from_literal(
            node['value'], source_range)

    def visit_comparator(self, node, value):
        left = self.visit(node['children'][0], value).value
        right = self.visit(node['children'][1], value).value
        comparator_func = self.COMPARATOR_FUNC[node['value']]
        if node['value'] in self._EQUALITY_OPS:
            return locations.TrackedValue.generated(
                comparator_func(left, right))
        if not (_is_comparable(left) and _is_comparable(right)):
            return locations.TrackedValue.generated(None)
        return locations.TrackedValue.generated(comparator_func(left, right))

    def visit_not_expression(self, node, value):
        original_result = self.visit(node['children'][0], value).value
        if _is_actual_number(original_result) and original_result == 0:
            # Special case for 0, !0 should be false, not true.
            # 0 is not a special cased integer in jmespath.
            return locations.TrackedValue.generated(False)
        return locations.TrackedValue.generated(not original_result)

    def visit_or_expression(self, node, value):
        matched = self.visit(node['children'][0], value)
        if self._is_false(matched.value):
            return self.visit(node['children'][1], value)
        return matched

    def visit_and_expression(self, node, value):
        matched = self.visit(node['children'][0], value)
        if self._is_false(matched.value):
            return matched
        return self.visit(node['children'][1], value)

    def visit_expref(self, node, value):
        return locations.TrackingExpression(node['children'][0], self)

    def visit_key_val_pair(self, node, value):
        return self.visit(node['children'][0], value)

    def visit_multi_select_list(self, node, value):
        if value.value is None:
            return locations.TrackedValue.generated(None)
        children = [self.visit(child, value) for child in node['children']]
        return self._synthetic([child.value for child in children], children)

    def visit_multi_select_dict(self, node, value):
        if value.value is None:
            return locations.TrackedValue.generated(None)
        children = {}
        for child in node['children']:
            children[child['value']] = self.visit(
                child['children'][0], value)
        result = self._dict_cls()
        for key, child in children.items():
            result[key] = child.value
        return self._synthetic(result, children)

    def visit_projection(self, node, value):
        base = self.visit(node['children'][0], value)
        if not isinstance(base.value, list):
            return locations.TrackedValue.generated(None)
        children = []
        for element in self._children(base):
            current = self.visit(node['children'][1], element)
            if current.value is not None:
                children.append(current)
        return self._synthetic(
            [child.value for child in children], children)

    def visit_value_projection(self, node, value):
        base = self.visit(node['children'][0], value)
        if not isinstance(base.value, dict):
            return locations.TrackedValue.generated(None)
        children = []
        for key, element in self._children(base).items():
            current = self.visit(node['children'][1], element)
            if current.value is not None:
                children.append(current)
        return self._synthetic(
            [child.value for child in children], children)

    def visit_filter_projection(self, node, value):
        base = self.visit(node['children'][0], value)
        if not isinstance(base.value, list):
            return locations.TrackedValue.generated(None)
        comparator_node = node['children'][2]
        children = []
        for element in self._children(base):
            if self._is_true(self.visit(comparator_node, element).value):
                current = self.visit(node['children'][1], element)
                if current.value is not None:
                    children.append(current)
        return self._synthetic(
            [child.value for child in children], children)

    def visit_flatten(self, node, value):
        base = self.visit(node['children'][0], value)
        if not isinstance(base.value, list):
            return locations.TrackedValue.generated(None)
        children = []
        for element in self._children(base):
            if isinstance(element.value, list):
                children.extend(self._children(element))
            else:
                children.append(element)
        return self._synthetic(
            [child.value for child in children], children)

    def visit_function_expression(self, node, value):
        resolved_args = []
        for child in node['children']:
            resolved_args.append(self.visit(child, value))
        name = node['value']
        if name == 'map' and len(resolved_args) == 2:
            result = self._call_map(node, resolved_args)
        elif name == 'reverse' and len(resolved_args) == 1:
            result = self._call_reverse(node, resolved_args)
        elif name == 'merge':
            result = self._call_merge(node, resolved_args)
        elif name == 'not_null':
            result = self._call_not_null(node, resolved_args)
        else:
            result = self._call_regular(node, resolved_args)
        return result

    def _validate(self, node, resolved_args, context):
        spec = self._functions.FUNCTION_TABLE.get(node['value'])
        if spec is None:
            self._functions.call_function(
                node['value'], [], context=context)
            return
        raw_args = [self._unwrap(argument) for argument in resolved_args]
        try:
            self._functions._validate_arguments(
                raw_args, spec['signature'], node['value'], context=context)
        except exceptions.JMESPathTypeError as error:
            if error.location is None:
                error.set_location(
                    self._fallback_location(
                        node, resolved_args, context, error))
            raise

    def _call_map(self, node, resolved_args):
        expref = resolved_args[0]
        argument = resolved_args[1]
        context = self._make_context(node, resolved_args)
        self._validate(node, resolved_args, context)
        if not isinstance(expref, locations.TrackingExpression):
            return self._call_regular(node, resolved_args)
        children = []
        for element in self._children(argument):
            children.append(self.visit(expref.expression, element))
        return self._synthetic(
            [child.value for child in children], children)

    def _call_reverse(self, node, resolved_args):
        argument = resolved_args[0]
        context = self._make_context(node, resolved_args)
        self._validate(node, resolved_args, context)
        if isinstance(argument.value, string_type):
            return locations.TrackedValue.generated(argument.value[::-1])
        children = list(reversed(self._children(argument)))
        return self._synthetic(
            [child.value for child in children], children)

    def _call_merge(self, node, resolved_args):
        context = self._make_context(node, resolved_args)
        self._validate(node, resolved_args, context)
        children = {}
        for argument in resolved_args:
            if not isinstance(argument.value, dict):
                # Preserve the built-in function behavior for the
                # variadic ``None`` argument case.
                return locations.TrackedValue.generated(
                    self._functions._func_merge(
                        *[self._unwrap(a) for a in resolved_args]))
            for key, child in self._children(argument).items():
                children[key] = child
        result = self._dict_cls()
        for key, child in children.items():
            result[key] = child.value
        return self._synthetic(result, children)

    def _call_not_null(self, node, resolved_args):
        context = self._make_context(node, resolved_args)
        self._validate(node, resolved_args, context)
        for argument in resolved_args:
            if argument.value is not None:
                return argument
        return locations.TrackedValue.generated(None)

    def _call_regular(self, node, resolved_args):
        raw_args = [self._unwrap(argument) for argument in resolved_args]
        context = self._make_context(node, resolved_args)
        self._register_elements(resolved_args)
        for index, argument in enumerate(resolved_args):
            if isinstance(argument, locations.TrackingExpression):
                argument._set_error_location = (
                    lambda error, index=index, argument=argument:
                    self._expref_error_info(
                        context, index, argument, error))
        try:
            result = self._functions.call_function(
                node['value'], raw_args, context=context)
        except exceptions.JMESPathTypeError as error:
            if error.location is None:
                argument_index = None
                for index, argument in enumerate(resolved_args):
                    if isinstance(argument, locations.TrackingExpression):
                        argument_index = index
                error.set_location(
                    self._fallback_location(
                        node, resolved_args, context, error,
                        argument_index=argument_index))
            raise
        finally:
            self._element_origins.clear()
        return locations.TrackedValue.generated(result)

    def _expref_error_info(self, context, argument_index, argument, error):
        info = context(error.function_name, argument_index, None, error)
        for key in ('data_pointer', 'pointer', 'source', 'source_range',
                    'literal_range'):
            info.pop(key, None)
        tracked = argument.last_tracked
        if tracked is not None:
            if tracked.location.source_range is not None:
                info['source_range'] = tracked.location.source_range
                info['literal_range'] = tracked.location.source_range
                info['source'] = tracked.location.source_range
            elif tracked.location.pointer is not None:
                pointer = tracked.location.pointer
                info['data_pointer'] = pointer
                info['pointer'] = pointer
                info['source'] = pointer
        if error.element_index is not None and error.element_index > 0:
            info['element_index'] = error.element_index
        return locations.normalize_location(info)

    def _register_elements(self, resolved_args):
        self._element_origins.clear()
        for argument in resolved_args:
            if not isinstance(argument, locations.TrackedValue):
                continue
            if not isinstance(argument.value, list):
                continue
            for element in self._children(argument):
                self._element_origins[id(element.value)] = element

    def _fallback_location(self, node, resolved_args, context, error,
                           argument_index=None):
        # Some built-in functions (``sort_by``, for example) raise type
        # errors from inside their implementation rather than from the
        # signature check.  Use the expref result that was actually read
        # during this evaluation to point at the failing value.
        for index, argument in enumerate(resolved_args):
            if not isinstance(argument, locations.TrackingExpression):
                continue
            tracked = argument.last_tracked
            if tracked is None:
                continue
            if argument_index is None:
                argument_index = index
            info = context(error.function_name, index, None, error)
            info.pop('data_pointer', None)
            info.pop('pointer', None)
            info.pop('source', None)
            info.pop('source_range', None)
            info.pop('literal_range', None)
            if tracked.location.source_range is not None:
                info['source_range'] = tracked.location.source_range
                info['literal_range'] = tracked.location.source_range
                info['source'] = tracked.location.source_range
            elif tracked.location.pointer is not None:
                info['data_pointer'] = tracked.location.pointer
                info['pointer'] = tracked.location.pointer
                info['source'] = tracked.location.pointer
            return locations.normalize_location(info)
        return locations.normalize_location(
            context(error.function_name, argument_index, None, error))

    def _make_context(self, node, resolved_args):
        call_range = self._source_range(node)
        children = node['children']

        def context(function_name, argument_index, element_index, error):
            info = locations.LocationInfo()
            info['function_name'] = function_name
            if call_range is not None:
                info['call_range'] = call_range
                info['function_range'] = call_range
            if argument_index is not None and argument_index < len(children):
                argument_range = self._source_range(children[argument_index])
                if argument_range is not None:
                    info['argument_range'] = argument_range
                    info['argument'] = argument_range
                info['argument_index'] = argument_index
            if element_index is not None:
                info['element_index'] = element_index
            origin = None
            if argument_index is not None and argument_index < len(resolved_args):
                origin = resolved_args[argument_index]
                if isinstance(origin, locations.TrackingExpression):
                    origin = origin.last_tracked
                if element_index is not None and origin is not None:
                    element_origin = origin.child_at(element_index)
                    if element_origin is not None:
                        origin = element_origin
            if origin is not None:
                source_range = origin.location.source_range
                pointer = origin.location.pointer
            else:
                source_range = None
                pointer = None
            if source_range is not None:
                info['source_range'] = source_range
                info['literal_range'] = source_range
            if pointer is not None:
                info['data_pointer'] = pointer
                info['pointer'] = pointer
                info['source'] = pointer
            elif source_range is not None:
                info['source'] = source_range
            return locations.normalize_location(info)
        return context

    def _is_true(self, value):
        if isinstance(value, locations.TrackedValue):
            value = value.value
        return super(TrackingInterpreter, self)._is_true(value)

    def _is_false(self, value):
        if isinstance(value, locations.TrackedValue):
            value = value.value
        return super(TrackingInterpreter, self)._is_false(value)



class GraphvizVisitor(Visitor):
    def __init__(self):
        super(GraphvizVisitor, self).__init__()
        self._lines = []
        self._count = 1

    def visit(self, node, *args, **kwargs):
        self._lines.append('digraph AST {')
        current = '%s%s' % (node['type'], self._count)
        self._count += 1
        self._visit(node, current)
        self._lines.append('}')
        return '\n'.join(self._lines)

    def _visit(self, node, current):
        self._lines.append('%s [label="%s(%s)"]' % (
            current, node['type'], node.get('value', '')))
        for child in node.get('children', []):
            child_name = '%s%s' % (child['type'], self._count)
            self._count += 1
            self._lines.append('  %s -> %s' % (current, child_name))
            self._visit(child, child_name)
