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

    Business-aware array handling
    =============================

    A plain array hook cannot distinguish an event list (where PHP integers
    are sequence numbers) from a hardware slot table (where the same integers
    are real hardware ids), and it destroys duplicate keys.  The business
    loader keeps every original key/value pair, its source position and a
    per-path rule:

    >>> result = loads_business(
    ...     b'a:2:{i:1;s:5:"first";i:0;s:6:"second";}',
    ...     {(): 'records'}, decode_strings=True)
    >>> result.data
    ['second', 'first']

    ``'records'`` arrays only land when the keys are unique integers forming
    the dense sequence ``0 .. n-1``; events are delivered ordered by key.
    ``'slots'`` arrays keep sparse hardware numbers and the recorded order:

    >>> slots = loads_business(b'a:2:{i:1;s:1:"A";i:0;s:1:"B";}',
    ...                        {(): 'slots'}, decode_strings=True)
    >>> slots.data.entries
    ((1, 'A'), (0, 'B'))

    Duplicate keys never collapse.  The array is unloaded to a review list
    with both original payloads, while the other fields of the document are
    still delivered:

    >>> bad = loads_business(
    ...     b'a:3:{i:0;s:1:"a";i:0;s:1:"b";i:1;s:1:"c";}',
    ...     {(): 'records'}, decode_strings=True)
    >>> isinstance(bad.data, QuarantinedArray)
    True
    >>> bad.review[0].find(key=0)
    [(1, 0, 'a'), (2, 0, 'b')]

    A string key such as ``"1"`` remains text and cannot fill a missing
    integer position.  Cross-array references are addressed by source path
    and original integer slot; a slot occurring more than once makes
    slot-only references pending, while references that also name the entry
    occurrence resolve independently.  `BusinessStream` pauses at every
    nested array boundary and resumes with the same paths and occurrence
    numbers, and `amend_import` re-lands a repaired array without discarding
    the original evidence.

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
           'PhpArray', 'SlotTable', 'QuarantinedArray', 'ReviewItem',
           'BusinessRule', 'ImportResult', 'Reference', 'RefResolution',
           'ArrayBoundary', 'BusinessStream', 'load_business',
           'loads_business', 'amend_import', 'iter_array_boundaries',
           'REF_RESOLVED', 'REF_PENDING', 'REF_FROZEN', 'REF_UNRESOLVED',
           'REASON_DUPLICATE_KEY', 'REASON_NON_INTEGER_KEY',
           'REASON_NON_SEQUENCE')


# reference resolution statuses
REF_RESOLVED = 'resolved'
REF_PENDING = 'pending'
REF_FROZEN = 'frozen'
REF_UNRESOLVED = 'unresolved'

# quarantine reasons
REASON_DUPLICATE_KEY = 'duplicate key'
REASON_NON_INTEGER_KEY = 'non-integer key'
REASON_NON_SEQUENCE = 'non-sequence keys'


def _key_equal(left, right, charset='utf-8', errors=default_errors):
    """Compare a parsed key with a rule path component.  Parsed string keys
    are bytes when ``decode_strings`` is disabled, so accept an equivalent
    decoded value as well."""
    if left == right:
        return True
    if isinstance(left, bytes) and isinstance(right, unicode):
        try:
            return left.decode(charset, errors) == right
        except UnicodeDecodeError:
            return False
    if isinstance(right, bytes) and isinstance(left, unicode):
        try:
            return right.decode(charset, errors) == left
        except UnicodeDecodeError:
            return False
    return False


def _path_matches(rule_path, actual_path, charset='utf-8', errors=default_errors):
    if len(rule_path) != len(actual_path):
        return False
    return all(_key_equal(a, b, charset, errors)
               for a, b in zip(rule_path, actual_path))


