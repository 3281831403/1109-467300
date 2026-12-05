Obtain Leaf Entities
====================

.. module:: ezdxf.instances

The :mod:`ezdxf.instances` module resolves the installation number of nested
block reference instances. The installation number is not a DXF attribute which
is inherited by the DXF format. The rule belongs to the drawing collection.

Number Resolution
-----------------

.. autofunction:: resolve_unit

.. autofunction:: resolve_installation_number

.. autofunction:: resolve_number

.. autofunction:: installation_number

.. autofunction:: get_installation_number

.. autofunction:: effective_layer

.. autofunction:: instance_path

.. autofunction:: insertion_point

.. autofunction:: station_point

.. autoclass:: UnitResolution

    .. autoproperty:: number

    .. autoproperty:: is_cleared

    .. autoproperty:: is_from_attrib

    .. autoproperty:: is_from_layer_description

.. autoclass:: NumberSource

    .. autoattribute:: CURRENT_ATTRIB

    .. autoattribute:: ANCESTOR_ATTRIB

    .. autoattribute:: LAYER_DESCRIPTION

    .. autoattribute:: CLEARED

Instance Enumeration
--------------------

.. autofunction:: iter_instances

.. autofunction:: iter_block_references

.. autoclass:: Instance

    .. autoproperty:: number

    .. autoproperty:: station

    .. autoproperty:: block_name

    .. autoproperty:: layer

    .. autoproperty:: effective_layers

.. autoclass:: InstancePath

    .. autoproperty:: block_names

    .. autoproperty:: handles

    .. autoproperty:: key

.. autoclass:: InstanceStep

    .. autoattribute:: block_name

    .. autoattribute:: handle

    .. autoattribute:: cell

.. autofunction:: ancestors_of

.. autofunction:: nearest_ancestor_of

.. autofunction:: insertion_point

.. autofunction:: station_point
