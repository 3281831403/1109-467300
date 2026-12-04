===================
agate-dbf |release|
===================

.. include:: ../README.rst

Install
=======

To install:

.. code-block:: bash

    pip install agate-dbf

For details on development or supported platforms see the `agate documentation <http://agate.readthedocs.org>`_.

Usage
=====

agate-dbf uses a monkey patching pattern to add read for dbf files support to all :class:`agate.Table <agate.table.Table>` instances.

.. code-block:: python

    import agate
    import agatedbf

Importing agate-dbf adds new methods to :class:`agate.Table <agate.table.Table>`.

.. code-block:: python

    table = agate.Table.from_dbf('examples/test.dbf')

    print(table)

===
API
===

.. autofunction:: agatedbf.table.from_dbf

Delivery planning
=================

The legacy billing module plans column delivery after reading the real DBF
field descriptors.  N columns keep their signed byte width, scale and
decimal-point permission; C columns stay plain text.  Numeric values are
never rounded, so capacities are checked against the full approved domain
(including an end-to-end work order in ``examples/delivery_planning.py``).

.. autoclass:: agatedbf.dispatch.ColumnSpec
    :members:

.. autoclass:: agatedbf.dispatch.RouteSpec
    :members:

.. autoclass:: agatedbf.dispatch.DeliveryPlanner
    :members:

.. autofunction:: agatedbf.dispatch.numeric_token

.. autofunction:: agatedbf.dispatch.numeric_requirements

.. autofunction:: agatedbf.dispatch.write_dbf

.. autofunction:: agatedbf.dispatch.read_source_rows

Authors
=======

.. include:: ../AUTHORS.rst

Changelog
=========

.. include:: ../CHANGELOG.rst

License
=======

.. include:: ../COPYING

Indices and tables
==================

* :ref:`genindex`
* :ref:`modindex`
* :ref:`search`