class PhpArray(object):
    """Evidence preserving view of one serialized PHP array.

    The original key/value pairs are kept in serialization order, including
    duplicate keys and the original source position (occurrence) of every
    entry.  No information is collapsed into an ordinary dict, which would
    silently overwrite repeated keys.
    """

    __slots__ = ('path', 'occurrence', '_pairs', '_occurrences')

    def __init__(self, path, occurrence, pairs, occurrences):
        object.__setattr__(self, 'path', tuple(path))
        object.__setattr__(self, 'occurrence', occurrence)
        object.__setattr__(self, '_pairs', tuple(pairs))
        object.__setattr__(self, '_occurrences', dict(
            (key, tuple(positions)) for key, positions in occurrences.items()
        ))

    def _key_matches(self, key, charset='utf-8', errors=default_errors):
        for existing in self._occurrences:
            if _key_equal(existing, key, charset, errors):
                return existing
        return None

    @property
    def pairs(self):
        """``(key, value)`` pairs in original entry order."""
        return self._pairs

    def keys(self):
        return [key for key, value in self._pairs]

    def values(self):
        return [value for key, value in self._pairs]

    def items(self):
        return self._pairs

    def entries(self):
        """Yield ``(entry_occurrence, key, value)`` tuples.

        ``entry_occurrence`` is the 1-based source position of the entry and
        stays stable even when integer keys repeat.
        """
        for position, (key, value) in enumerate(self._pairs, 1):
            yield position, key, value

    def entry(self, occurrence):
        """Return the ``(key, value)`` pair at a 1-based source position."""
        if not isinstance(occurrence, (int, long)) or \
                not 1 <= occurrence <= len(self._pairs):
            raise KeyError(occurrence)
        return self._pairs[occurrence - 1]

    def payload_at(self, occurrence):
        return self.entry(occurrence)[1]

    def occurrences_of(self, key):
        """1-based source positions of every entry carrying ``key``."""
        actual = self._key_matches(key)
        if actual is None:
            return ()
        return self._occurrences[actual]

    @property
    def duplicate_keys(self):
        return frozenset(key for key, positions in self._occurrences.items()
                         if len(positions) > 1)

    @property
    def integer_keys(self):
        return frozenset(key for key in self._occurrences
                         if isinstance(key, (int, long))
                         and not isinstance(key, bool))

    @property
    def string_keys(self):
        return frozenset(key for key in self._occurrences
                         if isinstance(key, basestring))

    def is_dense_sequence(self):
        """True when the keys are unique integers ``0 .. n-1``."""
        if self.duplicate_keys or self.string_keys:
            return False
        keys = set(key for key, value in self._pairs)
        return keys == set(xrange(len(self._pairs)))

    def to_list(self):
        """Return the payloads ordered by their unique integer keys."""
        if not self.is_dense_sequence():
            raise ValueError('array at %r is not a dense sequence'
                             % (self.path,))
        return [value for key, value in sorted(self._pairs)]

    def __iter__(self):
        return iter(self.keys())

    def __len__(self):
        return len(self._pairs)

    def __contains__(self, key):
        return self._key_matches(key) is not None

    def __getitem__(self, key):
        actual = self._key_matches(key)
        if actual is None:
            raise KeyError(key)
        positions = self._occurrences[actual]
        if len(positions) > 1:
            raise KeyError('key %r is ambiguous at %r; use '
                           'occurrences_of()' % (key, self.path))
        return self._pairs[positions[0] - 1][1]

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def __repr__(self):
        return 'PhpArray(path=%r, occurrence=%r, pairs=%r)' % (
            self.path, self.occurrence, list(self._pairs))


class SlotTable(object):
    """Landed slot array: original integer hardware numbers delivered with
    their values in the order the slots were recorded."""

    __slots__ = ('path', 'occurrence', '_entries')

    def __init__(self, php_array):
        object.__setattr__(self, 'path', php_array.path)
        object.__setattr__(self, 'occurrence', php_array.occurrence)
        object.__setattr__(self, '_entries', tuple(php_array.pairs))

    @property
    def entries(self):
        """``(integer_slot, value)`` tuples in recorded entry order."""
        return self._entries

    def slots(self):
        return [slot for slot, value in self._entries]

    def values(self):
        return [value for slot, value in self._entries]

    def items(self):
        return self._entries

    def __iter__(self):
        return iter(self.slots())

    def __len__(self):
        return len(self._entries)

    def __contains__(self, slot):
        return any(existing == slot for existing, value in self._entries)

    def __getitem__(self, slot):
        for existing, value in self._entries:
            if existing == slot:
                return value
        raise KeyError(slot)

    def get(self, slot, default=None):
        try:
            return self[slot]
        except KeyError:
            return default

    def __repr__(self):
        return 'SlotTable(path=%r, entries=%r)' % (
            self.path, list(self._entries))


