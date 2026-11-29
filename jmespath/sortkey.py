"""Independent semantics for manifest sort-key configurations.

This module deliberately has no dependency on the JMESPath parser, AST,
visitor, or search APIs.  It parses a small configuration language and
evaluates it directly against plain Python records, which makes it usable as
an oracle for differential regression tests.

A configuration is either a key expression node or an object of the form::

    {"name": "dock-code", "key": <node>}

Key expression nodes are dictionaries with a ``kind`` field:

``field``
    ``{"kind": "field", "name": "scan", "quoted": false}``
``index``
    ``{"kind": "index", "index": 0}``
``path``
    ``{"kind": "path", "steps": [<field>, <index>, ...]}``
``pipe``
    ``{"kind": "pipe", "left": <node>, "right": <node>}``
``not_null``
    ``{"kind": "not_null", "args": [<node>, ...]}``
``literal``
    ``{"kind": "literal", "value": <json value>}``
``current``
    ``{"kind": "current"}``

For convenience, strings are accepted as either field names or raw key
expressions.  Strings containing path/expression syntax are parsed by the
small parser in this module, never by JMESPath.
"""

import json
import re


_IDENTIFIER = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')

_NODE_KEYS = frozenset([
    'kind', 'field', 'quoted_field', 'index', 'path', 'steps', 'pipe',
    'not_null', 'fallback', 'first_non_null', 'literal', 'current', 'raw',
    'expression', 'chain', 'multi_select_list', 'name', 'args', 'values',
    'items', 'base', 'left', 'right', 'value', 'quoted', 'key', 'version',
])


class ConfigError(ValueError):
    """Raised when a sort-key configuration cannot be interpreted."""


class _Tokenizer(object):
    def __init__(self, expression):
        self.expression = expression
        self.position = 0
        self.current = None
        self._advance()

    def _advance(self):
        text = self.expression
        while self.position < len(text) and text[self.position].isspace():
            self.position += 1
        if self.position >= len(text):
            self.current = {'type': 'eof', 'value': '',
                            'start': self.position}
            return
        start = self.position
        char = text[self.position]
        if char in '.[]|(),@':
            self.position += 1
            self.current = {'type': char, 'value': char, 'start': start}
        elif char == '"':
            self.position += 1
            chunk = []
            while self.position < len(text):
                current = text[self.position]
                if current == '\\':
                    chunk.append(current)
                    self.position += 1
                    if self.position < len(text):
                        chunk.append(text[self.position])
                        self.position += 1
                elif current == '"':
                    self.position += 1
                    break
                else:
                    chunk.append(current)
                    self.position += 1
            else:
                raise ConfigError('unterminated quoted field name')
            try:
                value = json.loads('"' + ''.join(chunk) + '"')
            except ValueError:
                raise ConfigError('invalid quoted field name')
            self.current = {'type': 'quoted', 'value': value,
                            'start': start}
        elif char == '`':
            self.position += 1
            chunk = []
            while self.position < len(text):
                current = text[self.position]
                if current == '\\' and self.position + 1 < len(text):
                    chunk.append(current)
                    self.position += 1
                    chunk.append(text[self.position])
                    self.position += 1
                elif current == '`':
                    self.position += 1
                    break
                else:
                    chunk.append(current)
                    self.position += 1
            else:
                raise ConfigError('unterminated literal')
            try:
                value = json.loads(''.join(chunk))
            except ValueError:
                raise ConfigError('invalid literal')
            self.current = {'type': 'literal', 'value': value,
                            'start': start}
        elif char.isdigit() or (char == '-' and
                                self.position + 1 < len(text) and
                                text[self.position + 1].isdigit()):
            self.position += 1
            while (self.position < len(text) and
                   text[self.position].isdigit()):
                self.position += 1
            self.current = {'type': 'number',
                            'value': int(text[start:self.position]),
                            'start': start}
        elif char.isalpha() or char == '_':
            self.position += 1
            while (self.position < len(text) and
                   (text[self.position].isalnum() or
                    text[self.position] == '_')):
                self.position += 1
            self.current = {'type': 'identifier',
                            'value': text[start:self.position],
                            'start': start}
        else:
            raise ConfigError('invalid character %r in key expression' %
                              char)

    def advance(self):
        token = self.current
        self._advance()
        return token

    def peek(self):
        return self.current

    def peek_type(self, offset):
        saved_position = self.position
        saved_current = self.current
        for _ in range(offset):
            self.advance()
        token = self.peek()
        self.position = saved_position
        self.current = saved_current
        return token['type']


