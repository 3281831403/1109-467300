module RSolr
  module CopyAudit
    # One copyField rule as it was in effect when the archived document
    # was indexed.
    #
    # Source patterns are restricted to an exact field name ("title_en"),
    # a single prefix wildcard ("title_*") or a single suffix wildcard
    # ("*_en"). The destination pattern may contain the same single "*"
    # and reuses the segment captured from the source field name.
    class Rule
      attr_reader :number, :source, :dest, :max_chars

      def initialize(source:, dest:, number: nil, max_chars: nil)
        @number = number
        @source = source.to_s
        @dest = dest.to_s
        @max_chars = max_chars
        validate_patterns!
      end

      def source_match?(field_name)
        field = field_name.to_s
        if exact?
          field == @source
        elsif prefix?
          field.start_with?(source_head) && field.length > source_head.length
        else
          field.end_with?(source_tail) && field.length > source_tail.length
        end
      end

      # Destination field name for a matching source, or nil when the
      # source field does not match this rule.
      def target_for(field_name)
        return nil unless source_match?(field_name)

        field = field_name.to_s
        return @dest unless wildcard?

        segment = if prefix?
                    field[source_head.length..]
                  else
                    field[0...(field.length - source_tail.length)]
                  end
        @dest.sub('*', segment)
      end

      # Samples are restricted to ASCII literals, so a plain character
      # slice is the agreed first-N-characters copy semantics.
      def apply_value(value)
        text = value.to_s
        @max_chars ? text[0, @max_chars] : text
      end

      def exact?
        !wildcard?
      end

      def prefix?
        wildcard? && @source.end_with?('*')
      end

      def suffix?
        wildcard? && @source.start_with?('*')
      end

      def wildcard?
        @source.include?('*')
      end

      def dest_wildcard?
        @dest.include?('*')
      end

      private

      def source_head
        @source[0...-1]
      end

      def source_tail
        @source[1..]
      end

      def validate_patterns!
        raise ArgumentError, "rule source may contain at most one '*': #{@source}" if @source.count('*') > 1
        raise ArgumentError, "rule dest may contain at most one '*': #{@dest}" if @dest.count('*') > 1
        if !wildcard? && dest_wildcard?
          raise ArgumentError, "dest wildcard needs a wildcard source: #{@source} -> #{@dest}"
        end
        return unless wildcard? && !dest_wildcard?

        raise ArgumentError, "wildcard source needs a wildcard dest: #{@source} -> #{@dest}"
      end
    end
  end
end
