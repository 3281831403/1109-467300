# frozen_string_literal: true

require 'date'

module Fugit

  # Helpers for resolving "local wall clock" values in a timezone.
  #
  # A local time may be:
  # * unambiguous (one UTC instant),
  # * repeated (two UTC instants, when DST ends),
  # * skipped (no UTC instant, when DST starts).
  #
  module ZoneTime

    class << self

      def tzone(zone)

        return zone if zone.respond_to?(:periods_for_local)
        return ::EtOrbi.determine_local_tzone if zone == nil

        z = ::EtOrbi.get_tzone(zone)

        z || fail(ArgumentError.new("unknown timezone #{zone.inspect}"))
      end

      def local_candidates(zone, year, month, day, hour, min, sec, usec=0)

        zone = tzone(zone)

        year, month, day, hour, min, sec =
          [ year, month, day, hour, min, sec ]
            .collect { |v| v.is_a?(String) ? v.to_i : v }

        begin
          ::Date.new(year, month, day)
        rescue ArgumentError, TypeError
          return []
        end

        si = sec.to_i
        us = usec || ((sec.to_f - si) * 1_000_000).round

        local = ::Time.utc(year, month, day, hour, min, si, us)

        zone
          .periods_for_local(local)
          .map { |p| ::EtOrbi::EoTime.new(local.to_f - p.utc_total_offset, zone) }
          .sort_by(&:to_f)
      end

      # Returns [ y, m, d, h, min, sec ] for a local wall-clock string.
      # The seconds may be a Float.
      #
      def time_parts(s, default_date=nil)

        s = s.to_s.strip

        if m = s.match(
            /\A(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{1,2}(?:\.\d+)?))?\z/
          )
          return [
            m[1].to_i, m[2].to_i, m[3].to_i,
            m[4].to_i, m[5].to_i, (m[6] || 0).to_f ]
        end

        if m = s.match(/\A(\d{1,2}):(\d{2})(?::(\d{1,2}(?:\.\d+)?))?\z/)

          return nil unless default_date

          y, mo, d = date_parts(default_date)

          return [ y, mo, d, m[1].to_i, m[2].to_i, (m[3] || 0).to_f ]
        end

        nil
      end

      def date_parts(date)
        case date
        when ::Date then [ date.year, date.month, date.day ]
        when ::Time then [ date.year, date.month, date.day ]
        when ::EtOrbi::EoTime then [ date.year, date.month, date.day ]
        when Array then [ date[0], date[1], date[2] ]
        when Hash then [ date[:year], date[:month], date[:day] ]
        when String
          d = ::Date.parse(date)
          [ d.year, d.month, d.day ]
        else
          fail ArgumentError.new("cannot read date from #{date.inspect}")
        end
      end

      def eotime(value, zone=nil)

        parse_times(value, zone).first
      end

      # Returns all the EoTime instances matching the given local time
      # expression. Empty when the expression lands in a skipped hour.
      #
      def parse_times(value, zone=nil, default_date=nil)

        case value
        when ::EtOrbi::EoTime
          return [ zone ? value.translate(zone) : value ]
        when ::Time
          return [ ::EtOrbi.make_time(value, zone) ]
        when Numeric
          return [ ::EtOrbi::EoTime.new(value, tzone(zone)) ]
        when Array
          parts = value.collect { |v| v.is_a?(String) ? v.to_i : v }
          parts << 0 while parts.size < 6
          return local_candidates(zone, *parts[0, 6])
        when Hash
          g = value.inject({}) { |h, (k, v)| h[k.to_sym] = v; h }
          return local_candidates(
            zone,
            g[:year] || g[:y],
            g[:month] || g[:m],
            g[:day] || g[:d],
            g[:hour] || g[:h] || 0,
            g[:min] || g[:minute] || 0,
            g[:sec] || g[:second] || 0,
            g[:usec] || 0)
        when String
          return parse_string_times(value, zone, default_date)
        else
          fail ArgumentError.new("cannot parse time #{value.inspect}")
        end
      end

      protected

      def parse_string_times(s, zone, default_date)

        s = s.strip

        if m = s.match(/\A(.+?)\s*(Z|[+-]\d{1,2}:?\d{2})\z/)

          t = ::EtOrbi.parse(s)

          return [ zone ? t.translate(zone) : t ]
        end

        stripped, zone_name = ::EtOrbi.extract_zone(s)
        z = zone_name ? tzone(zone_name) : tzone(zone)

        if parts = time_parts(stripped, default_date)
          return local_candidates(z, *parts, 0)
        end

        t = ::EtOrbi.parse(s, zone: z)
        [ zone ? t.translate(zone) : t ]

      rescue ::TZInfo::AmbiguousTime, ::TZInfo::PeriodNotFound

        []

      rescue ArgumentError

        []
      end
    end
  end
end
