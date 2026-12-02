"""A Fortran 90 namelist parser and generator.

:copyright: Copyright 2014 Marshall Ward, see AUTHORS for details.
:license: Apache License, Version 2.0, see LICENSE for details.
"""
from f90nml.namelist import Namelist
from f90nml.parser import Parser
from f90nml.regional import (
    Dialect,
    RegionalDialect,
    STANDARD_DIALECT,
    WEST_DIALECT,
    RegionalNamelistError,
    WestNamelistError,
    RegionalParseError,
    RegionalError,
    WestError,
    resolve_dialect,
    normalize_source,
    reads_regional,
    read_regional,
    west_to_dot,
    to_dot_version,
    read_west_namelist,
    reads_west_namelist,
)
from f90nml.version import __version__

__all__ = [
    'Namelist',
    'Parser',
    '__version__',
    'read',
    'reads',
    'write',
    'patch',
    'read_west',
    'reads_west',
    'read_regional',
    'reads_regional',
    'read_west_namelist',
    'reads_west_namelist',
    'west_to_dot',
    'to_dot_version',
    'normalize_source',
    'resolve_dialect',
    'Dialect',
    'RegionalDialect',
    'STANDARD_DIALECT',
    'WEST_DIALECT',
    'RegionalNamelistError',
    'WestNamelistError',
    'RegionalParseError',
    'RegionalError',
    'WestError',
]


def read(nml_path, dialect=None, decimal_comma=None, **dialect_options):
    """Parse a Fortran namelist file and return its contents.

    File object usage:

    >>> with open(nml_path) as nml_file:
    >>>     nml = f90nml.read(nml_file)

    File path usage:

    >>> nml = f90nml.read(nml_path)

    Regional notation (e.g. the West District comma-decimal / semicolon
    convention) is selected explicitly via ``dialect='west'`` or
    ``decimal_comma=True``; the default ``'standard'`` dialect uses the
    traditional dot/comma notation.

    This function is equivalent to the ``read`` function of the ``Parser``
    object.

    >>> parser = f90nml.Parser()
    >>> nml = parser.read(nml_file)
    """
    parser = Parser(dialect=dialect, decimal_comma=decimal_comma,
                    **dialect_options)
    return parser.read(nml_path)


def reads(nml_string, dialect=None, decimal_comma=None, **dialect_options):
    """Parse a Fortran namelist string and return its contents.

    >>> nml_str = '&data_nml x=1 y=2 /'
    >>> nml = f90nml.reads(nml_str)

    The West District regional notation can be read explicitly with
    ``f90nml.reads(west_str, dialect='west')`` or
    ``f90nml.reads(west_str, decimal_comma=True)``.

    This function is equivalent to the ``reads`` function of the ``Parser``
    object.

    >>> parser = f90nml.Parser()
    >>> nml = parser.reads(nml_str)
    """
    parser = Parser(dialect=dialect, decimal_comma=decimal_comma,
                    **dialect_options)
    return parser.reads(nml_string)


def read_west(nml_path):
    """Read a West District namelist file (comma decimal, semicolon entries).

    Equivalent to ``f90nml.read(nml_path, dialect='west')``.  The parsed
    :class:`Namelist` contains native Python types and can be written with
    :func:`write` to produce the ordinary dot/comma version for a native
    Fortran receiving cabinet.
    """
    parser = Parser(dialect=WEST_DIALECT)
    return parser.read(nml_path)


def reads_west(nml_string):
    """Read a West District namelist string (comma decimal, semicolon entries).

    Equivalent to ``f90nml.reads(nml_string, dialect='west')``.
    """
    parser = Parser(dialect=WEST_DIALECT)
    return parser.reads(nml_string)


def write(nml, nml_path, force=False, sort=False):
    """Save a namelist to disk using either a file object or its file path.

    File object usage:

    >>> with open(nml_path, 'w') as nml_file:
    >>>     f90nml.write(nml, nml_file)

    File path usage:

    >>> f90nml.write(nml, 'data.nml')

    This function is equivalent to the ``write`` function of the ``Namelist``
    object ``nml``.

    >>> nml.write('data.nml')

    By default, ``write`` will not overwrite an existing file.  To override
    this, use the ``force`` flag.

    >>> nml.write('data.nml', force=True)

    To alphabetically sort the ``Namelist`` keys, use the ``sort`` flag.

    >>> nml.write('data.nml', sort=True)
    """
    # Promote dicts to Namelists
    if not isinstance(nml, Namelist) and isinstance(nml, dict):
        nml_in = Namelist(nml)
    else:
        nml_in = nml

    nml_in.write(nml_path, force=force, sort=sort)


def patch(nml_path, nml_patch, out_path=None):
    """Create a new namelist based on an input namelist and reference dict.

    >>> f90nml.patch('data.nml', nml_patch, 'patched_data.nml')

    This function is equivalent to the ``read`` function of the ``Parser``
    object with the patch output arguments.

    >>> parser = f90nml.Parser()
    >>> nml = parser.read('data.nml', nml_patch, 'patched_data.nml')

    A patched namelist file will retain any formatting or comments from the
    original namelist file.  Any modified values will be formatted based on the
    settings of the ``Namelist`` object.
    """
    parser = Parser()

    return parser.read(nml_path, nml_patch, out_path)
