# Dispatch 855 Batch Reconciliation Example

This scenario demonstrates the dispatch desk reading two real X12 `855`
Purchase Order Acknowledgment revisions through Stupidedi's `PO1 -> ACK`
parse path, then publishing original-PO1-line confirmations and shared
physical-batch deliveries.

## Scenario Result

The order `PO-59488` has two original PO1 lines, each ordering 24 pieces:

- PO1 line `1`: red buckle `RED-BUCKLE`
- PO1 line `2`: blue buckle `BLUE-BUCKLE`

Warehouse signature gives physical batch `X` a shared total of 24 pieces. Both
initial REV-01 ACKs reference the same outer package `OUTER-X`:

- Line 1 reports 2 cases with allowance `PO4*12**CA`: `2 × 12 = 24` pieces.
- Line 2 reports 2 cases with allowance `PO4*6**CA`: `2 × 6 = 12` pieces.

The two ACK extrapolations gross to `24 + 12 = 36` pieces against only 24
signed pieces in batch `X`. The engine publishes a 12-piece common excess
exception and never signs the shared batch as 36.

The signed REV-02 ACK for line 1 confirms 12 pieces on batch `X`. Line 2 has
no later revision and remains valid under its original allowance for another 12
pieces. The effective shared-batch allocation is therefore exactly `12 + 12 = 24`.

| Confirmation item | Source | Original PO1 line | Original batch / outer | Confirmed | Delivered | Still modifiable |
|---|---|---:|---|---:|---:|---:|
| `PO-59488-R2-L1-A1` | REV-02 `ACK*IA*12*PC` | 1 `RED-BUCKLE` | `X` / `OUTER-X` | 12 | 6 | 6 |
| `PO-59488-R1-L2-A1` | REV-01 `ACK*IP*2*CA` + `PO4*6` | 2 `BLUE-BUCKLE` | `X` / `OUTER-X` | 12 | 0 | 12 |
| `WH-CONF-59488-U1` | Warehouse shared-batch scan | unresolved | `X` / `OUTER-X` | 0 confirmed; 3 claimed | 0 | pending review |

The active departure signoff `DSP-59488-L1-X-001` links six shipped pieces to
line 1, ACK `PO-59488-R2-L1-A1`, batch `X`, shipment `SHP-59488-RED-001`, and
outer `OUTER-X`. Those six pieces remain locked to the original warehouse
association.

The subsequent move request `CHG-59488-L1-OUTER-Y` asks to move all 24 line-1
pieces to `Y` / `OUTER-Y`. The relocation plan preserves the six delivered
pieces on `X` and proposes an 18-piece target share on `Y`:

- 6 undelivered pieces from the confirmed line-1 share on `X`
- 12 pieces from the unconfirmed part of the 24-piece order line
- `6 preserved delivered + 18 new target share = 24 requested`

The unresolved confirmation `WH-CONF-59488-U1` is listed separately as pending
review because its original PO1 line cannot be determined. Its provable batch,
outer package, and three-piece claim are retained and excluded from confirmed
totals.

When withdrawal signoff `WD-59488-L1-X-001` is supplied, the six-piece delivery
is marked withdrawn. Line 1 returns to `0 delivered / 12 modifiable`, total
modifiable shares return to 24, and batch `X` physical on-hand is recalculated
to 24.

## Files

- `edi/PO-59488-855-revision-01.edi`: original REV-01 with both PO1 lines,
  PO4 pack allowances, and initial batch/outer ACK reports.
- `edi/PO-59488-855-revision-02.edi`: REV-02 change with the signed line-1
  confirmation of 12 pieces on batch `X`.
- `events/warehouse-events.json`: warehouse batch count, ACK signature, and
  unresolved shared-batch confirmation.
- `events/dispatch-events.json`: signed six-piece departure association.
- `events/change-orders.json`: request to move line 1 to `OUTER-Y`.
- `events/withdrawal-events.json`: later withdrawal of the departure signoff.
- `events/arrivals.json`: normal revision arrival order.

## Run

From the repository root:

```bash
BUNDLE_GEMFILE=.gsb/Gemfile BUNDLE_PATH=.gems bundle exec ruby -Ilib \
  bin/dispatch-855 \
  --scenario examples/dispatch_855 \
  --withdrawal \
  --late-arrival
```

This writes:

- `reconciliation.json` and `reconciliation.md`: current published state.
- `reconciliation-after-withdrawal.json` and `.md`: recalculation after the
  withdrawal signoff.
- `reconciliation-late-arrival.json` and `.md`: REV-02 received before late
  REV-01; the old receipt is retained but does not replace the effective
  line-1 REV-02 confirmation.

Run only the focused tests:

```bash
BUNDLE_GEMFILE=.gsb/Gemfile BUNDLE_PATH=.gems bundle exec rspec \
  -r spec/spec_helper.rb spec/lib/stupidedi/dispatch_855_spec.rb
```

## Implementation Notes

The reader uses `Stupidedi::Parser` and traverses the parsed transaction tree
through `TransactionSetVal -> TableVal -> LoopVal[PO1] -> SegmentVal[PO1, PO4,
ACK]`. The stock 004010 `PR855` definition models one ACK per PO1 loop; this
example registers a task-specific extended `PR855` definition in the reader's
own `Stupidedi::Config` so multiple batch ACKs and PO4 pack details are valid.
No existing Stupidedi standard definition or parser behavior is modified.

The reconciliation engine applies these rules at the root:

- The warehouse-signed physical batch quantity is authoritative and shared by
  all PO1 lines; the same outer package label is not counted per ACK or line.
- ACK package quantities are converted with the PO4 allowance attached to that
  line and revision.
- Revision selection is line-aware: a newer ACK for one line does not discard
  an older effective ACK for another line.
- A late older revision is retained as a receipt but cannot overwrite a newer
  effective line confirmation.
- Active dispatch signoffs create immutable line/batch/outer/ACK delivery
  associations and reduce the modifiable share.
- Relocation plans subtract locked delivered quantity from the requested new
  share instead of releasing delivered pieces from the original batch.
- Unresolved original-line confirmations remain visible in `pending_review`
  but are not added to confirmed allocation totals.
