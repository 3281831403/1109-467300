hdf5storage.regions
===================

.. currentmodule:: hdf5storage.regions

.. automodule:: hdf5storage.regions

.. autosummary::

   RegionSelection
   RegionTickets
   PendingCell
   ValueEntry
   TicketIssue
   as_tickets
   apply_revocations


RegionSelection
---------------

.. autoclass:: RegionSelection
   :members: revoke, to_dict, empty, entries, provenance, cells, pending_cells
   :show-inheritance:


RegionTickets
-------------

.. autoclass:: RegionTickets
   :members: ticket, open, cell, revoke, revoke_cells, provenance, invalid, empty, delivered, to_dict, from_dataset, from_reference
   :show-inheritance:


PendingCell
-----------

.. autoclass:: PendingCell
   :members: to_dict
   :show-inheritance:


ValueEntry
----------

.. autoclass:: ValueEntry
   :members: to_dict
   :show-inheritance:


TicketIssue
-----------

.. autoclass:: TicketIssue
   :members: to_dict
   :show-inheritance:


as_tickets
----------

.. autofunction:: as_tickets


apply_revocations
-----------------

.. autofunction:: apply_revocations
