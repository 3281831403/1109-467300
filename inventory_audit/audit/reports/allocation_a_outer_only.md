# Sign-off allocation — scenario `a_outer_only`

## Batch summary

| Batch | Receipts | Status | Allocated occurrence |
| ----- | -------- | ------ | -------------------- |
| A | R-A1 | allocated | relay_notice.eml 1.2 |
| B | R-B1, R-B2 | allocated | relay_notice.eml 1.2 |
| C | R-C1 | allocated | returned_origin.eml 1.2 |
| D | R-D1 | unproven | — |

## Receipt detail

| Receipt | Batch | Basis | Digest passes alone | Status | Source file | MIME path |
| ------- | ----- | ----- | ------------------- | ------ | ----------- | --------- |
| R-A1 | A | content | True | allocated | relay_notice.eml | 1.2 |
| R-B1 | B | content | True | allocated | relay_notice.eml | 1.2 |
| R-B2 | B | representation | True | allocated | relay_notice.eml | 1.2 |
| R-C1 | C | representation | True | allocated | returned_origin.eml | 1.2 |
| R-D1 | D | content | False | unproven | — | — |

## Awaiting proof

- R-D1 (content):
  - candidate ('relay_notice_incomplete.eml', '<notice@origin.example>', '1.3.1.2') not present: the referenced MIME layer is missing from that source file

## Unauthorised reuse

- batches ['A', 'B'] both take relay_notice.eml 1.2: no trusted transit relation authorises reuse