class QuarantinedArray(object):
    """Placeholder left in the delivered tree where an array failed its
    business rule.  The full evidence lives in the review list."""

    __slots__ = ('path', 'occurrence', 'reasons', 'evidence')

    def __init__(self, php_array, reasons):
        object.__setattr__(self, 'path', php_array.path)
        object.__setattr__(self, 'occurrence', php_array.occurrence)
        object.__setattr__(self, 'reasons', tuple(reasons))
        object.__setattr__(self, 'evidence', php_array)

    def __repr__(self):
        return 'QuarantinedArray(path=%r, occurrence=%r, reasons=%r)' % (
            self.path, self.occurrence, self.reasons)


class ReviewItem(object):
    """An array unloaded to the pending-review list instead of a table."""

    __slots__ = ('path', 'occurrence', 'reasons', 'evidence')

    def __init__(self, php_array, reasons):
        self.path = php_array.path
        self.occurrence = php_array.occurrence
        self.reasons = tuple(reasons)
        self.evidence = php_array

    def find(self, key=None, entry=None):
        """Look up retained payloads by original key and/or source position."""
        result = []
        for position, original_key, value in self.evidence.entries():
            if key is not None and not _key_equal(original_key, key):
                continue
            if entry is not None and position != entry:
                continue
            result.append((position, original_key, value))
        return result

    def __repr__(self):
        return 'ReviewItem(path=%r, occurrence=%r, reasons=%r)' % (
            self.path, self.occurrence, self.reasons)


class BusinessRule(object):
    """Declares how a business path must be treated.

    ``'records'`` arrays are event lists: they land only when every key is a
    unique integer forming the dense sequence ``0 .. n-1``, and events are
    delivered in integer-key order.

    ``'slots'`` arrays are hardware slot tables: they land only when every
    key is a unique integer; sparse hardware numbers and the recorded entry
    order are both preserved.
    """

    __slots__ = ('path', 'kind')

    def __init__(self, path, kind):
        if kind not in ('records', 'slots'):
            raise ValueError('unknown business rule kind %r' % (kind,))
        self.path = tuple(path)
        self.kind = kind

    def classify(self, php_array):
        reasons = []
        if php_array.duplicate_keys:
            reasons.append(REASON_DUPLICATE_KEY)
        if php_array.string_keys:
            reasons.append(REASON_NON_INTEGER_KEY)
        if self.kind == 'records' and not reasons and \
                not php_array.is_dense_sequence():
            reasons.append(REASON_NON_SEQUENCE)
        return tuple(reasons)


class Reference(object):
    """A cross-array reference addressed by source array path, the original
    integer slot and, optionally, the 1-based entry occurrence."""

    __slots__ = ('path', 'slot', 'occurrence', 'frozen')

    def __init__(self, path, slot, occurrence=None, frozen=False):
        self.path = tuple(path)
        self.slot = slot
        self.occurrence = occurrence
        self.frozen = frozen

    def __repr__(self):
        return 'Reference(path=%r, slot=%r, occurrence=%r, frozen=%r)' % (
            self.path, self.slot, self.occurrence, self.frozen)


class RefResolution(object):
    """Outcome of resolving a :class:`Reference` against retained evidence."""

    __slots__ = ('reference', 'status', 'payload', 'reason', 'recovered')

    def __init__(self, reference, status, payload=None, reason=None,
                 recovered=False):
        self.reference = reference
        self.status = status
        self.payload = payload
        self.reason = reason
        self.recovered = recovered

    def __repr__(self):
        return 'RefResolution(reference=%r, status=%r, reason=%r)' % (
            self.reference, self.status, self.reason)


class ArrayBoundary(object):
    """Event emitted when parsing reaches the end of a business array."""

    __slots__ = ('path', 'occurrence', 'kind', 'evidence', 'landed',
                 'quarantined', 'reasons')

    def __init__(self, rule, php_array, landed, reasons):
        self.path = php_array.path
        self.occurrence = php_array.occurrence
        self.kind = rule.kind
        self.evidence = php_array
        self.landed = landed
        self.quarantined = isinstance(landed, QuarantinedArray)
        self.reasons = reasons

    def __repr__(self):
        return 'ArrayBoundary(path=%r, occurrence=%r, quarantined=%r)' % (
            self.path, self.occurrence, self.quarantined)


class _Frame(object):

    __slots__ = ('path', 'occurrence', 'pending_key', 'pairs',
                 'occurrence_map', 'php_array')

    def __init__(self, path, occurrence):
        self.path = path
        self.occurrence = occurrence
        self.pending_key = None
        self.pairs = []
        self.occurrence_map = {}
        self.php_array = None


