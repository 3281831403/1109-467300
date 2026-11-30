# frozen_string_literal: true

require "spec_helper"
require File.expand_path("../../fixtures/attachment_ledger/registry", __dir__)

describe Feedjira::AttachmentLedger do
  include AttachmentLedgerFixtures

  def fixture(name)
    File.read(File.expand_path("../../fixtures/attachment_ledger/#{name}", __dir__))
  end

  def releases
    [release("r1", length: "120"), release("r2", length: "150")]
  end

  it "observes RSS and JSON attachments on the same page" do
    with_ledger(releases: releases) do |ledger|
      rss = Feedjira.parse(fixture("rss_tracks.xml"))
      json = Feedjira::Parser::JSONFeed.parse(fixture("json_backfill.json"))

      ledger.observe_feed(rss, page_id: "rss")
      ledger.observe_feed(json, page_id: "json")

      expect(ledger.page("rss").observations.map(&:fields)).to eq [
        { "length" => "120", "mime_type" => "audio/mpeg", "duration" => "31:00",
          "url" => "https://media.example.test/r1/track" },
        { "length" => "150", "mime_type" => "audio/mpeg", "duration" => "44:00",
          "url" => "https://media.example.test/r2/track" }
      ]
      expect(ledger.page("json").observations.size).to eq 2
      expect(ledger.page("json").observations.first.fields).to eq(
        "language" => "en", "url" => "https://media.example.test/r1/track"
      )
      expect(ledger.page("json").observations.last.fields).to eq(
        "duration" => 0, "url" => "https://media.example.test/r1/track"
      )
    end
  end

  it "reuses an existing page when observing twice" do
    with_ledger(releases: releases) do |ledger|
      json = Feedjira::Parser::JSONFeed.parse(fixture("json_backfill.json"))
      first = ledger.observe_feed(json, page_id: "json")
      second = ledger.observe_feed(json, page_id: "json")

      expect(second).to be first
      expect(second.observations.size).to eq 4
    end
  end
end

describe Feedjira::AttachmentLedger do
  include AttachmentLedgerFixtures

  it "ignores entries that do not expose attachments" do
    entry = Struct.new(:id).new("plain")
    feed = Struct.new(:entries).new([entry])

    with_ledger(releases: [release("r1", length: "120")]) do |ledger|
      page = ledger.observe_feed(feed, page_id: "plain")

      expect(page.observations).to eq []
    end
  end
end
