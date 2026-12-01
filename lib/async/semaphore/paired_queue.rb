# frozen_string_literal: true

# Released under the MIT License.

require_relative "../cancel"
require_relative "../condition"
require_relative "../list"
require_relative "../semaphore"
require_relative "../task"

module Async
	class Semaphore
		# A queue of work items which each need a pair of resources, represented by two semaphores.
		#
		# Each work item registers one or more allowed pairs. When a round of capacity becomes available, the queue matches all waiting items as a group: it starts as many items as possible, prefers earlier items when the number of started items is the same, and then follows each item's declared pair order.
		#
		# Waiting items do not hold any capacity. Once an item has been granted a pair or has started, it is never moved in order to make a later round more convenient.
		#
		# The block is invoked one reactor iteration after the pair is granted. This leaves an observable window in which a granted item can be cancelled before its block runs.
		#
		# @public Since *Async v2*.
		class PairedQueue
			# The states an entry may be in.
			#
			# - `:waiting`: waiting for a pair.
			# - `:granted`: a pair has been reserved, but the entry's block has not started yet.
			# - `:running`: the entry's block is running (or, for a blockless acquisition, the caller owns the pair).
			# - `:cancelled`: the entry was cancelled.
			# - `:completed`: the entry's block finished and released its pair.
			STATES = [:waiting, :granted, :running, :cancelled, :completed].freeze

			# A single work item, including the pairs it is allowed to use.
			class Entry
				def initialize(queue, sequence, pairs, arguments, options, block, parent, label)
					@queue = queue
					@sequence = sequence
					@parent = parent
					@pairs = pairs
					@arguments = arguments
					@options = options
					@block = block

					@label = label
					@state = :waiting
					@pairs_granted = nil
					@holding = false
					@started = false
					@notified = false
					@cancel_requested = false
					@task = nil

					@condition = Condition.new
				end

				# @attribute [Integer] The order in which this entry was enqueued.
				attr :sequence

				# @attribute [Object | Nil] An optional label for this entry.
				attr :label

				# @attribute [PairedQueue] The queue this entry belongs to.
				attr :queue

				# @attribute [Array(Array(Semaphore, Semaphore))] The allowed pairs, in preference order.
				attr :pairs

				# @attribute [Array] The arguments passed to the block.
				attr :arguments

				# @attribute [Hash] The options passed to the task.
				attr :options

				# @attribute [Task | Semaphore | Nil] The parent for the task which runs the block.
				attr :parent

				# @attribute [Proc | Nil] The block to invoke once a pair is granted.
				attr :block

				# @attribute [Symbol] One of {STATES}.
				attr :state

				# @returns [Boolean] Whether cancellation has been requested.
				def cancel_requested?
					@cancel_requested
				end

				# @attribute [Task | Nil] The task executing the block, if it has been created.
				attr_accessor :task

				# @attribute [Condition] Signalled whenever the entry's state changes.
				# @private
				attr :condition

				# The pair which was granted to this entry, if any.
				#
				# The pair is retained in the record after the entry finishes, so that it is possible to reconcile the allocation which actually took place.
				# @returns [Array(Semaphore, Semaphore) | Nil]
				def pair
					@pairs_granted
				end

				alias granted_pair pair

				# @returns [Boolean] Whether this entry is still waiting to be granted a pair.
				def waiting?
					@state == :waiting
				end

				# @returns [Boolean] Whether a pair has been granted but the block has not started.
				def granted?
					@state == :granted
				end

				# @returns [Boolean] Whether this entry is running (or owns a pair without a block).
				def running?
					@state == :running
				end

				# @returns [Boolean] Whether this entry ever started.
				def started?
					@started
				end

				# @returns [Boolean] Whether this entry has finished.
				def finished?
					@state == :cancelled or @state == :completed
				end

				# @returns [Boolean] Whether this entry completed normally.
				def completed?
					@state == :completed
				end

				# @returns [Boolean] Whether this entry was cancelled.
				def cancelled?
					@state == :cancelled
				end

				# @returns [Boolean] Whether this entry currently holds its pair.
				def holding?
					@holding
				end

				# The pair currently occupied by this entry. Unlike {#pair}, this becomes `nil` as soon as the pair is released.
				# @returns [Array(Semaphore, Semaphore) | Nil]
				def occupied
					@pairs_granted if @holding
				end

				alias occupied_pair occupied

				# Wait until the entry leaves the `:waiting` state.
				# @returns [Entry] Itself.
				def wait_for_grant
					@condition.wait while waiting?

					return self
				end

				# Wait until the entry is running.
				# @returns [Entry] Itself.
				def wait_for_start
					@condition.wait while waiting? || granted?

					return self
				end

				# Wait until the entry finishes.
				# @returns [Entry] Itself.
				def wait
					@condition.wait until finished?

					@task&.wait

					return self
				end

				# Cancel this entry.
				#
				# If the entry is still waiting, it is removed from the current round. If a pair has already been granted, the pair is held until the executing task actually exits, at which point it is released.
				#
				# @returns [Entry] Itself.
				def cancel
					return self if finished?

					@cancel_requested = true

					case @state
					when :waiting
						@state = :cancelled
						@queue.entry_finished(self)
					when :granted
						# If the task has not started its block yet, it will never run the block's ensure clause, so release the pair now. If it has started, the task's own ensure clause releases the pair when it actually retires.
						unless @started
							@state = :cancelled
							@task&.cancel
							@queue.entry_finished(self)
						else
							@task&.cancel
						end
					when :running
						if @task
							@task.cancel
						else
							# A blockless acquisition owns its pair directly. Treat cancellation as a release:
							@state = :cancelled
							@queue.entry_finished(self)
						end
					end

					return self
				end

				# Release a pair acquired without a block.
				# @returns [Entry] Itself.
				def release
					return self if finished?

					@state = :completed if @state == :running
					@queue.entry_finished(self)

					return self
				end

				# @private
				def cancel!
					@state = :cancelled
				end

				# @private
				def notified?
					@notified
				end

				# @private
				def notified!
					@notified = true
				end

				# @private
				def grant!(pair)
					@pairs_granted = pair
					@holding = true
					@state = :granted
					@condition.signal
				end

				# @private
				def start!
					@started = true
					@state = :running
					@condition.signal
				end

				# @private
				def finish!(task = @task)
					unless @state == :cancelled
						@state = if @cancel_requested or task&.cancelled? or !@started
							:cancelled
						else
							:completed
						end
					end

					release_pair
					@condition.signal
				end

				# @private
				def release_pair
					return unless @holding

					@holding = false
					@queue.release(@pairs_granted)
				end

				# A snapshot of this entry, suitable for inspection and testing.
				# @returns [Hash] The state, whether it started, and the pair which was actually assigned.
				def to_h
					{
						sequence: @sequence,
						label: @label,
						state: @state,
						started: @started,
						cancelled: @cancel_requested,
						pair: @pairs_granted,
						occupied: self.occupied,
					}
				end

				def to_s
					"\#<#{self.class} sequence=#{@sequence} state=#{@state}>"
				end

				alias inspect to_s
			end

			# Create a new paired queue.
			#
			# @parameter parent [Task | Semaphore | Nil] The parent for holding any children tasks.
			def initialize(parent: nil)
				@parent = parent
				@entries = []
				@pending = []
				@sequence = 0
				@dispatch_scheduled = false

				@observers = nil
				@observed = Hash.new(0)
			end

			# @attribute [Array(Entry)] All entries which have been enqueued, in order.
			attr :entries

			# Run a block in a new task once a pair can be granted to it.
			#
			# The block does not start until after the entry has been granted. This provides an observable window in which the entry can be cancelled without executing the block, and without moving any entry which has already started.
			#
			# @parameter pairs [Array(Array(Semaphore, Semaphore))] The allowed pairs, in preference order.
			# @parameter arguments [Array] Arguments to pass to the block.
			# @parameter label [Object | Nil] An optional label for the entry, included in {#state}.
			# @parameter parent [Task | Semaphore | Nil] The parent for holding any children tasks.
			# @parameter options [Hash] Options to pass to the task.
			# @yields {|task, *arguments| ...} The block to execute once a pair is granted.
			# @returns [Entry] The entry which was enqueued.
			def async(pairs, *arguments, label: nil, parent: (@parent or Task.current), **options, &block)
				raise ArgumentError, "A block is required!" unless block
				raise ArgumentError, "At least one pair is required!" if pairs.empty?

				entry = enqueue(pairs, arguments, options, block, parent, label)
				schedule_dispatch

				return entry
			end

			# Acquire a pair without running a block.
			#
			# The caller owns the pair until {Entry#release} is called.
			#
			# @parameter pairs [Array(Array(Semaphore, Semaphore))] The allowed pairs, in preference order.
			# @parameter label [Object | Nil] An optional label for the entry, included in {#state}.
			# @returns [Entry] The entry, with {Entry#pair} set.
			def acquire(pairs, label: nil)
				entry = enqueue(pairs, [], {}, nil, nil, label)
				schedule_dispatch

				entry.wait_for_grant

				# A blockless acquisition owns its pair as soon as it is granted:
				entry.start! if entry.granted?

				return entry
			end

			# Start a granted entry.
			#
			# Normally the queue starts granted entries one reactor iteration after granting, which leaves a window in which a granted entry can be cancelled before its block runs. This method starts a specific entry immediately.
			#
			# @parameter entry [Entry] The entry to start.
			# @returns [Entry | Nil] The entry, if it was started.
			def start(entry)
				return nil unless entry.granted?

				@pending.delete(entry)

				task = entry.parent.async do |task|
					entry.task = task

					begin
						unless entry.granted?
							# The entry was cancelled between task creation and execution:
							next
						end

						entry.start!

						entry.block.call(task, *entry.arguments)
					rescue Cancel
						entry.cancel!
						raise
					ensure
						entry.finish!(task)
						entry_finished(entry)
					end
				end

				# Record the task even if it has already finished, so that {Entry#wait} can propagate its result:
				entry.task ||= task

				return entry
			end

			# Release a pair of semaphores.
			#
			# @parameter pair [Array(Semaphore, Semaphore)] The pair to release.
			def release(pair)
				pair.each(&:release)
			end

			# Grant pairs to the current round of waiting entries immediately, without starting their blocks.
			#
			# This method returns the entries which were granted. It is useful when deterministic control over the grant/start boundary is required. Granted entries are started by {#dispatch}, or individually by {#start}.
			#
			# @returns [Array(Array(Entry, Array(Semaphore, Semaphore)))] The granted entries and their pairs.
			def grant
				@dispatch_scheduled = false

				assignments = schedule
				return assignments if assignments.empty?

				granted = []

				# Reserve every pair before starting any block, so that the matching decision is not affected by blocks which finish immediately:
				assignments.each do |entry, pair|
					reserved = []

					pair.each do |semaphore|
						if semaphore.try_acquire
							reserved << semaphore
						else
							reserved.each(&:release)
							reserved = nil
							break
						end
					end

					next unless reserved

					entry.grant!(pair)
					@pending << entry
					granted << [entry, pair]
				end

				return granted
			end

			# Process the current round of waiting entries immediately.
			#
			# Dispatching is normally scheduled on the next reactor iteration so that items enqueued during the same turn are matched together. This method is useful when an explicit round is required.
			def dispatch
				grant

				# Starting is deferred by one reactor iteration, so that granted entries can be observed (and cancelled) before their blocks run. The first pushed entry is the first popped entry, so push in the order the entries were granted.
				pending = @pending
				@pending = []

				pending.each do |entry|
					if entry.block
						schedule_start(entry)
					elsif entry.granted?
						entry.start!
					end
				end

				return pending
			end

			# Look up an entry by its sequence number.
			# @parameter sequence [Integer] The sequence number.
			# @returns [Entry | Nil] The entry.
			def entry(sequence)
				@entries.find{|entry| entry.sequence == sequence}
			end

			# A snapshot of all entries, in order.
			# @returns [Array(Hash)] The state and pair of each entry.
			def state
				@entries.map(&:to_h)
			end

			alias records state

			# The entries which are currently waiting.
			# @returns [Array(Entry)]
			def waiting
				@entries.select(&:waiting?)
			end

			# The number of entries which currently hold a pair.
			# @returns [Integer]
			def running_count
				@entries.count(&:holding?)
			end

			# Add an object which is notified when the state of the queue changes.
			# @parameter observer [Interface(:paired_queue_changed)] The observer.
			# @private
			def add_observer(observer)
				(@observers ||= []) << observer
			end

			# Remove a previously added observer.
			# @parameter observer [Interface(:paired_queue_changed)] The observer.
			# @private
			def remove_observer(observer)
				@observers&.delete(observer)
			end

			# @private
			def semaphore_changed
				schedule_dispatch
			end

			# @private
			def entry_finished(entry)
				return if entry.notified?

				entry.notified!
				@pending.delete(entry)
				entry.release_pair
				remove_observers(entry.pairs)
				entry.condition.signal
				schedule_dispatch
			end

			private

			def schedule_start(entry)
				if Fiber.scheduler
					Fiber.scheduler.push(Starter.new(entry))
				else
					start(entry)
				end
			end

			def enqueue(pairs, arguments, options, block, parent, label)
				unless pairs.all?{|pair| pair.is_a?(Array) and pair.size == 2 and pair.all?{|semaphore| semaphore.is_a?(Semaphore)}}
					raise ArgumentError, "Each pair must contain exactly two semaphores!"
				end

				entry = Entry.new(self, @sequence, pairs, arguments, options, block, parent, label)
				@sequence += 1

				@entries << entry
				add_observers(entry.pairs)
				notify

				return entry
			end

			def add_observers(pairs)
				pairs.flatten.uniq.each do |semaphore|
					if @observed[semaphore].zero?
						semaphore.add_observer(self)
					end

					@observed[semaphore] += 1
				end
			end

			def remove_observers(pairs)
				pairs.flatten.uniq.each do |semaphore|
					@observed[semaphore] -= 1

					if @observed[semaphore].zero?
						@observed.delete(semaphore)
						semaphore.remove_observer(self)
					end
				end
			end

			def notify
				@observers&.dup&.each(&:paired_queue_changed)
			end

			def schedule_dispatch
				return if @dispatch_scheduled

				if Fiber.scheduler
					@dispatch_scheduled = true
					Fiber.scheduler.push(Dispatcher.new(self))
				else
					self.dispatch
				end
			end

			# The waiting entries which should be started with the currently available capacity.
			#
			# The result maximizes the number of started entries. Ties are resolved by preferring earlier entries, then by preferring each entry's earlier declared pair.
			def schedule
				entries = self.waiting
				return [] if entries.empty?

				capacity = Hash.new(0)
				entries.each do |entry|
					entry.pairs.flatten.each do |semaphore|
						capacity[semaphore] = 0 unless capacity.key?(semaphore)

						if semaphore.reservable?
							capacity[semaphore] = semaphore.limit - semaphore.count
						end
					end
				end

				cache = {}
				_, starts, pairs = solve(entries, 0, capacity, cache)

				return starts.each_index.filter_map do |index|
					if starts[index]
						[entries[index], entries[index].pairs[pairs[index]]]
					end
				end
			end

			# Solve the suffix starting at `index`.
			#
			# @returns [Array(Integer, Array(Boolean), Array(Integer | Nil))] The maximum number of entries which can start, whether each suffix entry starts, and the chosen pair index for each started entry.
			def solve(entries, index, remaining, cache)
				key = [index, remaining_key(remaining)]

				if cached = cache[key]
					return cached
				end

				if index == entries.size
					result = [0, [], []]
				else
					entry = entries[index]

					# The fallback is to leave this entry waiting:
					best = solve(entries, index + 1, remaining, cache)
					best = [best[0], [false] + best[1], [nil] + best[2]]

					entry.pairs.each_with_index do |pair, pair_index|
						next unless capacity_available?(pair, remaining)

						suffix = solve(entries, index + 1, consume(pair, remaining), cache)
						candidate = [suffix[0] + 1, [true] + suffix[1], [pair_index] + suffix[2]]

						if better?(candidate, best)
							best = candidate
						end
					end

					result = best
				end

				cache[key] = result

				return result
			end

			def remaining_key(remaining)
				remaining.filter_map{|semaphore, count| [semaphore.object_id, count] if count > 0}.sort
			end

			# Whether `candidate` is preferable to `current`.
			#
			# Preference order is: more started entries, then earlier entries started, then earlier declared pairs.
			def better?(candidate, current)
				return true if candidate[0] > current[0]
				return false if candidate[0] < current[0]

				candidate[1].zip(current[1]) do |candidate_started, current_started|
					if candidate_started != current_started
						return candidate_started
					end
				end

				candidate[2].zip(current[2]) do |candidate_pair, current_pair|
					next if candidate_pair == current_pair

					return candidate_pair < current_pair
				end

				return false
			end

			def capacity_available?(pair, remaining)
				required = Hash.new(0)
				pair.each{|semaphore| required[semaphore] += 1}

				required.all? do |semaphore, count|
					remaining[semaphore] >= count
				end
			end

			def consume(pair, remaining)
				remaining = remaining.dup
				pair.each do |semaphore|
					remaining[semaphore] -= 1
				end

				return remaining
			end

			# Runs the dispatch on the next reactor iteration.
			class Dispatcher
				def initialize(queue)
					@queue = queue
				end

				def alive?
					true
				end

				def transfer
					@queue.dispatch
				end
			end

			private_constant :Dispatcher

			# Starts a granted entry on the next reactor iteration.
			class Starter
				def initialize(entry)
					@entry = entry
				end

				def alive?
					true
				end

				def transfer
					@entry.queue.start(@entry)
				end
			end

			private_constant :Starter
		end
	end
end
