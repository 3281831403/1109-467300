Feature Context Free Grammar
============================

.. automodule:: pyformlang.fcfg
   :members:

Feature Structures and Trial Corrections
========================================

A :class:`~pyformlang.fcfg.FeatureStructure` can group several corrections in a
trial round. Starting a transaction returns a
:class:`~pyformlang.fcfg.FeatureStructureTransaction`. Each correction is
applied atomically: when it cannot be unified, only that correction is
discarded, while the corrections accepted before remain visible. The whole
round can then be committed or rolled back.

.. code-block:: python

    from pyformlang.fcfg import FeatureStructure

    base = FeatureStructure.from_text(
        "left=[id=?shared], right=[id=?shared], status=pass")
    left_id = base.get_feature_by_path(["left", "id"])

    transaction = base.begin_transaction()
    transaction.try_apply("left=[id=7], right=[extra=foo], status=reject")
    # The correction is rejected: left.id is still unset, extra is absent
    transaction.try_apply("right=[id=8], status=pass")
    # The shared node is updated: left_id.value is now "8"

    transaction.commit()  # or transaction.rollback()

The nodes returned by ``get_feature_by_path`` are updated in place. A node
kept from before the transaction therefore still designates the same feature
after a commit or a rollback. Likewise, an incoming structure is never
modified by the transaction, so it can be reused on another structure and
still holds its original values.

Accepted corrections are visible to the next corrections of the same round.
When one is rejected, the resulting
:class:`~pyformlang.fcfg.CorrectionResult` carries the error and the field
path responsible, for instance ``result.conflict_field == "left.id"``.

``transaction.report()`` returns a :class:`~pyformlang.fcfg.ChangeReport`
comparing the original and the new values of the features. Its ``to_text()``
method prints a table with the shared fields, their original values and their
new values.
