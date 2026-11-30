# encoding: UTF-8

module Prometheus
  module Client
    module Reconciliation
      # Parses non-negative exact numeric input without going through Float.
      module Number
        module_function

        def parse(value, what)
          case value
          when Integer
            Rational(value)
          when Rational
            value
          when Float
            raise InputError, "#{what} must be exact; use an integer, Rational, or decimal string (got #{value.inspect})" unless value.finite?
            value.to_r
          when String
            parse_string(value, what)
          else
            raise InputError, "#{what} must be a number (got #{value.inspect})"
          end
        end

        def format(value)
          number = parse(value, "value")
          sign = number.negative? ? "-" : ""
          numerator = number.numerator.abs
          denominator = number.denominator

          twos = 0
          fives = 0
          remainder = denominator
          while (remainder % 2).zero?
            twos += 1
            remainder /= 2
          end
          while (remainder % 5).zero?
            fives += 1
            remainder /= 5
          end

          unless remainder == 1
            return "#{sign}#{numerator}/#{denominator}"
          end

          places = [twos, fives].max
          scaled = numerator * (2**(places - twos)) * (5**(places - fives))
          digits = scaled.to_s.rjust(places + 1, "0")
          return "#{sign}#{digits}" if places.zero?

          integer = digits[0...-places]
          fraction = digits[-places..-1].sub(/0+\z/, "")
          return "#{sign}#{integer}" if fraction.empty?

          "#{sign}#{integer}.#{fraction}"
        end

        # JSON-friendly number. Integers stay exact; finite decimals become
        # Floats; non-terminating rationals stay as their exact fraction text.
        def json_value(value)
          number = parse(value, "value")
          return number.to_i if number.denominator == 1

          text = format(number)
          return number.to_f unless text.include?("/")

          text
        end

        def parse_string(value, what)
          text = value.strip
          raise InputError, "#{what} is blank" if text.empty?

          unless text.match?(/\A[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\z/)
            raise InputError, "#{what} must be a decimal number (got #{value.inspect})"
          end

          Rational(text)
        rescue ArgumentError, ZeroDivisionError
          raise InputError, "#{what} must be a finite decimal number (got #{value.inspect})"
        end
      end
    end
  end
end
