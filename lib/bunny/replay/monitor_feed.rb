# frozen_string_literal: true

module Bunny
  module Replay
    # One monitoring feed. Operations inside a feed are reliably ordered by
    # +seq+; absolute timestamps of different feeds are only partially
    # comparable, so callers must never merge two feeds by +at+ alone.
    class MonitorFeed
      attr_reader :name, :operations

      def initialize(name, operations = [])
        @name = name
        @operations = operations.dup
        validate!
      end

      def <<(operation)
        @operations << operation
        validate!
        self
      end

      # @return [Array<Operation>] operations touching +queue+, feed order kept
      def for_queue(queue)
        @operations.select { |op| op.queue == queue }
      end

      # Global event ids reported by this feed, mapped to the operation. The
      # archiver may assign the same id to the same retrieval in both feeds.
      def by_global_event_id
        @operations.each_with_object({}) do |op, acc|
          acc[op.global_event_id] = op unless op.global_event_id.nil?
        end
      end

      def validate!
        seqs = @operations.map(&:seq)
        raise ReplayError, "feed #{name.inspect} has duplicate seq values" unless seqs.uniq.size == seqs.size

        sorted = @operations.sort_by(&:seq)
        raise ReplayError, "feed #{name.inspect} is not ordered by seq" unless sorted == @operations
      end
    end
  end
end
