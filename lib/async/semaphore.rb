# frozen_string_literal: true

# Released under the MIT License.
# Copyright, 2018-2024, by Samuel Williams.

require_relative "list"

module Async
	# A synchronization primitive, which limits access to a given resource.
	# @public Since *Async v1*.
	class Semaphore
		# @parameter limit [Integer] The maximum number of times the semaphore can be acquired before it blocks.
		# @parameter parent [Task | Semaphore | Nil] The parent for holding any children tasks.
		def initialize(limit = 1, parent: nil)
			@count = 0
			@limit = limit
			@waiting = List.new
			@observers = nil
			
			@parent = parent
		end
		
		# The current number of tasks that have acquired the semaphore.
		attr :count
		
		# The maximum number of tasks that can acquire the semaphore.
		attr :limit
		
		# The tasks waiting on this semaphore.
		attr :waiting
		
		# Allow setting the limit. This is useful for cases where the semaphore is used to limit the number of concurrent tasks, but the number of tasks is not known in advance or needs to be modified.
		#
		# On increasing the limit, some tasks may be immediately resumed. On decreasing the limit, some tasks may execute until the count is < than the limit. 
		#
		# @parameter limit [Integer] The new limit.
		def limit= limit
			difference = limit - @limit
			@limit = limit
			
			# We can't suspend 
			if difference > 0
				difference.times do
					break unless node = @waiting.first
					
					node.resume
				end
			end

			changed
		end

		# Whether the semaphore has capacity for another acquisition and no tasks are already waiting for it.
		#
		# This is used by combined acquisition to avoid taking capacity ahead of tasks which are already queued on this semaphore.
		def reservable?
			@count < @limit and @waiting.empty?
		end

		# Try to acquire the semaphore without blocking.
		#
		# @returns [Boolean] Whether the semaphore was acquired.
		def try_acquire
			return false unless reservable?

			@count += 1

			return true
		end

		# Add an object which will be notified when this semaphore's capacity changes.
		#
		# @parameter observer [Interface(:semaphore_changed)] The observer to add.
		# @private
		def add_observer(observer)
			(@observers ||= []) << observer
		end

		# Remove a previously added observer.
		#
		# @parameter observer [Interface(:semaphore_changed)] The observer to remove.
		# @private
		def remove_observer(observer)
			@observers&.delete(observer)
		end
		
		# Is the semaphore currently acquired?
		def empty?
			@count.zero?
		end
		
		# Whether trying to acquire this semaphore would block.
		def blocking?
			@count >= @limit
		end
		
		# Run an async task. Will wait until the semaphore is ready until spawning and running the task.
		def async(*arguments, parent: (@parent or Task.current), **options)
			wait
			
			parent.async(**options) do |task|
				@count += 1
				
				begin
					yield task, *arguments
				ensure
					self.release
				end
			end
		end
		
		# Acquire the semaphore, block if we are at the limit.
		# If no block is provided, you must call release manually.
		# @yields {...} When the semaphore can be acquired.
		# @returns The result of the block if invoked.
		def acquire
			wait
			
			@count += 1
			
			return unless block_given?
			
			begin
				return yield
			ensure
				self.release
			end
		end
		
		# Release the semaphore. Must match up with a corresponding call to `acquire`. Will release waiting fibers in FIFO order.
		def release
			@count -= 1
			
			while (@limit - @count) > 0 and node = @waiting.first
				node.resume
			end

			changed
		end

		private

		def changed
			@observers&.each(&:semaphore_changed)
		end
		
		class FiberNode < List::Node
			def initialize(fiber)
				@fiber = fiber
			end
			
			def resume
				if @fiber.alive?
					Fiber.scheduler.resume(@fiber)
				end
			end
		end
		
		private_constant :FiberNode
		
		# Wait until the semaphore becomes available.
		def wait
			return unless blocking?
			
			begin
				@waiting.stack(FiberNode.new(Fiber.current)) do
					Fiber.scheduler.transfer while blocking?
				end
			ensure
				# A waiting task can leave without changing the count, e.g. because it was cancelled. Notify observers so they can re-evaluate the available capacity.
				changed
			end
		end
	end
end
