# frozen_string_literal: true

require "spec_helper"

describe "attachment parsing" do
  def fixture(name)
    File.read(File.expand_path("../../fixtures/attachment_ledger/#{name}", __dir__))
  end

  describe "RSS" do
    it "exposes every enclosure as an attachment" do
      feed = Feedjira::Parser::ITunesRSS.parse(fixture("rss_tracks.xml"))
      attachments = feed.entries.map { |entry| entry.attachments.first }

      expect(attachments.map(&:url)).to eq [
        "https://media.example.test/r1/track",
        "https://media.example.test/r2/track"
      ]
      expect(attachments.map(&:length)).to eq %w[120 150]
      expect(attachments.map(&:mime_type)).to eq ["audio/mpeg", "audio/mpeg"]
    end

    it "keeps the item duration on the attachment" do
      entry = Feedjira::Parser::ITunesRSS.parse(fixture("rss_tracks.xml")).entries.first

      expect(entry.attachments.first.duration).to eq "31:00"
    end

    it "keeps the legacy enclosure accessors working" do
      entry = Feedjira::Parser::ITunesRSS.parse(fixture("rss_tracks.xml")).entries.first

      expect(entry.enclosure_url).to eq "https://media.example.test/r1/track"
      expect(entry.enclosure_length).to eq "120"
      expect(entry.enclosure_type).to eq "audio/mpeg"
      expect(entry.image).to eq "https://media.example.test/r1/track"
    end

    it "exposes a plain RSS enclosure without an iTunes duration" do
      feed = Feedjira::Parser::RSS.parse(sample_rss_feed)
      entry = feed.entries.find { |candidate| candidate.attachments.any? }

      expect(entry.attachments.first.duration).to be_nil
      expect(entry.attachments.first.duration?).to be false
    end

    it "returns an empty list when no enclosure exists" do
      xml = "<rss version='2.0'><channel><item><title>x</title></item></channel></rss>"

      expect(Feedjira.parse(xml).entries.first.attachments).to eq []
    end
  end

  describe "JSON Feed" do
    it "maps size, duration and language literals" do
      feed = Feedjira::Parser::JSONFeed.parse(fixture("json_backfill.json"))
      attachments = feed.entries.first.attachments

      expect(attachments.map(&:url)).to eq [
        "https://media.example.test/r1/track",
        "https://media.example.test/r1/track"
      ]
      expect(attachments.first.language).to eq "en"
      expect(attachments.last.language).to be_nil
      expect(attachments.last.duration).to eq 0
      expect(attachments.first.duration?).to be false
    end

    it "parses the attachments of the sample feed" do
      feed = Feedjira::Parser::JSONFeed.parse(sample_json_feed)

      expect(feed.entries.first.attachments).to eq []
    end

    it "parses size_in_bytes and mime_type" do
      json = <<~JSON
        {"version":"https://jsonfeed.org/version/1.1","title":"t","items":[
          {"id":"1","url":"https://example.test/1","attachments":[
            {"url":"https://example.test/track","size_in_bytes":120,"mime_type":"audio/mpeg"}
          ]}
        ]}
      JSON

      attachment = Feedjira::Parser::JSONFeed.parse(json).entries.first.attachments.first
      expect(attachment.length).to eq 120
      expect(attachment.mime_type).to eq "audio/mpeg"
      expect(attachment.duration?).to be false
    end
  end
end
