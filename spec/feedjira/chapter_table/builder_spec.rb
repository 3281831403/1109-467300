# frozen_string_literal: true

require "spec_helper"

describe Feedjira::ChapterTable do
  def chapter(source_index, chapter_index, start_time, title)
    Feedjira::ChapterTable::SourceChapter.new(
      source_index: source_index,
      chapter_index: chapter_index,
      start_time: start_time,
      title: title
    )
  end

  def interval(track_index, start_time, end_time, origin:, slope:,
               weight_origin:, weight_slope:)
    Feedjira::ChapterTable::Interval.new(
      track_index: track_index,
      start_time: start_time,
      end_time: end_time,
      origin: origin,
      slope: slope,
      weight_origin: weight_origin,
      weight_slope: weight_slope
    )
  end

  def build(range:, intervals:, chapters:)
    described_class::Builder.new(
      range: range, intervals: intervals, chapters: chapters
    ).build
  end

  def random_work_order(rng)
    range_start = rng.rand(0..10)
    range_end = range_start + rng.rand(1..12)
    track_count = rng.rand(1..3)
    intervals = []
    chapters = Array.new(track_count) { [] }

    track_count.times do |track|
      cursor = range_start
      while cursor < range_end
        seg_end = [cursor + rng.rand(1..4), range_end].min
        intervals << interval(
          track, cursor, seg_end,
          origin: rng.rand(0..5),
          slope: Rational(rng.rand(1..3), rng.rand(1..3)),
          weight_origin: Rational(rng.rand(0..5), rng.rand(1..4)),
          weight_slope: Rational(rng.rand(-2..2), rng.rand(1..4))
        )
        cursor = seg_end
      end
      rng.rand(0..3).times do |index|
        chapters[track] << chapter(track, index,
                                   rng.rand(0..8), "T#{track}C#{index}")
      end
    end
    [[range_start, range_end], intervals, chapters]
  end

  # Independent, straightforward re-implementation of the display rule, used
  # only in tests to check the synthesized table one integer at a time.
  def reference_chapter(intervals, chapters, time)
    active = intervals.select { |candidate| candidate.cover?(time) }
    return nil if active.empty?

    winner = active.min_by do |candidate|
      [-candidate.weight_at(time), candidate.track_index]
    end
    source_time = winner.source_at(time)
    chapters.fetch(winner.track_index, []).reverse.find do |entry|
      entry.start_time <= source_time
    end
  end

  describe "the worked overlap example" do
    let(:a_interval) do
      interval(0, 4000, 4002, origin: 0, slope: 1,
                            weight_origin: 1, weight_slope: 0)
    end
    let(:b_interval) do
      interval(1, 4000, 4002, origin: Rational(37, 4), slope: 1,
                            weight_origin: Rational(3, 4), weight_slope: 1)
    end
    let(:chapters) do
      [
        [chapter(0, 0, 0, "A 开场")],
        [chapter(1, 0, 0, "B 前章"), chapter(1, 1, 10, "B 后章")]
      ]
    end
    let(:result) do
      build(range: [4000, 4002],
            intervals: [a_interval, b_interval],
            chapters: chapters)
    end

    it "reads A at 4000 and the later B chapter at 4001" do
      expect(result.chapter_at(4000).title).to eq "A 开场"
      expect(result.chapter_at(4000).source_index).to eq 0
      expect(result.chapter_at(4001).title).to eq "B 后章"
      expect(result.chapter_at(4001).source_index).to eq 1
    end

    it "keeps the tie point on the work-order-prioritized track A" do
      a_row = result.rows.first

      expect(a_row.source_index).to eq 0
      expect(a_row.effective_start_time).to eq 4000
      expect(a_row.effective_end_time).to eq Rational(16001, 4)
      expect(a_row.effective_start_inclusive).to be true
      expect(a_row.effective_end_inclusive).to be true
    end

    it "emits two visible rows with exact integer millisecond spans" do
      expect(result.rows.map { |row| [row.display_start_time,
                                      row.display_end_time,
                                      row.title] })
        .to eq [[4000, 4001, "A 开场"], [4001, 4002, "B 后章"]]
      expect(result.rows.map(&:segment_no)).to eq [1, 2]
    end

    it "reports the short-lived B chapter as a hidden continuous range" do
      expect(result.hidden_ranges.size).to eq 1
      hidden = result.hidden_ranges.first

      expect(hidden[:title]).to eq "B 前章"
      expect(hidden[:source_index]).to eq 1
      expect(hidden[:chapter_index]).to eq 0
      expect(hidden[:source_start_time]).to eq 0
      expect(hidden[:effective_start_time]).to eq Rational(16001, 4)
      expect(hidden[:effective_end_time]).to eq Rational(16003, 4)
      expect(hidden[:effective_start_inclusive]).to be false
      expect(hidden[:effective_end_inclusive]).to be false
    end

    it "matches a direct integer-millisecond evaluation" do
      (4000...4002).each do |time|
        expected = reference_chapter(
          [a_interval, b_interval], chapters, time
        )
        expect(result.chapter_at(time)&.identity).to eq expected&.identity
      end
    end
  end

  describe "an exact weight tie on a single integer millisecond" do
    let(:a_interval) do
      interval(0, 5000, 5004, origin: 0, slope: 1,
                            weight_origin: 2, weight_slope: 0)
    end
    let(:b_first) do
      interval(1, 5000, 5002, origin: 0, slope: 1,
                            weight_origin: 3, weight_slope: 0)
    end
    let(:b_second) do
      interval(1, 5002, 5004, origin: 2, slope: 1,
                            weight_origin: 2, weight_slope: 1)
    end
    let(:chapters) do
      [
        [chapter(0, 0, 0, "A 同权章")],
        [chapter(1, 0, 0, "B 常胜章")]
      ]
    end
    let(:result) do
      build(range: [5000, 5004],
            intervals: [a_interval, b_first, b_second],
            chapters: chapters)
    end

    it "reads the prioritized A chapter only at the tied millisecond" do
      readings = (5000...5004).map { |time| result.chapter_at(time).source_index }

      expect(readings).to eq [1, 1, 0, 1]
    end

    it "gives the A victory a point-sized effective range" do
      a_row = result.rows.find { |row| row.source_index == 0 }

      expect(a_row.display_start_time).to eq 5002
      expect(a_row.display_end_time).to eq 5003
      expect(a_row.effective_start_time).to eq 5002
      expect(a_row.effective_end_time).to eq 5002
      expect(a_row.effective_start_inclusive).to be true
      expect(a_row.effective_end_inclusive).to be true
    end

    it "has no hidden ranges because every run owns an integer" do
      expect(result.hidden_ranges).to be_empty
    end
  end

  describe "identically titled chapters" do
    it "keeps provenance distinct when titles match" do
      intervals = [
        interval(0, 7000, 7002, origin: 0, slope: 1,
                               weight_origin: 2, weight_slope: 0),
        interval(1, 7000, 7002, origin: 0, slope: 1,
                               weight_origin: 1, weight_slope: 1)
      ]
      chapters = [
        [chapter(0, 0, 0, "同名章")],
        [chapter(1, 0, 0, "同名章")]
      ]
      result = build(range: [7000, 7002],
                     intervals: intervals,
                     chapters: chapters)
      identities = result.rows.map(&:identity)

      expect(identities).to eq [[0, 0]]
      expect(result.rows.map(&:title)).to eq %w[同名章]
      expect(result.hidden_ranges.map { |entry| [entry[:source_index],
                                                 entry[:chapter_index]] })
        .to eq [[1, 0]]
      expect(result.hidden_ranges.first[:title]).to eq "同名章"
    end
  end

  describe "points without an active track" do
    it "returns nil instead of reusing the previous chapter" do
      active = interval(0, 8000, 8001, origin: 0, slope: 1,
                                     weight_origin: 1, weight_slope: 0)
      chapters = [[chapter(0, 0, 0, "独占章")]]
      result = build(range: [8000, 8003],
                     intervals: [active],
                     chapters: chapters)

      expect(result.chapter_at(8000).title).to eq "独占章"
      expect(result.chapter_at(8001)).to be_nil
      expect(result.chapter_at(8002)).to be_nil
      expect(result.rows.size).to eq 1
      expect(result.empty_ranges.first[:effective_start_time]).to eq 8001
      expect(result.empty_ranges.first[:effective_end_time]).to eq 8003
    end

    it "ignores original chapter starts that precede the interval origin" do
      active = interval(0, 0, 3, origin: 10, slope: 1,
                               weight_origin: 1, weight_slope: 0)
      chapters = [[chapter(0, 0, 0, "源时间之前"),
                   chapter(0, 1, 11, "区间内章")]]
      result = build(range: [0, 3],
                     intervals: [active],
                     chapters: chapters)

      expect(result.rows.map(&:title)).to eq ["源时间之前", "区间内章"]
      expect(result.rows.map { |row| [row.display_start_time,
                                      row.display_end_time] })
        .to eq [[0, 1], [1, 3]]
    end

    it "clamps work-order intervals that extend beyond the requested range" do
      spanning = interval(0, -5, 100, origin: 7, slope: 2,
                                   weight_origin: 1, weight_slope: 0)
      chapters = [[chapter(0, 0, 7, "跨范围章")]]
      result = build(range: [0, 3],
                     intervals: [spanning],
                     chapters: chapters)

      expect(result.rows.size).to eq 1
      row = result.rows.first
      expect(row.display_start_time).to eq 0
      expect(row.display_end_time).to eq 3
      expect(row.effective_start_time).to eq 0
      expect(row.effective_end_time).to eq 3
      expect(row.title).to eq "跨范围章"
      expect(result.empty_ranges).to be_empty
    end

    it "rejects non-integer display queries" do
      result = build(range: [0, 2], intervals: [], chapters: [])

      expect { result.chapter_at(Rational(1, 2)) }
        .to raise_error(ArgumentError)
    end
  end

  describe "exactness and production scale" do
    it "uses rational arithmetic through awkward coefficients" do
      weird = interval(0, 0, 3, origin: Rational(1, 7), slope: Rational(2, 3),
                               weight_origin: Rational(1, 10),
                               weight_slope: Rational(1, 1000))
      chapters = [[chapter(0, 0, 0, "章")]]
      result = build(range: [0, 3], intervals: [weird], chapters: chapters)
      row = result.rows.first

      expect(row.display_start_time).to be_a(Integer)
      expect(row.effective_start_time).to eq Rational(0)
      expect(result.chapter_at(2).source_index).to eq 0
    end

    it "handles a million-millisecond range without per-ms expansion" do
      long = interval(0, 0, 1_000_000, origin: 0, slope: 1,
                                  weight_origin: 1, weight_slope: 0)
      chapters = [[chapter(0, 0, 0, "长章")]]

      elapsed = Process.clock_gettime(Process::CLOCK_MONOTONIC)
      result = build(range: [0, 1_000_000],
                     intervals: [long],
                     chapters: chapters)
      elapsed = Process.clock_gettime(Process::CLOCK_MONOTONIC) - elapsed

      expect(result.rows.size).to eq 1
      expect(result.rows.first.display_end_time).to eq 1_000_000
      expect(elapsed).to be < 1.0
    end

    it "agrees with the direct rule over randomized rational configs" do
      rng = Random.new(41831)
      40.times do
        (range_start, range_end), intervals, chapters = random_work_order(rng)
        result = build(range: [range_start, range_end],
                       intervals: intervals,
                       chapters: chapters)
        (range_start...range_end).each do |time|
          expected = reference_chapter(intervals, chapters, time)
          expect(result.chapter_at(time)&.identity).to eq expected&.identity
        end
      end
    end
  end
end
