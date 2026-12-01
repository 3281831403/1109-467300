# frozen_string_literal: true

# Released under the MIT License.

require "async/semaphore/paired_queue"
require "sus/fixtures/async"

describe Async::Semaphore::PairedQueue do
	include Sus::Fixtures::Async::ReactorContext

	let(:semaphores) {4.times.map{Async::Semaphore.new(1)}}
	let(:queue) {subject.new}

	def state
		queue.state.map do |record|
			record.merge(pair: record[:pair]&.map{|semaphore| semaphores.index(semaphore)})
		end
	end

	with "#async" do
		it "starts as many waiting entries as possible in one round" do
			w1, w2, d1, d2 = semaphores
			gate = Async::Condition.new

			a = queue.async([[w1, d1], [w1, d2]], label: :a){gate.wait}
			b = queue.async([[w2, d1]], label: :b){gate.wait}

			reactor.yield

			# Both entries are granted at the same time. A prefers D1, but B can only use D1, so A takes its second choice:
			expect(queue.state.map{|record| [record[:label], record[:state], record[:pair]]}).to be == [
				[:a, :granted, [w1, d2]],
				[:b, :granted, [w2, d1]],
			]

			expect(semaphores.map(&:count)).to be == [1, 1, 1, 1]

			a.cancel
			b.cancel
		end

		it "prefers earlier entries when the same number of entries can start" do
			w1, w2, d1, d2 = semaphores
			d1.limit = 0

			# A cannot start at all. B and C compete for the same pair, and only one can start. B was enqueued earlier:
			a = queue.async([[w1, d1]], label: :a){}
			b = queue.async([[w2, d2]], label: :b){}
			c = queue.async([[w2, d2]], label: :c){}

			reactor.yield

			expect(queue.state.map{|record| [record[:label], record[:state]]}).to be == [
				[:a, :waiting],
				[:b, :granted],
				[:c, :waiting],
			]

			expect(queue.entry(1).pair).to be == [w2, d2]

			a.cancel
			b.cancel
		end

		it "prefers the declared pair order within a batch" do
			w1, w2, d1, d2 = semaphores

			# A can take either D1 or D2. B can also take either, but its first choice is D2. A's first choice must win:
			a = queue.async([[w1, d1], [w1, d2]], label: :a){}
			b = queue.async([[w2, d2], [w2, d1]], label: :b){}

			reactor.yield

			expect(queue.entry(0).pair).to be == [w1, d1]
			expect(queue.entry(1).pair).to be == [w2, d2]

			a.cancel
			b.cancel
		end

		it "does not hold unrelated capacity when one entry cannot start" do
			w1, w2, d1, d2 = semaphores
			d1.limit = 0

			a = queue.async([[w1, d1]], label: :a){}
			c = queue.async([[w2, d2]], label: :c){}

			reactor.yield

			# A is missing its only usable slot, but C is unrelated and must start:
			expect(queue.state.map{|record| [record[:label], record[:state]]}).to be == [
				[:a, :waiting],
				[:c, :granted],
			]

			expect(queue.entry(1).pair).to be == [w2, d2]

			a.cancel
			c.cancel
		end

		it "does not reserve capacity while waiting" do
			w1, _w2, d1, _d2 = semaphores
			d1.limit = 0

			entry = queue.async([[w1, d1]], label: :a){}

			reactor.yield

			expect(entry).to be(:waiting?)
			expect(entry.occupied).to be_nil
			expect(semaphores.map(&:count)).to be == [0, 0, 0, 0]

			entry.cancel
		end

		it "starts only the largest matching round" do
			w1, w2, d1, d2 = semaphores
			gate = Async::Condition.new

			# With one of each slot, only one entry can start:
			a = queue.async([[w1, d1]], label: :a){gate.wait}
			b = queue.async([[w1, d1]], label: :b){gate.wait}

			reactor.yield

			expect(queue.state.map{|record| [record[:label], record[:state]]}).to be == [
				[:a, :granted],
				[:b, :waiting],
			]

			a.cancel
			b.cancel
		end
	end

	with "cancellation" do
		it "releases a granted pair which has not started" do
			w1, w2, d1, d2 = semaphores
			gate = Async::Condition.new

			a = queue.async([[w1, d1], [w1, d2]], label: :a){gate.wait}
			b = queue.async([[w2, d1]], label: :b){gate.wait}

			reactor.yield

			expect(queue.state.map{|record| [record[:label], record[:state]]}).to be == [
				[:a, :granted],
				[:b, :granted],
			]

			a.cancel
			d2.limit = 0

			# A never ran its block, so its pair is released immediately:
			expect(queue.state.map{|record| [record[:label], record[:state], record[:pair]]}).to be == [
				[:a, :cancelled, [w1, d2]],
				[:b, :granted, [w2, d1]],
			]

			expect(semaphores.map(&:count)).to be == [0, 1, 1, 0]

			# B still owns its pair. D2 cannot be used by anyone because its limit is zero:
			c = queue.async([[w1, d2]], label: :c){gate.wait}
			reactor.yield

			expect(c).to be(:waiting?)

			# W1 is free, so an entry with a complete pair can start immediately:
			d3 = Async::Semaphore.new(1)
			semaphores << d3

			e = queue.async([[w1, d3]], label: :e){gate.wait}
			reactor.yield

			expect(e.state).to be == :granted
			expect(e.pair).to be == [w1, d3]

			b.cancel
			c.cancel
			e.cancel
		end

		it "holds a pair until a running entry actually retires" do
			w1, w2, d1, d2 = semaphores
			a_gate = Async::Condition.new
			b_gate = Async::Condition.new

			a = queue.async([[w1, d1], [w1, d2]], label: :a) do |task|
				task.defer_cancel{a_gate.wait}
			end
			b = queue.async([[w2, d1]], label: :b) do |task|
				task.defer_cancel{b_gate.wait}
			end

			reactor.yield
			reactor.yield

			expect(queue.state.map{|record| [record[:label], record[:state]]}).to be == [
				[:a, :running],
				[:b, :running],
			]

			a.cancel
			d2.limit = 0

			# A has started, so it keeps W1 and D2 until it actually retires:
			expect(queue.entry(0).state).to be == :running
			expect(semaphores.map(&:count)).to be == [1, 1, 1, 1]

			# D2 is unavailable and D1 is held by B, so C cannot start:
			c = queue.async([[w1, d2], [w1, d1]], label: :c){b_gate.wait}
			reactor.yield

			expect(c).to be(:waiting?)

			a_gate.signal
			reactor.yield

			# A has now retired and released W1. D2 stays unavailable because its limit is zero:
			expect(queue.state.map{|record| [record[:label], record[:state]]}).to be == [
				[:a, :cancelled],
				[:b, :running],
				[:c, :waiting],
			]

			expect(semaphores.map(&:count)).to be == [0, 1, 1, 0]

			d3 = Async::Semaphore.new(1)
			semaphores << d3

			e = queue.async([[w1, d3]], label: :e){b_gate.wait}
			reactor.yield

			expect(e).to be(:granted?)
			expect(e.pair).to be == [w1, d3]

			b.cancel
			b_gate.signal
			c.cancel
			e.cancel
		end
	end

	with "#state" do
		it "records each entry's state and actually occupied pair" do
			w1, w2, d1, d2 = semaphores
			gate = Async::Condition.new

			a = queue.async([[w1, d1], [w1, d2]], label: :a){gate.wait}
			b = queue.async([[w2, d1]], label: :b){gate.wait}
			c = queue.async([[w1, d1]], label: :c){gate.wait}

			reactor.yield
			reactor.yield

			expect(state.map{|record| record.slice(:label, :state, :started, :pair)}).to be == [
				{label: :a, state: :running, started: true, pair: [0, 3]},
				{label: :b, state: :running, started: true, pair: [1, 2]},
				{label: :c, state: :waiting, started: false, pair: nil},
			]

			# The record reconciles with the semaphore counts:
			occupied = queue.state.select{|record| record[:occupied]}.flat_map{|record| record[:occupied]}
			expect(occupied.size).to be == 4
			expect(semaphores.map(&:count)).to be == [1, 1, 1, 1]
			expect(queue.running_count).to be == 2

			a.cancel
			b.cancel
			c.cancel
		end
	end

	with "exceptions" do
		it "releases the pair and propagates the exception" do
			w1, _w2, d1, _d2 = semaphores

			entry = queue.async([[w1, d1]]){raise "Boom"}

			reactor.yield
			reactor.yield

			expect(entry).to be(:completed?)
			expect(semaphores.map(&:count)).to be == [0, 0, 0, 0]
			expect{entry.wait}.to raise_exception(RuntimeError, message: be == "Boom")
		end
	end

	with "#acquire" do
		it "acquires and releases a pair without a block" do
			w1, _w2, d1, d2 = semaphores

			entry = queue.acquire([[w1, d1], [w1, d2]])

			expect(entry).to be(:running?)
			expect(entry.pair).to be == [w1, d1]
			expect(semaphores.map(&:count)).to be == [1, 0, 1, 0]

			entry.release

			expect(entry).to be(:completed?)
			expect(entry.occupied).to be_nil
			expect(semaphores.map(&:count)).to be == [0, 0, 0, 0]
		end
	end
end