class _BusinessParser(object):
    """Recursive deserializer used whenever business paths are configured.
    It mirrors the tokenizer of :func:`load` but keeps a frame stack with the
    current business path, array occurrence numbers and raw key evidence."""

    def __init__(self, fp, rules, charset, errors, decode_strings,
                 object_hook, array_hook):
        self.fp = fp
        self.charset = charset
        self.errors = errors
        self.decode_strings = decode_strings
        self.object_hook = object_hook
        self.array_hook = array_hook
        self.rules = rules
        self.array_counter = 0
        self.stack = []
        self.review = []
        self.registry = {}

    def _rule_for(self, path):
        for rule in self.rules:
            if _path_matches(rule.path, path, self.charset, self.errors):
                return rule
        return None

    def _expect(self, expected):
        value = self.fp.read(len(expected))
        if value != expected:
            raise ValueError('failed expectation, expected %r got %r'
                             % (expected, value))

    def _read_until(self, delim):
        buf = []
        while 1:
            char = self.fp.read(1)
            if char == delim:
                break
            elif not char:
                raise ValueError('unexpected end of stream')
            buf.append(char)
        return b''.join(buf)

    def _read_scalar(self, type_):
        if type_ == b'n':
            self._expect(b';')
            return None
        if type_ in b'idb':
            self._expect(b':')
            data = self._read_until(b';')
            if type_ == b'i':
                return int(data)
            if type_ == b'd':
                return float(data)
            return int(data) != 0
        if type_ == b's':
            self._expect(b':')
            length = int(self._read_until(b':'))
            self._expect(b'"')
            data = self.fp.read(length)
            self._expect(b'"')
            if self.decode_strings:
                data = data.decode(self.charset, self.errors)
            self._expect(b';')
            return data
        raise ValueError('unexpected opcode')

    def _read_array(self):
        # generator: yields ArrayBoundary events, returns the landed object
        self._expect(b':')
        item_count = int(self._read_until(b':')) * 2
        self._expect(b'{')
        self.array_counter += 1
        parent = self.stack[-1] if self.stack else None
        if parent is None:
            path = ()
        else:
            path = parent.path + (parent.pending_key,)
        frame = _Frame(path, self.array_counter)
        self.stack.append(frame)
        try:
            for index in xrange(item_count):
                value = yield from self._read_value()
                if frame.pending_key is None:
                    frame.pending_key = value
                else:
                    key = frame.pending_key
                    frame.pairs.append((key, value))
                    frame.occurrence_map.setdefault(key, []).append(
                        len(frame.pairs))
                    frame.pending_key = None
            self._expect(b'}')
        finally:
            self.stack.pop()
        landed = self._finalize(frame)
        rule = self._rule_for(frame.path)
        if rule is not None:
            yield ArrayBoundary(rule, frame.php_array, landed,
                                landed.reasons if
                                isinstance(landed, QuarantinedArray) else ())
        return landed

    def _php_array(self, frame):
        if frame.php_array is None:
            frame.php_array = PhpArray(frame.path, frame.occurrence,
                                       frame.pairs, frame.occurrence_map)
        return frame.php_array

    def _finalize(self, frame):
        rule = self._rule_for(frame.path)
        if rule is None:
            # non-business array: behave exactly like a plain array_hook
            return self.array_hook(list(frame.pairs))
        php_array = self._php_array(frame)
        self.registry.setdefault(frame.path, []).append(php_array)
        reasons = rule.classify(php_array)
        if reasons:
            item = ReviewItem(php_array, reasons)
            self.review.append(item)
            return QuarantinedArray(php_array, reasons)
        if rule.kind == 'records':
            return php_array.to_list()
        return SlotTable(php_array)

    def _read_value(self):
        # generator yielding boundary events, returning the parsed value
        type_ = self.fp.read(1).lower()
        if type_ in (b'n', b'i', b'd', b'b', b's'):
            return self._read_scalar(type_)
        if type_ == b'a':
            return (yield from self._read_array())
        if type_ == b'o':
            if self.object_hook is None:
                raise ValueError('object in serialization dump but '
                                 'object_hook not given.')
            self._expect(b':')
            name_length = int(self._read_until(b':'))
            self._expect(b'"')
            name = self.fp.read(name_length)
            self._expect(b'":')
            if self.decode_strings:
                name = name.decode(self.charset, self.errors)
            return self.object_hook(name, self._read_object_members())
        raise ValueError('unexpected opcode')

    def _read_object_members(self):
        # object member arrays stay on the legacy plain-hook path; the
        # opening 'O:...":' colon was already consumed by the caller
        item_count = int(self._read_until(b':')) * 2
        self._expect(b'{')
        result = []
        pending = Ellipsis
        for index in xrange(item_count):
            item = self._read_legacy_value()
            if pending is Ellipsis:
                pending = item
            else:
                result.append((pending, item))
                pending = Ellipsis
        self._expect(b'}')
        return dict(result)

    def _read_legacy_value(self):
        type_ = self.fp.read(1).lower()
        if type_ in (b'n', b'i', b'd', b'b', b's'):
            return self._read_scalar(type_)
        if type_ == b'a':
            self._expect(b':')
            item_count = int(self._read_until(b':')) * 2
            self._expect(b'{')
            result = []
            pending = Ellipsis
            for index in xrange(item_count):
                item = self._read_legacy_value()
                if pending is Ellipsis:
                    pending = item
                else:
                    result.append((pending, item))
                    pending = Ellipsis
            self._expect(b'}')
            return self.array_hook(result)
        if type_ == b'o':
            if self.object_hook is None:
                raise ValueError('object in serialization dump but '
                                 'object_hook not given.')
            self._expect(b':')
            name_length = int(self._read_until(b':'))
            self._expect(b'"')
            name = self.fp.read(name_length)
            self._expect(b'":')
            if self.decode_strings:
                name = name.decode(self.charset, self.errors)
            return self.object_hook(name, self._read_object_members())
        raise ValueError('unexpected opcode')

    def parse(self):
        generator = self._read_value()
        try:
            while 1:
                next(generator)
        except StopIteration as stop:
            return stop.value

    def iter_events(self):
        return self._read_value()


