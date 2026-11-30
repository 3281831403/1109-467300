# frozen_string_literal: true

require "spec_helper"
require "json"
require File.expand_path("../../fixtures/attachment_ledger/registry", __dir__)

describe Feedjira::AttachmentLedger do
  include AttachmentLedgerFixtures

  # Signed originals from the RSS archive. The literal language belongs to the
  # per-day appearance, not to the release itself, so it is not compared here.
  def releases
    [
      release("r1", length: "120"),
      release("r2", length: "150")
    ]
  end

  # Page 1: two /track occurrences whose publication version was not kept.
  def first_page(declares: %w[X Y])
    page("json-1", [
           observation("X", "language" => "en"),
           observation("Y", "language" => "de")
         ], distinct: %w[X Y], declares: declares)
  end

  # Page 2: a copy of X with an explicit, literal zero duration.
  def second_page(declares: %w[X])
    page("json-2", [
           observation("X", "duration" => 0)
         ], declares: declares)
  end

  def candidate_manifest
    [
      candidates("json-1", "X", %w[r1 r2]),
      candidates("json-1", "Y", %w[r1 r2]),
      candidates("json-2", "X", %w[r1 r2])
    ]
  end

  def handoffs
    [handoff("h1", [%w[json-1 X], %w[json-2 X]])]
  end

  def evidence_for_y
    [evidence("ev-y", "json-1", "Y", "r2")]
  end

  it "assigns X to r1 from the whole-page reading with Y signed as r2" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs, evidence: evidence_for_y
    ) do |ledger|
      report = ledger.report

      expect(report.release_for("json-1", "X").id).to eq "r1"
      expect(report.release_for("json-1", "Y").id).to eq "r2"
      expect(report.release_for("json-2", "X").id).to eq "r1"
    end
  end

  it "does not let a single occurrence declare a different pair" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs, evidence: evidence_for_y
    ) do |ledger|
      readings = ledger.report.alternatives

      expect(readings.size).to eq 1
      expect(readings.first).to eq(
        "json-1#X" => "r1", "json-1#Y" => "r2", "json-2#X" => "r1"
      )
    end
  end

  it "reopens both X occurrences when Y's evidence is withdrawn" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs, evidence: []
    ) do |ledger|
      report = ledger.report

      expect(report.release_for("json-1", "X")).to be_nil
      expect(report.release_for("json-2", "X")).to be_nil
      expect(report.candidates_for("json-1", "X").map(&:id)).to eq %w[r1 r2]
      expect(report.candidates_for("json-2", "X").map(&:id)).to eq %w[r1 r2]
    end
  end

  it "offers two readings that cover the whole page" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs, evidence: []
    ) do |ledger|
      readings = ledger.report.alternatives

      expect(readings.size).to eq 2
      readings.each do |reading|
        expect(reading.keys).to contain_exactly("json-1#X", "json-1#Y", "json-2#X")
      end
      expect(readings.map { |reading| reading["json-1#X"] }).to contain_exactly("r1", "r2")
      expect(readings.map { |reading| reading["json-1#Y"] }).to contain_exactly("r1", "r2")
      expect(readings.map { |reading| reading["json-2#X"] }).to contain_exactly("r1", "r2")
    end
  end

  it "keeps the two page's X occurrences explained by one original" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs, evidence: []
    ) do |ledger|
      ledger.report.alternatives.each do |reading|
        expect(reading["json-1#X"]).to eq reading["json-2#X"]
      end
    end
  end

  it "rejects two occurrences of one page claiming the same signed original" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: [],
      evidence: [evidence("ev-y", "json-1", "Y", "r2")]
    ) do |ledger|
      expect(ledger.report.release_for("json-1", "X").id).to eq "r1"
    end
  end

  it "keeps an explicit zero duration distinct from an omission" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs, evidence: evidence_for_y
    ) do |ledger|
      fields = ledger.report.fields("json-2", "X")

      expect(fields).to eq("duration" => 0)
      expect(fields.key?("duration")).to be true
      expect(fields["duration"]).to be 0
    end
  end

  it "does not invent fields that the page did not declare" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs, evidence: evidence_for_y
    ) do |ledger|
      expect(ledger.report.fields("json-2", "X").keys).to eq ["duration"]
      expect(ledger.report.fields("json-1", "Y").keys).to eq ["language"]
    end
  end

  it "leaves a page that does not declare an occurrence out of the ledger" do
    with_ledger(
      releases: releases,
      pages: [page("json-1", [observation("X", "language" => "en"),
                              observation("W", "length" => "999")],
                   distinct: %w[X W], declares: %w[X])],
      candidates: [candidates("json-1", "X", %w[r1 r2])],
      evidence: evidence_for_y
    ) do |ledger|
      expect(ledger.report.release_for("json-1", "W")).to be_nil
      expect(ledger.report.fields("json-1", "W")).to eq("length" => "999")
      expect(ledger.report.release_for("json-1", "X")).to be_nil
      expect(ledger.report.candidates_for("json-1", "X").map(&:id)).to eq %w[r1 r2]
    end
  end

  it "reports evidence-backed occurrences per release" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs, evidence: evidence_for_y
    ) do |ledger|
      occurrences = ledger.report.for_release("r2")

      expect(occurrences.map { |entry| entry["key"] }).to eq ["Y"]
      expect(occurrences.first["evidence_ids"]).to eq ["ev-y"]
    end
  end

  it "traces each field back to its page, occurrence and evidence" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs, evidence: evidence_for_y
    ) do |ledger|
      trace = ledger.report.trace("r1")
      x_trace = trace["occurrences"].find do |entry|
        entry["key"] == "X" && entry["page_id"] == "json-2"
      end

      expect(trace["release"]["length"]).to eq "120"
      expect(x_trace["fields"]["duration"]).to eq(
        "value" => 0, "page_id" => "json-2", "key" => "X", "evidence_ids" => []
      )
    end
  end

  it "exposes source for an evidence-backed occurrence only" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs, evidence: evidence_for_y
    ) do |ledger|
      expect(ledger.report.source_for("json-1", "Y")).to eq "ev-y"
      expect(ledger.report.source_for("json-1", "X")).to be_nil
      expect(ledger.report.source_for("json-9", "X")).to be_nil
    end
  end

  it "splits confirmed output from pending output" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs, evidence: []
    ) do |ledger|
      expect(ledger.report.confirmed).to be_empty
      expect(ledger.report.pending.size).to eq 3
    end
  end

  it "reports a conflicting pin instead of guessing" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs,
      evidence: [evidence("ev-y", "json-1", "Y", "r1"), evidence("ev-x", "json-1", "X", "r1")]
    ) do |ledger|
      expect(ledger.solver.solutions?).to be false
      expect(ledger.report.release_for("json-1", "X")).to be_nil
      expect(ledger.report.release_for("json-1", "Y")).to be_nil
    end
  end

  it "ignores evidence that points at an unknown release" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs,
      evidence: [evidence("ev-y", "json-1", "Y", "r9")]
    ) do |ledger|
      expect(ledger.report.release_for("json-1", "X")).to be_nil
    end
  end

  it "ignores evidence for an occurrence that is not on the page" do
    with_ledger(
      releases: releases, pages: [first_page, second_page],
      candidates: candidate_manifest, handoffs: handoffs,
      evidence: [evidence("ev-y", "json-1", "Z", "r2")]
    ) do |ledger|
      expect(ledger.report.release_for("json-1", "Y")).to be_nil
    end
  end

  it "returns an empty report for an unknown page" do
    with_ledger(releases: releases) do |ledger|
      expect(ledger.report.observation("missing", "X")).to be_nil
      expect(ledger.report.release_for("missing", "X")).to be_nil
      expect(ledger.report.candidates_for("missing", "X")).to eq []
      expect(ledger.report.fields("missing", "X")).to eq({})
    end
  end
