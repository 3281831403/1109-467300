require 'test_helper'
require 'time'

class DeleteApiNanosecondTest < Minitest::Test
  BASE_NANOS = Time.utc(2026, 12, 3, 12, 0, 0).to_i * 1_000_000_000
  SAMPLES = [3, 4, 5].map { |position| { id: position, nanos: BASE_NANOS + position } }

  def setup
    WebMock.disable_net_connect!
    @requests = []
    stub_request(:post, %r{\Ahttp://localhost:8086/api/v2/delete}).to_return do |request|
      @requests << request
      { status: 204, body: '' }
    end
    client = InfluxDB2::Client.new('http://localhost:8086', 'my-token',
                                   bucket: 'my-bucket', org: 'my-org',
                                   precision: InfluxDB2::WritePrecision::NANOSECOND,
                                   use_ssl: false)
    @delete_api = client.create_delete_api
  end

  def captured_body
    JSON.parse(@requests.last.body)
  end

  def instant_nanos(rfc3339)
    time = Time.iso8601(rfc3339)
    time.to_i * 1_000_000_000 + time.nsec
  end

  # Emulates the receiving end applying the half-open delete rule [start, stop).
  def selected_sample_positions(body)
    start_nanos = instant_nanos(body['start'])
    stop_nanos = instant_nanos(body['stop'])
    SAMPLES.select { |sample| sample[:nanos] >= start_nanos && sample[:nanos] < stop_nanos }
           .map { |sample| sample[:id] }
  end

  def test_time_and_timezone_date_time_deliver_exact_nanosecond_range
    start = Time.new(2026, 12, 3, 20, 0, Rational(4, 1_000_000_000), '+08:00')
    stop = DateTime.new(2026, 12, 3, 20, 0, Rational(5, 1_000_000_000), Rational(8, 24))

    @delete_api.delete(start, stop, predicate: 'sample_id > 0', bucket: 'my-bucket', org: 'my-org')

    body = captured_body
    assert_equal '2026-12-03T20:00:00.000000004+08:00', body['start']
    assert_equal '2026-12-03T20:00:00.000000005+08:00', body['stop']
    assert_equal [4], selected_sample_positions(body)
  end

  def test_utc_rfc3339_strings_deliver_the_same_range
    @delete_api.delete('2026-12-03T12:00:00.000000004Z', '2026-12-03T12:00:00.000000005Z',
                       bucket: 'my-bucket', org: 'my-org')

    body = captured_body
    assert_equal '2026-12-03T12:00:00.000000004Z', body['start']
    assert_equal '2026-12-03T12:00:00.000000005Z', body['stop']
    assert_equal [4], selected_sample_positions(body)
  end

  def test_sub_nanosecond_rational_date_time_is_rejected_without_sending
    start = Time.new(2026, 12, 3, 20, 0, Rational(4, 1_000_000_000), '+08:00')
    boundary = DateTime.new(2026, 12, 3, 20, 0, Rational(9, 2_000_000_000), Rational(8, 24))

    error = assert_raises(ArgumentError) do
      @delete_api.delete(start, boundary, bucket: 'my-bucket', org: 'my-org')
    end
    assert_match(/sub-nanosecond|whole nanoseconds/i, error.message)
    assert_empty @requests
  end

  def test_empty_window_start_equals_stop_is_rejected
    start = Time.new(2026, 12, 3, 20, 0, Rational(4, 1_000_000_000), '+08:00')
    stop = DateTime.new(2026, 12, 3, 20, 0, Rational(4, 1_000_000_000), Rational(8, 24))

    error = assert_raises(ArgumentError) do
      @delete_api.delete(start, stop, bucket: 'my-bucket', org: 'my-org')
    end
    assert_match(/start before stop/i, error.message)
    assert_empty @requests
  end

  def test_inverted_window_start_after_stop_is_rejected
    start = Time.new(2026, 12, 3, 20, 0, Rational(5, 1_000_000_000), '+08:00')
    stop = DateTime.new(2026, 12, 3, 20, 0, Rational(4, 1_000_000_000), Rational(8, 24))

    assert_raises(ArgumentError) do
      @delete_api.delete(start, stop, bucket: 'my-bucket', org: 'my-org')
    end
    assert_empty @requests
  end

  def test_legacy_whole_second_call_passes_bucket_org_and_predicate
    predicate = 'key1="value1" AND key2="value"'
    @delete_api.delete(Time.utc(2019, 10, 15, 8, 20, 15), Time.utc(2019, 11, 15, 8, 20, 15),
                       predicate: predicate, bucket: 'my-bucket', org: 'my-org')

    body = '{"start":"2019-10-15T08:20:15+00:00","stop":"2019-11-15T08:20:15+00:00",' \
           '"predicate":"key1=\"value1\" AND key2=\"value\""}'
    assert_requested(:post, 'http://localhost:8086/api/v2/delete?bucket=my-bucket&org=my-org',
                     times: 1, body: body)
    request = @requests.last
    params = URI.decode_www_form(URI.parse(request.uri.to_s).query).to_h
    assert_equal 'my-bucket', params['bucket']
    assert_equal 'my-org', params['org']
    assert_equal predicate, JSON.parse(request.body)['predicate']
  end
end
