# -*- coding: utf-8 -*-
r"""
    phpserialize
    ~~~~~~~~~~~~

    a port of the ``serialize`` and ``unserialize`` functions of
    php to python.  This module implements the python serialization
    interface (eg: provides `dumps`, `loads` and similar functions).

    Usage
    =====

    >>> from phpserialize import *
    >>> obj = dumps("Hello World")
    >>> loads(obj)
    'Hello World'

    Due to the fact that PHP doesn't know the concept of lists, lists
    are serialized like hash-maps in PHP.  As a matter of fact the
    reverse value of a serialized list is a dict:

    >>> loads(dumps(range(2)))
    {0: 0, 1: 1}

    If you want to have a list again, you can use the `dict_to_list`
    helper function:

    >>> dict_to_list(loads(dumps(range(2))))
    [0, 1]

    It's also possible to convert into a tuple by using the `dict_to_tuple`
    function:

    >>> dict_to_tuple(loads(dumps((1, 2, 3))))
    (1, 2, 3)

    Another problem are unicode strings.  By default unicode strings are
    encoded to 'utf-8' but not decoded on `unserialize`.  The reason for
    this is that phpserialize can't guess if you have binary or text data
    in the strings:

    >>> loads(dumps(u'Hello W\xf6rld'))
    'Hello W\xc3\xb6rld'

    If you know that you have only text data of a known charset in the result
    you can decode strings by setting `decode_strings` to True when calling
    loads:

    >>> loads(dumps(u'Hello W\xf6rld'), decode_strings=True)
    u'Hello W\xf6rld'

    Dictionary keys are limited to strings and integers.  `None` is converted
    into an empty string and floats and booleans into integers for PHP
    compatibility:

    >>> loads(dumps({None: 14, 42.23: 'foo', True: [1, 2, 3]}))
    {'': 14, 1: {0: 1, 1: 2, 2: 3}, 42: 'foo'}

    Because that coercion can make two distinct Python keys share one PHP
    key, an optional hand-over check can run before writing.  It maps every
    original key to the locator each authorised receiver will actually read:

    >>> from phpserialize import *
    >>> php64 = Receiver('php64', 64)
    >>> table = DeliveryTable('sample', {1.7: 'a', 1.9: 'b'}, [php64])
    >>> plan = check_delivery([table])
    >>> plan.ok
    False
    >>> plan.conflicts[0].kind
    'collision'

    A table with legal keys is delivered and can be verified per receiver:

    >>> legal = DeliveryTable('legal', {1: 'a', b'box': 'b'}, [php64])
    >>> plan = check_delivery([legal])
    >>> plan.verify('legal', php64) == {1: 'a', b'box': 'b'}
    True

    Approved exact-byte aliases may resolve collisions; they are chosen across
    all tables that carry the same material, by lowest approval cost, and a
    group that cannot be resolved is withheld while independent groups still
    deliver.

    It also provides functions to read from file-like objects:

    >>> from StringIO import StringIO
    >>> stream = StringIO('a:2:{i:0;i:1;i:1;i:2;}')
    >>> dict_to_list(load(stream))
    [1, 2]

    And to write to those:

    >>> stream = StringIO()
    >>> dump([1, 2], stream)
    >>> stream.getvalue()
    'a:2:{i:0;i:1;i:1;i:2;}'

    Like `pickle` chaining of objects is supported:

    >>> stream = StringIO()
    >>> dump([1, 2], stream)
    >>> dump("foo", stream)
    >>> stream.seek(0)
    >>> load(stream)
    {0: 1, 1: 2}
    >>> load(stream)
    'foo'

    This feature however is not supported in PHP.  PHP will only unserialize
    the first object.

    Array Serialization
    ===================

    Starting with 1.2 you can provide an array hook to the unserialization
    functions that are invoked with a list of pairs to return a real array
    object.  By default `dict` is used as array object which however means
    that the information about the order is lost for associative arrays.

    For example you can pass the ordered dictionary to the unserilization
    functions:

    >>> from collections import OrderedDict
    >>> loads('a:2:{s:3:"foo";i:1;s:3:"bar";i:2;}',
    ...       array_hook=OrderedDict)
    collections.OrderedDict([('foo', 1), ('bar', 2)])

    Object Serialization
    ====================

    PHP supports serialization of objects.  Starting with 1.2 of phpserialize
    it is possible to both serialize and unserialize objects.  Because class
    names in PHP and Python usually do not map, there is a separate
    `object_hook` parameter that is responsible for creating these classes.

    For a simple test example the `phpserialize.phpobject` class can be used:

    >>> data = 'O:7:"WP_User":1:{s:8:"username";s:5:"admin";}'
    >>> user = loads(data, object_hook=phpobject)
    >>> user.username
    'admin'
    >>> user.__name__
    'WP_User'

    An object hook is a function that takes the name of the class and a dict
    with the instance data as arguments.  The instance data keys are in PHP
    format which usually is not what you want.  To convert it into Python
    identifiers you can use the `convert_member_dict` function.  For more
    information about that, have a look at the next section.  Here an
    example for a simple object hook:

    >>> class User(object):
    ...     def __init__(self, username):
    ...         self.username = username
    ...
    >>> def object_hook(name, d):
    ...     cls = {'WP_User': User}[name]
    ...     return cls(**d)
    ...
    >>> user = loads(data, object_hook=object_hook)
    >>> user.username
    'admin'

    To serialize objects you can use the `object_hook` of the dump functions
    and return instances of `phpobject`:

    >>> def object_hook(obj):
    ...     if isinstance(obj, User):
    ...         return phpobject('WP_User', {'username': obj.username})
    ...     raise LookupError('unknown object')
    ...
    >>> dumps(user, object_hook=object_hook)
    'O:7:"WP_User":1:{s:8:"username";s:5:"admin";}'

    PHP's Object System
    ===================

    The PHP object system is derived from compiled languages such as Java
    and C#.  Attributes can be protected from external access by setting
    them to `protected` or `private`.  This does not only serve the purpose
    to encapsulate internals but also to avoid name clashes.

    In PHP each class in the inheritance chain can have a private variable
    with the same name, without causing clashes.  (This is similar to the
    Python `__var` name mangling system).

    This PHP class::

        class WP_UserBase {
            protected $username;

            public function __construct($username) {
                $this->username = $username;
            }
        }

        class WP_User extends WP_UserBase {
            private $password;
            public $flag;

            public function __construct($username, $password) {
                parent::__construct($username);
                $this->password = $password;
                $this->flag = 0;
            }
        }

    Is serialized with a member data dict that looks like this:

    >>> data = {
    ...     ' * username':          'the username',
    ...     ' WP_User password':    'the password',
    ...     'flag':                 'the flag'
    ... }

    Because this access system does not exist in Python, the
    `convert_member_dict` can convert this dict:

    >>> d = convert_member_dict(data)
    >>> d['username']
    'the username'
    >>> d['password']
    'the password'

    The `phpobject` class does this conversion on the fly.  What is
    serialized is the special `__php_vars__` dict of the class:

    >>> user = phpobject('WP_User', data)
    >>> user.username
    'the username'
    >>> user.username = 'admin'
    >>> user.__php_vars__[' * username']
    'admin'

    As you can see, reassigning attributes on a php object will try
    to change a private or protected attribute with the same name.
    Setting an unknown one will create a new public attribute:

    >>> user.is_admin = True
    >>> user.__php_vars__['is_admin']
    True

    To convert the phpobject into a dict, you can use the `_asdict`
    method:

    >>> d = user._asdict()
    >>> d['username']
    'admin'

    Python 3 Notes
    ==============

    Because the unicode support in Python 3 no longer transparently
    handles bytes and unicode objects we had to change the way the
    decoding works.  On Python 3 you most likely want to always
    decode strings.  Because this would totally fail on binary data
    phpserialize uses the "surrogateescape" method to not fail on
    invalid data.  See the documentation in Python 3 for more
    information.

    Changelog
    =========

    1.3
        -   added support for Python 3

    1.2
        -   added support for object serialization
        -   added support for array hooks

    1.1
        -   added `dict_to_list` and `dict_to_tuple`
        -   added support for unicode
        -   allowed chaining of objects like pickle does


    :copyright: 2007-2012 by Armin Ronacher.
    license: BSD
"""
import codecs
try:
    codecs.lookup_error('surrogateescape')
    default_errors = 'surrogateescape'
