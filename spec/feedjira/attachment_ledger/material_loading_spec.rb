# frozen_string_literal: true

require "spec_helper"
require "json"
require File.expand_path("../../fixtures/attachment_ledger/registry", __dir__)

describe Feedjira::AttachmentLedger do
  include AttachmentLedgerFixtures

  describe ".load" do
    it "loads signed releases, pages and evidence" do
      with_ledger(
        releases: [release("r1", length: "120")],
        pages: [page("json-1", [observation("X", "length" => "120")])],
        evidence: [evidence("e1", "json-1", "X", "r1")]
      ) do |ledger|
        expect(ledger.release("r1").length).to eq "120"
        expect(ledger.page("json-1").keys).to eq ["X"]
        expect(ledger.evidence.map(&:id)).to eq ["e1"]
        expect(ledger).to be_a described_class
      end
    end

    it "reads the key from the material directory" do
      with_ledger(releases: [release("r1", length: "120")]) do |ledger|
        expect(ledger.key).to eq AttachmentLedgerFixtures::KEY
        expect(ledger.solver.solutions?).to be true
      end
    end

    it "accepts an explicit key" do
      Dir.mktmpdir do |dir|
        write(dir, releases: [release("r1", length: "120")])
        File.delete(File.join(dir, "key"))

        ledger = described_class.load(dir, key: AttachmentLedgerFixtures::KEY)
        expect(ledger.key).to eq AttachmentLedgerFixtures::KEY
      end
    end

    it "rejects a tampered release" do
      material = release("r1", length: "120").merge("length" => "150")

      expect do
        with_ledger(releases: [material]) { |ledger| ledger.solver.solutions? }
      end.to raise_error(Feedjira::AttachmentLedger::InvalidSignature, /release r1/)
    end

    it "rejects a tampered evidence claim" do
      material = evidence("e1", "json-1", "X", "r1").merge("release_id" => "r2")

      expect do
        with_ledger(
          releases: [release("r1"), release("r2")],
          pages: [page("json-1", [observation("X")])],
          evidence: [material]
        ) { |ledger| ledger.report }
      end.to raise_error(Feedjira::AttachmentLedger::InvalidSignature, /evidence e1/)
    end

    it "rejects a tampered handoff" do
      material = handoff("h1", [%w[json-1 X]]).merge("note" => "edited")

      expect do
        with_ledger(releases: [release("r1")], handoffs: [material]) { |ledger| ledger.report }
      end.to raise_error(Feedjira::AttachmentLedger::InvalidSignature, /handoff h1/)
    end

    it "treats absent optional materials as empty" do
      Dir.mktmpdir do |dir|
        write(dir, releases: [release("r1")])
        File.delete(File.join(dir, "handoffs.json"))

        ledger = described_class.load(dir)
        expect(ledger.handoffs).to eq []
        expect(ledger.evidence).to eq []
      end
    end

    it "rejects malformed material" do
      Dir.mktmpdir do |dir|
        write(dir, releases: [])
        File.write(File.join(dir, "pages.json"), "{")

        expect { described_class.load(dir) }
          .to raise_error(Feedjira::AttachmentLedger::MaterialError, /malformed material/)
      end
    end

    it "reports a release lookup for an unknown id" do
      with_ledger(releases: [release("r1")]) do |ledger|
        expect { ledger.report.trace("missing") }
          .to raise_error(Feedjira::AttachmentLedger::MaterialError, /unknown release/)
      end
    end
  end
end

describe Feedjira::AttachmentLedger do
  include AttachmentLedgerFixtures

  it "drops evidence for a page that is not registered" do
    with_ledger(
      releases: [release("r1", length: "120")],
      pages: [page("p", [observation("X")], declares: %w[X])],
      evidence: [evidence("ev", "other", "X", "r1")]
    ) do |ledger|
      expect(ledger.report.evidence_for("other", "X")).to eq []
      expect(ledger.report.release_for("p", "X").id).to eq "r1"
    end
  end

  it "ignores evidence whose release was not loaded" do
    with_ledger(
      releases: [release("r1", length: "120")],
      pages: [page("p", [observation("X")], declares: %w[X])],
      evidence: [evidence("ev", "p", "X", "r9")]
    ) do |ledger|
      expect(ledger.report.evidence_for("p", "X")).to eq []
      expect(ledger.report.release_for("p", "X").id).to eq "r1"
    end
  end
end
