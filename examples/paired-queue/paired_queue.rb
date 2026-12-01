#!/usr/bin/env ruby
# frozen_string_literal: true

# Released under the MIT License.

require "async"
require "async/semaphore"
require "async/semaphore/paired_queue"

$stdout.sync = true

# This example models work orders which need a capture slot (`W`) and an unpack slot (`D`) at the same time. Each order declares the pairs it is allowed to use, in preference order.
#
# It demonstrates:
# - Matching a whole round of waiting orders, preferring the earliest orders when the same number can start, and then each order's declared pair order.
# - The difference between cancelling an order after it is granted but before its block is scheduled, and cancelling it after it has actually started.

class Recorder
	def initialize(names)
		@names = names
		@events = []
	end

	attr :events

	def state(queue)
		queue.state.map do |record|
			{
				label: record[:label],
				state: record[:state],
				started: record[:started],
				pair: record[:pair]&.map{|semaphore| @names[semaphore]},
				occupied: record[:occupied]&.map{|semaphore| @names[semaphore]},
			}
		end
	end

	def record(label, queue, semaphores)
		snapshot = self.state(queue)
		counts = semaphores.transform_values(&:count)

		@events << [label, snapshot, counts]

		return snapshot
	end
end

def build_semaphores(*names)
	semaphores = names.to_h{|name| [name, Async::Semaphore.new(1)]}
	lookup = {}.compare_by_identity
	semaphores.each{|name, semaphore| lookup[semaphore] = name}

	return semaphores, lookup
end

def add_semaphore(semaphores, names, name)
	semaphore = Async::Semaphore.new(1)
	semaphores[name] = semaphore
	names[semaphore] = name

	return semaphore
end

def check!(description)
	unless yield
		abort("FAILED: #{description}")
	end
end

puts "Scenario 1: cancel while granted, before the block starts"

semaphores, names = build_semaphores(:W1, :W2, :D1, :D2)
w1, w2, d1, d2 = semaphores.values_at(:W1, :W2, :D1, :D2)
queue = Async::Semaphore::PairedQueue.new
recorder = Recorder.new(names)
gate = Async::Condition.new
events_scenario_1 = nil

Async do |task|
	a = queue.async([[w1, d1], [w1, d2]], label: :A){gate.wait}
	b = queue.async([[w2, d1]], label: :B){gate.wait}

	# Both orders are enqueued in the same turn, so they are matched together:
	task.yield

	round = recorder.record(:round, queue, semaphores)
	check!("A should be granted its second pair (W1, D2)"){round[0][:pair] == [:W1, :D2]}
	check!("B should be granted its only pair (W2, D1)"){round[1][:pair] == [:W2, :D1]}

	# A is granted but has not been scheduled yet. Cancelling it releases both slots immediately:
	a.cancel
	d2.limit = 0

	cancelled = recorder.record(:cancelled, queue, semaphores)
	check!("A should be cancelled"){cancelled[0][:state] == :cancelled}
	check!("A's recorded pair should remain (W1, D2)"){cancelled[0][:pair] == [:W1, :D2]}
	check!("A's slots should be released, while B still holds W2 and D1"){recorder.events.last[2] == {W1: 0, W2: 1, D1: 1, D2: 0}}

	task.yield
	after = recorder.record(:after_cancel, queue, semaphores)
	check!("B should be running after the start window"){after[1][:state] == :running}

	# D2 has a limit of zero, so an order which needs it cannot start, even though W1 is free:
	c = queue.async([[w1, d2]], label: :C){gate.wait}
	task.yield

	blocked = recorder.record(:blocked, queue, semaphores)
	check!("C should wait because D2 is unavailable"){blocked[2][:state] == :waiting}

	# An order with a complete free pair can use W1 immediately:
	d3 = add_semaphore(semaphores, names, :D3)

	e = queue.async([[w1, d3]], label: :E){gate.wait}
	task.yield

	available = recorder.record(:available, queue, semaphores)
	check!("E should be granted (W1, D3) immediately"){available.last[:pair] == [:W1, :D3]}

	[b, c, e].each(&:cancel)
	gate.signal

	events_scenario_1 = recorder.events
end

puts
puts "Scenario 2: cancel after the block has started, observe the actual retirement"

semaphores, names = build_semaphores(:W1, :W2, :D1, :D2, :D3)
w1, w2, d1, d2, d3 = semaphores.values_at(:W1, :W2, :D1, :D2, :D3)
queue = Async::Semaphore::PairedQueue.new
recorder = Recorder.new(names)
a_gate = Async::Condition.new
b_gate = Async::Condition.new
events_scenario_2 = nil

Async do |task|
	a = queue.async([[w1, d1], [w1, d2]], label: :A) do |subtask|
		subtask.defer_cancel{a_gate.wait}
	end
	b = queue.async([[w2, d1]], label: :B) do |subtask|
		subtask.defer_cancel{b_gate.wait}
	end

	task.yield
	task.yield

	recorder.record(:started, queue, semaphores)
	check!("A should be running"){queue.entry(0).state == :running}
	check!("B should be running"){queue.entry(1).state == :running}

	# A has already started, so cancelling it does not release W1 or D2 until its block actually retires:
	a.cancel
	d2.limit = 0

	recorder.record(:cancelled, queue, semaphores)
	check!("A should still be running while cancellation is deferred"){queue.entry(0).state == :running}
	check!("A should still hold W1 and D2"){recorder.events.last[2] == {W1: 1, W2: 1, D1: 1, D2: 1, D3: 0}}

	# D1 is held by B, and D2 is unavailable, so C cannot start:
	c = queue.async([[w1, d2], [w1, d1]], label: :C){b_gate.wait}
	task.yield

	recorder.record(:c_waiting, queue, semaphores)
	check!("C should wait for a complete pair"){queue.entry(2).state == :waiting}

	# Let A retire:
	a_gate.signal
	task.yield

	retired = recorder.record(:a_retired, queue, semaphores)
	check!("A should now be cancelled"){retired[0][:state] == :cancelled}
	check!("A should have released W1 and D2"){recorder.events.last[2] == {W1: 0, W2: 1, D1: 1, D2: 0, D3: 0}}
	check!("B should still hold W2 and D1"){retired[1][:occupied] == [:W2, :D1]}

	# W1 is now free, but D2 is unavailable and D1 is still held by B, so C must keep waiting:
	check!("C should still be waiting"){queue.entry(2).state == :waiting}

	# A new order with a complete free pair can use W1 immediately:
	e = queue.async([[w1, d3]], label: :E){b_gate.wait}
	task.yield

	available = recorder.record(:available, queue, semaphores)
	check!("E should be granted (W1, D3)"){queue.entry(3).state == :granted}
	check!("E should hold W1 and D3"){available.last[:pair] == [:W1, :D3]}

	b.cancel
	c.cancel
	e.cancel
	b_gate.signal

	events_scenario_2 = recorder.events
end

puts

[[:scenario_1, events_scenario_1], [:scenario_2, events_scenario_2]].each do |name, events|
	puts "#{name} records"

	events.each do |label, snapshot, counts|
		puts label.to_s + ": " + counts.map{|key, count| "#{key}=#{count}"}.join(", ")

		snapshot.each do |record|
			puts "  #{record[:label]}: #{record[:state]} (started=#{record[:started]}) pair=#{record[:pair].inspect} occupied=#{record[:occupied].inspect}"
		end
	end

	puts
end

puts "All checks passed."
