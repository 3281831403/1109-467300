Usage
=====

The basic API is available for working with conventional namelist files and
performing simple operations, such as reading or modifying values.

Users who require more control over parsing and namelist output formatting
should create objects which can be controlled using the properties described
below.


Basic API
---------

.. autofunction:: f90nml.read

.. autofunction:: f90nml.write

.. autofunction:: f90nml.patch

Classes
-------

.. autoclass:: f90nml.parser.Parser
   :members:

.. autoclass:: f90nml.namelist.Namelist(default_start_index=None, [items])
   :members:


Regional (decimal-comma) notation
----------------------------------

Some tables use a regional notation in which the decimal mark is a comma
(``1,25`` denotes ``1.25``) and entries are separated by semicolons
(``a=3;4`` denotes the two integers ``[3, 4]``).  The dialect is selected
explicitly from the table's handoff marker; it is never inferred from the
values.

.. autofunction:: f90nml.reads_west

.. autofunction:: f90nml.read_west

.. autofunction:: f90nml.west_to_dot

.. autofunction:: f90nml.regional.normalize_source

.. autoclass:: f90nml.regional.Dialect
   :members:

.. autoexception:: f90nml.regional.RegionalNamelistError
   :members:
