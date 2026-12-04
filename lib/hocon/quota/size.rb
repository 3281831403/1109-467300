# encoding: utf-8

require_relative '../config_error'
require_relative '../config_value_type'

module Hocon::Quota
  # Exact conversion of HOCON size values to whole bytes.
  #
  # HOCON numbers carry their original decimal text, and strings such as
  # "1.5 KiB" are also exact decimal values.  Converting through Float would
  # lose the value before it reaches the allocator, so the conversion is done
  # with Rational arithmetic and only rounded to a whole byte at the end.
  module Size
    BINARY = {
        "K" => 1024,
        "M" => 1024**2,
        "G" => 1024**3,
        "T" => 1024**4,
        "P" => 1024**5,
        "E" => 1024**6,
    }.freeze

    DECIMAL = {
        "" => 1,
        "b" => 1,
        "byte" => 1,
        "bytes" => 1,
        "k" => 1000,
        "kb" => 1000,
        "kilobyte" => 1000,
        "kilobytes" => 1000,
        "m" => 1000**2,
        "mb" => 1000**2,
        "megabyte" => 1000**2,
        "megabytes" => 1000**2,
        "g" => 1000**3,
        "gb" => 1000**3,
        "gigabyte" => 1000**3,
        "gigabytes" => 1000**3,
        "t" => 1000**4,
        "tb" => 1000**4,
        "terabyte" => 1000**4,
        "terabytes" => 1000**4,
        "p" => 1000**5,
        "pb" => 1000**5,
        "petabyte" => 1000**5,
        "petabytes" => 1000**5,
        "e" => 1000**6,
        "eb" => 1000**6,
        "exabyte" => 1000**6,
        "exabytes" => 1000**6,
        "ki" => 1024,
        "kib" => 1024,
        "kibibyte" => 1024,
        "kibibytes" => 1024,
        "mi" => 1024**2,
        "mib" => 1024**2,
        "mebibyte" => 1024**2,
        "mebibytes" => 1024**2,
        "gi" => 1024**3,
        "gib" => 1024**3,
        "gibibyte" => 1024**3,
        "gibibytes" => 1024**3,
        "ti" => 1024**4,
        "tib" => 1024**4,
        "tebibyte" => 1024**4,
        "tebibytes" => 1024**4,
        "pi" => 1024**5,
        "pib" => 1024**5,
        "pebibyte" => 1024**5,
        "pebibytes" => 1024**5,
        "ei" => 1024**6,
        "eib" => 1024**6,
        "exbibyte" => 1024**6,
        "exbibytes" => 1024**6,
    }.freeze

    SIZE_RE = /\A([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-z]*)\z/

    module_function

    def parse(value, path = nil)
      text = raw_text(value)
      if text.nil?
        raise Hocon::ConfigError::ConfigWrongTypeError.new(
            value && value.respond_to?(:origin) ? value.origin : nil,
            "#{path || 'size'} must be a number or a size string, not null", nil)
      end

      match = SIZE_RE.match(text.to_s.strip)
      unless match
        origin = value.respond_to?(:origin) ? value.origin : nil
        raise Hocon::ConfigError::ConfigWrongTypeError.new(
            origin,
            "#{path || 'size'} is not a valid size: #{text.inspect}", nil)
      end

      amount = Rational(match[1])
      unit = match[2]
      multiplier = multiplier_for(unit)

      exact = amount * multiplier
      if exact < 0
        origin = value.respond_to?(:origin) ? value.origin : nil
        raise Hocon::ConfigError::ConfigBadValueError.new(
            origin, "#{path || 'size'} may not be negative (#{text.inspect})", nil)
      end

      # The quota sheet has whole-byte rows.  Most HOCON sizes are exactly
      # integral already; a fractional byte is rounded up so that an
      # allocation never understates the storage it occupies.
      quotient, remainder = exact.divmod(1)
      remainder.zero? ? quotient.to_i : (quotient.to_i + 1)
    end

    def ceil_to(bytes, granularity)
      granularity = granularity.to_i
      if granularity <= 1
        bytes.to_i
      else
        ((bytes.to_i + granularity - 1) / granularity) * granularity
      end
    end

    def raw_text(value)
      return nil if value.nil?

      if value.is_a?(Hocon::ConfigValue)
        type = value.value_type
        if type == Hocon::ConfigValueType::NULL
          return nil
        elsif type == Hocon::ConfigValueType::NUMBER
          if value.respond_to?(:original_text) && !value.original_text.nil?
            return value.original_text
          end
        elsif type == Hocon::ConfigValueType::STRING
          return value.unwrapped.to_s
        end
        return value.unwrapped.to_s
      end

      value.to_s
    end

    def multiplier_for(unit)
      return 1 if unit.nil? || unit.empty?

      normalized = unit.to_s
      # A one-letter uppercase K/M/G/... (or B..E) is a binary power in
      # HOCON's size syntax; kB/MB and KiB/MiB are explicit.
      return BINARY[normalized] if normalized.length == 1 && BINARY.key?(normalized)

      lower = normalized.downcase
      return DECIMAL[lower] if DECIMAL.key?(lower)
      return BINARY[normalized] if BINARY.key?(normalized)

      raise Hocon::ConfigError::ConfigWrongTypeError.new(
          nil, "unknown size unit #{unit.inspect}", nil)
    end
  end
end
