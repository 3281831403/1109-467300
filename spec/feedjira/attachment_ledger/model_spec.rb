# frozen_string_literal: true

require "spec_helper"
require File.expand_path("../../fixtures/attachment_ledger/registry", __dir__)

describe "attachment ledger model" do
  include AttachmentLedgerFixtures

  describe Feedjira::AttachmentLedger::Observation do
    def attachment(**attributes)
      Feedjira::Parser::Attachment.new(**attributes)
    end

    it "collects only the fields the page declared" do
      observation = described_class.from_attachment(
        "p", "X", attachment(url: "u", length: "120", language: "en")
      )

      expect(observation.fields).to eq("url" => "u", "length" => "120", "language" => "en")
      expect(observation["length"]).to eq "120"
      expect(observation[:"length"]).to eq "120"
    end

    it "keeps a zero duration" do
      observation = described_class.from_attachment("p", "X", attachment(duration: 0))

      expect(observation.fields).to eq("duration" => 0)
    end

    it "keeps all remaining fields when present" do
      observation = described_class.from_attachment(
        "p", "X", attachment(mime_type: "audio/mpeg", title: "t")
      )

      expect(observation.fields).to eq("mime_type" => "audio/mpeg", "title" => "t")
    end

    it "reads a page entry with an explicit empty field set" do
      observation = described_class.from_page_entry("p", { "key" => "X" })

      expect(observation.fields).to eq({})
      expect(observation.position).to eq 0
    end
  end

  describe Feedjira::AttachmentLedger::Page do
    it "tracks scope only when declares is given" do
      scoped = described_class.new(id: "p", declares: ["X"])
      open = described_class.new(id: "q")

      expect(scoped.in_scope?(structure("X"))).to be true
      expect(scoped.in_scope?(structure("Y"))).to be false
      expect(open.in_scope?(structure("Y"))).to be true
    end

    def structure(key)
      Feedjira::AttachmentLedger::Observation.new(page_id: "p", key: key)
    end
  end

  describe Feedjira::AttachmentLedger::CandidateIndex do
    it "reports declared candidates and unknown occurrences" do
      index = described_class.new([candidates("p", "X", %w[r1 r2])])

      expect(index.declared?("p", "X")).to be true
      expect(index.release_ids("p", "X")).to eq %w[r1 r2]
      expect(index.declared?("p", "Y")).to be false
      expect(index.release_ids("p", "Y")).to eq []
    end
  end

  describe Feedjira::AttachmentLedger::Release do
    it "keeps the signed payload without the signature" do
      material = release("r1", length: "120", language: "en")
      model = described_class.from_material(material)

      expect(model.attributes).to eq(
        "id" => "r1", "length" => "120", "language" => "en"
      )
      expect(model.signature).to eq material["signature"]
    end
  end

  describe Feedjira::AttachmentLedger::Handoff do
    it "parses occurrence references" do
      model = described_class.from_material(handoff("h1", [%w[p X], %w[q X]]))

      expect(model.occurrences.map(&:page_id)).to eq %w[p q]
      expect(model.occurrences.map(&:key)).to eq %w[X X]
      expect(model.note).to be_nil
    end
  end
end