except LookupError:
    default_errors = 'strict'

try:
    from StringIO import StringIO as BytesIO
except ImportError:
    from io import BytesIO as BytesIO

try:
    unicode
except NameError:
    # Python 3
    unicode = str
    basestring = (bytes, str)

try:
    long
except NameError:
    # Python 3
    long = int

try:
    xrange
except NameError:
    xrange = range

__author__ = 'Armin Ronacher <armin.ronacher@active-4.com>'
__version__ = '1.3'
__all__ = ('phpobject', 'convert_member_dict', 'dict_to_list', 'dict_to_tuple',
           'load', 'loads', 'dump', 'dumps', 'serialize', 'unserialize',
           'Receiver', 'AliasCandidate', 'MaterialAlias', 'DeliveryTable',
           'DeliveryConflict', 'ReleaseGroup', 'DeliveryPlan', 'DeliveryGuard',
           'DeliveryError', 'plan_delivery', 'check_delivery',
           'dumps_checked')


def _translate_member_name(name):
    if name[:1] == ' ':
        name = name.split(None, 2)[-1]
    return name


class phpobject(object):
    """Simple representation for PHP objects.  This is used """
    __slots__ = ('__name__', '__php_vars__')

    def __init__(self, name, d=None):
        if d is None:
            d = {}
        object.__setattr__(self, '__name__', name)
        object.__setattr__(self, '__php_vars__', d)

    def _asdict(self):
        """Returns a new dictionary from the data with Python identifiers."""
        return convert_member_dict(self.__php_vars__)

    def _lookup_php_var(self, name):
        for key, value in self.__php_vars__.items():
            if _translate_member_name(key) == name:
                return key, value

    def __getattr__(self, name):
        rv = self._lookup_php_var(name)
        if rv is not None:
            return rv[1]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        rv = self._lookup_php_var(name)
        if rv is not None:
            name = rv[0]
        self.__php_vars__[name] = value

    def __repr__(self):
        return '<phpobject %r>' % (self.__name__,)


def convert_member_dict(d):
    """Converts the names of a member dict to Python syntax.  PHP class data
    member names are not the plain identifiers but might be prefixed by the
    class name if private or a star if protected.  This function converts them
    into standard Python identifiers:

    >>> convert_member_dict({"username": "user1", " User password":
    ...                      "default", " * is_active": True})
    {'username': 'user1', 'password': 'default', 'is_active': True}
    """
    return dict((_translate_member_name(k), v) for k, v in d.items())


# ---------------------------------------------------------------------------
# Delivery checking
# ---------------------------------------------------------------------------
#
# PHP arrays use integer and string keys only.  Python dictionaries are richer:
# floats collapse to integers, ``None`` collapses to the empty string and
# several distinct Python keys may therefore share one PHP key.  The helpers
# below inspect an array *before* it is serialized and report which Python key
# arrives at which receiver-side locator.
#
# The check is deliberately opt-in; `dumps` keeps its old behaviour.

