A queue which grants pairs of resources at the same time. It is useful when one unit of work needs two slots, and each unit can declare more than one acceptable pair.

Each entry declares its allowed pairs in preference order. When capacity becomes available, the queue considers the whole set of waiting entries as one round:

- It starts as many entries as possible.
- If several rounds start the same number of entries, it prefers the entries which were enqueued earlier.
- If an entry can use several of its declared pairs within a chosen round, it takes the earliest declared pair.

Waiting entries hold no capacity. Entries which have already been granted or started are never moved in order to improve a later round. An entry which cannot start because its only usable pair is incomplete does not block unrelated capacity.

## Example

~~~ ruby
require "async"
require "async/semaphore/paired_queue"

Sync do |task|
	capture_1 = Async::Semaphore.new(1)
	capture_2 = Async::Semaphore.new(1)
	unpack_1 = Async::Semaphore.new(1)
	unpack_2 = Async::Semaphore.new(1)

	queue = Async::Semaphore::PairedQueue.new

	# This order accepts either unpack slot:
	queue.async([[capture_1, unpack_1], [capture_1, unpack_2]]) do |task|
		# Use capture_1 and one unpack slot.
	end

	# This order only accepts unpack_1:
	queue.async([[capture_2, unpack_1]]) do |task|
		# Use capture_2 and unpack_1.
	end

	# Both entries are enqueued in the same turn, so they are matched together.
end
~~~

## Granting and starting

An entry moves through the following states:

- `:waiting`: the entry is waiting for a complete pair.
- `:granted`: a pair has been reserved, but the entry's block has not started yet.
- `:running`: the entry's block has started and holds the pair.
- `:cancelled`: the entry was cancelled.
- `:completed`: the entry's block finished and released the pair.

Granting and starting are separate reactor iterations. This leaves a window in which a granted entry can be cancelled before its block runs. If an entry is cancelled in that window, both slots are released immediately. If it is cancelled after its block has started, the pair is released only when the block actually retires.

Use {PairedQueue#state} to inspect every entry's state and allocated pair:

~~~ ruby
queue.state
# => [
#   {sequence: 0, label: :a, state: :running, started: true, cancelled: false, pair: [capture_1, unpack_2], occupied: [capture_1, unpack_2]},
#   {sequence: 1, label: :b, state: :waiting, started: false, cancelled: false, pair: nil, occupied: nil},
# ]
~~~

`#pair` is the pair which was allocated to the entry. `#occupied` is the pair which the entry holds right now. The distinction matters for an entry which has retired: its recorded `pair` remains available for reconciliation, while `occupied` becomes `nil`.

The queue also exposes {PairedQueue#grant} to reserve pairs without starting blocks, and {PairedQueue#start} to start a specific granted entry. These are useful when deterministic control over the grant/start boundary is required.
