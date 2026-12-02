# The MIT License
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.

require 'time'
require_relative 'models/delete_predicate_request'

module InfluxDB2
  # Delete time series data from InfluxDB
  #
  class DeleteApi < DefaultApi
    # The delete endpoint accepts timestamps with whole-nanosecond resolution.
    NANOSECONDS_PER_SECOND = 1_000_000_000

    # @param [Hash] options The options to be used by the client.
    def initialize(options:)
      super(options: options)
    end

    # Delete time series data from InfluxDB.
    #
    # The deletion interval is half-open: `start` is inclusive and `stop` is
    # exclusive (`[start, stop)`). Time, DateTime and RFC3339 String arguments
    # that point to the same instant produce the same nanosecond-accurate range.
    #
    # @example
    # delete('2019-02-03T04:05:06+07:00', '2019-04-03T04:05:06+07:00',
    #        predicate: 'key1="value1" AND key2="value"', bucket: 'my-bucket', org: 'my-org')
    #
    # @example Nanosecond boundaries with a non-zero timezone
    # delete(Time.new(2026, 12, 3, 20, 0, Rational(4, 1_000_000_000), '+08:00'),
    #        DateTime.new(2026, 12, 3, 20, 0, Rational(5, 1_000_000_000), Rational(8, 24)),
    #        bucket: 'my-bucket', org: 'my-org')
    #
    # @param [Object] start Start time of interval to delete (inclusive).
    #   The start could be represent by [Time], [DateTime] or [String] formatted as RFC3339.
    #   Fractional seconds are preserved up to nanosecond precision.
    # @param [Object] stop Stop time of interval to delete (exclusive).
    #   The stop could be represent by [Time], [DateTime] or [String] formatted as RFC3339.
    #   Fractional seconds are preserved up to nanosecond precision.
    # @param [String] predicate InfluxQL-like predicate Stop time of interval to delete data
    # @param [String] bucket specifies the bucket to remove data from
    # @param [String] org specifies the organization to remove data from
    # @raise [ArgumentError] if a boundary carries sub-nanosecond precision that cannot be
    #   represented exactly at whole-nanosecond resolution, or if `start` is not strictly
    #   before `stop` (an empty or inverted interval).
    def delete(start, stop, predicate: nil, bucket: nil, org: nil)
      start_boundary = _normalize_boundary(start, 'start')
      stop_boundary = _normalize_boundary(stop, 'stop')
      _ensure_valid_window(start_boundary, stop_boundary)

      delete_request = InfluxDB2::DeletePredicateRequest.new(start: start_boundary[:rfc3339],
                                                             stop: stop_boundary[:rfc3339],
                                                             predicate: predicate)

      _delete(delete_request, bucket: bucket, org: org)
    end

    private

    def _delete(delete_request, bucket: nil, org: nil)
      bucket_param = bucket || @options[:bucket]
      org_param = org || @options[:org]
      _check('bucket', bucket_param)
      _check('org', org_param)

      uri = _parse_uri('/api/v2/delete')
      uri.query = URI.encode_www_form(org: org_param, bucket: bucket_param)

      _request_json(delete_request.to_body.to_json, uri)
    end

    # Normalizes a delete boundary into the RFC3339 string sent on the wire and
    # its exact instant expressed in whole nanoseconds since the Unix epoch.
    #
    # @return [Hash{Symbol => Object}] `:rfc3339` is the wire value and `:nanos`
    #   is the absolute nanosecond instant used for interval validation.
    def _normalize_boundary(value, name)
      case value
      when String
        date_time = _parse_rfc3339(value, name)
        _sub_second_nanos, absolute_nanos = _boundary_nanoseconds(date_time, name, value)
        { rfc3339: value, nanos: absolute_nanos }
      when Time
        date_time = value.to_datetime
        sub_second_nanos, absolute_nanos = _boundary_nanoseconds(date_time, name, value)
        { rfc3339: _format_rfc3339(date_time, sub_second_nanos), nanos: absolute_nanos }
      when DateTime
        sub_second_nanos, absolute_nanos = _boundary_nanoseconds(value, name, value)
        { rfc3339: _format_rfc3339(value, sub_second_nanos), nanos: absolute_nanos }
      else
        raise ArgumentError,
              "Delete #{name} must be a Time, DateTime or an RFC3339 formatted String; " \
              "got #{value.class.name}"
      end
    end

    # Backwards-compatible conversion helper: returns the exact RFC3339 wire
    # representation of a boundary.
    def _to_rfc3339(time)
      _normalize_boundary(time, 'time')[:rfc3339]
    end

    def _parse_rfc3339(value, name)
      DateTime.rfc3339(value)
    rescue ArgumentError => e
      raise ArgumentError, "Delete #{name} is not a valid RFC3339 timestamp: #{value.inspect} (#{e.message})"
    end

    # Validates that the boundary is an exact whole number of nanoseconds and
    # returns `[sub_second_nanoseconds, absolute_nanoseconds_since_epoch]`.
    # Sub-nanosecond fractions are rejected instead of rounded or truncated.
    def _boundary_nanoseconds(date_time, name, source)
      sub_second = date_time.sec_fraction * NANOSECONDS_PER_SECOND
      unless sub_second.denominator == 1
        raise ArgumentError,
              "Delete #{name} boundary #{source.inspect} has sub-nanosecond precision " \
              "(#{date_time.sec_fraction} of a second); the delete endpoint only accepts " \
              'whole nanoseconds. Refusing to round or truncate the boundary before sending it.'
      end

      sub_second_nanos = sub_second.to_i
      utc = date_time.new_offset(0)
      epoch_seconds = Time.utc(utc.year, utc.month, utc.day, utc.hour, utc.min, utc.second).to_i
      absolute_nanos = epoch_seconds * NANOSECONDS_PER_SECOND + sub_second_nanos
      [sub_second_nanos, absolute_nanos]
    end

    # Emits RFC3339 with nanosecond fractions only when the boundary actually has
    # a sub-second component, keeping whole-second calls in their original form.
    def _format_rfc3339(date_time, sub_second_nanos)
      if sub_second_nanos.zero?
        date_time.rfc3339
      else
        date_time.rfc3339(9)
      end
    end

    def _ensure_valid_window(start_boundary, stop_boundary)
      return if start_boundary[:nanos] < stop_boundary[:nanos]

      raise ArgumentError,
            'Delete interval must be non-empty with start before stop because the delete range ' \
            "is [start, stop) (start inclusive, stop exclusive); got start=#{start_boundary[:rfc3339]} " \
            "and stop=#{stop_boundary[:rfc3339]}"
    end
  end
end
