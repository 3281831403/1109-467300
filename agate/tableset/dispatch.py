def dispatch(self, checks=None, version=None, **kwargs):
    """
    Create wide dispatch forms from a two-level detail TableSet.

    The result is a :class:`.FormVersion`, which is also the TableSet of wide
    forms. It records the actual headers, the header-to-check mapping and the
    value of every dispatched detail, so that returned forms can later be
    merged with :meth:`.FormVersion.backfill`.

    See :class:`agate.forms.FormVersion` for the parameters.
    """
    from agate.forms import FormVersion

    if version is None and 'version' in kwargs:
        version = kwargs.pop('version')

    return FormVersion(version, checks, tables=self, **kwargs)
