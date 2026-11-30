# Evidence-vault KV handover exercise

Replays the quality-inspection archive drama against a JetStream KV bucket
without requiring a running `nats-server` (no binary or network is available in
this workspace). The scripted bucket in `scripted_kv.py` reproduces the read
semantics of `nats.key_value.KeyValue` and returns real `KeyValueEntry`
objects built with the package's own header/op helpers.

The clerk's only bucket dependency is the KV read surface (`get`/`_get` plus
the put/delete/purge methods used to replay the caller's flow); against a live
server, `ScriptedKV` is a drop-in replacement for the real `KeyValue` object
(`read_entry` corresponds to `KeyValue._get`).

## Layout

- `scripted_kv.py` — in-memory KV bucket: stream revisions, per-subject
  history eviction, DEL/PURGE markers, and the two read entry points
  (`get` = public PUT-only read, `read_entry` = internal `_get` that also
  exposes markers).
- `handoff_journal.py` — the caller's raw flow records in true publish order:
  detail rows, approvals citing exact revisions, seal-purge notices and
  explicit archive lines.
- `clerk.py` — the archive clerk: verifies cited revisions through the KV read
  entry, freezes originals per case (never replaced by rebuilt rows), tracks
  seal-purges, seals or withholds at archive lines, and saves/reopens a local
  checkpoint.
- `scenarios.py` — the three journals:
  - `freeze-first`: approval 41 is sealed before the B38 purge; approval 46
    arrives later and is withheld by that purge.
  - `purge-before-sealing`: both approvals are fully collected but the purge is
    known before the sealing line, so both are withheld.
  - `unreadable-gap`: old rows disappear without an evidenced purge notice;
    gaps stay pending/missing instead of being guessed as revocations.
- `run_handoff.py` — end-to-end replay, checkpoint handoff and evidence proofs.
- `tests/test_handoff.py` — 22 assertions covering every rule above.

## Run

```bash
# Full narrative replay with audit trail and proofs
PYTHONPATH="nats-core/src:nats-jetstream/src:nats-key-value/src:." \
  python -m archive_handoff.run_handoff

# Test suite (works with the repo venv, no nats-server needed)
PYTHONPATH="nats-core/src:nats-jetstream/src:nats-key-value/src:." \
  .venv/bin/pytest archive_handoff/tests -q
```

## Outcomes demonstrated

- Approval 41 opens as a sealed case: A@30 and B@38 frozen when read, sealed at
  the early archive line; the later B38 purge is attached as a post-seal
  withdrawal, and the receipt still presents the original evidence.
- A deleted and byte-identically rebuilt A gets revision 47; it never replaces
  the frozen A@30 material.
- Approvals 41 and 46 share identical frozen B@38 material while both can still
  read it; only 46 is un-sealed when the purge lands.
- When the bucket alone cannot produce an old revision, ordinary eviction and
  evidenced purge are indistinguishable: the clerk records a pending gap naming
  the missing flow segment rather than inventing a reason.
- A successor reopened from the local checkpoint (frozen real revisions plus
  verified-to position) reaches exactly the uninterrupted run's dispositions
  when replaying the same original flow.
