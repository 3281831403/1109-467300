from collections import OrderedDict
from contextlib import contextmanager
from decimal import Decimal
import re

from .exceptions import JsonSchemaValueException, JsonSchemaValuesException, JsonSchemaDefinitionException
from .indent import indent
from .ref_resolver import RefResolver
from .strategy import (
    BUILTIN_STRATEGIES,
    JsonSchemaPatternAborted,
    JsonSchemaSearchBudgetExceeded,
    SearchBudget,
    check_pattern_support,
    get_strategy,
    normalize_max_searches,
    search_pattern,
)

# Both mean "this subschema did not match": a subschema behind a $ref becomes its own
# function, which reports through JsonSchemaValuesException while errors are collected.
VALIDATION_EXCEPTIONS = '(JsonSchemaValueException, JsonSchemaValuesException)'


def enforce_list(variable):
    if isinstance(variable, list):
        return variable
    return [variable]


# pylint: disable=too-many-instance-attributes,too-many-public-methods
class CodeGenerator:
    """
    This class is not supposed to be used directly. Anything
    inside of this class can be changed without noticing.

    This class generates code of validation function from JSON
    schema object as string. Example:

    .. code-block:: python

        CodeGenerator(json_schema_definition).func_code
    """

    INDENT = 4  # spaces

    def __init__(self, definition, resolver=None, detailed_exceptions=True, fast_fail=True,
                 strategy=None, max_searches=None):
        self._code = []
        self._compile_regexps = {}
        self._custom_formats = {}
        self._detailed_exceptions = detailed_exceptions
        self._fast_fail = fast_fail
        self._strategy = get_strategy(strategy)
        self._max_searches = normalize_max_searches(max_searches)
        if self._strategy is None and max_searches is not None:
            raise ValueError('max_searches requires a matching strategy')
        self._strategy_patterns = {}
        self._search_count = 0
        self._strategy_checked = False

        # Any extra library should be here to be imported only once.
        # Lines are imports to be printed in the file and objects
        # key-value pair to pass to compile function directly.
        self._extra_imports_lines = [
            "from decimal import Decimal",
        ]
        self._extra_imports_objects = {
            "Decimal": Decimal,
        }

        self._variables = {}
        self._scope_stack = []
        self._scope_counter = 0
        self._last_closed_scope = None
        self._indent = 0
        self._indent_last_line = None
        self._variable = None
        self._variable_name = None
        self._root_definition = definition
        self._definition = None

        # map schema URIs to validation function names for functions
        # that are not yet generated, but need to be generated
        self._needed_validation_functions = {}
        # validation function names that are already done
        self._validation_functions_done = set()

        if resolver is None:
            resolver = RefResolver.from_schema(definition, store={})
        self._resolver = resolver

        # add main function to `self._needed_validation_functions`
        self._needed_validation_functions[self._resolver.get_uri()] = self._resolver.get_scope_name()

        self._json_keywords_to_function = OrderedDict()

    @property
    def func_code(self):
        """
        Returns generated code of whole validation function as string.
        """
        self._generate_func_code()

        return '\n'.join(self._code)

    @property
    def global_state(self):
        """
        Returns global variables for generating function from ``func_code``. Includes
        compiled regular expressions and imports, so it does not have to do it every
        time when validation function is called.
        """
        self._generate_func_code()

        state = dict(
            **self._extra_imports_objects,
            REGEX_PATTERNS=self._compile_regexps,
            re=re,
            JsonSchemaValueException=JsonSchemaValueException,
            JsonSchemaValuesException=JsonSchemaValuesException,
        )
        if self._strategy is not None:
            state.update(
                MATCH_STRATEGY=self._strategy,
                STRATEGY_NAME=self._strategy.name,
                MAX_SEARCHES=self._max_searches,
                STRATEGY_PATTERNS=self._strategy_patterns,
                SearchBudget=SearchBudget,
                JsonSchemaPatternAborted=JsonSchemaPatternAborted,
                JsonSchemaSearchBudgetExceeded=JsonSchemaSearchBudgetExceeded,
                search_pattern=search_pattern,
            )
        return state

    @property
    def global_state_code(self):
        """
        Returns global variables for generating function from ``func_code`` as code.
        Includes compiled regular expressions and imports.
        """
        self._generate_func_code()

        lines = list(self._extra_imports_lines)
        if self._strategy is None:
            if self._compile_regexps:
                lines.append('import re')
            lines.append('from fastjsonschema import JsonSchemaValueException, JsonSchemaValuesException')
            lines.append('')
            lines.append('')
            if self._compile_regexps:
                lines.append('REGEX_PATTERNS = ' + serialize_regexes(self._compile_regexps))
                lines.append('')
            return '\n'.join(lines)

        if self._compile_regexps:
            lines.append('import re')
        lines.append('from fastjsonschema import JsonSchemaValueException, JsonSchemaValuesException')
        lines.append('from fastjsonschema.strategy import (')
        lines.append('    JsonSchemaPatternAborted,')
        lines.append('    JsonSchemaSearchBudgetExceeded,')
        lines.append('    SearchBudget,')
        lines.append('    get_strategy,')
        lines.append('    search_pattern,')
        lines.append(')')
        lines.append('')
        lines.append('')
        if self._compile_regexps:
            lines.append('REGEX_PATTERNS = ' + serialize_regexes(self._compile_regexps))
            lines.append('')
        lines.append('MATCH_STRATEGY = ' + self._strategy_repr())
        lines.append('STRATEGY_NAME = ' + repr(self._strategy.name))
        lines.append('MAX_SEARCHES = ' + repr(self._max_searches))
        lines.append('STRATEGY_PATTERNS = ' + serialize_strategy_patterns(self._strategy_patterns))
        lines.append('')
        return '\n'.join(lines)

    def _strategy_repr(self):
        if self._strategy.name in BUILTIN_STRATEGIES and BUILTIN_STRATEGIES[self._strategy.name] is self._strategy:
            return 'get_strategy({!r})'.format(self._strategy.name)
        raise JsonSchemaDefinitionException(
            'compile_to_code can only serialize a built-in matching strategy; '
            "{!r} must be used with compile()".format(self._strategy.name),
        )


    def _generate_func_code(self):
        if not self._code:
            self.generate_func_code()

    def generate_func_code(self):
        """
        Creates base code of validation function and calls helper
        for creating code by definition.
        """
        self.l('NoneType = type(None)')
        if self._strategy is not None:
            self._check_strategy_support()
        # Generate parts that are referenced and not yet generated
        while self._needed_validation_functions:
            # During generation of validation function, could be needed to generate
            # new one that is added again to `_needed_validation_functions`.
            # Therefore usage of while instead of for loop.
            uri, name = self._needed_validation_functions.popitem()
            self.generate_validation_function(uri, name)

    def generate_validation_function(self, uri, name):
        """
        Generate validation function for given uri with given name
        """
        self._validation_functions_done.add(uri)
        self.l('')
        with self._resolver.resolving(uri) as definition:
            signature = 'def {}(data, custom_formats={{}}, name_prefix=None'
            if self._strategy is not None:
                signature += ', search_budget=None'
            signature += '):'
            with self.l(signature, name):
                if not self._fast_fail:
                    self.l('errors = []')
                if self._strategy is not None:
                    # Every external call starts with a full allowance.  Referenced
                    # functions receive the caller's budget so one batch shares it.
                    with self.l('if search_budget is None:'):
                        self.l('search_budget = SearchBudget(MAX_SEARCHES)')
                self.generate_func_code_block(definition, 'data', 'data', clear_variables=True)
                if not self._fast_fail:
                    self.l('if errors: raise JsonSchemaValuesException(errors)')
                self.l('return data')

    def _check_strategy_support(self):
        """
        Reject patterns the selected strategy cannot handle, reporting each rule
        at its JSON pointer, before any validation code is generated.
        """
        if self._strategy is None or self._strategy_checked:
            return
        self._strategy_checked = True
        self._walk_strategy_patterns(self._root_definition, '#')

    def _walk_strategy_patterns(self, node, pointer):
        if isinstance(node, list):
            for index, item in enumerate(node):
                self._walk_strategy_patterns(item, '{}/{}'.format(pointer, index))
            return
        if not isinstance(node, dict):
            return
        pattern = node.get('pattern')
        if isinstance(pattern, str):
            where = pointer + '/pattern'
            check_pattern_support(self._strategy, pattern, 'pattern', where)
            if pattern not in self._strategy_patterns:
                self._strategy_patterns[pattern] = self._strategy.compile(pattern, 'pattern')
        pattern_properties = node.get('patternProperties')
        if isinstance(pattern_properties, dict):
            for key_pattern in pattern_properties:
                if not isinstance(key_pattern, str):
                    continue
                where = pointer + '/patternProperties/' + _escape_pointer_token(key_pattern)
                check_pattern_support(self._strategy, key_pattern, 'patternProperties', where)
                if key_pattern not in self._strategy_patterns:
                    self._strategy_patterns[key_pattern] = self._strategy.compile(key_pattern, 'patternProperties')
        for key, item in node.items():
            if isinstance(item, (dict, list)) and key not in ('default', 'enum', 'const', 'examples'):
                self._walk_strategy_patterns(item, pointer + '/' + _escape_pointer_token(key))

    def _strategy_pattern(self, pattern):
        """
        Return the strategy-compiled pattern, registering it on first use.

        The upfront walk covers the schema document, but a pattern reached only
        through a remote ``$ref`` is registered lazily here.  ``strategy.py`` is
        imported by the generated code, so a separately generated file can use
        either kind of pattern without rebuilding the strategy.
        """
        compiled = self._strategy_patterns.get(pattern)
        if compiled is None:
            compiled = self._strategy.compile(pattern, 'pattern')
            self._strategy_patterns[pattern] = compiled
        return compiled

    def generate_func_code_block(self, definition, variable, variable_name, clear_variables=False):
        """
        Creates validation rules for current definition.

        Returns the number of validation rules generated as code.
        """
        backup = self._definition, self._variable, self._variable_name
        self._definition, self._variable, self._variable_name = definition, variable, variable_name
        if clear_variables:
            backup_variables = self._variables
            self._variables = {}

        count = self._generate_func_code_block(definition)

        self._definition, self._variable, self._variable_name = backup
        if clear_variables:
            self._variables = backup_variables

        return count

    @contextmanager
    def trial_validation(self):
        """
        Subschemas of anyOf, oneOf, not, if, contains and propertyNames are only tried out.
        Their failure is control flow for the surrounding ``try``, not an error to report,
        so they have to raise even when ``fast_fail`` is off.
        """
        fast_fail, self._fast_fail = self._fast_fail, True
        try:
            yield
        finally:
            self._fast_fail = fast_fail

    def _generate_func_code_block(self, definition):
        if not isinstance(definition, dict):
            raise JsonSchemaDefinitionException("definition must be an object")
        if '$ref' in definition:
            # needed because ref overrides any sibling keywords
            return self.generate_ref()
        return self.run_generate_functions(definition)

    def run_generate_functions(self, definition):
        """Returns the number of generate functions that were executed."""
        count = 0
        for key, func in self._json_keywords_to_function.items():
            if key in definition:
                func()
                count += 1
        return count

    def generate_ref(self):
        """
        Ref can be link to remote or local definition.

        .. code-block:: python

            {'$ref': 'http://json-schema.org/draft-04/schema#'}
            {
                'properties': {
                    'foo': {'type': 'integer'},
                    'bar': {'$ref': '#/properties/foo'}
                }
            }
        """
        with self._resolver.in_scope(self._definition['$ref']):
            name = self._resolver.get_scope_name()
            uri = self._resolver.get_uri()
            if uri not in self._validation_functions_done:
                self._needed_validation_functions[uri] = name
            # call validation function
            assert self._variable_name.startswith("data")
            path = self._variable_name[4:]
            name_arg = '(name_prefix or "data") + "{}"'.format(path)
            if '{' in name_arg or '}' in name_arg:
                name_arg = name_arg + '.format(**locals())'
            if self._strategy is not None:
                name_arg = name_arg + ', search_budget'
            if self._fast_fail:
                self.l('{}({variable}, custom_formats, {name_arg})', name, name_arg=name_arg)
            else:
                # The referenced function collects into its own list, so merge it into ours
                # instead of letting it abort the validation of the rest of the document.
                with self.l('try:', optimize=False):
                    self.l('{}({variable}, custom_formats, {name_arg})', name, name_arg=name_arg)
                with self.l('except JsonSchemaValuesException as e:'):
                    self.l('errors.extend(e.errors)')


    # pylint: disable=invalid-name
    @indent
    def l(self, line, *args, **kwds):
        """
        Short-cut of line. Used for inserting line. It's formated with parameters
        ``variable``, ``variable_name`` (as ``name`` for short-cut), all keys from
        current JSON schema ``definition`` and also passed arguments in ``args``
        and named ``kwds``.

        .. code-block:: python

            self.l('if {variable} not in {enum}: raise JsonSchemaValueException("Wrong!")')

        When you want to indent block, use it as context manager. For example:

        .. code-block:: python

            with self.l('if {variable} not in {enum}:'):
                self.l('raise JsonSchemaValueException("Wrong!")')
        """
        spaces = ' ' * self.INDENT * self._indent

        name = self._variable_name
        if name:
            # Add name_prefix to the name when it is being outputted.
            assert name.startswith('data')
            name = '" + (name_prefix or "data") + "' + name[4:]
            if '{' in name or '}' in name:
                name = name + '".format(**locals()) + "'

        context = dict(
            self._definition if self._definition and self._definition is not True else {},
            variable=self._variable,
            name=name,
            **kwds
        )
        line = line.format(*args, **context)
        line = line.replace('\n', '\\n').replace('\r', '\\r')
        self._code.append(spaces + line)
        return line

    def e(self, string):
        """
        Short-cut of escape. Used for inserting user values into a string message.

        .. code-block:: python

            self.l('raise JsonSchemaValueException("Variable: {}")', self.e(variable))
        """
        if isinstance(string, str):
            return string.encode('unicode_escape').decode('ascii').replace('"', '\\"')
        return str(string).replace('"', '\\"')

    def exc(self, msg, *args, append_to_msg=None, rule=None):
        """
        Short-cut for creating raising exception in the code.
        """
        if not self._detailed_exceptions:
            if self._fast_fail:
                self.l('raise JsonSchemaValueException("'+msg+'")', *args)
            else:
                self.l('errors.append(JsonSchemaValueException("'+msg+'"))', *args)
            return

        arg = '"'+msg+'"'
        if append_to_msg:
            arg += ' + (' + append_to_msg + ')'
        # pylint: disable=line-too-long
        msg = (
            'raise JsonSchemaValueException('+arg+', value={variable}, name="{name}", definition={definition}, rule={rule})'
            if self._fast_fail else
            'errors.append(JsonSchemaValueException('+arg+', value={variable}, name="{name}", definition={definition}, rule={rule}))'
        )
        definition = self._expand_refs(self._definition)
        definition_rule = self.e(definition.get(rule) if isinstance(definition, dict) else None)
        self.l(msg, *args, definition=repr_default(definition), rule=repr(rule), definition_rule=definition_rule)

    def _expand_refs(self, definition):
        if isinstance(definition, list):
            return [self._expand_refs(v) for v in definition]
        if not isinstance(definition, dict):
            return definition
        if "$ref" in definition and isinstance(definition["$ref"], str):
            with self._resolver.resolving(definition["$ref"]) as schema:
                return schema
        return {k: self._expand_refs(v) for k, v in definition.items()}

    def _is_variable_in_scope(self, variable_name):
        """
        Whether ``variable_name`` was already defined in a block enclosing the
        current one, and is therefore still bound here. A variable defined in a
        sibling block is not, because that block may not have been entered.
        """
        scope = self._variables.get(variable_name)
        if scope is None:
            return False
        return tuple(self._scope_stack[:len(scope)]) == scope

    def create_variable_with_length(self):
        """
        Append code for creating variable with length of that variable
        (for example length of list or dictionary) with name ``{variable}_len``.
        It can be called several times and always it's done only when that variable
        still does not exists.
        """
        variable_name = '{}_len'.format(self._variable)
        if self._is_variable_in_scope(variable_name):
            return
        self._variables[variable_name] = tuple(self._scope_stack)
        self.l('{variable}_len = len({variable})')

    def create_variable_keys(self):
        """
        Append code for creating variable with keys of that variable (dictionary)
        with a name ``{variable}_keys``. Similar to `create_variable_with_length`.
        """
        variable_name = '{}_keys'.format(self._variable)
        if self._is_variable_in_scope(variable_name):
            return
        self._variables[variable_name] = tuple(self._scope_stack)
        self.l('{variable}_keys = set({variable}.keys())')

    def create_variable_is_list(self):
        """
        Append code for creating variable with bool if it's instance of list
        with a name ``{variable}_is_list``. Similar to `create_variable_with_length`.
        """
        variable_name = '{}_is_list'.format(self._variable)
        if self._is_variable_in_scope(variable_name):
            return
        self._variables[variable_name] = tuple(self._scope_stack)
        self.l('{variable}_is_list = isinstance({variable}, (list, tuple))')

    def create_variable_is_dict(self):
        """
        Append code for creating variable with bool if it's instance of list
        with a name ``{variable}_is_dict``. Similar to `create_variable_with_length`.
        """
        variable_name = '{}_is_dict'.format(self._variable)
        if self._is_variable_in_scope(variable_name):
            return
        self._variables[variable_name] = tuple(self._scope_stack)
        self.l('{variable}_is_dict = isinstance({variable}, dict)')