class _ExpressionParser(object):
    def __init__(self, expression):
        self.tokenizer = _Tokenizer(expression)

    def parse(self):
        node = self._expression()
        if self.tokenizer.peek()['type'] != 'eof':
            raise ConfigError('unexpected token in key expression')
        return normalize_node(node)

    def _expression(self):
        node = self._primary()
        while self.tokenizer.peek()['type'] == '|':
            self.tokenizer.advance()
            node = {'kind': 'pipe', 'left': node,
                    'right': self._primary()}
        return node

    def _primary(self):
        token = self.tokenizer.peek()
        if token['type'] == '@':
            self.tokenizer.advance()
            node = {'kind': 'current'}
        elif token['type'] == 'literal':
            self.tokenizer.advance()
            node = {'kind': 'literal', 'value': token['value']}
        elif token['type'] == '(':
            self.tokenizer.advance()
            node = self._expression()
            self._expect(')')
        elif token['type'] == 'number':
            self.tokenizer.advance()
            node = {'kind': 'index', 'index': token['value']}
        elif token['type'] == '[':
            self.tokenizer.advance()
            node = self._bracket(node_prefix=None)
        elif token['type'] == 'identifier':
            self.tokenizer.advance()
            if token['value'] == 'not_null' and \
                    self.tokenizer.peek()['type'] == '(':
                node = self._function()
            else:
                node = {'kind': 'field', 'name': token['value'],
                        'quoted': False}
        elif token['type'] == 'quoted':
            self.tokenizer.advance()
            node = {'kind': 'field', 'name': token['value'],
                    'quoted': True}
        else:
            raise ConfigError('expected a key expression')
        return self._postfix(node)

    def _function(self):
        self._expect('(')
        args = []
        if self.tokenizer.peek()['type'] != ')':
            args.append(self._expression())
            while self.tokenizer.peek()['type'] == ',':
                self.tokenizer.advance()
                args.append(self._expression())
        self._expect(')')
        return {'kind': 'not_null', 'args': args}

    def _bracket(self, node_prefix):
        if self.tokenizer.peek()['type'] == 'number' and \
                self.tokenizer.peek_type(1) == ']':
            number = self.tokenizer.advance()
            self._expect(']')
            return {'kind': 'index', 'index': number['value']}
        items = [self._expression()]
        while self.tokenizer.peek()['type'] == ',':
            self.tokenizer.advance()
            items.append(self._expression())
        self._expect(']')
        return {'kind': 'multi_select_list', 'items': items}

    def _postfix(self, node):
        base = None
        steps = []
        if node['kind'] == 'path':
            steps.extend(node['steps'])
        elif node['kind'] in ('field', 'index'):
            steps.append(node)
        elif node['kind'] == 'multi_select_list':
            base = node
        while True:
            token = self.tokenizer.peek()
            if token['type'] == '.':
                self.tokenizer.advance()
                field = self.tokenizer.peek()
                if field['type'] == 'identifier':
                    self.tokenizer.advance()
                    steps.append({'kind': 'field', 'name': field['value'],
                                  'quoted': False})
                elif field['type'] == 'quoted':
                    self.tokenizer.advance()
                    steps.append({'kind': 'field', 'name': field['value'],
                                  'quoted': True})
                else:
                    raise ConfigError('expected field name after "."')
            elif token['type'] == '[':
                self.tokenizer.advance()
                steps.append(self._bracket(node_prefix=None))
            else:
                break
        if base is not None:
            return {'kind': 'chain', 'base': base, 'steps': steps}
        if steps:
            return {'kind': 'path', 'steps': steps}
        return node

    def _expect(self, token_type):
        token = self.tokenizer.peek()
        if token['type'] != token_type:
            raise ConfigError('expected %r in key expression' % token_type)
        self.tokenizer.advance()


