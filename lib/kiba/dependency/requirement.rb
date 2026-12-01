module Kiba
  module Dependency
    # A precondition attached to one item.
    #
    # :external - an external token was actually delivered.
    # :item     - another item was actually delivered.
    # :output   - a named artifact was actually produced by a delivered item.
    # :tail     - a factory sent its close notice and its tail items were
    #             delivered.
    # :close    - a factory sent its close notice.
    class Requirement
      KINDS = %i[external item output tail close].freeze

      attr_reader :kind, :name, :track, :key

      def initialize(kind, name: nil, track: nil, key: nil)
        unless KINDS.include?(kind)
          raise ArgumentError, "Unknown requirement kind: #{kind.inspect}"
        end

        @kind = kind
        @name = name
        @track = track
        @key = key
      end

      def self.external(name)
        new(:external, name: name)
      end

      def self.item(key, track: nil)
        new(:item, track: track, key: key)
      end

      def self.output(key, name, track: nil)
        new(:output, track: track, key: key, name: name)
      end

      def self.tail(track)
        new(:tail, track: track)
      end

      def self.close(track)
        new(:close, track: track)
      end

      def external?
        kind == :external
      end

      def item?
        kind == :item
      end

      def output?
        kind == :output
      end

      def tail?
        kind == :tail
      end

      def close?
        kind == :close
      end

      def description
        case kind
        when :external then "external:#{name}"
        when :item then "item:#{key}"
        when :output then "output:#{key}.#{name}"
        when :tail then "tail:#{track}"
        when :close then "close:#{track}"
        end
      end

      def to_h
        {
          kind: kind,
          name: name,
          track: track,
          key: key,
          description: description
        }.compact
      end
    end
  end
end
