=========================================================
f90nml - A Fortran namelist parser, generator, and editor
=========================================================

A Python module and command line tool for parsing Fortran namelist files

.. image:: https://github.com/marshallward/f90nml/actions/workflows/testing.yaml/badge.svg?branch=main
   :target: https://github.com/marshallward/f90nml/actions/workflows/testing.yaml

.. image:: https://codecov.io/gh/marshallward/f90nml/graph/badge.svg?token=Ljh25jSMay
   :target: https://codecov.io/gh/marshallward/f90nml

.. image:: https://zenodo.org/badge/DOI/10.5281/zenodo.3245482.svg
   :target: https://doi.org/10.5281/zenodo.3245482


Documentation
=============

The documentation for ``f90nml`` is available from Read The Docs.

   http://f90nml.readthedocs.org/en/latest/


About f90nml
============

``f90nml`` is a Python module and command line tool that provides a simple
interface for the reading, writing, and modifying Fortran namelist files.

A namelist file is parsed and converted into a ``Namelist`` object, which
behaves like a Python ``dict``.  Values are converted from Fortran data types
to equivalent primitive Python types.

The command line tool ``f90nml`` can be used to modify individual values inside
of a shell environment.  It can also be used to convert the data between
namelists and other configuration formats.  JSON and YAML formats are currently
supported.


Quick usage guide
=================

To read a namelist file ``sample.nml`` which contains the following namelists:

.. code-block:: fortran

   &config_nml
      input = 'wind.nc'
      steps = 864
      layout = 8, 16
      visc = 1.0e-4
      use_biharmonic = .false.
   /

we would use the following script:

.. code:: python

   import f90nml
   nml = f90nml.read('sample.nml')

which would would point ``nml`` to the following ``dict``:

.. code:: python

   nml = {
       'config_nml': {
           'input': 'wind.nc',
           'steps': 864,
           'layout': [8, 16],
           'visc': 0.0001,
           'use_biharmonic': False
       }
   }

File objects can also be used as inputs:

.. code:: python

   with open('sample.nml') as nml_file:
       nml = f90nml.read(nml_file)

To modify one of the values, say ``steps``, and save the output, manipulate the
``nml`` contents and write to disk using the ``write`` function:

.. code:: python

   nml['config_nml']['steps'] = 432
   nml.write('new_sample.nml')

Namelists can also be saved to file objects:

.. code:: python

   with open('target.nml') as nml_file:
      nml.write(nml_file)

To modify a namelist but preserve its comments and formatting, create a
namelist patch and apply it to a target file using the ``patch`` function:

.. code:: python

   patch_nml = {'config_nml': {'visc': 1e-6}}
   f90nml.patch('sample.nml', patch_nml, 'new_sample.nml')


Command line interface
----------------------

A command line tool is provided to manipulate namelist files within the shell:

.. code:: sh

   $ f90nml config.nml -g config_nml -v steps=432

.. code-block:: fortran

   &config_nml
      input = 'wind.nc'
      steps = 432
      layout = 8, 16
      visc = 1.0e-4
      use_biharmonic = .false.
   /

See the documentation for details.


Regional decimal-comma notation
-------------------------------

Some regional test-bench tables (for example the West District convention)
write the decimal mark as a comma and separate entries with semicolons:

.. code-block:: fortran

   &control
      gain = 1,25
      response = (1,5;-2,5)
      hold = 1,5;;3,75
      tag = 'C,7; O''BRIEN'
      channels = 3;4 ! 8,5
   /

The dialect is selected explicitly from the handoff marker attached to each
table; ``f90nml`` never guesses the notation from the values.  Enable it
with ``dialect='west'`` (or ``decimal_comma=True``):

.. code:: python

   >>> import f90nml
   >>> nml = f90nml.reads(west_text, dialect='west')
   >>> nml['control']['gain']
   1.25
   >>> nml['control']['response']
   (1.5-2.5j)
   >>> nml['control']['hold']
   [1.5, None, 3.75]
   >>> nml['control']['tag']
   "C,7; O'BRIEN"
   >>> nml['control']['channels']
   [3, 4]

The same read is available through ``f90nml.read_west`` /
``f90nml.reads_west``, ``f90nml.reads_regional`` or a configured
``f90nml.Parser`` (``Parser(decimal_comma=True)``,
``Parser(dialect='west')``, or ``parser.decimal_comma = True``).  Quoted
strings and comments are protected, so commas and semicolons inside a
character literal (and the ``8,5`` in a trailing comment) remain literal
and are not registered as values.

Writing the parsed ``Namelist`` with ``nml.write('control_dot.nml')`` -- or
``f90nml.west_to_dot(west_text)`` for a direct lexical rewrite -- produces
the ordinary dot/comma version.  The native ``f90nml.read`` entry point
(and a standard Fortran reader) reopens that dot version with the same
characters, complex values, empty items and array positions.  The
traditional dot/comma format remains the default and is still accepted by
every entry point.

Malformed regional entries -- a decimal comma with no digits after it, or
a complex value missing its required half -- raise
``f90nml.RegionalNamelistError`` carrying the original table field and
line/column position, instead of forcing the two fragments into a
storable integer.

The command line exposes the same switch; namelist output is always the
traditional dot/comma form:

.. code:: sh

   $ f90nml --decimal-comma west_control.nml control_dot.nml
   $ f90nml --dialect west west_control.nml control_dot.nml


Installation
============

``f90nml`` is available on PyPI and can be installed via pip::

   $ pip install f90nml

The latest version of ``f90nml`` can be installed from source::

   $ git clone https://github.com/marshallward/f90nml.git
   $ cd f90nml
   $ pip install .

conda
-----

There is a conda-forge feedstock (not maintained by the author)::

    $ conda install -c conda-forge f90nml

Information on supported versions and platforms, and detailed installation
instructions using ``conda`` and ``conda-forge`` is available here:

   https://github.com/conda-forge/f90nml-feedstock


Package distribution
--------------------

``f90nml`` is not distributed through any official packaging tools, but it is
available on Arch Linux via the AUR::

   $ git clone https://aur.archlinux.org/python-f90nml.git
   $ cd python-f90nml
   $ makepkg -sri

Volunteers are welcome to submit and maintain ``f90nml`` on other
distributions.


Local install
-------------

Users without install privileges can append the ``--user`` flag to ``pip`` from
the top ``f90nml`` directory::

   $ pip install --user .

If pip is not available, then ``setup.py`` can still be used::

   $ python setup.py install --user

When using ``setup.py`` locally, some users have reported that ``--prefix=``
may need to be appended to the command::

   $ python setup.py install --user --prefix=


YAML support
------------

The command line tool offers support for conversion between namelists and YAML
formatted output.  If PyYAML is already installed, then no other steps are
required.  To require YAML support, install the ``yaml`` extras package::

   $ pip install f90nml[yaml]

To install as a user::

   $ pip install --user .[yaml]


Contributing to ``f90nml``
==========================

Users are welcome to submit bug reports, feature requests, and code
contributions to this project through GitHub.  More information is available in
the `Contributing`_ guidelines.

.. _Contributing: http://f90nml.readthedocs.org/en/latest/contributing.html