class DeliveryError(ValueError):
    """Raised when a checked delivery cannot be handed to all receivers."""

    def __init__(self, plan, message=None):
        self.plan = plan
        if message is None:
            message = plan.summary()
        ValueError.__init__(self, message)


def _to_bytes(value, charset='utf-8', errors=default_errors):
    if isinstance(value, bytes):
        return value
    if isinstance(value, unicode):
        return value.encode(charset, errors)
    raise TypeError('expected a byte or text key alias, got %r' % type(value))


def _decode_php_key(wire):
    """Return ``(kind, value)`` for one already encoded PHP key.

    Only integer and string keys are produced by this module.  The returned
    value is what a receiver that understands that key type obtains.
    """
    if wire[:2] == b'i:':
        return 'int', int(wire[2:-1])
    if wire[:2] == b's:':
        colon = wire.index(b':', 2)
        quote = wire.index(b'"', colon + 1)
        return 'bytes', wire[quote + 1:-2]
    raise ValueError('not a PHP scalar key: %r' % (wire,))


def _python_key_wire(key, charset='utf-8', errors=default_errors):
    """Encode one Python dictionary key exactly like `dumps` would.

    Returns ``(kind, value, wire)``.  ``kind`` is ``'int'``, ``'bytes'`` or
    ``'invalid'``.  ``value`` is the integer/byte value a receiver reads.
    """
    if key is None:
        return 'bytes', b'', b's:0:"";'
    if isinstance(key, bool):
        value = int(key)
        return 'int', value, ('i:%d;' % value).encode('latin1')
    if isinstance(key, (int, long)):
        value = int(key)
        return 'int', value, ('i:%d;' % value).encode('latin1')
    if isinstance(key, float):
        try:
            value = int(key)
        except (OverflowError, ValueError):
            return 'invalid', key, None
        return 'int', value, ('i:%d;' % value).encode('latin1')
    if isinstance(key, basestring):
        encoded = _to_bytes(key, charset, errors)
        wire = b''.join([
            b's:', str(len(encoded)).encode('latin1'), b':"', encoded, b'";'
        ])
        return 'bytes', encoded, wire
    return 'invalid', key, None


class Receiver(object):
    """One receiving programme and the key values it can actually retain.

    ``int_bits`` applies to PHP integer keys only.  Byte keys are delivered as
    bytes and are never numerically coerced (so ``b"1.7"`` stays a byte key).
    """

    def __init__(self, name, int_bits=64, signed=True):
        if int_bits not in (8, 16, 32, 64):
            raise ValueError('int_bits must be one of 8, 16, 32, 64')
        self.name = name
        self.int_bits = int_bits
        self.signed = signed

    def holds_int(self, value):
        if self.signed:
            low = -(1 << (self.int_bits - 1))
            high = (1 << (self.int_bits - 1)) - 1
        else:
            low, high = 0, (1 << self.int_bits) - 1
        return low <= value <= high

    def holds_wire(self, wire):
        kind, value = _decode_php_key(wire)
        if kind == 'bytes':
            return True
        return self.holds_int(value)

    def locator(self, wire):
        """The key value this receiver reads from the delivered wire."""
        return _decode_php_key(wire)[1]

    def __repr__(self):
        sign = 'signed' if self.signed else 'unsigned'
        return '<Receiver %r int%d %s>' % (self.name, self.int_bits, sign)


class AliasCandidate(object):
    """One approved, exact byte alias for a material.

    ``cost`` is the approval/settlement cost used to choose between valid
    aliases.  Only ``approved`` candidates may be used.  ``for_original`` may
    pin the alias to particular original keys; if omitted the alias applies
    to every occurrence of the material.
    """

    def __init__(self, alias, cost=1, approved=True, for_original=None):
        self.bytes = _to_bytes(alias)
        self.cost = cost
        self.approved = bool(approved)
        if for_original is None:
            self.for_original = None
        else:
            self.for_original = tuple(for_original)
        self.wire = _python_key_wire(self.bytes)[2]

    def matches(self, record):
        if not self.approved:
            return False
        if self.for_original is None:
            return True
        return record.key in self.for_original

    def __repr__(self):
        return '<AliasCandidate %r cost=%r approved=%r>' % (
            self.bytes, self.cost, self.approved)


class MaterialAlias(object):
    """The closed alias list for one material across all delivery tables."""

    def __init__(self, material, candidates):
        self.material = material
        self.candidates = _normalize_candidates(candidates)

    def __repr__(self):
        return '<MaterialAlias %r candidates=%r>' % (
            self.material, self.candidates)


def _normalize_candidates(candidates):
    result = []
    for item in candidates:
        if isinstance(item, AliasCandidate):
            result.append(item)
        elif isinstance(item, dict):
            result.append(AliasCandidate(item['alias'],
                                         item.get('cost', 1),
                                         item.get('approved', True),
                                         item.get('for_original')))
        elif isinstance(item, (tuple, list)):
            if len(item) == 1:
                result.append(AliasCandidate(item[0]))
            elif len(item) == 2:
                result.append(AliasCandidate(item[0], item[1]))
            else:
                result.append(AliasCandidate(item[0], item[1], item[2]))
        else:
            result.append(AliasCandidate(item))
    return result


def _normalize_aliases(aliases):
    result = {}
    if aliases is None:
        return result
    if isinstance(aliases, dict):
        for material, candidates in aliases.items():
            if isinstance(candidates, MaterialAlias):
                result[material] = candidates.candidates
            else:
                result[material] = _normalize_candidates(candidates)
        return result
    for item in aliases:
        if isinstance(item, MaterialAlias):
            result[item.material] = item.candidates
        elif isinstance(item, dict):
            result[item['material']] = _normalize_candidates(
                item['candidates'])
        elif isinstance(item, (tuple, list)):
            result[item[0]] = _normalize_candidates(item[1])
        else:
            raise TypeError('cannot understand alias %r' % (item,))
    return result


