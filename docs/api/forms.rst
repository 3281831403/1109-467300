=====
Forms
=====

.. automodule:: agate.forms
    :no-members:

.. autosummary::
    :nosignatures:

    agate.forms.FormVersion
    agate.forms.FormCheck
    agate.forms.FormBook
    agate.forms.FormSubmission

Dispatching
-----------

.. autosummary::
    :nosignatures:

    agate.forms.FormVersion
    agate.forms.FormVersion.build
    agate.forms.FormVersion.save
    agate.forms.FormVersion.load
    agate.forms.FormVersion.headers
    agate.forms.FormVersion.check_columns
    agate.forms.dispatch

Backfilling
-----------

.. autosummary::
    :nosignatures:

    agate.forms.FormVersion.backfill
    agate.forms.FormBook.backfill
    agate.forms.backfill_forms

Saving and loading
------------------

.. autosummary::
    :nosignatures:

    agate.forms.FormBook.save
    agate.forms.FormBook.load

.. autoclass:: agate.forms.FormVersion
    :members: build, backfill, save, load
.. autoclass:: agate.forms.FormCheck
.. autoclass:: agate.forms.FormBook
    :members: backfill, save, load
.. autoclass:: agate.forms.FormSubmission
