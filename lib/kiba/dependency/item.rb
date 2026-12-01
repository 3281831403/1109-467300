module Kiba
  module Dependency
    class Item
      attr_reader :track, :key, :requirements, :outputs, :payload, :position, :value
      attr_accessor :status, :reason, :cycle, :delivered_at

      def initialize(track:, key:, requirements:, outputs:, payload:, value:, tail:, position:, on_deliver: nil)
        @track = track
        @key = key
        @requirements = requirements
        @outputs = outputs
        @payload = payload
        @value = value
        @tail = tail
        @position = position
        @on_deliver = on_deliver
        @status = :pending
        @reason = nil
        @cycle = nil
        @delivered_at = nil
      end

      def tail?
        @tail
      end

      def original?
        !tail?
      end

      def delivered?
        status == :delivered
      end

      def pending?
        !delivered?
      end

      def on_deliver
        @on_deliver
      end

      def produced?(name)
        outputs.any? { |output| output.to_s == name.to_s }
      end

      def to_h
        {
          key: key,
          track: track.name,
          kind: tail? ? :tail : :original,
          position: position,
          value: value,
          status: status,
          reason: reason,
          cycle: cycle,
          delivered_at: delivered_at,
          outputs: outputs,
          requirements: requirements.map(&:to_h)
        }.compact
      end
    end
  end
end
