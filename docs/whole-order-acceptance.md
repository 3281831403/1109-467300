# Whole-order acceptance

By default Kiba streams rows to destinations as soon as each transform
produces them. Some pipelines need a stronger guarantee: all outputs of one
source row (for instance one purchase order) must be accepted or rejected
together.

`Kiba::Acceptance` adds an optional, whole-order mode. It is opt-in, so
existing jobs keep their current timing.

## Opting in

```ruby
Kiba.run do
  source OrdersSource
  transform SplitOrderLines
  transform TieredProcessingFee
  destination Warehouse
  rejection_destination ReturnedOrders

  acceptance do
    on_rejection { |rejection| logger.info(rejection.to_h) }
  end
end
```

The mode is also enabled explicitly with `config :kiba, acceptance: true`,
`acceptance enabled: true`, or `whole_order`.

## Group boundaries

Each row emitted by a source starts a group. Every row yielded by all
following transforms belongs to that group. Destinations receive accepted
groups after all transforms have finished with the group, so a rejected group
never writes partial rows.

A destination can declare a grouped write:

```ruby
def write_group(rows)
  # rows is the complete, accepted output of one source row
end
```

It may also accept `(original_row, rows)`. Otherwise `write_all`, `write_rows`,
`accept_group`, `accept` and finally `write` are used.

## Rejecting an order

A business rejection is signalled with any of:

```ruby
raise Kiba::Acceptance::BusinessRejection.new(line)
raise Kiba::BusinessRejection, "authorization expired"
Kiba::Acceptance.reject(line)
return Kiba::Acceptance::REJECT
throw Kiba::Acceptance::Runner::REJECTION_THROW, Kiba::Acceptance::BusinessRejection.new(line)
```

The returned value has `original_row`, `row` (the triggering row), `reason`,
`error` and behaves as the pair `[original_row, triggering_row]`.

Only business rejections are recovered. I/O, database and programming errors
still abort the run.

Rejected orders are delivered to `rejection_destination` / `rejections_to`
instances (using `write_rejection` when available), and returned as
`Kiba::Acceptance::Result` when `Kiba.run` finishes.

## Stateful components

A transform used in an accepted group can provide a reversible state. Any
matching pair from these families is used:

- `checkpoint` / `restore`
- `snapshot` / `rollback`
- `save_state` / `restore_state`

When a group is rejected, every transform is restored to the state captured
before the group started, and optional `rollback_acceptance` / `on_rollback` /
`rejected` hooks run. Components without explicit hooks get an automatic
snapshot of their instance variables, which is enough for simple counters and
accumulators.

This is what keeps a later order seeing the same running usage, fee tier or
balance as if the rejected order had never been sent.
