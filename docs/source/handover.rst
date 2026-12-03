Factory handover quoting convention
=====================================

The factory handover text is formatted RES in which character cells use
the Fortran-style escaping rule: a real single quote (apostrophe) inside
a string is written as two consecutive single quotes. Fields are
separated by whitespace and every other character -- including trailing
business spaces -- is significant.

For example a ``C008`` record carrying the four values
``O'BRIEN``, an empty string, ``A'`` (a real trailing apostrophe) and
``B `` (``B`` followed by one business space) is written as::

    'WELLNAME' 4 'C008' 'O''BRIEN' '' 'A''' 'B '

The third cell ``A'`` renders as ``'A'''``: the opening quote, ``A``,
the doubled apostrophe ``''`` and the closing quote, i.e. three
consecutive quotes at the end of the cell.

Reading
-------

The ordinary :func:`resfo.read` and :func:`resfo.lazy_read` entry points
understand the doubled-quote convention and return the decoded effective
values, so the example above yields::

    ["O'BRIEN", "", "A'", "B "]

For the full handover workflow -- declared-width binary character
members, effective lengths, source offsets, chunk-safe parsing and
manifest recovery -- use :func:`resfo.read_handover` (or
:func:`resfo.parse_handover_text` / :func:`resfo.parse_handover_chunks`)::

    from resfo import read_handover

    volume = read_handover("delivery.res")
    record = volume.records[0]

    record.values            # ["O'BRIEN", "", "A'", "B "]
    record.effective_lengths # [7, 0, 2, 2]
    record.type              # b"C008"
    record.width             # 8
    record.start_offset      # character offset of the record in the volume

    record.binary_array.tolist()
    # [b"O'BRIEN ", b"        ", b"A'      ", b"B       "]

Each :class:`resfo.HandoverCell` carries the decoded ``value``, its
``effective_length`` (the number of effective ASCII bytes), the declared
``width`` and the ``binary`` member: the ASCII value right-padded with
spaces to the declared width. The empty cell is therefore eight spaces
with effective length ``0``; the business space in ``B `` counts towards
the effective length ``2`` and is not removed together with the padding
bytes.

The binary members can be handed to the existing binary (unformatted)
receiving library::

    from resfo import handover_to_unformatted_bytes

    binary_volume = handover_to_unformatted_bytes(volume)
    # ... write/send binary_volume, or pass record.binary_array to
    #     resfo.write(..., fileformat=resfo.Format.UNFORMATTED)

Effective-length table
----------------------

The delivery is accompanied by an effective-length table registered by
original record occurrence number and one-based field (cell) index. It
has exactly one row per binary character member and is the authoritative
source of effective lengths -- old values are never recovered by
stripping padding bytes from a new volume::

    table = volume.length_table
    table.get(1, 4)          # 2 (the significant "B " cell)

    table.write("lengths.table")
    reloaded = resfo.read_length_table("lengths.table")

    report = volume.verify(length_table=reloaded)
    assert report.ok

A sidecar table is a simple text file with one row per cell::

    # record_occurrence field_index effective_ascii_length
    1 1 7
    1 2 0
    1 3 2
    1 4 2

Chunked delivery
----------------

Volumes may be fed in chunks, and consecutive quotes can straddle a
chunk boundary -- including a chunk that ends exactly on a quote whose
meaning (escaped apostrophe versus closing delimiter) is only confirmed
by the next chunk. :class:`resfo.CharCursor` keeps the pending quote
state across chunks, and parsing the same legal stream with different
chunkings produces identical record offsets, effective lengths and
binary products::

    chunks = [text[i : i + 13] for i in range(0, len(text), 13)]
    volume = resfo.parse_handover_chunks(chunks)

Errors
------

An unpaired apostrophe or an effective ASCII byte span longer than the
declared width raises :class:`resfo.ResfoFieldError` without truncating
or skipping the value. The error carries the one-based record occurrence
number, the one-based value index and the source position::

    try:
        resfo.parse_handover_text("'W' 1 'C008' 'O'BRIEN'")
    except resfo.ResfoFieldError as exc:
        exc.record_index   # 1
        exc.value_index    # 1
        exc.position       # SourcePosition(offset=..., line=..., column=...)
        str(exc)           # names 第 1 次记录、第 1 个值 and the source location

Manifest and recovery
---------------------

The approved delivery manifest (交割单) records the true record count
and the approved start offset of every record::

    manifest = resfo.HandoverManifest.from_records(volume.records)
    manifest.write("manifest.json")

If a confirmed preceding record is followed by a damaged record, recovery
may only re-align at the manifest-approved start of the following
record. A line resembling a new keyword inside the damaged value is
never used as a speculative recovery point::

    recovered = resfo.recover_handover("damaged.res", manifest)
    for event in recovered.events:
        print(event.record_index, event.error.kind, event.resumed_at_offset)

A delivery can be reopened and certified by its true record count
together with the sidecar table and manifest::

    report = resfo.reopen_and_verify(
        "delivery.res",
        table_path="lengths.table",
        manifest_path="manifest.json",
    )
    assert report.ok, report.mismatches

Writing re-readable text
------------------------

Use :func:`resfo.write_handover_text` (or :func:`resfo.write_handover`)
to write effective cell content with apostrophes doubled and the
original declared type preserved. Unlike the classic formatted writer's
array-width padding, the handover writer keeps each cell's effective
content verbatim (so an empty value stays ``''`` and a trailing business
space is preserved)::

    text = resfo.write_handover_text(volume.records)
    assert "'O''BRIEN' '' 'A''' 'B '" in text
    assert resfo.parse_handover_text(text).record_count == 2

The standard :func:`resfo.write` with ``fileformat=resfo.Format.FORMATTED``
also escapes embedded apostrophes, so its output remains re-readable by
the quote-aware reader. Keywords continue to follow their original
restrictions (exactly the 8-character keyword field, no embedded
single quotes).
"""
