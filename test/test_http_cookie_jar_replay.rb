# frozen_string_literal: true
require File.expand_path('helper', File.dirname(__FILE__))

class TestHTTPCookieJarReplay < Test::Unit::TestCase
  T0 = Time.utc(2026, 1, 1, 0, 0, 0)
  T1 = T0 + 86_400
  T2 = T0 + 2 * 86_400
  T3 = T0 + 3 * 86_400

  SHOP = 'http://shop.example/parts'
  OTHER = 'http://other.example/'

  # One Set-Cookie field with two cookie definitions interleaved:
  # * slot=one scoped to /parts with two Max-Age attributes, the
  #   second of which cannot be parsed
  # * slot=two scoped to the root path, whose Expires value contains
  #   a comma and which carries a quoted unknown attribute whose value
  #   also contains a comma
  HEADER_ONE =
    'slot=one; Path=/parts; Max-Age=86400; Max-Age=oops, ' \
    'slot=two; Path=/; Expires=Wed, 21 Jan 2030 00:00:00 GMT; ' \
    'X-Tag="a, b"'

  HEADER_EXPIRE =
    'slot=gone; Path=/parts; Expires=Thu, 01 Jan 1970 00:00:00 GMT'

  HEADER_OTHER = 'slot=alien; Path=/'

  def build_replay
    replay = HTTP::CookieJar::Replay.new
    [
      [HEADER_ONE,    SHOP,  T0, 1],
      [HEADER_EXPIRE, SHOP,  T1, 2],
      [HEADER_OTHER,  OTHER, T2, 3],
    ].each { |header, origin, time, occurrence|
      replay.replay(header, origin,
                    :received_at => time, :occurrence => occurrence)
    }
    replay
  end

  def test_parses_interleaved_definitions_with_real_scanner
    origins = []
    cookies = HTTP::Cookie.parse(HEADER_ONE, SHOP,
                                 :created_at => T0, :origins => origins)

    assert_equal %w[one two], cookies.map(&:value)

    one, two = cookies
    assert_equal '/parts', one.path
    assert_equal 86_400, one.max_age
    assert_equal T0 + 86_400, one.expires
    assert_equal T0, one.created_at

    assert_equal '/', two.path
    assert_nil two.max_age
    assert_equal Time.utc(2030, 1, 21), two.expires

    assert_equal 2, origins.size
    assert_equal HEADER_ONE[origins[0][:range]], origins[0][:raw]
    assert_equal HEADER_ONE[origins[1][:range]], origins[1][:raw]
  end

  def test_attribute_origins_mark_accepted_rejected_and_unknown
    origins = []
    HTTP::Cookie.parse(HEADER_ONE, SHOP,
                       :created_at => T0, :origins => origins)

    one_attrs = origins[0][:attributes]
    path = one_attrs.find { |attr| attr[:name] == 'path' }
    max_ages = one_attrs.select { |attr| attr[:name] == 'max-age' }

    assert_equal true, path[:known]
    assert_equal true, path[:accepted]
    assert_equal 'Path=/parts', HEADER_ONE[path[:range]]

    assert_equal [true, false], max_ages.map { |attr| attr[:accepted] }
    assert_equal ['Max-Age=86400', 'Max-Age=oops'],
                 max_ages.map { |attr| HEADER_ONE[attr[:range]] }

    two_attrs = origins[1][:attributes]
    expires = two_attrs.find { |attr| attr[:name] == 'expires' }
    unknown = two_attrs.find { |attr| attr[:name] == 'x-tag' }

    assert_equal true, expires[:accepted]
    assert_equal 'Expires=Wed, 21 Jan 2030 00:00:00 GMT',
                 HEADER_ONE[expires[:range]]

    assert_equal false, unknown[:known]
    assert_equal false, unknown[:accepted]
    assert_equal 'X-Tag="a, b"', HEADER_ONE[unknown[:range]]
  end

  def test_replay_records_add_replace_and_delete_events
    replay = build_replay
    first, second, third = replay.receipts

    assert_equal [1, 2, 3], replay.receipts.map(&:occurrence)
    assert_equal [T0, T1, T2], replay.receipts.map(&:received_at)

    assert_equal [:added, :added], first.events.map(&:action)
    assert_nil first.events.first.replaces

    expire_event = second.events.first
    assert_equal :deleted, expire_event.action
    assert_same first.events.first, expire_event.replaces
    assert_equal 'one', expire_event.replaces.cookie.value

    other_event = third.events.first
    assert_equal :added, other_event.action
    assert_equal 'other.example', other_event.cookie.domain
  end

  def test_longer_path_wins_before_expiry
    replay = build_replay

    selected = replay.cookies(SHOP, T0 + 3600)
    assert_equal %w[one two], selected.map(&:value)

    winner = selected.first
    assert_equal 'one', winner.value
    assert_equal 1, winner.event.occurrence
    assert_equal '/parts', winner.path

    winning_event = winner.event
    assert_equal 'slot=one; Path=/parts; Max-Age=86400; Max-Age=oops',
                 first_receipt(replay).slice(winning_event.cookie_origin)
  end

  def test_falls_back_to_root_after_expiration
    replay = build_replay

    assert_equal %w[two],
                 replay.cookies(SHOP, T1 + 3600).map(&:value)
    assert_equal %w[two],
                 replay.cookies(SHOP, T3).map(&:value)

    selected = replay.cookies(SHOP, T3)
    assert_equal 1, selected.first.event.occurrence
  end

  def test_natural_expiration_without_deletion_receipt
    replay = HTTP::CookieJar::Replay.new
    replay.replay(HEADER_ONE, SHOP,
                  :received_at => T0, :occurrence => 'one')

    assert_equal %w[one two],
                 replay.cookies(SHOP, T0 + 86_399).map(&:value)
    assert_equal %w[two],
                 replay.cookies(SHOP, T0 + 86_400).map(&:value)
  end

  def test_other_host_cookie_never_leaks
    replay = build_replay

    assert_equal %w[alien],
                 replay.cookies(OTHER, T3).map(&:value)
    assert_equal %w[two],
                 replay.cookies('http://shop.example/', T3).map(&:value)
    assert_equal [],
                 replay.cookies('http://shop.example/parts', T0 - 1)
  end

  def test_selection_traces_back_to_header_and_attributes
    replay = build_replay
    selected = replay.cookies(SHOP, T0 + 60).first
    receipt = first_receipt(replay)

    assert_equal receipt, selected.event.receipt
    assert_equal 'slot=one; Path=/parts; Max-Age=86400; Max-Age=oops',
                 receipt.slice(selected.cookie_origin)

    bad_max_age = selected.attribute_origins
                          .select { |attr| attr[:name] == 'max-age' }
                          .find { |attr| !attr[:accepted] }
    assert_equal 'Max-Age=oops', receipt.slice(bad_max_age)

    history = replay.history('slot',
                             :domain => 'shop.example', :path => '/parts')
    assert_equal [:added, :deleted], history.map(&:action)
    assert_equal [1, 2], history.map(&:sequence)
    assert_same history.first, history.last.replaces
  end

  def test_replaying_same_occurrence_does_not_rewrite_history
    replay = build_replay
    event_count = replay.events.size

    repeated = replay.replay(HEADER_ONE, SHOP,
                             :received_at => T0, :occurrence => 1)

    assert_same first_receipt(replay), repeated
    assert_equal event_count, replay.events.size
    assert_equal true, replay.replayed?(1)
    assert_equal false, replay.replayed?(99)
    assert_same repeated, replay.receipt(1)
  end

  def test_same_header_under_new_occurrence_is_a_real_update
    replay = build_replay
    later = T3

    receipt = replay.replay(HEADER_ONE, SHOP,
                            :received_at => later, :occurrence => 4)

    one_event, two_event = receipt.events

    # The /parts slot was deleted by occurrence 2, so it is created
    # afresh rather than resurrecting the expired cookie.
    assert_equal :added, one_event.action
    assert_nil one_event.replaces
    assert_equal later, one_event.cookie.created_at

    # The root slot was occupied all along and is genuinely replaced.
    assert_equal :replaced, two_event.action
    assert_equal 1, two_event.replaces.sequence
    assert_equal 'two', two_event.cookie.value

    selected = replay.cookies(SHOP, later + 60)
    assert_equal %w[one two], selected.map(&:value)
    assert_equal [4, 4], selected.map { |pick| pick.event.occurrence }
  end

  def test_backing_jar_matches_ordinary_jar_at_each_point
    replay = build_replay

    [T0 + 3600, T1 + 3600, T3].each { |time|
      jar, = replay.materialize(time)
      assert_equal jar.cookies(SHOP, :time => time).map(&:cookie_value),
                   replay.cookies(SHOP, time).map(&:cookie_value)
    }
  end

  def test_jar_accepts_fixed_clock_keyword
    jar = HTTP::CookieJar.new
    jar.parse(HEADER_ONE, SHOP, :created_at => T0)

    before = jar.cookies(SHOP, :time => T0 + 3600)
    assert_equal %w[one two], before.map(&:value)

    # Fixed-clock queries keep the stored creation time intact.
    parts_cookie = before.find { |cookie| cookie.path == '/parts' }
    assert_equal T0, parts_cookie.created_at
    jar.cookies(SHOP, :time => T0 + 7200)
    assert_equal T0, parts_cookie.created_at

    # Advancing the fixed clock past Max-Age drops the /parts cookie.
    assert_equal %w[two],
                 jar.cookies(SHOP, :time => T0 + 86_400).map(&:value)
  end

  def test_ordinary_response_usage_still_works
    jar = HTTP::CookieJar.new
    jar.parse(HEADER_ONE, SHOP)

    assert_equal 'slot=one; slot=two',
                 HTTP::Cookie.cookie_value(jar.cookies(SHOP))
  end

  private

  def first_receipt(replay)
    replay.receipts.first
  end
end
