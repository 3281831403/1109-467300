module Dotenv
  class Ledger
    # A single key declaration in a sheet.
    #
    # Entries are immutable and carry their compiled reference segments so an
    # unrelated value is never re-parsed when another key changes.
    class Entry
      # Sentinel for a declaration that masks a lower layer.
      DELETE = Object.new.freeze

      # Names accepted by dotenv's variable substitution: letters, digits, and
      # underscores. Dotenv's own regex is case-insensitive.
      KEY = /[A-Za-z0-9_]+/.freeze

      # A compiled reference segment. Keeping it distinct from literal text
      # prevents a key name from being confused with the value it resolves to.
      Reference = Struct.new(:name) do
        def to_s
          name
        end
      end

      attr_reader :key, :raw, :source, :segments, :direct_references, :literal

      def initialize(key, value, source, delete: false, literal: false)
        @key = key
        @source = source
        @literal = literal
        @delete = delete
        normalized, single_quoted = delete ? [nil, false] : self.class.normalize_value(value)
        @raw = delete ? nil : normalized.dup.freeze
        @segments = delete ? [].freeze : self.class.compile(@raw, literal: literal || single_quoted)
        @direct_references = references_in(@segments)
        freeze
      end

      def delete?
        @delete
      end

      def references?
        !@direct_references.empty?
      end

      def value
        @raw unless @delete
      end

      def evaluate(resolver)
        return nil if @delete

        @segments.reduce(+"") do |result, segment|
          if segment.is_a?(Reference)
            result << resolver.call(segment.name)
          else
            result << segment
          end
        end
      end

      def ==(other)
        other.is_a?(Entry) &&
          key == other.key &&
          raw == other.raw &&
          delete? == other.delete? &&
          source == other.source &&
          literal == other.literal
      end

      alias_method :eql?, :==

      def hash
        [key, raw, @delete, source, literal, @segments].hash
      end

      # Strip a single matching pair of outer quotes, mirroring the dotenv
      # parser's handling of quoted values. Unquoted text is left untouched.
      # Single-quoted values are literal and never expand references.
      def self.normalize_value(value)
        text = value.to_s
        if text.start_with?("'") && text.end_with?("'") && text.length >= 2
          [text[1...-1], true]
        elsif text.start_with?('"') && text.end_with?('"') && text.length >= 2
          [text[1...-1], false]
        else
          [text, false]
        end
      end

      # Compile a raw value into literal strings and reference names.
      #
      # Escaped dollars (\\$), $$, $(commands), and unknown dollar forms stay
      # literal so the substitution result matches Dotenv::Substitutions::Variable.
      def self.compile(raw, literal: false)
        return [raw.dup.freeze].freeze if literal

        segments = []
        index = 0
        while index < raw.length
          if raw[index] == "\\" && raw[index + 1] == "$"
            append_literal(segments, "$")
            index += 2
            next
          end

          unless raw[index] == "$"
            append_literal(segments, raw[index])
            index += 1
            next
          end
          if raw[index + 1] == "$"
            append_literal(segments, "$")
            index += 1
            next
          end

          reference, finish = reference_at(raw, index)
          if reference
            segments << Reference.new(reference).freeze
            index = finish
          else
            append_literal(segments, "$")
            index += 1
          end
        end

        segments.each { |segment| segment.freeze unless segment.frozen? }
        segments.freeze
      end

      def self.reference_at(raw, start)
        index = start + 1
        if raw[index] == "{"
          closing = raw.index("}", index + 1)
          return [nil, start] unless closing

          name = raw[(index + 1)...closing]
          return [nil, start] unless name.match?(/\A#{KEY}\z/)

          [name, closing + 1]
        else
          match = KEY.match(raw, index)
          return [nil, start] unless match && match.begin(0) == index

          [match[0], match.end(0)]
        end
      end
      private_class_method :reference_at

      def self.append_literal(segments, char)
        if segments.last.is_a?(String)
          segments[-1] = (segments.last + char)
        else
          segments << +char
        end
      end
      private_class_method :append_literal

      private

      def references_in(segments)
        segments.select { |segment| segment.is_a?(Reference) }.map(&:name).uniq.freeze
      end
    end
  end
end
