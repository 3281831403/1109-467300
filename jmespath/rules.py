"""Serializable rule packages for deferred JMESPath evaluation.

A rule package stores a compiled JMESPath expression together with the
values bound to the ``$name`` variables referenced by that expression and
an identifier for the function configuration to use when the package is
eventually evaluated.  Packages contain no data and no Python function
objects, so they can be written to a queue as JSON and evaluated later,
possibly in another process.

The expression stored in a package is generally an expression reference
(an expression prefixed with ``&``).  A reference can be used wherever an
expref is accepted, for example as the first argument to ``map()``.
"""
import json as _json

from jmespath import parser
from jmespath import visitor


# Keys accepted when loading a package written by an older or alternative
# producer.  ``to_dict()`` always emits the canonical names.
_EXPRESSION_KEYS = ('expression', 'expr', 'source')
_PARAMETER_KEYS = ('parameters', 'variables', 'params', 'bindings')
_FUNCTION_CONFIG_KEYS = (
    'function_config', 'function_config_id', 'function_configuration',
    'function_configuration_id', 'config',
)
_PACKAGE_TYPE_MARKERS = ('rule', 'rule_package', 'jmespath.rule')

_KEY_ALIASES = {
    'expr': 'expression',
    'source': 'expression',
    'variables': 'parameters',
    'params': 'parameters',
    'bindings': 'parameters',
    'function_config_id': 'function_config',
    'function_configuration': 'function_config',
    'function_configuration_id': 'function_config',
    'config': 'function_config',
}


def _first_key(mapping, keys):
    for key in keys:
        if key in mapping:
            return mapping[key]
    return None


def _contains_any(mapping, keys):
    return any(key in mapping for key in keys)


def _looks_like_package(value):
    if not isinstance(value, dict):
        return False
    marker = value.get('type')
    if marker in _PACKAGE_TYPE_MARKERS:
        return True
    expression = value.get('expression')
    if not isinstance(expression, str):
        return False
    # Only an expression reference can be queued as a rule; requiring the
    # leading ``&`` also keeps ordinary row data from being mistaken for a
    # package when it happens to contain "expression" and "parameters".
    if not expression.lstrip().startswith('&'):
        return False
    return (
        _contains_any(value, _FUNCTION_CONFIG_KEYS) or
        _contains_any(value, _PARAMETER_KEYS)
    )


def _decode_package(value):
    if not isinstance(value, (str, bytes, bytearray)):
        return None
    if isinstance(value, (bytes, bytearray)):
        value = value.decode('utf-8')
    stripped = value.lstrip()
    if not stripped.startswith('{'):
        return None
    try:
        data = _json.loads(value)
    except ValueError:
        return None
    return data if _looks_like_package(data) else None


def _serialize_value(value):
    if isinstance(value, RulePackage):
        return value.to_dict()
    if isinstance(value, dict):
        return {key: _serialize_value(item)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize_value(item) for item in value]
    return value


def _deserialize_value(value):
    if isinstance(value, RulePackage):
        return value
    if _looks_like_package(value):
        return RulePackage.from_dict(value)
    decoded = _decode_package(value)
    if decoded is not None:
        return RulePackage.from_dict(decoded)
    if isinstance(value, dict):
        return {key: _deserialize_value(item)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_deserialize_value(item) for item in value]
    return value


def coerce_rule_package(value):
    """Return *value* as a :class:`RulePackage`, if it represents one."""
    if isinstance(value, RulePackage):
        return value
    if _looks_like_package(value):
        return RulePackage.from_dict(value)
    decoded = _decode_package(value)
    if decoded is not None:
        return RulePackage.from_dict(decoded)
    return None


