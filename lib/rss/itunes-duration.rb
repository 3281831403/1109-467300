# frozen_string_literal: false
require_relative "itunes"

module RSS
  # Converter and receiver-side license negotiation for
  # <itunes:duration>.
  #
  # A program registers a single duration text. Receiving endpoints only
  # accept some of the writings the iTunes duration format allows: a pure
  # seconds count or a clock style. This module converts an imported
  # duration text into its actual second count and negotiates a writing
  # that every receiver can read back as the same second count, without
  # truncating a duration or splitting a program.
  module ITunesDurationSupport
    # Pure seconds writing, e.g. "3601".
    SECONDS = :seconds
    # Clock writing, e.g. "01:00:01", "1:00:01", "01:01" or "1:01".
    CLOCK = :clock

    TYPES = [SECONDS, CLOCK].freeze

    # A writing candidate for one actual second count.
    class Candidate
      attr_reader :literal, :type, :seconds

      def initialize(literal, type, seconds)
        @literal = literal
        @type = type
        @seconds = seconds
      end
    end

    # The receiving license of a single endpoint.
    #
    # +:types+ lists the writings the endpoint accepts (+:seconds+ and/or
    # +:clock+). +:max_seconds_digits+ limits the digit count of a pure
    # seconds value and +:max_hours+ limits the hour count of a clock
    # writing. +:omit_hour_zero+ permits the one-digit hour form
    # (+H:MM:SS+) and +:omit_minute_zero+ permits the one-digit minute
    # form (+M:SS+); both omissions have to be granted explicitly.
    class Receiver
      attr_reader :name, :types, :max_seconds_digits, :max_hours,
                  :omit_hour_zero, :omit_minute_zero

      def initialize(name: nil, types: nil, max_seconds_digits: nil,
                     max_hours: nil, omit_hour_zero: false,
                     omit_minute_zero: false)
        @name = name
        @types = types ? Array(types).dup : TYPES.dup
        if @types.empty? or @types.any? {|type| !TYPES.include?(type)}
          raise ArgumentError,
                "types must include :seconds and/or :clock: #{@types.inspect}"
        end
        @types.freeze
        @max_seconds_digits = max_seconds_digits
        @max_hours = max_hours
        @omit_hour_zero = omit_hour_zero
        @omit_minute_zero = omit_minute_zero
      end
    end

    class << self
      # Parses a duration text accepted by the existing iTunes duration
      # parser and returns [hour, minute, second].
      def parse(value, do_validate=true)
        ITunesItemModel::ITunesDuration.parse(value, do_validate)
      end

      # Converts an imported duration text to the actual second count.
      def to_seconds(value)
        hour, minute, second = parse(value)
        hour * 60 * 60 + minute * 60 + second
      end

      # Splits a non-negative second count into [hour, minute, second].
      def components(total_seconds)
        total_seconds = Integer(total_seconds)
        if total_seconds < 0
          raise ArgumentError,
                "duration must be non-negative: #{total_seconds.inspect}"
        end
        hour, rest = total_seconds.divmod(60 * 60)
        minute, second = rest.divmod(60)
        [hour, minute, second]
      end

      # The pure seconds writing, e.g. "360001".
      def seconds_literal(total_seconds)
        Integer(total_seconds).to_s
      end

      # All clock writings that describe the given second count. The
      # minute and second fields stay within 0..59.
      def clock_literals(total_seconds)
        hour, minute, second = components(total_seconds)
        second_text = "%02d" % second
        if hour > 0
          minute_text = "%02d" % minute
          [
            "%02d:%s:%s" % [hour, minute_text, second_text],
            "%d:%s:%s" % [hour, minute_text, second_text],
          ].uniq
        else
          [
            "%02d:%s" % [minute, second_text],
            "%d:%s" % [minute, second_text],
          ].uniq
        end
      end

      # All writings (pure seconds first, then clock writings) that
      # describe the given second count.
      def candidates(total_seconds)
        total_seconds = Integer(total_seconds)
        result = [Candidate.new(seconds_literal(total_seconds),
                                SECONDS, total_seconds)]
        clock_literals(total_seconds).each do |literal|
          result << Candidate.new(literal, CLOCK, total_seconds)
        end
        result
      end

      # Checks whether a literal is a legal writing for the receiver.
      # The receiver license is evaluated from the writing's own shape,
      # including hour widths that the current iTunes reader cannot
      # parse; use reopen verification for reader support.
      def legal?(literal, receiver)
        type, hour = split_literal(literal)
        case type
        when SECONDS
          legal_seconds?(literal, receiver)
        when CLOCK
          legal_clock?(literal, hour, receiver)
        end
      rescue ArgumentError
        false
      end

      # Returns the preferred candidate for a second count and a set of
      # receivers, or nil when no writing is legal for every receiver.
      #
      # +order+ is the program sheet's preference: an array of duration
      # literals. Entries that don't describe the same second count are
      # ignored instead of being trusted blindly.
      def preferred(total_seconds, receivers, order=nil)
        receivers = Array(receivers)
        if receivers.empty?
          raise ArgumentError, "at least one receiver is required"
        end
        total_seconds = Integer(total_seconds)
        candidate_table = candidates(total_seconds).each_with_object({}) do |candidate, table|
          table[candidate.literal] = candidate
        end

        ordered = (order || []).each_with_object([]) do |literal, result|
          candidate = candidate_table.delete(literal)
          result << candidate if candidate
        end
        ordered.concat(candidate_table.values)

        ordered.find do |candidate|
          receivers.all? do |receiver|
            legal?(candidate.literal, receiver)
          end
        end
      end

      private
      def split_literal(literal)
        if /\A\d+\z/.match?(literal)
          [SECONDS, nil]
        else
          parts = literal.split(":")
          unless (parts.size == 2 || parts.size == 3) &&
                 parts.all? {|part| /\A\d+\z/.match?(part)}
            raise ArgumentError, "invalid duration literal: #{literal.inspect}"
          end
          numeric = parts.collect(&:to_i)
          if numeric.last(2).any? {|value| value > 59}
            raise ArgumentError,
                  "minute and second must be within 0..59: #{literal.inspect}"
          end
          hour = parts.size == 3 ? numeric.first : 0
          [CLOCK, hour]
        end
      end

      def legal_seconds?(literal, receiver)
        return false unless receiver.types.include?(SECONDS)
        limit = receiver.max_seconds_digits
        limit.nil? || literal.length <= limit
      end

      def legal_clock?(literal, hour, receiver)
        return false unless receiver.types.include?(CLOCK)
        return false unless receiver.max_hours.nil? ||
                            hour <= receiver.max_hours

        parts = literal.split(":")
        if parts.size == 3
          if parts.first.length == 1 && !receiver.omit_hour_zero
            return false
          end
        elsif parts.first.length == 1 && !receiver.omit_minute_zero
          return false
        end
        true
      end
    end
  end
end