def _normalize_rules(rules):
    if rules is None:
        return []
    if isinstance(rules, dict):
        return [BusinessRule(tuple(path), kind)
                for path, kind in rules.items()]
    return list(rules)


class ImportResult(object):
    """Result of a business-aware import."""

    __slots__ = ('data', 'review', 'registry', 'rules', 'review_history',
                 '_prior_statuses')

    def __init__(self, data, review, registry, rules, review_history=None,
                 prior_statuses=None):
        self.data = data
        self.review = review
        self.registry = registry
        self.rules = rules
        self.review_history = review_history or []
        self._prior_statuses = prior_statuses or {}

    def evidence(self, path, occurrence=None):
        """Retained :class:`PhpArray` evidence for a business path.

        Without an occurrence all stored versions are returned (amended
        imports keep every version); otherwise the matching version.
        """
        versions = self._registry_entries(path)
        if not versions:
            raise KeyError(path)
        if occurrence is None:
            return list(versions)
        for version in versions:
            if version.occurrence == occurrence:
                return version
        raise KeyError((path, occurrence))

    def _registry_entries(self, path):
        for rule_path, versions in self.registry.items():
            if _path_matches(tuple(rule_path), tuple(path)):
                return versions
        return []

    def resolve(self, reference):
        versions = self._registry_entries(reference.path)
        if not versions:
            return RefResolution(reference, REF_UNRESOLVED,
                                 reason='unknown source path %r'
                                        % (reference.path,))
        php_array = versions[-1]
        positions = php_array.occurrences_of(reference.slot)
        if not positions:
            return RefResolution(reference, REF_UNRESOLVED,
                                 reason='slot %r absent at %r'
                                        % (reference.slot, reference.path))
        # A frozen reference belongs to an already approved outer record that
        # points into a quarantined nested array.  It stays unresolved even
        # when pinned to an occurrence; the pinned payload remains
        # independently inspectable through the retained evidence, and the
        # reference only recovers after an amendment lands.
        if reference.frozen and reference.slot in php_array.duplicate_keys:
            return RefResolution(
                reference, REF_FROZEN,
                reason='slot %r is duplicated at %r; the referencing record '
                       'is frozen until the payload is restored'
                       % (reference.slot, reference.path),
                recovered=False)
        if len(positions) == 1:
            status, payload, reason = self._finish_resolution(
                reference, php_array, positions[0])
            return RefResolution(reference, status, payload, reason,
                                 recovered=self._was_blocked(reference))
        if reference.occurrence is None:
            status = REF_FROZEN if reference.frozen else REF_PENDING
            return RefResolution(
                reference, status,
                reason='slot %r occurs %d times at %r; an entry occurrence '
                       'is required' % (reference.slot, len(positions),
                                        reference.path),
                recovered=False)
        try:
            key, value = php_array.entry(reference.occurrence)
        except KeyError:
            return RefResolution(reference, REF_UNRESOLVED,
                                 reason='entry occurrence %r absent at %r'
                                        % (reference.occurrence,
                                           reference.path))
        if not _key_equal(key, reference.slot):
            return RefResolution(reference, REF_UNRESOLVED,
                                 reason='entry %r at %r carries key %r, not '
                                        '%r' % (reference.occurrence,
                                                reference.path, key,
                                                reference.slot))
        status, payload, reason = self._finish_resolution(
            reference, php_array, reference.occurrence)
        return RefResolution(reference, status, payload, reason,
                             recovered=self._was_blocked(reference))

    def _finish_resolution(self, reference, php_array, position):
        key, value = php_array.entry(position)
        return REF_RESOLVED, value, None

    def _was_blocked(self, reference):
        key = (reference.path, reference.slot, reference.occurrence)
        return self._prior_statuses.get(key) in (REF_PENDING, REF_FROZEN)

    def resolve_many(self, references):
        return [self.resolve(reference) for reference in references]

    def __repr__(self):
        return 'ImportResult(review=%d, registered=%d)' % (
            len(self.review), len(self.registry))