end

describe Feedjira::AttachmentLedger do
  include AttachmentLedgerFixtures

  def scoped_page(id, keys, extra: [])
    page(id, keys.map { |key| observation(key) } + extra, declares: keys)
  end

  it "solves without a candidate manifest" do
    with_ledger(
      releases: [release("r1", length: "120"), release("r2", length: "150")],
      pages: [page("p", [observation("X", "length" => "120")])]
    ) do |ledger|
      expect(ledger.report.release_for("p", "X").id).to eq "r1"
    end
  end

  it "restricts alternatives to the requested pages" do
    with_ledger(
      releases: [release("r1"), release("r2")],
      pages: [scoped_page("p", %w[X]), scoped_page("q", %w[Y])]
    ) do |ledger|
      readings = ledger.report.alternatives(page_ids: ["p"])

      expect(readings.size).to eq 2
      expect(readings.map(&:keys).uniq).to eq [["p#X"]]
    end
  end

  it "returns no alternatives for a page outside the ledger" do
    with_ledger(releases: [release("r1")], pages: [scoped_page("p", %w[X])]) do |ledger|
      expect(ledger.report.alternatives(page_ids: ["missing"])).to eq([{}])
    end
  end

  it "assigns a page without a candidate manifest from signed releases" do
    with_ledger(
      releases: [release("r1", length: "120"), release("r2", length: "150")],
      pages: [page("p", [observation("X", "length" => "120")])]
    ) do |ledger|
      expect(ledger.report.candidates_for("p", "X").map(&:id)).to eq ["r1"]
    end
  end

  it "skips evidence for an occurrence that is not on the page" do
    with_ledger(
      releases: [release("r1"), release("r2")],
      pages: [scoped_page("p", %w[X])],
      evidence: [evidence("ev", "p", "Y", "r2")]
    ) do |ledger|
      expect(ledger.solver.solutions?).to be true
      expect(ledger.report.release_for("p", "X")).to be_nil
    end
  end

  it "skips evidence whose release was not loaded" do
    with_ledger(
      releases: [release("r1")],
      pages: [scoped_page("p", %w[X])],
      evidence: [evidence("ev", "p", "X", "r9")]
    ) do |ledger|
      expect(ledger.report.release_for("p", "X").id).to eq "r1"
    end
  end
