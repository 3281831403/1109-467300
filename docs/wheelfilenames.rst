Wheel filenames
===============

.. currentmodule:: packaging.wheelfilenames

Generate the shortest official list of wheel filenames for one distribution
from an approved set of compatibility tag triples.

A wheel filename compresses several tags into one name using dot-separated
lists of interpreters, ABIs, and platforms. Every combination of those lists
must be an approved tag, so each generated name covers a complete Cartesian
product of approved tags, and every approved tag appears exactly once across
the generated names.

Reader tools declare the tags they must be able to read together with limits
on the number of values in each compressed list and on the byte length of a
name. A name may only carry a tag a reader requires when that reader accepts
the whole name. The shared list is the shortest possible; ties are broken by
total filename bytes and then by the lexicographic order of the sorted names.

If a reader cannot accept even the shortest legal name containing a tag it
requires, :class:`UnsatisfiableWheelConstraintsError` reports the reader and
the exact tag.

.. versionadded:: 26.4

Usage
-----

.. code-block:: python

   from packaging.tags import Tag
   from packaging.wheelfilenames import (
       WheelFilenameConstraints,
       generate_wheel_filenames,
   )

   approved = frozenset(
       {
           Tag("py3", "none", "any"),
           Tag("py3", "none", "manylinux_2_17_x86_64"),
           Tag("cp311", "none", "manylinux_2_17_x86_64"),
       }
   )
   readers = [
       WheelFilenameConstraints(
           name="legacy-py3",
           required_tags=frozenset({Tag("py3", "none", "any")}),
           max_platforms=1,
       )
   ]
   generate_wheel_filenames("example", "1.0", approved, readers)

Reference
---------

.. automodule:: packaging.wheelfilenames
    :members:
