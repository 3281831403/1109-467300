# Inventory notice sign-off audit

Forensic review of several offline EML copies of one stock-taking notice.
The notice body, the forwarded original and the inner/outer attachments can
all be named `stock.csv`. This package reopens the local originals with
`mail-parser`, hashes each attachment on two bases and produces a
re-checkable allocation of actual attachments to sign-batch receipts.

## The two digest bases

A receipt uses exactly one of these bases:

- `content` — the file bytes after the MIME transfer encoding is removed
  (`Message.get_payload(decode=True)`). Two transmissions of the same file
  match here even when their wire encodings differ.
- `representation` — the exact encoded body bytes that were transmitted,
  read straight from the original file. Gateway line re-folding changes this
  digest while leaving the content digest untouched.

The Python `email` package re-folds base64 (`as_bytes()`) and strips the
terminating CRLF (`get_payload(decode=False)`), so neither call returns the
transmitted bytes. `audit/wire.py` scans the raw file using only the wire
boundary delimiters and never re-encodes. Per RFC 2046 section 5.1.1 the
CRLF immediately before a boundary belongs to the delimiter line, so the
representation body excludes that transport CRLF; this matches
`get_payload(decode=False)` and lets every receipt be re-checked both ways.

## Policy rules enforced

1. A receipt matches an occurrence only when its candidate table references
   that physical occurrence, the filename agrees and its digest matches on
   the receipt's own basis.
2. One sign batch must complete all its receipts against one actual
   attachment. If every receipt passes alone but no single occurrence serves
   them all, the batch is a conflict.
3. Two batches cannot share an occurrence unless a trusted transit relation
   sets `allows_reuse: true`. A reused Message-ID never grants reuse.
4. A candidate whose MIME layer is absent is reported unproven and names the
   candidate that could not be established.

## Scenarios

`tables/receipt_candidates.json` holds two candidate sets over the same
receipts:

- `baseline` — sign batch A may use outer or inner; B may use outer or
  inner but carries a representation digest that only the outer satisfies.
  Result: B takes the outer `1.2`, A takes the actual inner `1.3.1.2`.
- `a_outer_only` — A's candidate is restricted to the outer. A and B then
  both need the outer with no reuse permission, producing a conflict even
  though each digest still verifies individually.

Other fixed outcomes: the separately registered return copy (same
Message-ID, different transit layer) is signed from its own occurrence and
never inherits the earlier attachment; the outer-only/incomplete mail leaves
the inner-layer receipt unproven.

## Layout

- `mail/` — original EML files, including a gateway re-folded inner part and
  an incomplete envelope missing the inner layer.
- `receipts/` — one JSON receipt per sign entry (`mime_path` may be null).
- `tables/` — citable Message-IDs, trusted transit relations and per-receipt
  candidate originals for each scenario.
- `audit/reports/` — re-checkable Markdown and JSON tables, plus extracted
  content/representation evidence bytes.
- `audit/history/` — append-only ledger and write-once snapshots; reruns
  preserve earlier signings.
- `tests/` — wire fidelity, allocation/conflict and history tests.

## Reproduce

```bash
python -m audit.build_fixtures   # (re)generate mail, receipts, tables
python -m audit.report           # index with mail-parser and write reports
python -m pytest tests -o addopts=""
```

Every digest is computed by the code rather than hand-typed, and each
allocation record stores the source mail, MIME path, on-disk encoding
location (byte offset, line count and width) and both digest values.
Re-hashing the files under `audit/reports/evidence/` reproduces the report
digests without any library.

## RFC notes

- RFC 2045 section 6 — transfer encodings; base64 line breaks are transport
  artifacts removed on decode.
- RFC 2046 sections 5.1.1 and 5.2.1 — multipart boundary delimiters and the
  `message/rfc822` nesting used to attribute an inner attachment to its
  enclosing Message-ID.
- RFC 5322 sections 3.6.4 and 3.6.8 — Message-ID and MIME header structure.
