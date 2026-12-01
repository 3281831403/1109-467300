require 'date'

module EDTF
  module Almanac

    # Translates the EDTF forms accepted by the first version into DaySets.
    #
    # Accepted records:
    #   * a concrete date, at day precision           2026-04-02
    #   * a set of concrete dates                     [2026-04-02,2026-04-03]
    #   * a same-precision range member               [2026-04-01..2026-04-05]
    #   * a same-precision EDTF interval              2026-04-01/2026-04-05
    #
    # A bare date is fixed: it happened on that day.  A bare interval is one
    # choice over the range read from the EDTF (its beginning and end), so it
    # replaces a small bracketed list without changing the rule that exactly
    # one day is taken.  Use braces for every day of a range:
    # {2026-04-01..2026-04-05}.
    #
    # Bracketed records (EDTF::Set) are choices: exactly one of their days
    # happened.  Braced records (EDTF::List) are fixed: every listed day
    # happened.  Intervals and range members keep the range they were read as
    # and are never converted to an array of days.
    #
    # Open sets, qualified dates, and non-day precision are rejected by this
    # first version.
    module Reader
      class InvalidRecord < ArgumentError; end

      module_function

      def record(edtf, index:, order: nil, source: nil)
        object = parse(edtf)
        reject_empty!(object, edtf)

        kind, days = decompose(object, edtf)

        Record.new(
          index: index,
          order: order && !order.to_s.strip.empty? ? order.to_s : nil,
          kind: kind,
          edtf: edtf.freeze,
          days: days,
          source: source
        ).freeze
      end

      def window(name, edtf, expected: nil)
        object = parse(edtf)

        unless object.is_a?(Interval) || object.is_a?(::Date)
          raise InvalidRecord,
            "window #{name}: expected a date or a date range, got #{object.class}"
        end

        if object.is_a?(Interval)
          if object.open? || object.unknown?
            raise InvalidRecord, "window #{name}: an open end is not allowed"
          end

          check_plain!(object.from, edtf)
          check_plain!(object.to, edtf)
          check_precision!(object.from, object.to, edtf)
        else
          check_plain!(object, edtf)
        end

        first, last = bounds(object, edtf)
        raise InvalidRecord, "window #{name}: empty range #{edtf}" if last < first

        Window.new(
          key: name,
          name: name,
          from: first,
          to: last,
          expected: expected,
          edtf: edtf.freeze
        ).freeze
      end

      def parse(edtf)
        raise InvalidRecord, 'missing EDTF value' if edtf.nil? || edtf.to_s.empty?

        EDTF.parse!(edtf.to_s)
      rescue ArgumentError, TypeError => error
        raise InvalidRecord, "invalid EDTF #{edtf.inspect}: #{error.message}"
      end

      def reject_empty!(object, edtf)
        return unless object.is_a?(Set) || object.is_a?(List)

        raise InvalidRecord, "empty set #{edtf}" if object.empty?
      end

      def decompose(object, edtf)
        case object
        when Interval
          [:choice, interval_days(object, edtf)]
        when Set
          [:choice, members_days(object, edtf)]
        when List
          [:fixed, members_days(object, edtf)]
        when ::Date, Epoch
          [:fixed, date_days(object, edtf)]
        else
          raise InvalidRecord,
            "#{edtf}: only dates, sets of dates, and date ranges are supported"
        end
      end

      def interval_days(interval, edtf)
        if interval.open? || interval.unknown?
          raise InvalidRecord,
            "#{edtf}: open or unknown interval ends are not supported"
        end

        check_plain!(interval.from, edtf)
        check_plain!(interval.to, edtf)
        check_precision!(interval.from, interval.to, edtf)
        check_day_precision!(interval.from, edtf)

        day_range(interval.from, interval.to, edtf)
      end

      def members_days(members, edtf)
        if members.earlier? || members.later?
          raise InvalidRecord, "#{edtf}: open set ends are not supported"
        end

        members.values.map { |value|
          case value
          when Range
            check_plain!(value.begin, edtf)
            check_plain!(value.end, edtf)
            check_precision!(value.begin, value.end, edtf)
            day_range(value.begin, value.end, edtf)
          else
            date_days(value, edtf)
          end
        }.reduce(DaySet.new) { |memo, days| memo.union(days) }
      end

      def day_range(first, last, edtf)
        low = first.jd
        high = last.jd
        raise InvalidRecord, "#{edtf}: reversed range" if high < low

        DaySet.range(low, high)
      end

      def date_days(date, edtf)
        check_plain!(date, edtf)
        check_day_precision!(date, edtf)
        DaySet.singleton(date.jd)
      end

      def check_day_precision!(date, edtf)
        return unless date.is_a?(Date) && date.precision != :day

        raise InvalidRecord,
          "#{edtf}: only day precision is supported (got #{date.precision})"
      end

      def check_plain!(date, edtf)
        unless date.is_a?(::Date) || date.is_a?(Date) || date.is_a?(Epoch)
          raise InvalidRecord, "#{edtf}: expected a concrete date"
        end

        if date.respond_to?(:uncertain?) &&
           (date.uncertain? || date.approximate?)
          raise InvalidRecord,
            "#{edtf}: uncertain or approximate dates are not supported"
        end

        if date.respond_to?(:unspecified?) && date.unspecified?
          raise InvalidRecord,
            "#{edtf}: dates with unspecified digits are not supported"
        end
      end

      def check_precision!(first, last, edtf)
        unless first.precision == last.precision
          raise InvalidRecord,
            "#{edtf}: range ends must have the same precision"
        end
      end

      def bounds(object, edtf)
        first = object.begin
        last = object.end

        if first.nil? || last.nil?
          raise InvalidRecord, "#{edtf}: an open window is not allowed"
        end

        [first.jd, last.jd]
      end
    end

  end
end
