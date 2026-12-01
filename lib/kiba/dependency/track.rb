module Kiba
  module Dependency
    class ClosedTrackError < StandardError; end

    # One factory's readings. Items stay in the factory's own receiving order:
    # a later item never overtakes an earlier pending one, even if its
    # requirements are already met.
    class Track
      attr_reader :scheduler, :name, :items
      attr_accessor :last_allowed

      def initialize(scheduler, name)
        @scheduler = scheduler
        @name = name
        @items = []
        @expected = []
        @closed = false
        @last_allowed = nil
      end

      def add(key, requires: nil, wait_for: nil, depends_on: nil, outputs: nil,
        produces: nil, payload: nil, data: nil, value: nil, on_deliver: nil, tail: false)
        if !tail && closed?
          raise ClosedTrackError, "Track #{name.inspect} already sent its close notice"
        end

        @scheduler.register(
          track: self,
          key: key,
          requirements: [requires, wait_for, depends_on].compact.flatten(1),
          outputs: outputs || produces || [],
          payload: payload.nil? ? data : payload,
          value: value,
          tail: tail,
          on_deliver: on_deliver
        )
      end
      alias_method :item, :add
      alias_method :data, :add

      def tail(key, requires: nil, wait_for: nil, depends_on: nil, outputs: nil,
        produces: nil, payload: nil, data: nil, value: nil, on_deliver: nil)
        add(key, requires: requires, wait_for: wait_for, depends_on: depends_on,
          outputs: outputs, produces: produces, payload: payload, data: data,
          value: value, on_deliver: on_deliver, tail: true)
      end
      alias_method :statement, :tail

      def close(last: nil, through: nil, upto: nil, allow_last: nil, expect: nil, expected: nil)
        @closed = true
        @last_allowed = last || through || upto || allow_last || @last_allowed
        @expected |= Array(expect || expected)
        self
      end
      alias_method :finish, :close
      alias_method :expire, :close
      alias_method :close_notice, :close

      def closed?
        @closed
      end

      def open?
        !@closed
      end

      def status
        closed? ? :closed : :open
      end

      def expect(*keys)
        @expected |= keys.flatten
        self
      end

      def expected
        @expected.dup
      end

      def originals
        items.reject(&:tail?)
      end

      def tails
        items.select(&:tail?)
      end

      def pending
        items.select(&:pending?)
      end

      def pending_originals
        originals.select(&:pending?)
      end

      def pending_tails
        tails.select(&:pending?)
      end

      def delivered
        items.select(&:delivered?)
      end

      def next_candidate
        return pending_originals.first if pending_originals.any?
        return nil unless closed?
        pending_tails.first
      end

      def missing_expected
        received = originals.map(&:key)
        expected.reject { |key| received.include?(key) }
      end

      def allowed_position
        return nil unless last_allowed

        items.find { |item| item.key == last_allowed }&.position
      end

      def allowed?(item)
        return true if item.tail?

        limit = allowed_position
        return true unless limit

        item.position <= limit
      end

      def out_of_range
        originals.select { |item| !allowed?(item) }
      end

      def originals_complete?
        pending_originals.empty? && missing_expected.empty?
      end

      # Numeric readings above `threshold`, counted in this factory's original
      # receiving order. Tail items are settlements, not readings, so they are
      # intentionally excluded.
      def crossings(threshold)
        return 0 unless threshold

        originals.count do |item|
          item.value.is_a?(Numeric) && item.value > threshold
        end
      end

      def to_h
        {
          name: name,
          status: status,
          last_allowed: last_allowed,
          expected: expected,
          missing: missing_expected,
          out_of_range: out_of_range.map(&:key),
          items: items.map(&:key),
          pending: pending.map(&:key),
          delivered: delivered.map(&:key),
          tails: tails.map(&:key)
        }
      end
    end
  end
end
