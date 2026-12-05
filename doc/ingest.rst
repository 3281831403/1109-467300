
Streaming Ingestion of Delayed TeX Pieces and Field Seals
---------------------------------------------------------

.. automodule:: pylatexenc.ingest

.. contents:: Contents:
   :local:


Overview
~~~~~~~~

Bibliographic transfer batches deliver byte *pieces* (``Chunk``) and field
*seals* (``Seal``) at different times.  The :class:`~pylatexenc.ingest.StreamingIngestor`
appends every piece to an append-only :class:`~pylatexenc.ingest.Ledger` and,
when a fragment is written out, signs it with the original field and the exact
incoming byte ranges (``ByteSpan``).  Ledger records are frozen and the ledger
has no update/delete API, so a signature can never be changed afterwards.

Prefixes that are already determined -- for instance a settleable title
segment, or a manifest-verified TeX segment (``Chunk(verified=True)``) -- are
emitted and signed immediately.  The region around an unresolved piece seam is
held back until a seal confirms whether the two sides are the same column
(``Seal.same_column``) or a column switch (``Seal.new_column``).  An
unfinished control word such as ``\al`` is never signed to a column early,
even though its first bytes are identical under both interpretations.


Worked scenario
~~~~~~~~~~~~~~~

::

    from pylatexenc.ingest import StreamingIngestor, Seal

    r = StreamingIngestor(replacements=[("pha", "PHA")])

    # A title that is already settleable: emitted before any seal.
    r.feed("A Settled Title", chunk_id="title-1", field="title",
           kind="ordinary", settled=True)

    # The verbatim-approved backslash-al, then the next piece.
    r.feed(r"\al", chunk_id="al-1", field="tex", kind="tex", verbatim=True)
    r.feed("pha", chunk_id="pha-1", field="tex", kind="tex")

    # The seal says pha stays in the original TeX column: the two byte
    # positions are signed together as the single control word alpha.
    r.seal(Seal.same_column("seal-1", after_chunk="al-1",
                             field="tex", kind="tex"))
    assert r.output == r"A Settled Title\alpha"
    alpha = r.ledger.entries[-1]
    assert alpha.name == "alpha"
    assert [s.chunk_id for s in alpha.spans] == ["al-1", "pha-1"]

With a column-switch seal instead::

    r.seal(Seal.new_column("seal-2", after_chunk="al-1",
                           field="tex", kind="tex",
                           new_field="ordinary-2", new_kind="ordinary"))
    # The old TeX column settles as control word ``al`` (source ``\al``);
    # a synthetic ``{}`` is inserted at the permitted boundary and recorded
    # separately as handoff-generated; pha is processed as ordinary text.
    assert r.output == r"A Settled Title\al{}PHA"

The same hold-back rule covers Unicode composition: ``e`` followed by a
combining acute composes to ``é`` (NFC, the normalization used by
:func:`pylatexenc.latexencode.utf8tolatex`) only when the seal confirms both
pieces are in the same ordinary column.  Original ``%`` comments keep their
line ending, so the newline terminates the comment and the next column is
read correctly by :class:`pylatexenc.latexwalker.LatexWalker`.

Use :meth:`~pylatexenc.ingest.StreamingIngestor.review` and
:meth:`~pylatexenc.ingest.StreamingIngestor.seam_report` for the seam-by-seam
audit view, including which source pieces were still unconfirmed at the time
each record was signed.


API Reference
~~~~~~~~~~~~~

.. autoclass:: pylatexenc.ingest.StreamingIngestor
   :members:

.. autoclass:: pylatexenc.ingest.Chunk
   :members:

.. autoclass:: pylatexenc.ingest.Seal
   :members:

.. autoclass:: pylatexenc.ingest.ByteSpan
   :members:

.. autoclass:: pylatexenc.ingest.LedgerEntry
   :members:

.. autoclass:: pylatexenc.ingest.Ledger
   :members:

.. autoclass:: pylatexenc.ingest.BatchReplacements
   :members:

.. autofunction:: pylatexenc.ingest.run_stream

.. autofunction:: pylatexenc.ingest.self_check