def parse_key_expression(expression):
    """Parse a key expression without using JMESPath."""
    return _ExpressionParser(expression).parse()


def _unwrap_sort_expression(expression):
    text = expression.strip()
    prefix = 'sort_by(@, &'
    if text.startswith(prefix) and text.endswith(')'):
        inner = text[len(prefix):-1].strip()
        if inner.startswith('(') and inner.endswith(')'):
            inner = inner[1:-1].strip()
        return inner
    return text


def _field(name, quoted=False):
    if not isinstance(name, str):
        raise ConfigError('field name must be a string')
    return {'kind': 'field', 'name': name, 'quoted': bool(quoted)}


def _index(index):
    if isinstance(index, bool) or not isinstance(index, int):
        raise ConfigError('array index must be an integer')
    return {'kind': 'index', 'index': index}


def normalize_step(step):
    if isinstance(step, bool):
        raise ConfigError('invalid path step: %r' % (step,))
    if isinstance(step, int):
        return _index(step)
    if isinstance(step, str):
        return _field(step)
    if not isinstance(step, dict):
        raise ConfigError('invalid path step: %r' % (step,))
    if 'kind' in step:
        node = normalize_node(step)
        if node['kind'] not in ('field', 'index', 'multi_select_list',
                                'chain'):
            raise ConfigError('invalid path step: %r' % (step,))
        return node
    if 'quoted_field' in step:
        return _field(step['quoted_field'], quoted=True)
    if 'field' in step:
        return _field(step['field'], quoted=step.get('quoted', False))
    if 'index' in step:
        return _index(step['index'])
    raise ConfigError('invalid path step: %r' % (step,))


def normalize_node(node):
    if isinstance(node, bool):
        raise ConfigError('invalid key expression: %r' % (node,))
    if isinstance(node, int):
        return _index(node)
    if isinstance(node, str):
        if _IDENTIFIER.match(node):
            return _field(node)
        return parse_key_expression(node)
    if isinstance(node, list):
        return {'kind': 'path',
                'steps': [normalize_step(step) for step in node]}
    if not isinstance(node, dict):
        raise ConfigError('invalid key expression: %r' % (node,))

    kind = node.get('kind')
    if kind == 'field':
        return _field(node['name'], quoted=node.get('quoted', False))
    if kind == 'quoted_field':
        return _field(node['name'], quoted=True)
    if kind == 'index':
        return _index(node['index'])
    if kind == 'path':
        steps = node.get('steps', [])
        if not steps:
            raise ConfigError('path must contain at least one step')
        return {'kind': 'path',
                'steps': [normalize_step(step) for step in steps]}
    if kind == 'pipe':
        return {'kind': 'pipe', 'left': normalize_node(node['left']),
                'right': normalize_node(node['right'])}
    if kind in ('not_null', 'fallback', 'first_non_null'):
        args = node.get('args', node.get('values', []))
        if not args:
            raise ConfigError('not_null requires at least one argument')
        return {'kind': 'not_null',
                'args': [normalize_node(arg) for arg in args]}
    if kind == 'literal':
        return {'kind': 'literal', 'value': node['value']}
    if kind == 'current':
        return {'kind': 'current'}
    if kind == 'multi_select_list':
        items = node.get('items', [])
        if not items:
            raise ConfigError('multi-select list must contain an item')
        return {'kind': 'multi_select_list',
                'items': [normalize_node(item) for item in items]}
    if kind == 'chain':
        return {'kind': 'chain', 'base': normalize_node(node['base']),
                'steps': [normalize_step(step) for step in node['steps']]}
    if kind is not None:
        raise ConfigError('unknown key expression kind %r' % (kind,))

    if 'raw' in node:
        return parse_key_expression(_unwrap_sort_expression(node['raw']))
    if 'expression' in node:
        return parse_key_expression(
            _unwrap_sort_expression(node['expression']))
    if 'quoted_field' in node:
        return _field(node['quoted_field'], quoted=True)
    if 'field' in node:
        return _field(node['field'], quoted=node.get('quoted', False))
    if 'index' in node:
        return _index(node['index'])
    if 'steps' in node:
        return normalize_node({'kind': 'path', 'steps': node['steps']})
    if 'path' in node:
        path = node['path']
        if isinstance(path, dict):
            return normalize_node(path)
        return normalize_node({'kind': 'path', 'steps': path})
    if 'pipe' in node:
        pipe = node['pipe']
        if isinstance(pipe, dict):
            left, right = pipe['left'], pipe['right']
        else:
            left, right = pipe
        return normalize_node({'kind': 'pipe', 'left': left,
                               'right': right})
    for alias in ('not_null', 'fallback', 'first_non_null'):
        if alias in node:
            return normalize_node({'kind': 'not_null',
                                   'args': node[alias]})
    if 'name' in node and 'quoted' in node:
        return _field(node['name'], quoted=node['quoted'])
    raise ConfigError('invalid key expression: %r' % (node,))