def serialize_regexes(patterns_dict):
    # Unfortunately using `pprint.pformat` is causing errors
    # specially with big regexes
    regex_patterns = (
        repr(k) + ": " + repr_regex(v)
        for k, v in patterns_dict.items()
    )
    return '{\n    ' + ",\n    ".join(regex_patterns) + "\n}"


def _escape_pointer_token(token):
    return str(token).replace('~', '~0').replace('/', '~1')


def serialize_strategy_patterns(patterns_dict):
    """
    Render strategy-compiled patterns as source for ``compile_to_code``.

    A string (literal strategy) is rendered as a string; a compiled regex is
    rendered with :func:`repr_regex` so flags survive the round trip.
    """
    compiled = (
        repr(k) + ": " + repr_regex(v)
        if isinstance(v, re.Pattern)
        else repr(k) + ": " + repr(v)
        for k, v in patterns_dict.items()
    )
    return '{\n    ' + ",\n    ".join(compiled) + "\n}"



def repr_default(value):
    """
    Like ``repr``, but renders non-finite floats as valid Python source.

    ``repr(float('nan'))`` is ``'nan'``, which is not a name available in the
    generated code, so a schema default of NaN or infinity has to be written
    out as a ``float(...)`` call instead.
    """
    if isinstance(value, float) and (value != value or value in (float('inf'), float('-inf'))):
        return "float({!r})".format(str(value))
    if isinstance(value, list):
        return '[' + ', '.join(repr_default(item) for item in value) + ']'
    if isinstance(value, tuple):
        return '(' + ''.join(repr_default(item) + ', ' for item in value) + ')'
    if isinstance(value, dict):
        return '{' + ', '.join(
            '{}: {}'.format(repr_default(k), repr_default(v)) for k, v in value.items()
        ) + '}'
    return repr(value)


def repr_regex(regex):
    all_flags = ("A", "I", "DEBUG", "L", "M", "S", "X")
    flags = " | ".join(f"re.{f}" for f in all_flags if regex.flags & getattr(re, f))
    flags = ", " + flags if flags else ""
    return "re.compile({!r}{})".format(regex.pattern, flags)
