# frozen_string_literal: true

# Released under the MIT License.

require_relative "semaphore/paired_queue"

module Async
	# A convenience alias for {Async::Semaphore::PairedQueue}.
	PairedQueue = Semaphore::PairedQueue
end
