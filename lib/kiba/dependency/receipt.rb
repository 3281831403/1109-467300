module Kiba
  module Dependency
    class Receipt
      attr_reader :entries, :cycles, :blocked, :statuses, :pending, :tails, :tracks, :externals

      def initialize(entries:, cycles:, blocked:, statuses:, pending:, tails:, tracks:, externals:)
        @entries = entries
        @cycles = cycles
        @blocked = blocked
        @statuses = statuses
        @pending = pending
        @tails = tails
        @tracks = tracks
        @externals = externals
      end

      def delivered
        entries.select { |entry| entry[:outcome] == :delivered }
      end

      def deferred
        entries.select { |entry| entry[:outcome] == :deferred }
      end

      def delivered_keys
        delivered.map { |entry| entry[:key] }
      end

      def blocked?
        blocked.any?
      end

      def complete?
        !blocked? &&
          pending.values.all?(&:empty?) &&
          tracks.values.none? { |track| track[:missing].any? }
      end

      def deadlocked?
        cycles.any?
      end

      def cycle_keys
        cycles.flat_map { |cycle| cycle[:keys] }
      end

      def blocked_keys
        blocked.flat_map { |group| group[:keys] }
      end

      def status_for(key)
        return :delivered if delivered_keys.include?(key)
        statuses.dig(key, :status)
      end

      def waiting_on(key)
        statuses[key]
      end

      def pending_for(track)
        pending[track]
      end

      def track(name)
        tracks[name]
      end

      def external(name)
        externals[name]
      end

      def to_h
        {
          delivered: delivered,
          cycles: cycles,
          blocked: blocked,
          statuses: statuses,
          pending: pending,
          tails: tails,
          tracks: tracks,
          externals: externals
        }
      end
    end
  end
end