def normalize_config(config):
    """Return a canonical sort-key configuration."""
    version = 1
    name = None
    if isinstance(config, str):
        key = {'raw': _unwrap_sort_expression(config)}
    elif isinstance(config, dict) and 'key' in config:
        key = config['key']
        name = config.get('name')
        version = config.get('version', 1)
    else:
        key = config
    if isinstance(key, dict) and 'name' in key and 'kind' not in key \
            and 'field' not in key:
        if name is None:
            name = key['name']
        key = {k: v for k, v in key.items() if k != 'name'}
    normalized = {'version': version, 'key': normalize_node(key)}
    if name is not None:
        normalized['name'] = name
    return normalized


def config_key_node(config):
    return normalize_config(config)['key']


def _field_token(name, quoted=False):
    if not quoted and _IDENTIFIER.match(name):
        return name
    return json.dumps(name, ensure_ascii=False)


def _render_steps(steps):
    pieces = []
    for step in steps:
        if step['kind'] == 'field':
            token = _field_token(step['name'], step.get('quoted', False))
            if pieces:
                pieces.append('.')
            pieces.append(token)
        elif step['kind'] == 'index':
            pieces.append('[%d]' % step['index'])
        else:
            rendered = render_node(step)
            if pieces and not rendered.startswith('['):
                pieces.append('.')
            pieces.append(rendered)
    return ''.join(pieces)


def render_node(node):
    node = normalize_node(node)
    kind = node['kind']
    if kind == 'field':
        return _field_token(node['name'], node.get('quoted', False))
    if kind == 'index':
        return '[%d]' % node['index']
    if kind == 'path':
        return _render_steps(node['steps'])
    if kind == 'pipe':
        left = render_node(node['left'])
        right = render_node(node['right'])
        if node['left']['kind'] == 'pipe':
            left = '(%s)' % left
        if node['right']['kind'] == 'pipe':
            right = '(%s)' % right
        return '%s | %s' % (left, right)
    if kind == 'not_null':
        rendered = []
        for arg in node['args']:
            text = render_node(arg)
            if arg['kind'] == 'pipe':
                text = '(%s)' % text
            rendered.append(text)
        return 'not_null(%s)' % ', '.join(rendered)
    if kind == 'literal':
        encoded = json.dumps(node['value'], ensure_ascii=False,
                             separators=(',', ':'))
        return '`%s`' % encoded.replace('`', '\\`')
    if kind == 'current':
        return '@'
    if kind == 'multi_select_list':
        return '[%s]' % ', '.join(render_node(item)
                                  for item in node['items'])
    if kind == 'chain':
        rendered = render_node(node['base'])
        for step in node['steps']:
            if step['kind'] == 'field':
                token = _field_token(step['name'], step.get('quoted', False))
                if rendered.endswith(']'):
                    rendered += '.'
                rendered += token
            elif step['kind'] == 'index':
                rendered += '[%d]' % step['index']
            else:
                rendered += render_node(step)
        return rendered
    raise ConfigError('invalid key expression: %r' % (node,))


def render_key_expression(config):
    """Render the single-record key expression for a configuration."""
    return render_node(config_key_node(config))


def render_row_expression(config):
    return render_key_expression(config)


def render_batch_expression(config):
    """Render the sort_by expression checked by the differential harness."""
    return 'sort_by(@, &(%s))' % render_key_expression(config)