end

describe Feedjira::AttachmentLedger do
  include AttachmentLedgerFixtures

  it "releases confirmed occurrences while another page is still open" do
    pages = [
      page("settled", [observation("Z", "length" => "120")], declares: %w[Z]),
      page("open-a", [observation("X")], declares: %w[X]),
      page("open-b", [observation("X")], declares: %w[X])
    ]
    with_ledger(
      releases: [release("r1", length: "120"), release("r2", length: "150")],
      pages: pages,
      candidates: [candidates("settled", "Z", %w[r1]),
                   candidates("open-a", "X", %w[r1 r2]),
                   candidates("open-b", "X", %w[r1 r2])],
      handoffs: [handoff("h", [%w[open-a X], %w[open-b X]])]
    ) do |ledger|
      report = ledger.report

      expect(report.release_for("settled", "Z").id).to eq "r1"
      expect(report.release_for("open-a", "X")).to be_nil
      expect(report.confirmed.map(&:key)).to eq ["Z"]
      expect(report.pending.map(&:key)).to eq %w[X X]
    end
  end
end

describe Feedjira::AttachmentLedger do
  include AttachmentLedgerFixtures

  it "traces an occurrence through its agreed reading" do
    with_ledger(
      releases: [release("r1", length: "120"), release("r2", length: "150")],
      pages: [page("p", [observation("X", "length" => "120")])],
      candidates: [candidates("p", "X", %w[r1 r2])]
    ) do |ledger|
      trace = ledger.report.trace("r1")
      keys = trace["occurrences"].map { |entry| entry["key"] }

      expect(keys).to eq ["X"]
      expect(ledger.report.release_for("p", "X").id).to eq "r1"
    end
  end
end
