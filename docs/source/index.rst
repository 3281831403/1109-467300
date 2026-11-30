python-cabarchive
=================

.. toctree::
   :maxdepth: 2
   :caption: Contents:

.. automodule:: cabarchive
   :imported-members:
   :members:
   :undoc-members:
   :show-inheritance:

Indices and tables
==================

* :ref:`genindex`
* :ref:`search`

Split cabinets
==============

Multi-volume cabinets are opened explicitly with the delivered local volumes,
which may arrive in any order and may still be incomplete:

.. code-block:: python

    from cabarchive import read_volumes

    result = read_volumes(["vol1.cab", "vol3.cab"])
    archive = result.primary
    print(archive.status)            # CabSetStatus.MISSING
    print(archive.missing_volumes)   # ("vol2.cab",)
    print(archive["note.txt"].status)   # CabFileStatus.READY
    print(archive["sample.bin"].status) # CabFileStatus.MISSING
    print(archive["note.txt"].volume_refs)
    # (CabBlockRef(volume='vol1.cab', folder=0, index=0),)

Volumes are matched by their CFHEADER chain, not by local file name:
``setID``, ``iCabinet`` and the registered previous/next names must agree.
A same-named volume that points back to another cabinet is reported as a
``relation-mismatch`` issue naming both local files, and remains in a separate
group returned by ``result.groups``.
