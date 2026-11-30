Normalization Rules
===================

Normalization rules are applied to fields, also in ``schema`` for mappings, as
well when defined as a bulk operation by ``schema`` (for sequences),
``allow_unknown``, ``keysrules`` and ``valuesrules``.  Normalization rules
in definitions for testing variants like with ``anyof`` are not processed.

The normalizations are applied as given in this document for each level in the
mapping, traversing depth-first.

Renaming Of Fields
------------------
You can define a field to be renamed before any further processing.

.. doctest::

   >>> v = Validator({'foo': {'rename': 'bar'}})
   >>> v.normalized({'foo': 0})
   {'bar': 0}

To let a callable rename a field or arbitrary fields, you can define a handler
for renaming. If the constraint is a string, it points to a
:doc:`custom method <customize>`. If the constraint is an iterable, the value
is processed through that chain.

.. doctest::

   >>> v = Validator({}, allow_unknown={'rename_handler': int})
   >>> v.normalized({'0': 'foo'})
   {0: 'foo'}

.. doctest::

   >>> even_digits = lambda x: '0' + x if len(x) % 2 else x
   >>> v = Validator({}, allow_unknown={'rename_handler': [str, even_digits]})
   >>> v.normalized({1: 'foo'})
   {'01': 'foo'}


.. versionadded:: 1.0

.. _purging-unknown-fields:

Purging Unknown Fields
----------------------
After renaming, unknown fields will be purged if the
:attr:`~cerberus.Validator.purge_unknown` property of a
:class:`~cerberus.Validator` instance is ``True``; it defaults to ``False``.
You can set the property per keyword-argument upon initialization or as rule for
subdocuments like ``allow_unknown`` (see :ref:`allowing-the-unknown`). The default is
``False``.
If a subdocument includes an ``allow_unknown`` rule then unknown fields
will not be purged on that subdocument.

.. doctest::

   >>> v = Validator({'foo': {'type': 'string'}}, purge_unknown=True)
   >>> v.normalized({'bar': 'foo'})
   {}

.. versionadded:: 1.0

.. _default-values:

Default Values
--------------
You can set default values for missing fields in the document by using the ``default`` rule.

.. doctest::

   >>> v.schema = {'amount': {'type': 'integer'}, 'kind': {'type': 'string', 'default': 'purchase'}}
   >>> v.normalized({'amount': 1}) == {'amount': 1, 'kind': 'purchase'}
   True

   >>> v.normalized({'amount': 1, 'kind': None}) == {'amount': 1, 'kind': 'purchase'}
   True

   >>> v.normalized({'amount': 1, 'kind': 'other'}) == {'amount': 1, 'kind': 'other'}
   True

You can also define a default setter callable to set the default value
dynamically. The callable gets called with the current (sub)document as the
only argument. Callables can even depend on one another, but normalizing will
fail if there is a unresolvable/circular dependency. If the constraint is a
string, it points to a :doc:`custom method <customize>`.

.. doctest::

   >>> v.schema = {'a': {'type': 'integer'}, 'b': {'type': 'integer', 'default_setter': lambda doc: doc['a'] + 1}}
   >>> v.normalized({'a': 1}) == {'a': 1, 'b': 2}
   True

   >>> v.schema = {'a': {'type': 'integer', 'default_setter': lambda doc: doc['not_there']}}
   >>> v.normalized({})
   >>> v.errors
   {'a': ["default value for 'a' cannot be set: Circular dependencies of default setters."]}

Declared Default Reads
......................
A ``default_setter`` can declare which fields it reads with ``default_reads``.
Declared reads make the dependency explicit: Cerberus sets a default only after
every declared source is available, and it does not invoke the setter while a
source is still pending. Defaults whose reads are callables may select a branch
dynamically, so only fields in the selected branch are awaited.

.. doctest::

   >>> schema = {
   ...     'item': {'rename': 'sku'},
   ...     'sku': {'type': 'string'},
   ...     'zone': {'type': 'string'},
   ...     'rate_v1': {'type': 'number'},
   ...     'rate_v2': {'type': 'number'},
   ...     'default_rate': {
   ...         'type': 'number',
   ...         'default_reads': lambda document: [
   ...             'sku',
   ...             'zone',
   ...             ('rate_v1',) if document['zone'] == 'A' else ('rate_v2',),
   ...         ],
   ...         'default_setter': lambda document: (
   ...             document['rate_v1']
   ...             if document['zone'] == 'A'
   ...             else document['rate_v2']
   ...         ),
   ...     },
   ... }
   >>> v = Validator(schema)
   >>> v.validate({'item': 'S1', 'zone': 'A', 'rate_v1': 10})
   True
   >>> v.document['default_rate']
   10
   >>> v.default_receipt('default_rate').source_origins['sku']
   'item'

A read may be a field name, a dotted path or a tuple of path elements. A
declared setter is not retried while a declared source is unavailable; if the
sources never become available the receipt states whether a real cycle was found
or which source is missing. An explicitly supplied value is a source like any
other, so it cuts off the dependency on that field's own default.

.. doctest::

   >>> schema = {
   ...     'quantity': {'type': 'integer'},
   ...     'default_rate': {
   ...         'default_reads': ['total', 'quantity'],
   ...         'default_setter': lambda document: document['total'] / document['quantity'],
   ...     },
   ...     'total': {
   ...         'default_reads': ['default_rate', 'quantity'],
   ...         'default_setter': lambda document: document['default_rate']
   ...         * document['quantity'],
   ...     },
   ... }
   >>> v = Validator(schema)
   >>> v.validate({'quantity': 2, 'default_rate': 5})
   True
   >>> v.document['total']
   10

Receipts
........
:attr:`~cerberus.Validator.default_receipts` records how every default was
determined. Each :class:`~cerberus.validator.DefaultReceipt` lists the default
rule, the fields that were read, the values that were read and the original
input keys before renaming. Its ``status`` is ``defaulted``, ``missing-source``
or ``circular``. :attr:`~cerberus.Validator.rename_origins` maps renamed fields
back to their input keys.

:class:`~cerberus.validator.DefaultSetter` is available as an alternative to a
mapping; it bundles a callable and its declared reads.

``default_setter`` callables without declared reads keep their previous
behavior, including the existing circular-dependency detection.

.. versionadded:: 1.3.9
   Declared default reads, rename origins and default receipts.

You can even use both ``default`` and :ref:`readonly` on the same field. This
will create a field that cannot be assigned a value manually but it will be
automatically supplied with a default value by Cerberus. Of course the same
applies for ``default_setter``.

.. versionchanged:: 1.0.2
   Can be used in conjunction with :ref:`readonly`.

.. versionadded:: 1.0

.. _type-coercion:

Value Coercion
--------------
Coercion allows you to apply a callable (given as object or the name of a
:ref:`custom coercion method <custom-coercer>`) to a value before the document
is validated. The return value of the callable replaces the new value in the
document. This can be used to convert values or sanitize data before it is
validated.  If the constraint is an iterable of callables and names, the value
is processed through that chain of coercers.

.. doctest::

   >>> v.schema = {'amount': {'type': 'integer'}}
   >>> v.validate({'amount': '1'})
   False

   >>> v.schema = {'amount': {'type': 'integer', 'coerce': int}}
   >>> v.validate({'amount': '1'})
   True
   >>> v.document
   {'amount': 1}

   >>> to_bool = lambda v: v.lower() in ('true', '1')
   >>> v.schema = {'flag': {'type': 'boolean', 'coerce': (str, to_bool)}}
   >>> v.validate({'flag': 'true'})
   True
   >>> v.document
   {'flag': True}

.. versionadded:: 0.9
