Added
-----

*   Add lazy, resumable pagination for field, array, wildcard, and descendant
    queries.

    ``find_page()`` returns a finite batch plus a JSON-serializable receipt,
    and ``resume_page()`` continues from that receipt in another process.
    Pages preserve the order and duplicate matches of a full ``find()``, and
    resumed matches keep their real parent contexts.

    A ``VersionedSource`` can pin the document version recorded in a receipt
    while the source's ordinary path moves on. Receipts reject a different
    query, a different source version or fingerprint, or an unavailable
    document.
