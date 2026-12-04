module Dotenv
  class Ledger
    # A named, immutable collection of declarations that may be accepted onto
    # a ledger and withdrawn later.
    class Sheet
      UNSET = Object.new.freeze

      attr_reader :name, :entries

      def initialize(name, values = UNSET, literal: false, entries: nil)
        raise Ledger::InvalidSheet, "Sheet name must be a non-empty String" unless name.is_a?(String) && !name.empty?

        @name = name.dup.freeze
        @entries = (entries || build_entries(values, literal: literal)).freeze
        freeze
      end

      def keys
        @entries.keys
      end

      def [](key)
        @entries[key]
      end

      def delete?(key)
        entry = @entries[key]
        entry ? entry.delete? : false
      end

      def to_h
        @entries.each_with_object({}) do |(key, entry), hash|
          hash[key] = entry.delete? ? nil : entry.raw
        end
      end

      def inspect
        "#<#{self.class} #{@name.inspect} keys=#{@entries.keys.inspect}>"
      end

      private

      def build_entries(values, literal:)
        unless values.respond_to?(:each_pair)
          raise Ledger::InvalidSheet, "Sheet values must be a Hash-like mapping"
        end

        values.each_with_object({}) do |(key, value), entries|
          unless (key.is_a?(String) || key.is_a?(Symbol)) && !key.to_s.empty?
            raise Ledger::InvalidSheet, "Sheet keys must be non-empty Strings: #{key.inspect}"
          end

          deleted = value.equal?(Ledger::DELETE) || value.nil?
          entries[key.to_s.dup.freeze] = Entry.new(key.to_s, value, @name, delete: deleted, literal: literal)
        end
      end
    end
  end
end
