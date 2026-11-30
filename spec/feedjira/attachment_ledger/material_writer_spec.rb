# frozen_string_literal: true

require "spec_helper"
require File.expand_path("../../fixtures/attachment_ledger/registry", __dir__)

describe Feedjira::AttachmentLedger::MaterialWriter do
  include AttachmentLedgerFixtures

  it "writes a re-openable signed material set" do
    Dir.mktmpdir do |dir|
      writer = described_class.new(dir)
      released = writer.sign("id" => "r1", "length" => "120")
      claimed = writer.sign("id" => "e1", "page_id" => "json-1", "key" => "X", "release_id" => "r1")
      linked = writer.sign("id" => "h1",
                           "occurrences" => [{ "page_id" => "json-1", "key" => "X" }])

      writer.write(
        releases: [released],
        pages: [{ "id" => "json-1", "attachments" => [
          { "id" => "X", "key" => "X", "fields" => { "length" => "120" } }
        ] }],
        candidates: [],
        evidence: [claimed],
        handoffs: [linked]
      )

      ledger = Feedjira::AttachmentLedger.load(dir)
      expect(ledger.key).to eq File.read(File.join(dir, "key"))
      expect(ledger.release("r1").length).to eq "120"
      expect(ledger.evidence.first.id).to eq "e1"
      expect(ledger.handoffs.first.id).to eq "h1"
    end
  end

  it "writes all material files, including empty ones" do
    Dir.mktmpdir do |dir|
      described_class.new(dir, key: AttachmentLedgerFixtures::KEY).write

      expect(Dir.children(dir).sort).to eq(
        %w[candidates.json evidence.json handoffs.json key pages.json releases.json]
      )
    end
  end
end
