Welcome to |project| documentation!
===================================

.. sidebar-links::
   :home:
   :pypi:

.. toctree::
   :maxdepth: 1

   history


.. tidelift-referral-banner::

.. automodule:: zipp
    :members:
    :undoc-members:
    :show-inheritance:

.. automodule:: zipp.glob
    :members:
    :undoc-members:
    :show-inheritance:


Nested ZIP volumes and approved byte ranges
===========================================

A quarterly outer volume (外卷) carries whole shard ZIP artifacts as
its entries (for example ``raw.zip`` written with ``stored`` and
``packed.zip`` written with ordinary ``Deflate``).  Cold-storage
handover may approve only a few original byte ranges ("windows") of the
outer file.  :mod:`zipp.nested` turns those grants into an independent
:class:`zipp.Path` browser for each inner volume (内卷), with a
directory, per-member status and provenance for every result.

The coordinate spaces are kept explicit:

- outer physical offsets index bytes of the outer volume and are the
  only offsets the :class:`~zipp.nested.RangeGrant` authorizes;
- inner logical offsets index the independently browsed inner image --
  a stored entry mapped linearly (``outer_data_start + inner_offset``),
  or the bytes produced by decompressing a fully granted Deflate outer
  body.  Logical offsets are never reported as outer physical positions.

Typical usage::

    from zipp import ByteRange, NestedVolume, RangeGrant

    grant = RangeGrant([
        ByteRange(start, stop, kind='outer-local-header',
                  label='raw.zip:outer-local-header'),
        ByteRange(start, stop, kind='inner-tail-directory',
                  label='raw.zip:inner-eocd-and-central-directory'),
        ByteRange(start, stop, kind='inner-member-window',
                  label='raw.zip:report.csv:inner-local-header+body'),
    ])
    volume = NestedVolume('outer-quarterly.zip', grant)

    raw = volume.inner('raw.zip')          # windowed-stored inner Path
    list(raw.path.iterdir())               # evidence-backed directory
    raw.read('report.csv')                 # member bytes through the windows
    report = raw.read_member('report.csv')  # bytes + MemberEvidence

    catalog = volume.catalog().as_dict()    # entries, member numbers,
                                            # statuses and source ranges

A Deflate outer entry whose compressed body is only partially granted
is reported as ``sealed`` (no inner Path); the stored-entry linear
offset formula is not used to guess its ranges.  Once the whole body is
granted, ``volume.inner('packed.zip')`` decompresses it into a normal
inner image (``deflated-image`` mode) and the same catalog/report flow
applies.  Every guarded read is checked against the grant and recorded
in an audit trail, so an unapproved large member is listed from the
central directory but never read.

The complete ``raw.zip`` / ``packed.zip`` sample with computed windows
and 31 evidence checks is built by ``tests/nested_fixture.py`` and
verified end-to-end by ``tests/nested_scenario.py`` (exit status 0 means
all prompt requirements are evidenced)::

    python tests/nested_scenario.py            # human-readable report
    python tests/nested_scenario.py --json evidence.json

Ordinary single-layer ``zipp.Path`` usage is unchanged.

.. automodule:: zipp.nested
    :members:
    :undoc-members:
    :show-inheritance:


Indices and tables
==================

* :ref:`genindex`
* :ref:`modindex`
* :ref:`search`
