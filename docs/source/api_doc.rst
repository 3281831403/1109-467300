API-Doc
=======

.. autofunction:: resfo.lazy_read

.. autofunction:: resfo.read

.. autofunction:: resfo.write

.. autoclass:: resfo.Format

.. autoclass:: resfo.MESS

.. autoclass:: resfo.array_entry.ResArray
   :exclude-members: is_eof, parse
   :members:

Factory handover convention
---------------------------

.. autofunction:: resfo.read_handover

.. autofunction:: resfo.parse_handover_text

.. autofunction:: resfo.parse_handover_chunks

.. autofunction:: resfo.write_handover_text

.. autofunction:: resfo.write_handover

.. autoclass:: resfo.HandoverVolume
   :members:

.. autoclass:: resfo.HandoverRecord
   :members:

.. autoclass:: resfo.HandoverCell
   :members:

.. autoclass:: resfo.EffectiveLengthTable
   :members:

.. autoclass:: resfo.HandoverManifest
   :members:

.. autoclass:: resfo.RecordAnchor
   :members:

.. autoclass:: resfo.CharCursor
   :members:

.. autoclass:: resfo.ResfoFieldError
   :members:

.. autofunction:: resfo.verify_delivery

.. autofunction:: resfo.reopen_and_verify

.. autofunction:: resfo.recover_handover

.. autofunction:: resfo.handover_to_unformatted_bytes

.. autofunction:: resfo.character_binary_array