class RulePackage(dict):
    """A compiled expression plus its bindings and function configuration.

    The package is a ``dict`` subclass and can therefore be passed directly
    to ``json.dumps()``.  Use :meth:`to_json` or :func:`dumps` when nested
    packages need to be converted to plain dictionaries, and
    :meth:`from_dict`, :meth:`from_json`, or :func:`loads` to restore one.

    Bound parameters may themselves be :class:`RulePackage` instances; those
    nested references are restored when the package is loaded.
    """

    def __init__(self, expression=None, parameters=None,
                 function_config=None, parsed=None, **parameters_kwargs):
        if isinstance(expression, RulePackage):
            source = expression
            expression = source.expression
            merged = dict(source.parameters)
            if parameters:
                merged.update(parameters)
            parameters = merged
            if function_config is None:
                function_config = source.function_config
            parsed = parsed or source._parsed_result
        elif isinstance(expression, dict) and _looks_like_package(expression):
            source = RulePackage.from_dict(expression)
            expression = source.expression
            merged = dict(source.parameters)
            if parameters:
                merged.update(parameters)
            parameters = merged
            if function_config is None:
                function_config = source.function_config
            parsed = parsed or source._parsed_result

        if parameters is None:
            parameters = {}
        else:
            parameters = dict(parameters)
        if parameters_kwargs:
            parameters.update(parameters_kwargs)

        if isinstance(expression, parser.ParsedResult):
            parsed = expression
            source_expression = expression.expression
        elif isinstance(expression, str):
            source_expression = expression
            if parsed is None:
                parsed = parser.Parser().parse(expression)
        else:
            raise TypeError(
                'expression must be a string or ParsedResult')
        if not isinstance(parsed, parser.ParsedResult):
            raise TypeError('parsed must be a ParsedResult')

        super(RulePackage, self).__init__({
            'expression': source_expression,
            'parameters': parameters,
            'function_config': function_config,
        })
        self._parsed_result = parsed
        self._expression_node = self._unwrap_expression(parsed.parsed)

    @staticmethod
    def _unwrap_expression(node):
        # Packages normally hold an expref.  When used as an expref the
        # value passed to map() is the expression inside the expref.
        if node.get('type') == 'expref':
            return node['children'][0]
        return node

    def __getitem__(self, key):
        try:
            return super(RulePackage, self).__getitem__(key)
        except KeyError:
            canonical = _KEY_ALIASES.get(key)
            if canonical is not None:
                return super(RulePackage, self).__getitem__(canonical)
            raise

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    @property
    def expression(self):
        return self['expression']

    @property
    def parameters(self):
        return self['parameters']

    @property
    def variables(self):
        return self['parameters']

    @property
    def bindings(self):
        return self['parameters']

    @property
    def function_config(self):
        return self['function_config']

    @property
    def function_config_id(self):
        return self['function_config']

    @property
    def variables_binding(self):
        return self['parameters']

    @property
    def bindings_dict(self):
        return self['parameters']

    @property
    def config(self):
        return self['function_config']

    @property
    def expr(self):
        return self['expression']

    @property
    def rule(self):
        # The loaded package itself is the outer expression reference.
        return self

    @property
    def parsed(self):
        return self._parsed_result

    @property
    def expression_node(self):
        return self._expression_node

    def to_dict(self):
        """Return a plain-dict, JSON-ready representation."""
        return {
            'expression': self.expression,
            'parameters': _serialize_value(dict(self.parameters)),
            'function_config': self.function_config,
        }

    as_dict = to_dict

    def to_json(self, **kwargs):
        return _json.dumps(self.to_dict(), **kwargs)

    dumps = to_json
    serialize = to_json
    json = to_json

    def pack(self):
        """Return this package (which is already JSON serializable)."""
        return self

    def wrap(self):
        """Return an expref package for this already-bound expression.

        The returned package has no extra parameters and can be bound to
        one function configuration, which makes it usable as an expref.
        """
        return RulePackage(
            self.expression, {}, self.function_config,
            parsed=self._parsed_result)

    def bind(self, *args, **kwargs):
        """Return a new package with additional bound parameters."""
        merged = dict(self.parameters)
        function_config = self.function_config
        explicit_config = kwargs.pop('function_config', None)
        if explicit_config is not None:
            function_config = explicit_config
        else:
            for alias in _FUNCTION_CONFIG_KEYS[1:]:
                if alias in kwargs:
                    function_config = kwargs.pop(alias)
                    break
        explicit = kwargs.pop('parameters', None)
        if explicit is None:
            explicit = kwargs.pop('variables', None)
        if explicit is None:
            explicit = kwargs.pop('params', None)
        if explicit is None:
            explicit = kwargs.pop('bindings', None)
        if explicit is not None:
            merged.update(explicit)
        if args:
            positional = list(args)
            if isinstance(positional[0], dict):
                merged.update(positional.pop(0))
            elif isinstance(positional[0], str):
                function_config = positional.pop(0)
            else:
                raise TypeError(
                    'bind() positional argument must be a dict or '
                    'function configuration identifier')
            if positional:
                if len(positional) > 1:
                    raise TypeError(
                        'bind() accepts at most two positional arguments')
                function_config = positional[0]
        merged.update(kwargs)
        return RulePackage(
            self.expression, _deserialize_value(merged),
            function_config, parsed=self._parsed_result)

    def as_expression(self, options=None):
        """Create a runtime expref bound to *options*.

        The function configuration is resolved lazily, when the expression
        eventually calls a function.
        """
        if options is None:
            options = visitor.Options()
        interpreter = visitor.TreeInterpreter(
            options,
            function_config=self.function_config,
            variables=dict(self.parameters),
        )
        return visitor._Expression(self._expression_node, interpreter)

    def search(self, value, options=None):
        expression = self.as_expression(options)
        return expression.visit(expression.expression, value)

    evaluate = search

    def unpack(self):
        """Return ``(expression, parameters, function_config)``."""
        return self.expression, dict(self.parameters), self.function_config

    def __call__(self, value, options=None):
        return self.search(value, options)

    def __repr__(self):
        return 'RulePackage(%r)' % (self.to_dict(),)

    @classmethod
    def from_dict(cls, data):
        if isinstance(data, RulePackage):
            return data
        if not isinstance(data, dict):
            raise TypeError('a rule package must be a dict')
        source = _first_key(data, _EXPRESSION_KEYS)
        if source is None:
            raise ValueError('rule package has no expression')
        parameters = _first_key(data, _PARAMETER_KEYS)
        if parameters is None:
            parameters = {}
        config = _first_key(data, _FUNCTION_CONFIG_KEYS)
        return cls(source, _deserialize_value(parameters), config)

    @classmethod
    def from_json(cls, data):
        if isinstance(data, (str, bytes, bytearray)):
            data = _json.loads(data)
        if not isinstance(data, dict):
            raise TypeError('a rule package must decode to a dict')
        return cls.from_dict(data)

    loads = from_json


