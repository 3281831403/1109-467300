# frozen_string_literal: true

require "spec_helper"

describe Feedjira::Parser::Attachment do
  def attachment(**attributes)
    described_class.new(**attributes)
  end

  it "distinguishes an explicit zero from a missing value" do
    explicit = attachment(length: "0", duration: 0)
    missing = attachment

    expect(explicit.length?).to be true
    expect(explicit.duration?).to be true
    expect(explicit.length).to eq "0"
    expect(explicit.duration).to eq 0
    expect(missing.length?).to be false
    expect(missing.duration?).to be false
  end

  it "distinguishes a missing language" do
    expect(attachment.language?).to be false
    expect(attachment(language: "en").language?).to be true
  end

  it "compares by all fields" do
    left = attachment(url: "https://example.test/track", length: "120")
    right = attachment(url: "https://example.test/track", length: "120")

    expect(left).to eq right
    expect(left.hash).to eq right.hash
    expect(left).not_to eq attachment(url: "https://example.test/track", length: "150")
    expect(left).not_to eq "https://example.test/track"
  end

  it "exposes the literal values as a hash" do
    expect(attachment(length: 0, language: "en").to_h).to eq(
      "url" => nil, "length" => 0, "duration" => nil,
      "language" => "en", "mime_type" => nil, "title" => nil
    )
  end
end
