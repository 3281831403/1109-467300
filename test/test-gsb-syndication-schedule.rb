# frozen_string_literal: false

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__)) unless $LOAD_PATH.include?(File.expand_path("../lib", __dir__))

require "test/unit"
require "tmpdir"
require "fileutils"
require "json"

require "gsb/syndication_schedule"
require "gsb/schedule_batch"

module GSB
  class TestSyndicationSchedule < Test::Unit::TestCase
    Engine = GSB::SyndicationSchedule
    Batch = GSB::ScheduleBatch
    FIXTURE_DIR = File.expand_path("../gsb_fixtures", __dir__)

    def epoch_utc(text)
      Engine.parse_time(text)
    end

    def test_canonical_monthly_example_matches_statement
      schedule = Engine::Schedule.new("2025-01-31T12:00:00Z", "monthly", 2)

      assert_equal epoch_utc("2025-01-31T12:00:00Z"), schedule.boundary_r(0)
      assert_equal epoch_utc("2025-02-28T12:00:00Z"), schedule.boundary_r(1)
      assert_equal epoch_utc("2025-03-31T12:00:00Z"), schedule.boundary_r(2)

      assert_equal 28 * 86_400, schedule.boundary_r(1) - schedule.boundary_r(0)
      assert_equal 31 * 86_400, schedule.boundary_r(2) - schedule.boundary_r(1)
      assert_equal epoch_utc("2025-02-14T12:00:00Z"), schedule.slot_r(0, 1)

      result = Engine.find_earliest_allowed(
        schedule,
        "2025-02-28T12:00:00Z",
        [["2025-02-28T12:00:00Z", "2025-03-16T00:00:00Z"]]
      )
      answer = result["answer"]

      assert_equal "2025-03-16T00:00:00Z", answer["time_utc"]
      assert_equal "1742083200", answer["epoch_seconds_exact"]
      assert_equal 1, answer["period_index"]
      assert_equal 1, answer["slot_index"]
      assert_equal 2, answer["period_no"]
      assert_equal 2, answer["slot_no"]
      assert_equal 1, result["jumps"].size
      assert_equal "2025-02-28T12:00:00Z", result["jumps"].first["blocked_slot"]["time_utc"]

      reconstructed = schedule.slot_r(answer["period_index"], answer["slot_index"])
      assert_equal epoch_utc("2025-03-16T00:00:00Z"), reconstructed
    end

    def test_monthly_short_month_clamps_then_returns_to_original_day
      schedule = Engine::Schedule.new("2025-01-31T00:00:00Z", "monthly", 1)

      assert_equal "2025-01-31T00:00:00Z", Engine.format_utc(schedule.boundary_r(0))
      assert_equal "2025-02-28T00:00:00Z", Engine.format_utc(schedule.boundary_r(1))
      assert_equal "2025-03-31T00:00:00Z", Engine.format_utc(schedule.boundary_r(2))
      assert_equal "2025-04-30T00:00:00Z", Engine.format_utc(schedule.boundary_r(3))
      assert_equal "2025-05-31T00:00:00Z", Engine.format_utc(schedule.boundary_r(4))
    end

    def test_yearly_feb29_clamps_and_reverts
      schedule = Engine::Schedule.new("2024-02-29T08:30:00Z", "yearly", 1)

      assert_equal "2024-02-29T08:30:00Z", Engine.format_utc(schedule.boundary_r(0))
      assert_equal "2025-02-28T08:30:00Z", Engine.format_utc(schedule.boundary_r(1))
      assert_equal "2026-02-28T08:30:00Z", Engine.format_utc(schedule.boundary_r(2))
      assert_equal "2027-02-28T08:30:00Z", Engine.format_utc(schedule.boundary_r(3))
      assert_equal "2028-02-29T08:30:00Z", Engine.format_utc(schedule.boundary_r(4))
    end

    def test_fixed_periods_add_actual_utc_seconds
      daily = Engine::Schedule.new("2025-01-31T12:00:30.25Z", "daily", 1)
      assert_equal epoch_utc("2025-02-01T12:00:30.25Z"), daily.boundary_r(1)
      assert_equal 86_400, daily.boundary_r(1) - daily.boundary_r(0)

      weekly = Engine::Schedule.new("2025-01-01T00:00:00Z", "weekly", 1)
      assert_equal epoch_utc("2025-01-08T00:00:00Z"), weekly.boundary_r(1)
      assert_equal 7 * 86_400, weekly.boundary_r(1) - weekly.boundary_r(0)

      hourly = Engine::Schedule.new("2025-01-01T00:00:00Z", "hourly", 1)
      assert_equal epoch_utc("2025-01-01T02:00:00Z"), hourly.boundary_r(2)
    end

    def test_hourly_frequency_seven_keeps_exact_fractions
      schedule = Engine::Schedule.new("2025-01-01T00:00:00Z", "hourly", 7)
      base = epoch_utc("2025-01-01T00:00:00Z")

      7.times do |k|
        assert_equal base + Rational(3600 * k, 7), schedule.slot_r(0, k)
      end

      first_slot = schedule.first_slot_at_or_after("2025-01-01T00:00:01Z")
      assert_equal 0, first_slot.period_index
      assert_equal 1, first_slot.slot_index
      assert_equal base + Rational(3600, 7), first_slot.at_r
      assert_equal "2025-01-01T00:08:34.285714285714285714Z", Engine.format_utc(first_slot.at_r)
      assert_equal "12149830800/7", Engine.rational_string(first_slot.at_r)
      assert_equal "3600/7", first_slot.to_report["segment_seconds_exact"]

      exact_slot_time = schedule.slot_r(0, 2)
      exact_slot = schedule.first_slot_at_or_after(exact_slot_time)
      assert_equal 2, exact_slot.slot_index
      assert_equal base + Rational(7200, 7), exact_slot.at_r

      rounded_query = "2025-01-01T00:17:08.571428571428571428Z"
      rounded_slot = schedule.first_slot_at_or_after(rounded_query)
      assert_equal 2, rounded_slot.slot_index

      last_in_period = schedule.first_slot_at_or_after(schedule.slot_r(0, 6))
      assert_equal 0, last_in_period.period_index
      assert_equal 6, last_in_period.slot_index

      between_last_slot_and_boundary = schedule.first_slot_at_or_after("2025-01-01T00:59:59Z")
      assert_equal 1, between_last_slot_and_boundary.period_index
      assert_equal 0, between_last_slot_and_boundary.slot_index

      next_hour = schedule.first_slot_at_or_after("2025-01-01T01:00:00Z")
      assert_equal 1, next_hour.period_index
      assert_equal 0, next_hour.slot_index
    end

    def test_ban_left_inclusive_right_exclusive
      schedule = Engine::Schedule.new("2025-01-01T00:00:00Z", "hourly", 1)

      result = Engine.find_earliest_allowed(
        schedule,
        "2025-01-01T00:00:00Z",
        [["2025-01-01T00:00:00Z", "2025-01-01T03:00:00Z"]]
      )
      assert_equal "2025-01-01T03:00:00Z", result["answer"]["time_utc"]
      assert_equal 3, result["answer"]["period_index"]
      assert_equal 1, result["jumps"].size

      touching = Engine.merge_ban_pairs([
        ["2025-01-01T00:00:00Z", "2025-01-01T02:00:00Z"],
        ["2025-01-01T02:00:00Z", "2025-01-01T04:00:00Z"],
      ])
      assert_equal 1, touching.size
      assert_equal epoch_utc("2025-01-01T04:00:00Z"), touching.first[1]

      overlapping = Engine.merge_ban_pairs([
        ["2025-01-01T00:00:00Z", "2025-01-01T05:00:00Z"],
        ["2025-01-01T03:00:00Z", "2025-01-01T06:00:00Z"],
      ])
      assert_equal [[epoch_utc("2025-01-01T00:00:00Z"), epoch_utc("2025-01-01T06:00:00Z")]], overlapping
    end

    def test_query_before_base_starts_at_base_slot
      schedule = Engine::Schedule.new("2025-06-01T12:00:00Z", "daily", 1)
      slot = schedule.first_slot_at_or_after("2020-01-01T00:00:00Z")
      assert_equal "2025-06-01T12:00:00Z", Engine.format_utc(slot.at_r)
      assert_equal [0, 0], [slot.period_index, slot.slot_index]
    end

    def test_huge_ban_coverage_is_skipped_without_enumeration
      schedule = Engine::Schedule.new("2020-01-01T00:00:00Z", "hourly", 24)
      ban_start = epoch_utc("2020-01-01T00:00:00Z")
      ban_end = epoch_utc("2050-01-01T00:00:00Z")
      covered_slots = ((ban_end - ban_start) * schedule.frequency / 3600).to_i
      assert_operator covered_slots, :>, 1_000_000

      result = Engine.find_earliest_allowed(
        schedule,
        "2020-01-01T00:00:00Z",
        [[ban_start, ban_end]]
      )
      assert_equal 1, result["jumps"].size
      assert_equal "2050-01-01T00:00:00Z", result["answer"]["time_utc"]
      assert_equal 262_992, result["answer"]["period_index"]
      assert_equal 0, result["answer"]["slot_index"]
    end

    def test_extract_feed_reports_missing_fields_with_location
      Dir.mktmpdir do |dir|
        path = File.join(dir, "missing.rdf")
        File.write(path, <<~XML)
          <?xml version="1.0"?>
          <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
                   xmlns="http://purl.org/rss/1.0/"
                   xmlns:sy="http://purl.org/rss/1.0/modules/syndication/">
            <channel>
              <title>Missing</title>
              <link>http://x/</link>
              <description>d</description>
              <sy:updatePeriod>daily</sy:updatePeriod>
              <sy:updateFrequency>2</sy:updateFrequency>
            </channel>
          </rdf:RDF>
        XML

        feed = Batch.extract_feed(path)
        assert_equal false, feed["ok"]
        issue = feed["issue"]
        assert_equal ["sy:updateBase"], issue["missing"]
        assert_equal path, issue["location"]["file"]
        assert_equal 5, issue["location"]["channel_line"]
        assert_nil issue["location"]["declaration_lines"]["sy:updateBase"]
        assert_equal 9, issue["location"]["declaration_lines"]["sy:updatePeriod"]
      end
    end

    def test_extract_feed_reports_invalid_values
      Dir.mktmpdir do |dir|
        path = File.join(dir, "bad.rdf")
        File.write(path, <<~XML)
          <?xml version="1.0"?>
          <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
                   xmlns="http://purl.org/rss/1.0/"
                   xmlns:sy="http://purl.org/rss/1.0/modules/syndication/">
            <channel>
              <title>Bad</title>
              <link>http://x/</link>
              <description>d</description>
              <sy:updatePeriod>hourly</sy:updatePeriod>
              <sy:updateFrequency>-3</sy:updateFrequency>
              <sy:updateBase>2025-01-01T00:00:00Z</sy:updateBase>
            </channel>
          </rdf:RDF>
        XML

        feed = Batch.extract_feed(path)
        assert_equal false, feed["ok"]
        tags = feed["issue"]["invalid"].map { |entry| entry["tag"] }
        assert_includes tags, "sy:updateFrequency"
      end
    end

    def test_end_to_end_fixture_batch_report
      workorder = File.join(FIXTURE_DIR, "workorder.json")
      _report, json = Batch.run(
        feed_values: [File.join(FIXTURE_DIR, "feeds")],
        workorder_path: workorder
      )
      report = JSON.parse(json)

      assert_equal 6, report["feed_count"]
      assert_equal 4, report["answered_count"]
      assert_equal 2, report["issue_count"]

      by_id = report["sites"].each_with_object({}) { |site, hash| hash[site["site_id"]] = site }

      monthly = by_id["site-monthly-jan31"]
      assert_equal true, monthly["ok"]
      assert_equal "2025-03-16T00:00:00Z", monthly["answer"]["time_utc"]
      assert_equal [1, 1], [monthly["answer"]["period_index"], monthly["answer"]["slot_index"]]

      fractional = by_id["site-hourly-f7"]
      assert_equal "2025-01-01T00:08:34.285714285714285714Z", fractional["answer"]["time_utc"]
      assert_equal "3600/7", fractional["answer"]["segment_seconds_exact"]

      yearly = by_id["site-yearly-feb29"]
      assert_equal "2026-02-28T08:30:00Z", yearly["answer"]["time_utc"]
      assert_equal 2, yearly["answer"]["period_index"]

      far = by_id["site-far-catalog"]
      assert_equal "2050-01-01T00:00:00Z", far["answer"]["time_utc"]
      assert_equal 1, far["ban_skips"].size

      issue_ids = report["issues"].map { |issue| File.basename(issue["location"]["file"]) }.sort
      assert_equal ["site-bad-declaration.rdf", "site-missing-base.rdf"], issue_ids
      missing_issue = report["issues"].find { |issue| issue["location"]["file"].end_with?("site-missing-base.rdf") }
      assert_equal ["sy:updateBase"], missing_issue["missing"]
      assert_equal 5, missing_issue["location"]["channel_line"]
    end

    def test_workorder_manifest_drives_feeds_and_alias_keys
      Dir.mktmpdir do |dir|
        File.write(File.join(dir, "site.rdf"), <<~XML)
          <?xml version="1.0"?>
          <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
                   xmlns="http://purl.org/rss/1.0/"
                   xmlns:sy="http://purl.org/rss/1.0/modules/syndication/">
            <channel>
              <title>Manifest Site</title>
              <link>http://x/</link>
              <description>d</description>
              <sy:updatePeriod>monthly</sy:updatePeriod>
              <sy:updateFrequency>2</sy:updateFrequency>
              <sy:updateBase>2025-01-31T12:00:00Z</sy:updateBase>
            </channel>
          </rdf:RDF>
        XML

        workorder = File.join(dir, "work.json")
        File.write(workorder, JSON.generate(
          "feeds" => ["site.rdf"],
          "query" => "2025-02-28T12:00:00Z",
          "stop_intervals" => [{ "from" => "2025-02-28T12:00:00Z", "to" => "2025-03-16T00:00:00Z" }]
        ))

        _report, json = Batch.run(workorder_path: workorder)
        report = JSON.parse(json)
        assert_equal 1, report["feed_count"]
        site = report["sites"].first
        assert_equal "2025-03-16T00:00:00Z", site["answer"]["time_utc"]
        assert_equal 1, site["answer"]["period_index"]
        assert_equal 1, site["answer"]["slot_index"]
      end
    end

    def test_cli_ban_flags_produce_canonical_answer
      Dir.mktmpdir do |dir|
        out_path = File.join(dir, "out.json")
        status = Batch.cli([
          "--feed", File.join(FIXTURE_DIR, "feeds", "site-monthly-jan31.rdf"),
          "--query-at", "2025-02-28T12:00:00Z",
          "--ban", "2025-02-28T12:00:00Z,2025-03-16T00:00:00Z",
          "--out", out_path,
        ])
        assert_equal 0, status
        report = JSON.parse(File.read(out_path))
        answer = report["sites"].first["answer"]
        assert_equal "2025-03-16T00:00:00Z", answer["time_utc"]
        assert_equal [1, 1], [answer["period_index"], answer["slot_index"]]
      end
    end

    def test_cli_selftest_returns_success
      assert_equal 0, Batch.cli(["--selftest"])
    end

    def test_cli_requires_feed
      assert_equal 2, Batch.cli([])
    end
  end
end
