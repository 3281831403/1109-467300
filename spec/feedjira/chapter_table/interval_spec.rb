# frozen_string_literal: true

require "spec_helper"

describe Feedjira::ChapterTable::Interval do
  def build(**overrides)
    defaults = {
      track_index: 0,
      start_time: 10,
      end_time: 20,
      origin: 5,
      slope: 2,
      weight_origin: 1,
      weight_slope: Rational(1, 2)
    }
    described_class.new(**defaults.merge(overrides))
  end

  it "keeps every coefficient as an exact rational" do
    interval = build(origin: "9.25", slope: "1/3", weight_origin: "0.1")

    expect(interval.origin).to eq Rational(37, 4)
    expect(interval.slope).to eq Rational(1, 3)
    expect(interval.weight_origin).to eq Rational(1, 10)
  end

  it "treats the range as half-open" do
    interval = build

    expect(interval.cover?(10)).to be true
    expect(interval.cover?(15)).to be true
    expect(interval.cover?(20)).to be false
  end

  it "maps new time through the affine source mapping" do
    interval = build

    expect(interval.source_at(10)).to eq 5
    expect(interval.source_at(13)).to eq 11
  end

  it "evaluates the affine display weight" do
    interval = build

    expect(interval.weight_at(10)).to eq 1
    expect(interval.weight_at(14)).to eq 3
  end

  it "rejects a non-positive slope" do
    expect { build(slope: 0) }.to raise_error(ArgumentError)
    expect { build(slope: -1) }.to raise_error(ArgumentError)
  end

  it "rejects an empty or backwards range" do
    expect { build(end_time: 10) }.to raise_error(ArgumentError)
    expect { build(end_time: 9) }.to raise_error(ArgumentError)
  end
end
