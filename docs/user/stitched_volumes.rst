Stitched Volumes
================

A backup machine sometimes concatenates several files into a single *volume*.
Seams between the original files are recorded in a journal, but the journal
cannot tell a genuine encoding boundary from a mere transmission break inside
the same encoding segment.  ``charset_normalizer.seams`` replays such a volume
offline and audits every possibility against the site's encoding table, its
recoding budget and the business fields that were copied between byte ranges.

This interface is a verification tool, not a detector.  It never guesses on
its own: a layout only survives when it decodes strictly, respects every
constraint and agrees with every comparable copied field.

Input
-----

The site supplies five things:

- the stitched volume bytes;
- a seam journal, each entry marked ``new_segment`` or
  ``transmission_break``;
- the closed table of encodings that may be used;
- an upper bound on how many times the encoding may change across the volume;
- small groups of business fields that were copied, each copy given as its own
  original byte range.

In Python::

    from charset_normalizer import FieldCopy, SeamMark, VolumeSpec, audit_volume

    spec = VolumeSpec(
        raw=volume_bytes,
        seams=(
            SeamMark(1200, "transmission_break"),
            SeamMark(3000, "new_segment"),
        ),
        allowed_encodings=("shift_jis", "euc_jp", "cp1252", "latin_1"),
        max_changes=2,
        field_copies=(
            FieldCopy((900, 1000), (3100, 3200), "customer_name"),
        ),
    )
    audit = audit_volume(spec)

The same specification can live in JSON next to the volume::

    {
      "volume": "volume.bin",
      "seams": [
        {"offset": 1200, "kind": "transmission_break"},
        {"offset": 3000, "kind": "new_segment"}
      ],
      "allowed_encodings": ["shift_jis", "euc_jp", "cp1252", "latin_1"],
      "max_changes": 2,
      "field_copies": [
        {"first": [900, 1000], "second": [3100, 3200],
         "field_id": "customer_name"}
      ]
    }

and audited from the command line::

    normalizer --audit-volume spec.json
    normalizer --audit-volume spec.json --audit-output audit.json

``raw``, ``raw_hex`` or ``raw_base64`` may be used instead of ``volume`` when
the bytes are supplied inline.

What is decided
---------------

Every seam layout is enumerated.  At a journal mark the audit tries both
readings:

- *transmission break*: the current segment continues and its incremental
  decoder state carries over into the next block, so a multibyte character may
  borrow bytes from both blocks across the seam;
- *new segment*: the current segment must close cleanly at the mark and a
  fresh decoder starts.  A new segment never borrows bytes from before the
  boundary.

A layout is rejected when any segment fails to decode strictly, when the
number of encoding changes exceeds ``max_changes``, or when a copied field
pair whose two ends are *both complete* decodes to different text.  A copy
that cannot be completed (for example because it starts inside a multibyte
character) is never compared, and never by itself disqualifies a layout.

Surviving layouts are ordered with the same candidate ranking that
:func:`charset_normalizer.from_bytes` uses, then by noise and coherence.  The
order is only a hint for browsing: a candidate with a poor score that still
decodes strictly and satisfies every record remains a survivor.

The number of enumerable layouts is bounded by ``max_layouts`` (default
100,000).  When that bound is reached the audit stops and sets
``truncated``; a truncated audit never reports ``unique``.

Results
-------

The returned :class:`~charset_normalizer.seams.VolumeAudit` exposes:

- ``layouts``: every sound layout, best first;
- ``verdicts``: one verdict per journal mark, with ``proven``,
  ``resolved_kind`` and ``backward_borrow``;
- ``resolutions``: how each field copy decoded in each surviving layout,
  including ``ByteSource`` spans against the original blocks;
- ``ambiguities``: fields that decode completely but to more than one text,
  with two full-volume layouts (``bases``) that can be replayed;
- ``unique``: true only when exactly one sound layout survived.

``audit.replay(layout)`` re-decodes a layout strictly from the original bytes.
``audit.replay_blocks(layout)`` re-reads the original blocks in order, carrying
the same decoder across ordinary transmission breaks.  Both are independent
of any cached decoded text.

A single field text is not proof of a unique seam layout.  Several layouts can
produce the same text while disagreeing about whether a mark starts a new
segment; in that case ``unique`` stays ``False`` and the mark is reported as
``ambiguous``.  The audit never claims a unique seam merely because the
decoded text collapsed to one reading.