def _index_node(node, key):
    if isinstance(node, (dict, SlotTable, PhpArray)):
        return node[key]
    if isinstance(node, (list, tuple)):
        return node[key]
    if isinstance(node, QuarantinedArray):
        raise KeyError('path crosses quarantined array %r' % (node.path,))
    raise KeyError(key)


def _set_index(node, key, value):
    if isinstance(node, dict):
        node[key] = value
    elif isinstance(node, list):
        node[key] = value
    else:
        raise KeyError('cannot set %r on %r' % (key, type(node).__name__))


def _replace_at_path(root, path, value):
    if not path:
        return value
    node = root
    for key in path[:-1]:
        node = _index_node(node, key)
    _set_index(node, path[-1], value)
    return root


def load_business(fp, rules, charset='utf-8', errors=default_errors,
                  decode_strings=False, object_hook=None, array_hook=None):
    """Read one PHP-serialized document applying per-path business rules.

    ``rules`` is either a mapping of ``path -> kind`` (``'records'`` or
    ``'slots'``) or an iterable of :class:`BusinessRule` objects.  Paths are
    tuples of the array keys leading to the array; the root array has the
    empty path.
    """
    if array_hook is None:
        array_hook = dict
    normalized = _normalize_rules(rules)
    parser = _BusinessParser(fp, normalized, charset, errors, decode_strings,
                             object_hook, array_hook)
    root = parser.parse()
    return ImportResult(root, parser.review, parser.registry, normalized)


def loads_business(data, rules, charset='utf-8', errors=default_errors,
                   decode_strings=False, object_hook=None, array_hook=None):
    """Business-aware counterpart of :func:`loads`."""
    return load_business(BytesIO(data), rules, charset, errors,
                         decode_strings, object_hook, array_hook)


def iter_array_boundaries(fp, rules, charset='utf-8', errors=default_errors,
                          decode_strings=False, object_hook=None,
                          array_hook=None):
    """Yield an :class:`ArrayBoundary` at every business array boundary.

    The consumer may stop consuming at any boundary and resume later; the
    generator keeps the frame stack, business paths and occurrence counters,
    so continuation reuses the exact paths and occurrence numbers.
    """
    if array_hook is None:
        array_hook = dict
    normalized = _normalize_rules(rules)
    parser = _BusinessParser(fp, normalized, charset, errors, decode_strings,
                             object_hook, array_hook)
    return parser.iter_events()