def jmespath_type(value):
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'boolean'
    if isinstance(value, (int, float)):
        return 'number'
    if isinstance(value, str):
        return 'string'
    if isinstance(value, list):
        return 'array'
    if isinstance(value, dict):
        return 'object'
    return 'unknown'


def _eval_step(step, value):
    if step['kind'] == 'field':
        if isinstance(value, dict):
            return value.get(step['name'])
        return None
    if isinstance(value, list):
        try:
            return value[step['index']]
        except IndexError:
            return None
    return None


def eval_node(node, value):
    """Evaluate a canonical key node without invoking JMESPath."""
    kind = node['kind']
    if kind == 'current':
        return value
    if kind == 'literal':
        return node['value']
    if kind == 'field':
        return _eval_step(node, value)
    if kind == 'index':
        return _eval_step(node, value)
    if kind == 'path':
        result = value
        for step in node['steps']:
            result = _eval_step(step, result)
        return result
    if kind == 'chain':
        result = eval_node(node['base'], value)
        for step in node['steps']:
            result = eval_node(step, result) \
                if step['kind'] == 'multi_select_list' \
                else _eval_step(step, result)
        return result
    if kind == 'multi_select_list':
        if value is None:
            return None
        return [eval_node(item, value) for item in node['items']]
    if kind == 'pipe':
        return eval_node(node['right'], eval_node(node['left'], value))
    if kind == 'not_null':
        for arg in node['args']:
            result = eval_node(arg, value)
            if result is not None:
                return result
        return None
    raise ConfigError('invalid key expression: %r' % (node,))


def oracle_key(config, record):
    """Return ``(value, jmespath type)`` for one record."""
    value = eval_node(config_key_node(config), record)
    return value, jmespath_type(value)


def oracle_row(config, record):
    return {'status': 'ok', 'value': oracle_key(config, record)[0],
            'type': oracle_key(config, record)[1]}


def _sort_type_error(index, value, actual_type, expected_types):
    return {
        'status': 'error',
        'category': 'type_mismatch',
        'function': 'sort_by',
        'index': index,
        'value': value,
        'value_type': actual_type,
        'actual_type': actual_type,
        'expected_types': list(expected_types),
    }


def oracle_batch(config, records):
    """Independently compute JMESPath ``sort_by`` semantics for a batch."""
    node = config_key_node(config)
    keys = [eval_node(node, record) for record in records]
    key_types = [jmespath_type(key) for key in keys]
    if not records:
        return {'status': 'ok', 'result': [], 'keys': [],
                'key_types': [], 'order': []}

    first_type = key_types[0]
    if first_type not in ('string', 'number'):
        # sort_by() reports the whole first record when the first key type
        # is unsupported, but reports the extracted key for later rows.
        return {
            'status': 'error',
            'category': 'type_mismatch',
            'error': _sort_type_error(
                0, records[0], first_type, ['string', 'number']),
            'keys': keys,
            'key_types': key_types,
        }
    for index, key_type in enumerate(key_types):
        if key_type != first_type:
            return {
                'status': 'error',
                'category': 'type_mismatch',
                'error': _sort_type_error(
                    index, keys[index], key_type, [first_type]),
                'keys': keys,
                'key_types': key_types,
            }
    order = sorted(range(len(records)), key=lambda i: keys[i])
    return {
        'status': 'ok',
        'result': [records[i] for i in order],
        'keys': keys,
        'key_types': key_types,
        'order': order,
    }


def referenced_fields(config):
    """Names of all fields referenced anywhere in a configuration."""
    found = set()

    def walk(node):
        kind = node['kind']
        if kind == 'field':
            found.add(node['name'])
        elif kind == 'path':
            for step in node['steps']:
                walk(step)
        elif kind == 'pipe':
            walk(node['left'])
            walk(node['right'])
        elif kind == 'not_null':
            for arg in node['args']:
                walk(arg)
        elif kind in ('multi_select_list',):
            for item in node['items']:
                walk(item)
        elif kind == 'chain':
            walk(node['base'])
            for step in node['steps']:
                walk(step)
        elif kind in ('literal', 'current', 'index'):
            pass
        else:
            raise ConfigError('invalid key expression: %r' % (node,))

    walk(config_key_node(config))
    return found