class _KeyRecord(object):
    __slots__ = ('key', 'position', 'material', 'kind', 'value', 'wire')

    def __init__(self, key, position, material, charset, errors):
        self.key = key
        self.position = position
        self.material = material
        kind, value, wire = _python_key_wire(key, charset, errors)
        self.kind = kind
        self.value = value
        self.wire = wire

    def snapshot(self):
        return {
            'key': self.key,
            'position': self.position,
            'wire': self.wire,
            'value': self.value,
        }

    def label(self):
        return {self.key: self.position}


class DeliveryTable(object):
    """One PHP array to be checked and, if possible, delivered.

    ``mapping`` is the Python mapping that would be passed to `dumps`.
    ``receivers`` lists the programmes this particular table is authorised to
    reach; the table is checked against exactly those receivers, never against
    a batch-wide narrowest window.  ``material_of`` maps a Python key to the
    material it identifies.  Materials are what alias lists are keyed by.
    ``path`` optionally locates this table inside a larger nested structure.
    """

    def __init__(self, name, mapping, receivers, path=None, material_of=None,
                 group=None):
        self.name = name
        self.mapping = mapping
        self.receivers = tuple(receivers)
        if not self.receivers:
            raise ValueError('a delivery table needs at least one receiver')
        self.path = tuple(path) if path is not None else None
        if material_of is None:
            material_of = lambda key: key
        self.material_of = material_of
        self.group = group

    def records(self, charset='utf-8', errors=default_errors):
        result = []
        for position, key in enumerate(self.mapping, start=1):
            result.append(_KeyRecord(key, position,
                                     self.material_of(key),
                                     charset, errors))
        return result

    def __repr__(self):
        return '<DeliveryTable %r receivers=%r>' % (
            self.name, [r.name for r in self.receivers])


class DeliveryConflict(object):
    """A reason one table (or one alias attempt) cannot be delivered."""

    def __init__(self, table, kind, sources=None, receiver=None,
                 candidate=None, detail=None, receivers=None):
        self.table = table
        self.kind = kind
        self.sources = sources or []
        self.receiver = receiver
        self.candidate = candidate
        self.detail = detail
        self.receivers = receivers

    def _source_text(self):
        parts = []
        for source in self.sources:
            parts.append('key %r at position %d (wire %r)' % (
                source['key'], source['position'], source['wire']))
        return '; '.join(parts)

    def as_dict(self):
        result = {
            'table': self.table,
            'kind': self.kind,
            'sources': list(self.sources),
        }
        if self.receiver is not None:
            result['receiver'] = self.receiver
        if self.receivers is not None:
            result['receivers'] = list(self.receivers)
        if self.candidate is not None:
            result['candidate'] = self.candidate
        if self.detail is not None:
            result['detail'] = self.detail
        return result

    def __repr__(self):
        where = 'table %r' % (self.table,) if self.table else ''
        if self.receiver:
            where += ' at receiver %r' % (self.receiver,)
        text = '; '.join(filter(None, [where, self._source_text(), self.detail]))
        return '<DeliveryConflict %s %s>' % (self.kind, text)


class ReleaseGroup(object):
    """Tables tied together by one material's alias list.

    A group is released as a whole or not at all.  Other independent groups
    are unaffected when one group cannot be resolved.
    """

    def __init__(self, identifier, materials, tables):
        self.identifier = identifier
        self.materials = tuple(materials)
        self.tables = tuple(tables)
        self.status = 'pending'
        self.conflicts = []
        self.candidate_reports = []
        self.selected = {}

    @property
    def table_names(self):
        return [t.name for t in self.tables]

    def __repr__(self):
        return '<ReleaseGroup %r tables=%r status=%r>' % (
            self.identifier, self.table_names, self.status)


class DeliveryEntry(object):
    """One original key and the locator each receiver actually gets."""

    __slots__ = ('table', 'path', 'original_key', 'delivered_key', 'wire',
                 'locators', 'value')

    def __init__(self, table, path, original_key, delivered_key, wire,
                 locators, value):
        self.table = table
        self.path = path
        self.original_key = original_key
        self.delivered_key = delivered_key
        self.wire = wire
        self.locators = locators
        self.value = value

    def as_dict(self):
        return {
            'table': self.table,
            'path': self.path,
            'original_key': self.original_key,
            'delivered_key': self.delivered_key,
            'wire': self.wire,
            'locators': dict(self.locators),
            'value': self.value,
        }

    def __repr__(self):
        return '<DeliveryEntry %r %r -> %r locators=%r>' % (
            self.table, self.original_key, self.delivered_key, self.locators)


