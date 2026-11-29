def backfill(self, submissions, versions=None, site=None, round=None, columns=None):
    """
    Merge returned wide forms into this detail TableSet.

    The submissions must identify the dispatch version, site and round they
    belong to, for example using :class:`agate.forms.FormSubmission`. Versions
    that were created or loaded are used when ``versions`` is not given.

    The details are returned in the same grouping, row order and column types
    as this TableSet. Nothing is changed if any submission conflicts with
    another or with the current details.

    See :meth:`agate.forms.FormBook.backfill`.
    """
    from agate.forms import backfill_forms

    return backfill_forms(self, submissions, versions=versions, site=site, round=round, columns=columns)
