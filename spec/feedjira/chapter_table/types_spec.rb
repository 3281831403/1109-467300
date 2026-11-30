# frozen_string_literal: true

require "spec_helper"

describe Feedjira::ChapterTable::SourceChapter do
  it "keeps provenance, rational start and media metadata" do
    chapter = described_class.new(
      source_index: 2,
      chapter_index: 5,
      start_time: "3/4",
      title: "原章",
      url: "https://example.test/chapter",
      image: "https://example.test/poster.png"
    )

    expect(chapter.start_time).to eq Rational(3, 4)
    expect(chapter.identity).to eq [2, 5]
    expect(chapter.to_h).to eq(
      source_index: 2,
      chapter_index: 5,
      start_time: Rational(3, 4),
      title: "原章",
      url: "https://example.test/chapter",
      image: "https://example.test/poster.png"
    )
  end

  it "defaults optional media metadata to nil" do
    chapter = described_class.new(
      source_index: 0, chapter_index: 0, start_time: 0, title: "章"
    )

    expect(chapter.url).to be_nil
    expect(chapter.image).to be_nil
  end
end

describe Feedjira::ChapterTable::Row do
  let(:chapter) do
    Feedjira::ChapterTable::SourceChapter.new(
      source_index: 1, chapter_index: 2, start_time: Rational(5, 2),
      title: "出处章",
      url: "https://example.test/c", image: "https://example.test/i"
    )
  end

  def build_row(**overrides)
    defaults = {
      segment_no: 7,
      effective_start_time: Rational(11, 2),
      effective_end_time: Rational(13, 2),
      effective_start_inclusive: false,
      effective_end_inclusive: false,
      display_start_time: 6,
      display_end_time: 7,
      chapter: chapter
    }
    described_class.new(**defaults.merge(overrides))
  end

  it "copies provenance and metadata from the original chapter" do
    row = build_row

    expect(row.identity).to eq [1, 2]
    expect(row.source_start_time).to eq Rational(5, 2)
    expect(row.title).to eq "出处章"
    expect(row.url).to eq "https://example.test/c"
    expect(row.image).to eq "https://example.test/i"
    expect(row.segment_no).to eq 7
  end

  it "enumerates its integer display milliseconds" do
    expect(build_row(display_start_time: 6, display_end_time: 9)
             .display_times.to_a).to eq [6, 7, 8]
  end

  it "treats an empty display span as invisible" do
    visible = build_row
    invisible = build_row(display_start_time: 6, display_end_time: 6)

    expect(visible.visible?).to be true
    expect(invisible.visible?).to be false
    expect(invisible.display_times.to_a).to eq []
  end

  it "serializes every field including exact effective bounds" do
    expect(build_row.to_h).to eq(
      segment_no: 7,
      display_start_time: 6,
      display_end_time: 7,
      effective_start_time: Rational(11, 2),
      effective_end_time: Rational(13, 2),
      effective_start_inclusive: false,
      effective_end_inclusive: false,
      source_index: 1,
      chapter_index: 2,
      source_start_time: Rational(5, 2),
      title: "出处章",
      url: "https://example.test/c",
      image: "https://example.test/i"
    )
  end
end

describe Feedjira::ChapterTable::Result do
  def build_result(rows: [])
    described_class.new(
      range_start: 10, range_end: 13,
      rows: rows, hidden_ranges: [], empty_ranges: []
    )
  end

  let(:row) do
    chapter = Feedjira::ChapterTable::SourceChapter.new(
      source_index: 0, chapter_index: 0, start_time: 0, title: "章"
    )
    Feedjira::ChapterTable::Row.new(
      segment_no: 1,
      effective_start_time: 10,
      effective_end_time: 13,
      effective_start_inclusive: true,
      effective_end_inclusive: false,
      display_start_time: 10,
      display_end_time: 13,
      chapter: chapter
    )
  end

  it "returns the row covering an integer millisecond" do
    expect(build_result(rows: [row]).chapter_at(11).identity).to eq [0, 0]
  end

  it "returns nil for integer queries outside the requested range" do
    result = build_result(rows: [row])

    expect(result.chapter_at(9)).to be_nil
    expect(result.chapter_at(13)).to be_nil
    expect(result.chapter_at(100)).to be_nil
  end
end
