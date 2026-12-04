# Attachment migration review

Local evidence base: mime-types 3.7.0 with bundled mime-types-data (offline).

## item-1
- evidence: declared Content-Type: application/x-javascript
- evidence: declared Content-Transfer-Encoding: 7bit
- evidence: body bytes: 60, sha256: 4374132e99078c5e
- evidence: local sample: application/x-javascript obsolete=true registered=false encoding=8bit use_instead=text/javascript
- evidence: decoded content: 60 bytes, sha256: 4374132e99078c5e
- verdict: 完整合法 (fully legal)
  - application/x-javascript -> application/javascript: hop only confirms binary, cannot explain the actual 7bit output of the previous step
  - legal endpoint: text/javascript + 7bit, cost 4
    - application/x-javascript --(7bit->7bit, cost 2)--> application/ecmascript
    - application/ecmascript --(7bit->7bit, cost 2)--> text/javascript
  - legal endpoint: text/javascript + base64, cost 5
    - application/x-javascript --(7bit->7bit, cost 2)--> application/ecmascript
    - application/ecmascript --(7bit->base64, cost 3)--> text/javascript
  - legal endpoint: text/javascript + 7bit, cost 6
    - application/x-javascript --(7bit->base64, cost 3)--> application/ecmascript
    - application/ecmascript --(base64->7bit, cost 3)--> text/javascript
  - legal endpoint: text/javascript + base64, cost 5
    - application/x-javascript --(7bit->base64, cost 3)--> application/ecmascript
    - application/ecmascript --(base64->base64, cost 2)--> text/javascript

## item-2
- evidence: declared Content-Type: application/javascript
- evidence: declared Content-Transfer-Encoding: base64
- evidence: body bytes: 85, sha256: 01363efa07ed8ee8
- evidence: local sample: application/javascript obsolete=true registered=true encoding=8bit use_instead=text/javascript
- evidence: decoded content: 62 bytes, sha256: 932d8e3c8c2072d5, non-ASCII bytes: 12
- verdict: 完整合法 (fully legal)
  - application/javascript -> text/javascript: hop only confirms binary, cannot explain the actual base64 output of the previous step
  - legal endpoint: text/javascript + base64, cost 2
    - application/javascript --(base64->base64, cost 2)--> text/javascript

## item-3
- evidence: declared Content-Type: application/wordperfect6.1
- evidence: declared Content-Transfer-Encoding: base64
- evidence: body bytes: 41, sha256: cdad243c6dbfdab9
- evidence: local sample: application/wordperfect6.1 obsolete=true registered=false encoding=base64 use_instead=application/x-wordperfect6.1
- evidence: decoded content: 28 bytes, sha256: 439f9cb2f51c9fb8
- verdict: 缺证 (missing evidence)
  - cycle: application/wordperfect6.1 -> application/x-wordperfect6.1 -> application/wordperfect6.1 never reaches a modern terminal

## item-4
- evidence: declared Content-Type: application/x-msword
- evidence: declared Content-Transfer-Encoding: base64
- evidence: body bytes: 17, sha256: cc1831d4cae7b4d7
- evidence: local sample: application/x-msword obsolete=true registered=false encoding=base64 use_instead=application/msword
- verdict: 损坏 (corrupt)
  - declared base64 reading fails on actual bytes: invalid base64 byte(s) in body

## item-5
- evidence: declared Content-Type: application/x-rtf
- evidence: Content-Transfer-Encoding field empty -> RFC 2045 default 7bit
- evidence: body bytes: 37, sha256: 9ffc7cfe5af6e384
- evidence: local sample: application/x-rtf obsolete=true registered=false encoding=base64 use_instead=application/rtf
- evidence: decoded content: 37 bytes, sha256: 9ffc7cfe5af6e384
- verdict: 完整合法 (fully legal)
  - legal endpoint: application/rtf + 7bit, cost 1
    - application/x-rtf --(7bit->7bit, cost 1)--> application/rtf

## Group A (item-1, item-2)
- common delivery: text/javascript + base64, group cost 7 (limit 10)
- item-1: delivered review/outbox/item-1.eml (cost 5); receiver read-back OK: decoded sha256 4374132e99078c5e vs original 4374132e99078c5e
- item-2: delivered review/outbox/item-2.eml (cost 2); receiver read-back OK: decoded sha256 932d8e3c8c2072d5 vs original 932d8e3c8c2072d5
- outcome: 出件 (submitted)

## Group B (item-3)
- item-3: 缺证 (missing evidence) -> original kept, not submitted
- outcome: 保留原件 (no signable reading for every member)

## Group C (item-4)
- item-4: 损坏 (corrupt) -> original kept, not submitted
- outcome: 保留原件 (no signable reading for every member)

## Group D (item-5)
- common delivery: application/rtf + 7bit, group cost 1 (limit 10)
- item-5: delivered review/outbox/item-5.eml (cost 1); receiver read-back OK: decoded sha256 9ffc7cfe5af6e384 vs original 9ffc7cfe5af6e384
- outcome: 出件 (submitted)

## Sanity
- normal query MIME::Types["text/html"] -> text/html (encoding 8bit): OK
