Deduplication Support
=====================

This documents the failure-batch deduplication support built on top of
:class:`~logbook.FingersCrossedHandler`.  See :doc:`/dedup` for the
end-to-end workflow and examples.

.. module:: logbook.dedup

.. autoclass:: DeduplicatingFingersCrossedHandler
   :members:

.. autoclass:: ArchiveBackend
   :members:

.. autoclass:: InMemoryArchiveBackend
   :members:

.. autoclass:: ArchiveEntry
   :members:

.. autoclass:: Receipt
   :members:

.. autoclass:: BatchReceipt
   :members:

.. autoclass:: Reference
   :members:

.. autoclass:: ReferencedRecord
   :members:

.. autoclass:: MissingReferenceError
   :members:
