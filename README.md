# Kiba ETL

[![Gem Version](https://badge.fury.io/rb/kiba.svg)](http://badge.fury.io/rb/kiba)
[![Build Status](https://github.com/thbar/kiba/actions/workflows/ci.yml/badge.svg)](https://github.com/thbar/kiba/actions)

Writing reliable, concise, well-tested & maintainable data-processing code is tricky.

Kiba lets you define and run such high-quality ETL ([Extract-Transform-Load](http://en.wikipedia.org/wiki/Extract,_transform,_load)) jobs using Ruby.

:warning: Kiba is considered "done". It works in its current form, and gets maintenance update (mostly ensuring its compatibility with [releases of Ruby](https://www.ruby-lang.org/en/downloads/branches/) and following their EOL lifecycle).

## Getting Started

Head over to the [Wiki](https://github.com/thbar/kiba/wiki) for up-to-date documentation.

**If you need help**, please [ask your question with tag kiba-etl on StackOverflow](http://stackoverflow.com/questions/ask?tags=kiba-etl) so that other can benefit from your contribution! I monitor this specific tag and will reply to you.

[Kiba Pro](https://www.kiba-etl.org/kiba-pro) customers get priority private email support for any unforeseen issues and simple matters such as installation troubles. Our consulting services will also be prioritized to Kiba Pro subscribers. If you need any coaching on ETL & data pipeline implementation, please [reach out via email](mailto:info@logeek.fr) so we can discuss how to help you out.

You can also check out the [author blog](https://thibautbarrere.com) and [StackOverflow answers](http://stackoverflow.com/questions/tagged/kiba-etl).

## Two-ledger alignment (到货簿 × 签收簿)

`Kiba::Ledger` adds a streaming matcher for two ordered ledgers: the arrival ledger (到货簿) and the signature/receipt ledger (签收簿). Both books are read in their original ascending work-order order (a work order may span several pages), and correction sheets (更正纸) let a signature either additionally reach one adjacent work order (`mode: :extend`, e.g. `14` or `15` usable) or be restricted to the corrected order (`mode: :redirect`, e.g. registered at `15` but corrected back to `14`). The association range never exceeds one work-order number from the original slip; ordinary slips only match their registered order.

Each connected, mutually-influencing range is closed once its envelope is provably collected, then aligned globally: maximize the number of pairs, then the number of original (registered-work-order) pairs, then arrival order with the earliest available receipt. Every signature is used at most once; unmatched arrivals become `missing_signature` results (缺签回执). Closed ranges are released in arrival original order as soon as they are complete, so unrelated earlier orders are delivered without waiting for the whole roll.

```ruby
require "kiba"

report = Kiba::Ledger.match(
  arrival_book: [
    Kiba::Ledger::Arrival.new(12, id: "A0"),
    Kiba::Ledger::Arrival.new(14, id: "A1"),
    Kiba::Ledger::Arrival.new(15, id: "A2")
  ],
  signature_book: [
    Kiba::Ledger::Signature.new(12, id: "S0"),
    Kiba::Ledger::Signature.new(14, id: "S1",
      correction: Kiba::Ledger::Correction.new(mode: :extend, target: 15)),
    Kiba::Ledger::Signature.new(15, id: "S2",
      correction: Kiba::Ledger::Correction.new(mode: :redirect, target: 14))
  ]
)

report.results.map { |r| [r.arrival.id, r.signature&.id] }
# => [["A0", "S0"], ["A1", "S2"], ["A2", "S1"]]
```

In a Kiba job, `Kiba::Ledger::MatchingSource` reads both books lazily and yields paired `Kiba::Ledger::MatchResult` rows (or hashes with `row_mode: :hash`) before downstream transforms run:

```ruby
Kiba.run do
  source Kiba::Ledger::MatchingSource,
         arrival_book: arrival_rows,      # arrays/hashes or any #each source
         signature_book: signature_rows
  transform MyEnrichTransform
  destination MyDestination
end
```

The push-style `Kiba::Ledger::Matcher` exposes `add_arrival`/`add_signature`, `pump`, `finish`, and the early-end query `status_for(work_order)` / `blocking_influences(work_order)` / `explain(work_order)`, which name the not-yet-collected adjacent order still affecting a pending result. `Kiba::Ledger::PairingTransform` adapts the same engine to a single tagged stream. Hash rows accept both English keys (`work_order`, `vehicle`, `correction`) and Chinese headers (`工单号`, `车次`, `更正方式`, `更正目标`). Existing Kiba jobs without matching are unaffected. See `examples/ledger_books_demo.rb` for the full worked scenario and `test/test_ledger_matcher.rb` for the specification tests (including an exhaustive brute-force cross-check of the optimizer).

## Supported Ruby versions

Kiba currently supports Ruby 3.1+, JRuby 10+ and TruffleRuby. See [test matrix](https://github.com/thbar/kiba/actions).

## ETL consulting & commercial version

**Consulting services**: if your organization needs guidance on Kiba / ETL implementations, we provide consulting services. Contact at [https://www.logeek.fr](https://www.logeek.fr).

**Kiba Pro**: for vendor-backed ETL extensions, check out [Kiba Pro](https://www.kiba-etl.org/kiba-pro).

## License

Copyright (c) LoGeek SARL. Kiba is an Open Source project licensed under the terms of
the LGPLv3 license.  Please see <http://www.gnu.org/licenses/lgpl-3.0.html> for license text.

## Contributing & Legal

(agreement below borrowed from [Sidekiq Legal](https://github.com/mperham/sidekiq/blob/master/Contributing.md))

By submitting a Pull Request, you disavow any rights or claims to any changes submitted to the Kiba project and assign the copyright of those changes to LoGeek SARL.

If you cannot or do not want to reassign those rights (your employment contract for your employer may not allow this), you should not submit a PR. Open an issue and someone else can do the work.

This is a legal way of saying "If you submit a PR to us, that code becomes ours". 99.9% of the time that's what you intend anyways; we hope it doesn't scare you away from contributing.
