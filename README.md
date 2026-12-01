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

## Dependency-aware multi-factory lines

When one Kiba line receives readings from several factories, some readings
must wait for a range table or for another factory's actual settlement
document. `Kiba::Dependency::Scheduler` keeps each factory in its own receiving
order, releases only items whose evidence really exists, and reports genuine
deadlocks without stopping independent factories.

```ruby
scheduler = Kiba::Dependency::Scheduler.new
scheduler.external(:a_range_v2)

a = scheduler.track(:A)
a.item(:A1, requires: [{external: :a_range_v2}],
  outputs: [:calibration], value: 101)

b = scheduler.track(:B)
b.item(:B1, value: 90)
b.item(:B2, requires: [{output: :A1, name: :calibration}], value: 92)
b.close(last: :B2, expect: [:B1, :B2])   # readings are complete for this shift
b.tail(:b_settlement, requires: [{item: :B2}], value: 182)

c = scheduler.track(:C)
c.item(:C1, value: 77)
c.close
c.tail(:c_settlement, requires: [{item: :C1}], value: 77)

receipt = scheduler.run
receipt.delivered_keys    # => [:B1, :C1, :c_settlement]
receipt.pending[:A]       # => [:A1]
receipt.status_for(:B2)   # => :waiting

scheduler.deliver(:a_range_v2, "v2")
scheduler.run.delivered_keys # => [..., :A1, :B2, :b_settlement]
```

Important semantics:

- Items on one track stay in insertion order. A later item never overtakes an
  earlier pending item.
- `external` tokens must actually be delivered. A token left merely undelivered
  is not treated as a dead end, so an apparent ring can stay open and wait.
- `close` / `last` / `expect` declare a factory's end-of-readings notice and
  the last allowed item. Use `tail` for that factory's settlement row.
- `run` returns a `Kiba::Dependency::Receipt` with delivered entries,
  per-track pending items, missing expected items, statuses, and any real
  cycles. A cycle is reported only after every external token it waits on has
  been delivered or explicitly closed with `close_external`.
- Items delivered before a deadlock are never reclassified as failed.
- `Kiba::Dependency::KibaSource` adapts the scheduler to an ordinary Kiba
  `source`; the normal `Kiba::StreamingRunner` path is unchanged.
- `Track#crossings(threshold)` counts a factory's own numeric readings above a
  threshold in original receiving order, excluding settlement tails.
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