def bind(expression, *args, **kwargs):
    """Bind parameters to a compiled expression and return a package.

    ``expression`` can be a compiled result, a package, or an expression
    string.  Keyword arguments are bound as ``$name`` variables.  Use the
    ``function_config`` keyword (or one of its aliases) for the function
    configuration identifier.
    """
    if isinstance(expression, RulePackage):
        return expression.bind(*args, **kwargs)
    if isinstance(expression, str):
        expression = parser.Parser().parse(expression)
    elif not isinstance(expression, parser.ParsedResult):
        raise TypeError(
            'expression must be a string, ParsedResult, or RulePackage')

    parameters = {}
    function_config = kwargs.pop('function_config', None)
    if function_config is None:
        for alias in _FUNCTION_CONFIG_KEYS[1:]:
            if alias in kwargs:
                function_config = kwargs.pop(alias)
                break

    if args:
        positional = list(args)
        if len(positional) > 2:
            raise TypeError('bind() accepts at most two positional arguments')
        first = positional.pop(0)
        if isinstance(first, dict):
            parameters.update(first)
        elif isinstance(first, str) and function_config is None:
            function_config = first
        else:
            raise TypeError(
                'bind() first positional argument must be a dict or '
                'function configuration identifier')
        if positional:
            function_config = positional.pop(0)

    explicit = kwargs.pop('parameters', None)
    if explicit is None:
        explicit = kwargs.pop('variables', None)
    if explicit is None:
        explicit = kwargs.pop('params', None)
    if explicit is None:
        explicit = kwargs.pop('bindings', None)
    if explicit is not None:
        parameters.update(explicit)
    parameters.update(kwargs)
    return RulePackage(
        expression, _deserialize_value(parameters), function_config)


package = bind
pack = bind
rule_package = bind
to_package = bind


def dumps(rule, **kwargs):
    """Serialize a package (or package dictionary) to JSON."""
    if not isinstance(rule, RulePackage):
        rule = RulePackage.from_dict(rule)
    return rule.to_json(**kwargs)


def loads(data):
    """Read a JSON string or decoded dictionary into a RulePackage."""
    if isinstance(data, RulePackage):
        return data
    if isinstance(data, (str, bytes, bytearray)):
        data = _json.loads(data)
    return RulePackage.from_dict(data)


load = loads
from_json = loads


def from_dict(data):
    return RulePackage.from_dict(data)


def to_dict(rule):
    if not isinstance(rule, RulePackage):
        rule = RulePackage.from_dict(rule)
    return rule.to_dict()


def to_json(rule, **kwargs):
    return dumps(rule, **kwargs)


def serialize(rule, **kwargs):
    return dumps(rule, **kwargs)


def deserialize(data):
    return loads(data)


class Rule(RulePackage):
    """Alias of :class:`RulePackage` for callers that prefer ``Rule``."""
    pass


RulePack = RulePackage
BundledRule = RulePackage
CompiledRule = RulePackage
ExpressionPackage = RulePackage
