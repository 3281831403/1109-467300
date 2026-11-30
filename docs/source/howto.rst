======
How-to
======


How to quickly calculate a CRC/checksum
=======================================
If only one data buffer needs to be processed a CRC/checksum can be generated quickly using the class method
:meth:`.calc`::

    from crccheck.crc import Crc32
    crc = Crc32.calc(data)

If the result is needed as hexstring or bytes use :meth:`.calchex` or :meth:`.calcbytes`, respectively.



How to calculate over multiple data blocks
==========================================
Create an instance and feed all data blocks to :meth:`.process`.
Once done, use :meth:`.final` to get the final result::

    from crccheck.crc import Crc32
    crcinst = Crc32()
    crcinst.process(data1)
    crcinst.process(data2)
    crcinst.process(data3)
    crc = crcinst.final()

The intermediate value can be read using :meth:`.value` and, if required, set again using :meth:`.init`.



How to use a CRC not implemented by the package
===============================================
The package implements all CRCs listed in the
`Catalogue of parametrised CRC algorithms <http://reveng.sourceforge.net/crc-catalogue/>`_.

The general class :class:`crccheck.crc.Crc` can be used for any other CRCs.
You need to provide the CRC parameters. These are described in detail in the publication
`A paninless guide to CRC error detection alogithms <http://www.ross.net/crc/download/crc_v3.txt>`_.

For advanced users is also possible to create an own subclass. See the source code for details.



How to calculate the CRC or checksum of a file
==============================================

You need to provide an interable over all bytes in the file.
For this `mmap <https://docs.python.org/3.5/library/mmap.html>`_ is recommended::

    from mmap import ACCESS_READ, mmap
    from crccheck.crc import Crc32

    with open("somefile.ext", 'rb') as fh, mmap(fh.fileno(), 0, access=ACCESS_READ) as mm:
        crc = Crc32.calc((b[0] for b in mm))



How to check a revised archive in original coordinates
======================================================
The :mod:`crccheck.revision` module keeps the original byte stream and a
revision table.  Revisions always name zero-based ``[start, stop)`` spans in
the original stream, even after earlier insertions or deletions have shifted
the text::

    from crccheck.checksum import Checksum32
    from crccheck.revision import Archive

    archive = Archive(bytes.fromhex("010203040506070809"))
    archive.insert(4, bytes.fromhex("0a0b"))  # before original index 4
    archive.delete(6, 7)                       # original 07, not shifted 05

    old = archive.check(Checksum32, (1, 9), version="old")
    new = archive.check(Checksum32, (1, 9), version="new")
    short = archive.check(Checksum32, (2, 9), version="new")

The window numbers are read in the selected version, grouped from that
window's first byte.  A short window may end with an incomplete four-byte
group; that tail is skipped and reported in ``receipt.skipped``.  Each
receipt reports ``version``, ``start``, ``stop``, ``skipped`` and ``value``.

For repeated checks after many revisions, build an
:class:`~crccheck.revision.ArchiveLedger`.  Its first pass records group
aggregates for the original stream; later revisions only split or replace the
pieces they touch, so the shifted tail is not rechecked and a short query does
not reread the whole window::

    from crccheck.revision import ArchiveLedger

    ledger = ArchiveLedger(original_bytes)
    ledger.replace(100, 104, new_bytes)
    receipt = ledger.check(Checksum32, (100, 108), version="new")
