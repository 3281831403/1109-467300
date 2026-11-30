# frozen_string_literal: true

require "spec_helper"
require "json"
require File.expand_path("../../fixtures/attachment_ledger/registry", __dir__)

# End-to-end acceptance for the documented example: the RSS archive carries
# signed /track originals, the JSON backfill pages lost their release version,
# and one page re-copies an occurrence.
describe "attachment ledger acceptance" do
  include AttachmentLedgerFixtures

  def fixture(name)
    File.read(File.expand_path("../../fixtures/attachment_ledger/#{name}", __dir__))
  end

  def releases
    [
      release("r1", length: "120", mime_type: "audio/mpeg"),
      release("r2", length: "150", mime_type: "audio/mpeg")
    ]
  end

  def manifests
    {
      pages: [
        page("json-day-1", [
               observation("X", "language" => "en"),
               observation("Y")
             ], distinct: %w[X Y], declares: %w[X Y]),
        page("json-day-2", [observation("X", "duration" => 0)], declares: %w[X])
      ],
      candidates: [
        candidates("json-day-1", "X", %w[r1 r2]),
        candidates("json-day-1", "Y", %w[r1 r2]),
        candidates("json-day-2", "X", %w[r1 r2])
      ],
      handoffs: [handoff("h1", [%w[json-day-1 X], %w[json-day-2 X]])]
    }
  end

  it "reconciles the re-opened ledger against the real signed evidence" do
    with_ledger(releases: releases, **manifests,
                evidence: [evidence("ev-y", "json-day-1", "Y", "r2")]) do |ledger|
      ledger.observe_feed(Feedjira.parse(fixture("rss_tracks.xml")), page_id: "rss-archive")

      rss = ledger.page("rss-archive")
      expect(rss.observations.map { |item| item.fields["length"] }).to eq %w[120 150]
      expect(rss.observations.map { |item| item.fields["duration"] }).to eq ["31:00", "44:00"]
      expect(rss.observations.map { |item| item.fields["url"] }).to eq [
        "https://media.example.test/r1/track",
        "https://media.example.test/r2/track"
      ]

      report = ledger.report
      expect(report.release_for("json-day-1", "X").id).to eq "r1"
      expect(report.release_for("json-day-1", "Y").id).to eq "r2"
      expect(report.release_for("json-day-2", "X").id).to eq "r1"
      expect(report.fields("json-day-2", "X")).to eq("duration" => 0)
      expect(report.fields("json-day-1", "X")).to eq("language" => "en")
    end
  end

  it "returns two whole-page readings after the evidence is withdrawn" do
    with_ledger(releases: releases, **manifests, evidence: []) do |ledger|
      readings = ledger.report.alternatives

      expect(readings.size).to eq 2
      expect(readings.map { |reading| reading["json-day-1#X"] }).to contain_exactly("r1", "r2")
      expect(readings.map { |reading| reading["json-day-1#Y"] }).to contain_exactly("r1", "r2")
      expect(readings.map { |reading| reading["json-day-2#X"] }).to contain_exactly("r1", "r2")
      readings.each do |reading|
        expect(reading["json-day-1#X"]).to eq reading["json-day-2#X"]
      end
    end
  end
end