class BusinessStream(object):
    """Resumable handle over :func:`iter_array_boundaries`."""

    def __init__(self, fp, rules, **options):
        self._parser = _BusinessParser(
            fp, _normalize_rules(rules),
            options.get('charset', 'utf-8'),
            options.get('errors', default_errors),
            options.get('decode_strings', False),
            options.get('object_hook'),
            options.get('array_hook', dict))
        self._generator = self._parser.iter_events()
        self._finished = False
        self.data = None

    def read_event(self):
        """Advance to the next business array boundary.

        Returns the :class:`ArrayBoundary`, or ``None`` at end of document.
        Between calls the stream is paused with all paths and occurrence
        numbers intact.
        """
        if self._finished:
            return None
        try:
            return next(self._generator)
        except StopIteration as stop:
            self._finished = True
            self.data = stop.value
            return None

    @property
    def review(self):
        return list(self._parser.review)

    @property
    def registry(self):
        return dict(self._parser.registry)


def amend_import(result, path, occurrence, payload, new_key=None,
                 references=None):
    """Return a new :class:`ImportResult` after restoring one original
    payload at ``(path, occurrence)``.

    ``payload`` replaces the value at the 1-based entry occurrence; when
    ``new_key`` is given the entry also receives its corrected original key,
    which is how a duplicated integer key can be repaired.  The target array
    is re-evaluated against its rule and re-landed when it becomes valid.
    Previously issued review items and every prior evidence version remain
    queryable, and references that were blocked by the defect are resolved
    against the corrected evidence.
    """
    path = tuple(path)
    versions = result._registry_entries(path)
    if not versions:
        raise KeyError(path)
    previous = versions[-1]
    new_pairs = []
    for position, key, value in previous.entries():
        if position == occurrence:
            value = payload
            if new_key is not None:
                key = new_key
        new_pairs.append((key, value))
    new_occurrences = {}
    for position, (key, value) in enumerate(new_pairs, 1):
        new_occurrences.setdefault(key, []).append(position)
    amended = PhpArray(path, previous.occurrence, new_pairs,
                       new_occurrences)
    rule = None
    for candidate in result.rules:
        if _path_matches(candidate.path, path):
            rule = candidate
            break
    if rule is None:
        raise KeyError('no business rule for %r' % (path,))
    reasons = rule.classify(amended)
    new_registry = dict((key, list(value))
                        for key, value in result.registry.items())
    new_registry[path] = versions + [amended]
    new_review = []
    review_history = list(result.review_history)
    for item in result.review:
        if item.path == path and item.occurrence == previous.occurrence:
            review_history.append(item)
        else:
            new_review.append(item)
    if reasons:
        landed = QuarantinedArray(amended, reasons)
        new_review.append(ReviewItem(amended, reasons))
    elif rule.kind == 'records':
        landed = amended.to_list()
    else:
        landed = SlotTable(amended)
    new_data = _clone_tree(result.data)
    new_data = _replace_at_path(new_data, path, landed)
    prior_statuses = dict(result._prior_statuses)
    if references is None:
        references = []
    for reference in references:
        prior = result.resolve(reference)
        if prior.status in (REF_PENDING, REF_FROZEN):
            prior_statuses[(reference.path, reference.slot,
                            reference.occurrence)] = prior.status
    new_result = ImportResult(new_data, new_review, new_registry,
                              result.rules, review_history, prior_statuses)
    return new_result


def _clone_tree(node):
    if isinstance(node, dict):
        return dict((key, _clone_tree(value)) for key, value in node.items())
    if isinstance(node, list):
        return [_clone_tree(value) for value in node]
    if isinstance(node, SlotTable):
        clone = SlotTable.__new__(SlotTable)
        object.__setattr__(clone, 'path', node.path)
        object.__setattr__(clone, 'occurrence', node.occurrence)
        object.__setattr__(clone, '_entries',
                           tuple((slot, _clone_tree(value))
                                 for slot, value in node._entries))
        return clone
    if isinstance(node, QuarantinedArray):
        clone = QuarantinedArray.__new__(QuarantinedArray)
        object.__setattr__(clone, 'path', node.path)
        object.__setattr__(clone, 'occurrence', node.occurrence)
        object.__setattr__(clone, 'reasons', node.reasons)
        object.__setattr__(clone, 'evidence', node.evidence)
        return clone
    return node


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


def dumps(data, charset='utf-8', errors=default_errors, object_hook=None):
    """Return the PHP-serialized representation of the object as a string,
    instead of writing it to a file like `dump` does.  On Python 3
    this returns bytes objects, on Python 3 this returns bytestrings.
    """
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


def dump(data, fp, charset='utf-8', errors=default_errors, object_hook=None):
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
    """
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
