# frozen_string_literal: true
# rubocop:todo all

module BSON
  class ObjectId

    # A contiguous range of ObjectId timestamp values expressed in the native
    # byte ordering used by an ObjectId index.
    #
    # The ObjectId timestamp is stored in the first four bytes and only keeps
    # the low 32 bits of the absolute second, so a range is represented by the
    # inclusive prefix interval +first_second_low..last_second_low+. The eight
    # trailing bytes are not part of the prefix, but every query bound below
    # deliberately includes the whole trailing-byte space.
    #
    # @api public
    class IndexRange
      include Comparable

      # Number of absolute seconds represented by the ObjectId timestamp.
      MODULUS = 2**32

      # @return [ Integer ] The first low-32 timestamp in the range.
      attr_reader :first_second_low

      # @return [ Integer ] The last low-32 timestamp in the range.
      attr_reader :last_second_low

      # The inclusive lower ObjectId bound.
      #
      # @return [ BSON::ObjectId ]
      attr_reader :min

      # The inclusive upper ObjectId bound. This is the ObjectId with the
      # last prefix and all eight trailing bytes set.
      #
      # @return [ BSON::ObjectId ]
      attr_reader :max

      # The exclusive upper ObjectId bound, or nil when the range reaches the
      # last possible ObjectId prefix. When present, +max_exclusive+ is the
      # first ObjectId of the following timestamp prefix.
      #
      # @return [ BSON::ObjectId, nil ]
      attr_reader :max_exclusive

      # Create a range from the inclusive prefix interval.
      #
      # @param [ Integer ] first_second_low The first low-32 timestamp.
      # @param [ Integer ] last_second_low The last low-32 timestamp.
      #
      # @raise [ BSON::Error::InvalidObjectIdQuery ] If the interval is invalid.
      #
      # @return [ IndexRange ]
      def initialize(first_second_low, last_second_low)
        unless first_second_low.is_a?(Integer) && last_second_low.is_a?(Integer)
          raise Error::InvalidObjectIdQuery, 'ObjectId range bounds must be integers'
        end
        unless first_second_low >= 0 && last_second_low < MODULUS &&
            first_second_low <= last_second_low
          raise Error::InvalidObjectIdQuery, 'ObjectId range bounds must satisfy 0 <= first <= last < 2**32'
        end

        @first_second_low = first_second_low
        @last_second_low = last_second_low
        @min = self.class.object_id_at(first_second_low, 0)
        @max = self.class.object_id_at(last_second_low, 255)
        @max_exclusive = if last_second_low == MODULUS - 1
          nil
        else
          self.class.object_id_at(last_second_low + 1, 0)
        end
      end

      # Build a range of ObjectIds sharing one low-32 timestamp prefix.
      #
      # @param [ Integer ] low The low-32 timestamp.
      # @param [ Integer ] tail_byte The byte value used for all eight trailing bytes.
      #
      # @return [ BSON::ObjectId ]
      def self.object_id_at(low, tail_byte)
        ObjectId.from_data([ low ].pack('N') + ([ tail_byte ].pack('C') * 8))
      end

      # Build the native ObjectId index ranges for a half-open absolute second
      # window.
      #
      # The ranges are returned in native ObjectId byte order. A window that
      # does not cross a wrap point produces one range. A window that crosses
      # a wrap point produces two ranges: the post-wrap part first, followed by
      # the pre-wrap part, because that is how an ObjectId index orders them.
      #
      # @param [ Integer, Time ] window_start The inclusive absolute second.
      # @param [ Integer, Time ] window_end The exclusive absolute second.
      #
      # @return [ Array<IndexRange> ]
      def self.for_window(window_start, window_end)
        first = absolute_second(window_start)
        last_exclusive = absolute_second(window_end)
        unless last_exclusive > first
          raise Error::InvalidObjectIdQuery, 'the query window must be a non-empty half-open interval'
        end

        span = last_exclusive - first
        return [ new(0, MODULUS - 1) ] if span >= MODULUS

        first_low = first % MODULUS
        last_low = (last_exclusive - 1) % MODULUS

        if first_low <= last_low
          [ new(first_low, last_low) ]
        else
          [
            new(0, last_low),
            new(first_low, MODULUS - 1),
          ]
        end
      end

      # Convert a Time-like value to an absolute second.
      #
      # @api private
      #
      # @param [ Integer, Time ] value The value to convert.
      #
      # @return [ Integer ]
      def self.absolute_second(value)
        return value if value.is_a?(Integer)

        unless value.respond_to?(:to_i)
          raise Error::InvalidObjectIdQuery, "cannot interpret #{value.inspect} as an absolute second"
        end

        value.to_i
      end

      # Determine whether this range contains the ObjectId prefix of another
      # ObjectId. All eight trailing bytes are included.
      #
      # @param [ BSON::ObjectId ] object_id The ObjectId to test.
      #
      # @return [ true, false ]
      def cover?(object_id)
        return false unless object_id.is_a?(ObjectId)

        (min <=> object_id) <= 0 && (object_id <=> max) <= 0
      end
      alias include? cover?

      # The inclusive native range, useful for local verification.
      #
      # @return [ Range ]
      def to_range
        min..max
      end

      # The index query fragment for this range. The fragment is inclusive at
      # the lower bound and either exclusive at the next prefix or inclusive at
      # the final possible ObjectId.
      #
      # @return [ Hash ]
      def to_query
        query = { '$gte' => min }
        if max_exclusive
          query['$lt'] = max_exclusive
        else
          query['$lte'] = max
        end
        query
      end

      # Compare ranges by their native ObjectId order.
      #
      # @param [ IndexRange ] other The range to compare to.
      #
      # @return [ Integer ]
      def <=>(other)
        return nil unless other.is_a?(IndexRange)

        min <=> other.min
      end

      # @return [ Hash ] A hash representation of the range.
      def to_h
        {
          first_second_low: first_second_low,
          last_second_low: last_second_low,
          min: min,
          max: max,
          max_exclusive: max_exclusive,
          query: to_query,
        }
      end
    end
  end
end
