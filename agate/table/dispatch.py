def dispatch(self, checks=None, version=None, **kwargs):
    """
    Create wide dispatch forms from a detail table.

    See :class:`agate.forms.FormVersion` for the parameters.
    """
    from agate.forms import FormVersion

    if version is None and 'version' in kwargs:
        version = kwargs.pop('version')

    return FormVersion(version, checks, tables=self, **kwargs)