class DeliveryPlan(object):
    """The result of `check_delivery` / `plan_delivery`."""

    def __init__(self, tables, groups, charset, errors):
        self.tables = tuple(tables)
        self.groups = list(groups)
        self.charset = charset
        self.errors = errors
        self.delivered = {}
        self.blocked = []
        self.conflicts = []
        self.entries = []

    @property
    def ok(self):
        return not self.blocked

    def __bool__(self):
        return self.ok

    __nonzero__ = __bool__

    def table(self, name):
        for table in self.tables:
            if table.name == name:
                return table
        raise KeyError(name)

    def add_conflict(self, conflict):
        self.conflicts.append(conflict)

    def mark_blocked(self, table, conflicts):
        self.blocked.append(table.name)
        self.conflicts.extend(conflicts)

    def wire_bytes(self, name, charset=None, errors=None, object_hook=None):
        """Serialized bytes for one successfully delivered table."""
        if name in self.blocked or name not in self.delivered:
            raise DeliveryError(self, 'table %r was not delivered' % (name,))
        charset = charset or self.charset
        errors = errors or self.errors
        table = self.table(name)
        parts = []
        for entry in self.entries:
            if entry.table != name:
                continue
            parts.append(entry.wire)
            parts.append(dumps(entry.value, charset, errors, object_hook))
        return b''.join([
            b'a:', str(len(parts) // 2).encode('latin1'), b':{',
            b''.join(parts), b'}'
        ])

    def _wire_for(self, table_name, original_key):
        for entry in self.entries:
            if entry.table == table_name and entry.original_key == original_key:
                return entry.wire
        raise KeyError(original_key)

    def apply(self, data):
        """Return a copy of ``data`` with delivered tables substituted.

        A table with a ``path`` is replaced in place.  A table without a path
        replaces the key ``table.name`` at the top level.  Each original key is
        replaced by the exact byte value the receiver reads, so a plain `dumps`
        of the returned structure matches `wire_bytes` of the delivered table.
        """
        import copy
        result = copy.deepcopy(data)
        for table in self.tables:
            if table.name in self.blocked:
                continue
            if table.path is not None:
                target = result
                for part in table.path[:-1]:
                    target = target[part]
                slot = table.path[-1]
            elif isinstance(result, dict) and table.name in result:
                target = result
                slot = table.name
            else:
                continue
            replacement = {}
            for entry in self.entries:
                if entry.table != table.name:
                    continue
                replacement[entry.delivered_key] = entry.value
            target[slot] = replacement
        return result

    def verify(self, table_name, receiver):
        """Count the delivered keys as that receiver reads them."""
        if receiver not in self.table(table_name).receivers:
            raise ValueError('receiver %r is not authorised for table %r' % (
                receiver.name, table_name))
        result = {}
        for entry in self.entries:
            if entry.table == table_name:
                locator = entry.locators[receiver.name]
                result[locator] = entry.value
        return result

    def manifest(self):
        return [entry.as_dict() for entry in self.entries]

    def summary(self):
        lines = []
        if self.ok:
            lines.append('delivery ok: %d table(s)' % len(self.delivered))
        else:
            lines.append('delivery blocked: %s' % ', '.join(self.blocked))
        for conflict in self.conflicts:
            lines.append('  - %r' % (conflict,))
        return '\n'.join(lines)

    def __repr__(self):
        return '<DeliveryPlan ok=%r delivered=%r blocked=%r>' % (
            self.ok, sorted(self.delivered), self.blocked)


def _explicit_group_members(tables, groups):
    """Map group name -> table names from ``groups`` and table.group."""
    members = {}
    for table in tables:
        if table.group is not None:
            members.setdefault(table.group, []).append(table.name)
    if groups:
        if isinstance(groups, dict):
            for name, names in groups.items():
                members.setdefault(name, []).extend(names)
        else:
            for index, item in enumerate(groups):
                if isinstance(item, basestring):
                    members.setdefault(item, [])
                elif isinstance(item, dict):
                    name = item.get('name', index)
                    members.setdefault(name, []).extend(item['tables'])
                else:
                    members.setdefault(index, []).extend(item)
    return members


def _group_tables(tables, alias_map, explicit_groups=None):
    """Connected components of tables linked by an aliased material.

    ``explicit_groups`` may name release groups directly; a table's ``group``
    attribute is the other way to pin membership.  All members of a named
    group are delivered together even when no material alias links them.
    """
    parent = dict((table.name, table.name) for table in tables)

    def find(name):
        while parent[name] != name:
            parent[name] = parent[parent[name]]
            name = parent[name]
        return name

    def union(left, right):
        left, right = find(left), find(right)
        if left != right:
            parent[left] = right

    explicitly_named = _explicit_group_members(tables, explicit_groups)
    for names in explicitly_named.values():
        for name in names[1:]:
            union(names[0], name)

    by_material = {}
    for table in tables:
        for record in table.records():
            if record.material in alias_map:
                by_material.setdefault(record.material, []).append(table.name)
    for names in by_material.values():
        for name in names[1:]:
            union(names[0], name)

    components = {}
    for table in tables:
        components.setdefault(find(table.name), []).append(table)

    result = []
    for identifier, component in components.items():
        materials = []
        for table in component:
            for record in table.records():
                if record.material in alias_map and \
                        record.material not in materials:
                    materials.append(record.material)
        result.append((identifier, materials, component))
    return result


def _check_table(table, chosen, charset, errors):
    """Check one table under a material -> selected-alias assignment.

    ``chosen`` maps a material to an `AliasCandidate` (or ``None`` for the
    untouched original).  An alias only replaces the original keys it matches;
    other keys of the same material keep their own value.  Returns
    ``(True, None, wires)`` or ``(False, conflict, wires)``.
    """
    records = table.records(charset, errors)
    wires = []
    for record in records:
        selected = chosen.get(record.material)
        if selected is not None and selected.matches(record):
            wire = selected.wire
        else:
            wire = record.wire
        wires.append((record, wire))

    seen = {}
    for record, wire in wires:
        if wire is None:
            return False, DeliveryConflict(
                table.name, 'invalid_key', [record.snapshot()],
                detail='key cannot be represented as a PHP key'), wires
        if wire in seen:
            return False, DeliveryConflict(
                table.name, 'collision',
                [seen[wire].snapshot(), record.snapshot()],
                detail='both original keys serialize to %r' % (wire,)), wires
        seen[wire] = record

    for receiver in table.receivers:
        for record, wire in wires:
            try:
                readable = receiver.holds_wire(wire)
            except ValueError:
                readable = False
            if not readable:
                return False, DeliveryConflict(
                    table.name, 'out_of_range', [record.snapshot()],
                    receiver=receiver.name,
                    receivers=[receiver.name],
                    detail='%r cannot hold %r' % (receiver.name, wire)), wires
    return True, None, wires


def _group_materials(tables, alias_map, charset, errors):
    materials = []
    for table in tables:
        for record in table.records(charset, errors):
            if record.material in alias_map and record.material not in materials:
                materials.append(record.material)
    return materials


def _material_options(material, alias_map):
    """Approved ways to deliver one material, cheapest first.

    The untouched original is always the zero-cost option; it simply fails
    later if the original keys collide.
    """
    options = [None]
    for candidate in alias_map[material]:
        if candidate.approved:
            options.append(candidate)
    options.sort(key=lambda item: 0 if item is None else item.cost)
    return options


def _first_conflict(tables, chosen, charset, errors):
    for table in sorted(tables, key=lambda item: item.name):
        ok, conflict, wires = _check_table(table, chosen, charset, errors)
        if not ok:
            return conflict
    return None


def _solve_group(tables, alias_map, charset, errors):
    """Find the cheapest assignment that delivers every table in a group.

    Returns ``(cost, chosen, reports)`` when a solution exists, otherwise
    ``(None, None, reports)``.  ``reports`` contains one entry per approved
    alias attempt that is actually blocked, naming the table and receiver.
    """
    materials = _group_materials(tables, alias_map, charset, errors)
    options = dict((material, _material_options(material, alias_map))
                   for material in materials)

    # A table can be checked as soon as every material that appears in it has
    # been assigned; that keeps large groups from exploring every combination.
    ordered_tables = sorted(tables, key=lambda item: item.name)
    table_materials = {}
    for table in ordered_tables:
        needed = set()
        for record in table.records(charset, errors):
            if record.material in alias_map:
                needed.add(record.material)
        table_materials[table.name] = needed

    best_cost = [None]
    best_chosen = [None]

    def check_partial(chosen):
        for table in ordered_tables:
            if table_materials[table.name] <= set(chosen):
                ok, _, _ = _check_table(table, chosen, charset, errors)
                if not ok:
                    return False
        return True

    def visit(index, cost, chosen):
        if best_cost[0] is not None and cost >= best_cost[0]:
            return
        if index == len(materials):
            if check_partial(chosen):
                best_cost[0] = cost
                best_chosen[0] = dict(chosen)
            return
        material = materials[index]
        for option in options[material]:
            chosen[material] = option
            step = 0 if option is None else option.cost
            if check_partial(chosen):
                visit(index + 1, cost + step, chosen)
            del chosen[material]

    visit(0, 0, {})

    if best_chosen[0] is not None:
        return best_cost[0], best_chosen[0], []

    # No assignment works.  Explain both the untouched mapping and every
    # approved alias attempt, naming the table and receiver where each is
    # actually stopped.  Other materials stay on their original keys so the
    # report isolates the attempted alias.
    reports = []
    conflict = _first_conflict(tables, {}, charset, errors)
    if conflict is not None:
        reports.append(conflict)

    for material in materials:
        for candidate in alias_map[material]:
            if not candidate.approved:
                continue
            forced = dict((other, None) for other in materials)
            forced[material] = candidate
            blocked = _first_conflict(tables, forced, charset, errors)
            reports.append(DeliveryConflict(
                blocked.table if blocked else None,
                'candidate_blocked',
                blocked.sources if blocked else [],
                receiver=blocked.receiver if blocked else None,
                candidate=candidate,
                detail=('material %r alias %r blocked in table %r' % (
                    material,
                    candidate.bytes,
                    blocked.table if blocked else None) +
                    (' at receiver %r' % (blocked.receiver,) if
                     blocked and blocked.receiver else '') +
                    (' by %s' % (blocked.detail,) if blocked else ''))))
    return None, None, reports


def plan_delivery(tables, aliases=None, charset='utf-8',
                  errors=default_errors, groups=None):
    """Check all tables and return a `DeliveryPlan`.

    Each table is checked only against the receivers listed on that table.
    Groups connected by an aliased material are solved together and are
    released independently of other groups.  A blocked group contributes no
    entries; other groups still deliver.

    ``groups`` optionally names release groups that must be released or
    withheld as a unit, independent of material linkage.
    """
    alias_map = _normalize_aliases(aliases)
    plan = DeliveryPlan(tables, [], charset, errors)
    group_components = _group_tables(tables, alias_map, groups)

    delivered = {}
    for identifier, materials, component in group_components:
        group = ReleaseGroup(identifier, materials, component)
        if not materials:
            # No alias constraints.  A table is still withheld unless every
            # member of its release group can be delivered.
            wires_by_table = {}
            group_conflicts = []
            for table in sorted(component, key=lambda item: item.name):
                ok, conflict, wires = _check_table(table, {}, charset, errors)
                if not ok:
                    group_conflicts.append(conflict)
                else:
                    wires_by_table[table.name] = wires
            if group_conflicts:
                group.status = 'blocked'
                group.conflicts.extend(group_conflicts)
                plan.conflicts.extend(group_conflicts)
                for table in component:
                    plan.blocked.append(table.name)
            else:
                group.status = 'delivered'
                delivered.update(wires_by_table)
            plan.groups.append(group)
            continue

        cost, chosen, reports = _solve_group(component, alias_map,
                                             charset, errors)
        if chosen is None:
            group.status = 'blocked'
            group.conflicts.extend(reports)
            plan.conflicts.extend(reports)
            for table in component:
                plan.blocked.append(table.name)
            plan.groups.append(group)
            continue

        # A whole group is delivered together, after re-checking every table.
        wires_by_table = {}
        for table in sorted(component, key=lambda item: item.name):
            ok, conflict, wires = _check_table(table, chosen, charset, errors)
            if not ok:
                wires_by_table = None
                group.status = 'blocked'
                group.conflicts.append(conflict)
                plan.conflicts.append(conflict)
                for member in component:
                    plan.blocked.append(member.name)
                break
            wires_by_table[table.name] = wires
        if wires_by_table is None:
            plan.groups.append(group)
            continue

        group.status = 'delivered'
        group.selected = chosen
        group.cost = cost
        plan.groups.append(group)
        delivered.update(wires_by_table)

    for table in plan.tables:
        wires = delivered.get(table.name)
        if wires is None or table.name in plan.blocked:
            continue
        # The delivered array must give every authorised receiver as many
        # distinct keys as there were original entries.  Distinct original
        # keys that share one receiver locator would silently drop an entry.
        receiver_problem = None
        for receiver in table.receivers:
            seen = set(receiver.locator(wire) for _, wire in wires)
            if len(seen) != len(wires):
                receiver_problem = DeliveryConflict(
                    table.name, 'receiver_collision',
                    receiver=receiver.name, receivers=[receiver.name],
                    detail='receiver %r would read %d of %d entries' % (
                        receiver.name, len(seen), len(wires)))
                break
        if receiver_problem is not None:
            group = [g for g in plan.groups if table in g.tables][0]
            group.status = 'blocked'
            group.conflicts.append(receiver_problem)
            plan.conflicts.append(receiver_problem)
            for member in group.tables:
                if member.name not in plan.blocked:
                    plan.blocked.append(member.name)
            plan.delivered.pop(table.name, None)
            plan.entries = [entry for entry in plan.entries
                            if entry.table != table.name]
            continue

        mapping = {}
        for record, wire in wires:
            mapping[record.key] = wire
            locators = dict((receiver.name, receiver.locator(wire))
                            for receiver in table.receivers)
            delivered_key = _decode_php_key(wire)[1]
            plan.entries.append(DeliveryEntry(
                table.name, table.path, record.key, delivered_key, wire,
                locators, table.mapping[record.key]))
        plan.delivered[table.name] = mapping

    return plan


def check_delivery(tables, aliases=None, charset='utf-8',
                   errors=default_errors, groups=None):
    """Alias for `plan_delivery`; returns the checked `DeliveryPlan`."""
    return plan_delivery(tables, aliases, charset, errors, groups)


def dumps_checked(tables, aliases=None, charset='utf-8',
                  errors=default_errors, object_hook=None, groups=None):
    """Serialize every deliverable table, returning a `DeliveryPlan`.

    The plan's ``wire_bytes`` method produces each table's bytes.  Blocked
    tables are never partially written.
    """
    plan = plan_delivery(tables, aliases, charset, errors, groups)
    # Materialise the bytes eagerly so a later caller cannot mutate a table
    # and get a half-written array.
    plan.bytes = {}
    for table in plan.tables:
        if table.name in plan.delivered:
            plan.bytes[table.name] = plan.wire_bytes(
                table.name, charset, errors, object_hook)
    return plan


class DeliveryGuard(object):
    """Reusable, lazy delivery check.

    >>> guard = DeliveryGuard(tables, aliases)
    >>> guard.plan.ok
    """

    def __init__(self, tables, aliases=None, charset='utf-8',
                 errors=default_errors, groups=None):
        self.tables = tuple(tables)
        self.aliases = aliases
        self.charset = charset
        self.errors = errors
        self.groups = groups

    def check(self):
        return plan_delivery(self.tables, self.aliases,
                             self.charset, self.errors, self.groups)

    @property
    def plan(self):
        return self.check()


def dumps(data, charset='utf-8', errors=default_errors, object_hook=None,
          delivery=None):
    """Return the PHP-serialized representation of the object as a string,
    instead of writing it to a file like `dump` does.  On Python 3
    this returns bytes objects, on Python 3 this returns bytestrings.

    If ``delivery`` is a `DeliveryPlan` or `DeliveryGuard`, it is checked
    first and a refused plan raises `DeliveryError` before any bytes are
    produced.

    >>> plan = check_delivery(tables, aliases)
    >>> dumps(data, delivery=plan)
    """
    if delivery is not None:
        plan = delivery.check() if isinstance(delivery, DeliveryGuard) \
            else delivery
        if not plan.ok:
            raise DeliveryError(plan)
    def _serialize(obj, keypos):
        if keypos:
            if isinstance(obj, (int, long, float, bool)):
                return ('i:%i;' % obj).encode('latin1')
            if isinstance(obj, basestring):
                encoded_obj = obj
                if isinstance(obj, unicode):
                    encoded_obj = obj.encode(charset, errors)
                s = BytesIO()
                s.write(b's:')
                s.write(str(len(encoded_obj)).encode('latin1'))
                s.write(b':"')
                s.write(encoded_obj)
                s.write(b'";')
                return s.getvalue()
            if obj is None:
                return b's:0:"";'
            raise TypeError('can\'t serialize %r as key' % type(obj))
        else:
            if obj is None:
                return b'N;'
            if isinstance(obj, bool):
                return ('b:%i;' % obj).encode('latin1')
            if isinstance(obj, (int, long)):
                return ('i:%s;' % obj).encode('latin1')
            if isinstance(obj, float):
                return ('d:%s;' % obj).encode('latin1')
            if isinstance(obj, basestring):
                encoded_obj = obj
                if isinstance(obj, unicode):
                    encoded_obj = obj.encode(charset, errors)
                s = BytesIO()
                s.write(b's:')
                s.write(str(len(encoded_obj)).encode('latin1'))
                s.write(b':"')
                s.write(encoded_obj)
                s.write(b'";')
                return s.getvalue()
            if isinstance(obj, (list, tuple, dict)):
                out = []
                if isinstance(obj, dict):
                    iterable = obj.items()
                else:
                    iterable = enumerate(obj)
                for key, value in iterable:
                    out.append(_serialize(key, True))
                    out.append(_serialize(value, False))
                return b''.join([
                    b'a:',
                    str(len(obj)).encode('latin1'),
                    b':{',
                    b''.join(out),
                    b'}'
                ])
            if isinstance(obj, phpobject):
                return b'O' + _serialize(obj.__name__, True)[1:-1] + \
                       _serialize(obj.__php_vars__, False)[1:]
            if object_hook is not None:
                return _serialize(object_hook(obj), False)
            raise TypeError('can\'t serialize %r' % type(obj))

    return _serialize(data, False)


def load(fp, charset='utf-8', errors=default_errors, decode_strings=False,
         object_hook=None, array_hook=None):
    """Read a string from the open file object `fp` and interpret it as a
    data stream of PHP-serialized objects, reconstructing and returning
    the original object hierarchy.

    `fp` must provide a `read()` method that takes an integer argument.  Both
    method should return strings.  Thus `fp` can be a file object opened for
    reading, a `StringIO` object (`BytesIO` on Python 3), or any other custom
    object that meets this interface.

    `load` will read exactly one object from the stream.  See the docstring of
    the module for this chained behavior.

    If an object hook is given object-opcodes are supported in the serilization
    format.  The function is called with the class name and a dict of the
    class data members.  The data member names are in PHP format which is
    usually not what you want.  The `simple_object_hook` function can convert
    them to Python identifier names.

    If an `array_hook` is given that function is called with a list of pairs
    for all array items.  This can for example be set to
    `collections.OrderedDict` for an ordered, hashed dictionary.
    """
    if array_hook is None:
        array_hook = dict

    def _expect(e):
        v = fp.read(len(e))
        if v != e:
            raise ValueError('failed expectation, expected %r got %r' % (e, v))

    def _read_until(delim):
        buf = []
        while 1:
            char = fp.read(1)
            if char == delim:
                break
            elif not char:
                raise ValueError('unexpected end of stream')
            buf.append(char)
        return b''.join(buf)

    def _load_array():
        items = int(_read_until(b':')) * 2
        _expect(b'{')
        result = []
        last_item = Ellipsis
        for idx in xrange(items):
            item = _unserialize()
            if last_item is Ellipsis:
                last_item = item
            else:
                result.append((last_item, item))
                last_item = Ellipsis
        _expect(b'}')
        return result

    def _unserialize():
        type_ = fp.read(1).lower()
        if type_ == b'n':
            _expect(b';')
            return None
        if type_ in b'idb':
            _expect(b':')
            data = _read_until(b';')
            if type_ == b'i':
                return int(data)
            if type_ == b'd':
                return float(data)
            return int(data) != 0
        if type_ == b's':
            _expect(b':')
            length = int(_read_until(b':'))
            _expect(b'"')
            data = fp.read(length)
            _expect(b'"')
            if decode_strings:
                data = data.decode(charset, errors)
            _expect(b';')
            return data
        if type_ == b'a':
            _expect(b':')
            return array_hook(_load_array())
        if type_ == b'o':
            if object_hook is None:
                raise ValueError('object in serialization dump but '
                                 'object_hook not given.')
            _expect(b':')
            name_length = int(_read_until(b':'))
            _expect(b'"')
            name = fp.read(name_length)
            _expect(b'":')
            if decode_strings:
                name = name.decode(charset, errors)
            return object_hook(name, dict(_load_array()))
        raise ValueError('unexpected opcode')

    return _unserialize()


def loads(data, charset='utf-8', errors=default_errors, decode_strings=False,
          object_hook=None, array_hook=None):
    """Read a PHP-serialized object hierarchy from a string.  Characters in the
    string past the object's representation are ignored.  On Python 3 the
    string must be a bytestring.
    """
    return load(BytesIO(data), charset, errors, decode_strings,
                object_hook, array_hook)


def dump(data, fp, charset='utf-8', errors=default_errors, object_hook=None,
         delivery=None):
    """Write a PHP-serialized representation of obj to the open file object
    `fp`.  Unicode strings are encoded to `charset` with the error handling
    of `errors`.

    `fp` must have a `write()` method that accepts a single string argument.
    It can thus be a file object opened for writing, a `StringIO` object
    (or a `BytesIO` object on Python 3), or any other custom object that meets
    this interface.

    The `object_hook` is called for each unknown object and has to either
    raise an exception if it's unable to convert the object or return a
    value that is serializable (such as a `phpobject`).

    If ``delivery`` is given, the check runs before anything is written and a
    refused plan raises `DeliveryError`, leaving ``fp`` untouched.
    """
    if delivery is not None:
        plan = delivery.check() if isinstance(delivery, DeliveryGuard) \
            else delivery
        if not plan.ok:
            raise DeliveryError(plan)
    fp.write(dumps(data, charset, errors, object_hook))


def dict_to_list(d):
    """Converts an ordered dict into a list."""
    # make sure it's a dict, that way dict_to_list can be used as an
    # array_hook.
    d = dict(d)
    try:
        return [d[x] for x in xrange(len(d))]
    except KeyError:
        raise ValueError('dict is not a sequence')


def dict_to_tuple(d):
    """Converts an ordered dict into a tuple."""
    return tuple(dict_to_list(d))


serialize = dumps
unserialize = loads
