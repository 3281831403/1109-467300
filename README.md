# python-cabarchive

Contributors welcome, either adding new functionality or fixing bugs.

Documentation available here: https://python-cabarchive.readthedocs.io/

See also: https://msdn.microsoft.com/en-us/library/bb417343.aspx

# Release Process

These notes are probably only for the maintainer of this module!

    make pkg
    ./env/bin/twine upload dist/*

# Split cabinets

`CabArchive.from_volumes(...)` (or `cabarchive.read_volumes(...)`) opens a
multi-volume cabinet set from the local volumes that were actually delivered.
Order does not matter, missing volumes are reported, and each file records the
volumes and CFDATA blocks needed to rebuild it.
