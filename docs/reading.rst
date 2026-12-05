Reading operations
==================

.. note::

   Starting from version 3, **all of the methods on this page** can return a ``NeedTANResponse`` instead of actual
   data if your bank requires a TAN. You should then enter a TAN, read our chapter :ref:`tans` to find out more.

Fetching your bank accounts
---------------------------

The most simple method allows you to get all bank accounts that your user has access to:

.. autoclass:: fints.client.FinTS3Client
   :noindex:
   :members: get_sepa_accounts

This method will return a list of named tuples of the following type:

.. autoclass:: fints.models.SEPAAccount

You will need this account object for many further operations to show which account you want to operate on.

.. _information:

Fetching bank information
-------------------------

During the first interaction with the bank some meta information about the bank and your user is transmitted
from the bank.

.. autoclass:: fints.client.FinTS3Client
   :members: get_information
   :noindex:


Fetching account balances
-------------------------

You can fetch the current balance of an account with the ``get_balance`` operation.

.. autoclass:: fints.client.FinTS3Client
  :members: get_balance
  :noindex:

This method will return a list of ``Balance`` objects from the ``mt-940`` library. You can find more information
in `their documentation <https://mt940.readthedocs.io/en/latest/mt940.html#mt940.models.Balance>`_.

.. _transactions:

Reading account transactions
----------------------------

You can fetch the banking statement of an account within a certain timeframe with the ``get_transactions``
operation.

.. autoclass:: fints.client.FinTS3Client
   :members: get_transactions, get_transactions_xml
   :noindex:

This method will return a list of ``Transaction`` objects from the ``mt-940`` library. You can find more information
in `their documentation <https://mt940.readthedocs.io/en/latest/mt940.html#mt940.models.Transaction>`_.


Fetching holdings
-----------------

You can fetch the holdings of an account with the ``get_holdings`` method:

.. autoclass:: fints.client.FinTS3Client
   :members: get_holdings
   :noindex:

This method will return a list of ``Holding`` objects:

.. autoclass:: fints.models.Holding

Reconciling archived holdings
-----------------------------

``fints.mt535`` is an offline parser and reconciler for archived MT535
fragments. It does not contact a bank and keeps the original text, one-based
inclusive line ranges, and exact decimal values.

.. code-block:: python

   from fints.mt535 import HoldingsReconciler, Correction, Receipt

   reconciler = HoldingsReconciler()
   reconciler.sign("archive/morning.mt535", version_id="morning")
   reconciler.sign("archive/night.mt535", version_id="night")

   # A correction is applied only when evidence ties it to an occurrence.
   reconciler.submit(Correction(
       "C1", "SUBBAL", position_id="X", amount="40", currency="USD",
       isin="DE0000000001", candidates=("A", "B"), approved_level="SUBBAL",
   ))

   # Re-open any signed version with its original FIN/SUBBAL line ranges.
   reconciler.reopen("morning").fins

A HOLD directly under ``FIN`` is the local-currency total. A HOLD inside a
``SUBBAL`` belongs only to that position and is never promoted to the total.
``USD0,00`` is a reported zero; ``USD`` without an amount is a pending
``no_value`` state. An unclosed FIN/SUBBAL is reported separately and is not
signed. A standalone ``-`` only terminates a fragment when it occupies the
whole line, so long product names remain intact.
