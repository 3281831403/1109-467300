# frozen_string_literal: false
require_relative "rss-testcase"

require "rss"
require "rss/maker"

module RSS
  class TestITunesDurationSupport < TestCase
    def test_parse_seconds_to_components
      assert_equal([100, 0, 1], ITunesDurationSupport.parse("360001"))
      assert_equal([0, 1, 1], ITunesDurationSupport.parse("1:01"))
      assert_equal([1, 0, 1], ITunesDurationSupport.parse("3601"))
    end

    def test_to_seconds
      assert_equal(360001, ITunesDurationSupport.to_seconds("360001"))
      assert_equal(61, ITunesDurationSupport.to_seconds("1:01"))
      assert_equal(0, ITunesDurationSupport.to_seconds("0"))
    end

    def test_components
      assert_equal([100, 0, 1], ITunesDurationSupport.components(360001))
      assert_equal([0, 1, 1], ITunesDurationSupport.components(61))
      assert_equal([0, 0, 0], ITunesDurationSupport.components(0))
      assert_raise(ArgumentError) do
        ITunesDurationSupport.components(-1)
      end
    end

    def test_seconds_literal
      assert_equal("360001", ITunesDurationSupport.seconds_literal(360001))
      assert_equal("0", ITunesDurationSupport.seconds_literal(0))
    end

    def test_clock_literals
      assert_equal(["01:00:01", "1:00:01"],
                   ITunesDurationSupport.clock_literals(3601))
      assert_equal(["01:01", "1:01"],
                   ITunesDurationSupport.clock_literals(61))
      assert_equal(["00:00", "0:00"],
                   ITunesDurationSupport.clock_literals(0))
      assert_equal(["100:00:01"],
                   ITunesDurationSupport.clock_literals(360001))
    end

    def test_candidates
      literals = ITunesDurationSupport.candidates(61).collect(&:literal)
      assert_equal(["61", "01:01", "1:01"], literals)
      assert_equal([:seconds, :clock, :clock],
                   ITunesDurationSupport.candidates(61).collect(&:type))
      assert(ITunesDurationSupport.candidates(61).all? do |candidate|
               candidate.seconds == 61
             end)
    end

    def test_legal_seconds
      receiver = ITunesDurationSupport::Receiver.new(
        :types => [:seconds], :max_seconds_digits => 6)
      assert(ITunesDurationSupport.legal?("360001", receiver))
      assert(!ITunesDurationSupport.legal?("3600001", receiver))
      assert(!ITunesDurationSupport.legal?("1:01", receiver))
    end

    def test_legal_clock_max_hours
      receiver = ITunesDurationSupport::Receiver.new(
        :types => [:clock], :max_hours => 99)
      assert(ITunesDurationSupport.legal?("99:59:59", receiver))
      assert(!ITunesDurationSupport.legal?("100:00:01", receiver))
      assert(ITunesDurationSupport.legal?("01:01", receiver))
    end

    def test_legal_clock_without_max_hours
      receiver = ITunesDurationSupport::Receiver.new(:types => [:clock])
      assert(ITunesDurationSupport.legal?("100:00:01", receiver))
      assert(ITunesDurationSupport.legal?("01:01", receiver))
    end

    def test_legal_omit_hour_zero
      strict = ITunesDurationSupport::Receiver.new(
        :types => [:clock], :max_hours => 99)
      relaxed = ITunesDurationSupport::Receiver.new(
        :types => [:clock], :max_hours => 99,
        :omit_hour_zero => true, :omit_minute_zero => true)
      assert(!ITunesDurationSupport.legal?("1:00:01", strict))
      assert(ITunesDurationSupport.legal?("1:00:01", relaxed))
      assert(!ITunesDurationSupport.legal?("1:01", strict))
      assert(ITunesDurationSupport.legal?("1:01", relaxed))
      assert(ITunesDurationSupport.legal?("01:01", strict))
    end

    def test_legal_keeps_minute_second_within_59
      receiver = ITunesDurationSupport::Receiver.new(:types => [:clock])
      assert(!ITunesDurationSupport.legal?("1:61", receiver))
      assert(!ITunesDurationSupport.legal?("1:00:61", receiver))
      assert(!ITunesDurationSupport.legal?("xx:xx", receiver))
    end

    def test_preferred_intersection
      permissive = ITunesDurationSupport::Receiver.new(
        :name => "mixed",
        :types => [:seconds, :clock],
        :max_seconds_digits => 6,
        :max_hours => 99)
      assert_nil(ITunesDurationSupport.preferred(
                   360001,
                   [
                     ITunesDurationSupport::Receiver.new(
                       :name => "seconds",
                       :types => [:seconds],
                       :max_seconds_digits => 6),
                     ITunesDurationSupport::Receiver.new(
                       :name => "clock",
                       :types => [:clock],
                       :max_hours => 99),
                   ]))
      assert_equal("3601",
                   ITunesDurationSupport.preferred(
                     3601, [permissive, permissive]).literal)
      assert_equal("61",
                   ITunesDurationSupport.preferred(
                     61,
                     [
                       ITunesDurationSupport::Receiver.new(
                         :types => [:seconds],
                         :max_seconds_digits => 2),
                       permissive,
                     ]).literal)
    end

    def test_preferred_uses_program_sheet_order
      receiver = ITunesDurationSupport::Receiver.new(
        :types => [:seconds, :clock],
        :omit_hour_zero => true,
        :omit_minute_zero => true)
      assert_equal("1:01",
                   ITunesDurationSupport.preferred(
                     61, [receiver], ["1:01", "61"]).literal)
      assert_equal("61",
                   ITunesDurationSupport.preferred(
                     61, [receiver], ["61", "1:01"]).literal)
    end

    def test_preferred_ignores_unrelated_order_entries
      receiver = ITunesDurationSupport::Receiver.new(
        :types => [:seconds, :clock])
      preferred = ITunesDurationSupport.preferred(61, [receiver], ["999"])
      assert_equal("61", preferred.literal)
    end

    def test_receiver_requires_known_type
      assert_raise(ArgumentError) do
        ITunesDurationSupport::Receiver.new(:types => [])
      end
      assert_raise(ArgumentError) do
        ITunesDurationSupport::Receiver.new(:types => [:unknown])
      end
    end
  end

  class TestITunesDurationPublishing < TestCase
    def test_from_literal_keeps_original
      program = Maker::ITunesDurationPublishing::Program.from_literal(
        "p1", "1:01")
      assert_equal("1:01", program.original)
      assert_equal(61, program.seconds)
      assert(program.filled?)
    end

    def test_missing_duration_is_distinct_from_zero
      zero = Maker::ITunesDurationPublishing::Program.from_literal("zero", "0")
      missing = Maker::ITunesDurationPublishing::Program.from_literal(
        "missing", nil)
      assert(zero.filled?)
      assert_equal(0, zero.seconds)
      assert(!missing.filled?)
      assert_nil(missing.seconds)
      assert_nil(missing.original)
    end

    def test_publish_six_digit_seconds
      publisher = Maker::ITunesDurationPublishing::Publisher.new(
        :receivers => [ITunesDurationSupport::Receiver.new(
          :types => [:seconds], :max_seconds_digits => 6)],
        :order => ["360001"])
      program = Maker::ITunesDurationPublishing::Program.from_literal(
        "long", "360001")
      result = publisher.publish([program])
      assert_equal(:published, result.status("long"))
      assert_equal("360001", result.literal_for("long"))
      verify_feed_duration(result.feeds.fetch("default"), "long", "360001")
    end

    def test_publish_holds_too_long_clock_and_publishes_others
      long = Maker::ITunesDurationPublishing::Program.from_literal(
        "long", "360001")
      other = Maker::ITunesDurationPublishing::Program.from_literal(
        "other", "3601")
      publisher = Maker::ITunesDurationPublishing::Publisher.new(
        :receivers => [
          ITunesDurationSupport::Receiver.new(
            :name => "permissive",
            :types => [:seconds, :clock],
            :max_seconds_digits => 6,
            :max_hours => 999),
          ITunesDurationSupport::Receiver.new(
            :name => "two-digit-hour",
            :types => [:clock],
            :max_hours => 99),
        ])
      result = publisher.publish([long, other])

      assert_equal(:held, result.status("long"))
      assert_equal(:published, result.status("other"))
      assert_equal("01:00:01", result.literal_for("other"))

      hold = result.held.first
      assert_equal("long", hold.program.id)
      assert_equal(360001, hold.program.seconds)
      assert(hold.blockers.fetch("360001").any? do |reason|
               reason.include?("two-digit-hour")
             end)
      assert(hold.blockers.fetch("100:00:01").any? do |reason|
               reason.include?("max_hours=99")
             end)
      assert(hold.blockers.fetch("100:00:01").include?(
               "not reopenable from an RSS::Maker product"))
    end

    def test_publish_distinct_programs_use_distinct_literals
      first = Maker::ITunesDurationPublishing::Program.from_literal(
        "first", "1:01", :reference_literals => ["61"])
      second = Maker::ITunesDurationPublishing::Program.from_literal(
        "second", "1:01")
      publisher = Maker::ITunesDurationPublishing::Publisher.new(
        :receivers => [ITunesDurationSupport::Receiver.new(
          :types => [:seconds, :clock])])
      result = publisher.publish([first, second])

      assert_equal("61", result.literal_for("first"))
      assert_equal("01:01", result.literal_for("second"))
      assert(result.conflicts.empty?)
      literals = result.published.collect(&:literal)
      assert_equal(literals.uniq, literals)
      result.published.each do |entry|
        assert_equal(entry.seconds, 61)
        verify_feed_duration(result.feeds.fetch("default"),
                             entry.program.id, entry.literal)
      end
    end

    def test_publish_conflict_retains_group_and_publishes_other_groups
      first = Maker::ITunesDurationPublishing::Program.from_literal(
        "first", "1:01", :reference_literals => ["61"])
      second = Maker::ITunesDurationPublishing::Program.from_literal(
        "second", "1:01")
      other_group = Maker::ITunesDurationPublishing::Program.from_literal(
        "solo", "5", :group_id => "other")
      publisher = Maker::ITunesDurationPublishing::Publisher.new(
        :receivers => [ITunesDurationSupport::Receiver.new(
          :name => "seconds-only",
          :types => [:seconds],
          :max_seconds_digits => 2)])
      result = publisher.publish([first, second, other_group])

      assert_equal(["default"], result.retained_group_ids)
      conflict = result.conflicts.first
      assert_equal(["first", "second"],
                   conflict.programs.collect(&:id))
      assert_equal(["seconds-only"],
                   conflict.receivers.collect(&:name))
      assert_equal(:retained, result.status("first"))
      assert_equal(:retained, result.status("second"))
      assert_equal(:published, result.status("solo"))
      assert_equal("5", result.literal_for("solo"))
      assert(!result.feeds.key?("default"))
      verify_feed_duration(result.feeds.fetch("other"), "solo", "5")
    end

    def test_publish_second_program_adopts_relaxed_clock_writing
      first = Maker::ITunesDurationPublishing::Program.from_literal(
        "first", "1:01", :reference_literals => ["61"])
      second = Maker::ITunesDurationPublishing::Program.from_literal(
        "second", "1:01")
      publisher = Maker::ITunesDurationPublishing::Publisher.new(
        :receivers => [ITunesDurationSupport::Receiver.new(
          :types => [:seconds, :clock],
          :omit_minute_zero => true)],
        :order => ["1:01", "01:01", "61"])
      result = publisher.publish([first, second])

      assert_equal("61", result.literal_for("first"))
      assert_equal("1:01", result.literal_for("second"))
      assert(result.conflicts.empty?)
    end

    def test_held_program_keeps_full_duration_without_split
      long = Maker::ITunesDurationPublishing::Program.from_literal(
        "long", "360001")
      publisher = Maker::ITunesDurationPublishing::Publisher.new(
        :receivers => [ITunesDurationSupport::Receiver.new(
          :name => "two-digit-hour",
          :types => [:clock],
          :max_hours => 99)])
      result = publisher.publish([long])

      assert_equal(:held, result.status("long"))
      hold = result.held.first
      assert_equal(360001, hold.program.seconds)
      assert_equal([100, 0, 1],
                   ITunesDurationSupport.components(hold.program.seconds))
      assert_nil(result.feeds["default"])
    end

    def test_inconsistent_old_reference_is_conflict
      program = Maker::ITunesDurationPublishing::Program.from_literal(
        "p", "1:01", :reference_literals => ["61"])
      assert_raise(ArgumentError) do
        program.add_reference("1:01")
      end
    end

    def test_unfilled_program_has_no_duration_in_feed
      missing = Maker::ITunesDurationPublishing::Program.from_literal(
        "missing", nil)
      publisher = Maker::ITunesDurationPublishing::Publisher.new(
        :receivers => [ITunesDurationSupport::Receiver.new(
          :types => [:seconds, :clock])])
      result = publisher.publish([missing])
      assert_equal(:unfilled, result.status("missing"))
      assert_nil(result.literal_for("missing"))
      feed = result.feeds.fetch("default")
      item = feed.items.find {|entry| entry.title == "missing"}
      assert_nil(item.itunes_duration)
    end

    def test_each_published_literal_reopens_from_maker_product
      program = Maker::ITunesDurationPublishing::Program.from_literal(
        "p", "1:01")
      publisher = Maker::ITunesDurationPublishing::Publisher.new(
        :receivers => [ITunesDurationSupport::Receiver.new(
          :types => [:seconds, :clock],
          :omit_minute_zero => true)],
        :order => ["1:01", "61"])
      result = publisher.publish([program])
      literal = result.literal_for("p")
      assert_equal("1:01", literal)
      verify_feed_duration(result.feeds.fetch("default"), "p", literal)
    end

    private
    def verify_feed_duration(feed, title, expected_literal)
      reparsed = RSS::Parser.parse(feed.to_s)
      item = reparsed.items.find {|entry| entry.title == title}
      assert_not_nil(item)
      duration = item.itunes_duration
      assert_not_nil(duration)
      assert_equal(expected_literal, duration.content)
    end
  end
end
