# frozen_string_literal: true

require "spec_helper"
require File.expand_path("../../fixtures/attachment_ledger/registry", __dir__)

describe Feedjira::AttachmentLedger::Signature do
  let(:key) { AttachmentLedgerFixtures::KEY }
  let(:payload) { { "id" => "r1", "length" => "120" } }

  it "produces a stable signature for hash key order" do
    left = described_class.sign(key, payload)
    right = described_class.sign(key, { "length" => "120", "id" => "r1" })

    expect(left).to eq right
  end

  it "verifies its own signatures" do
    signature = described_class.sign(key, payload)

    expect(described_class.verify(key, payload, signature)).to be true
  end

  it "rejects a changed payload" do
    signature = described_class.sign(key, payload)

    expect(described_class.verify(key, payload.merge("length" => "150"), signature)).to be false
  end

  it "rejects a different key" do
    signature = described_class.sign(key, payload)
    other = "f" * 64

    expect(described_class.verify(other, payload, signature)).to be false
  end

  it "rejects missing and wrong-length signatures" do
    expect(described_class.verify(key, payload, nil)).to be false
    expect(described_class.verify(key, payload, "")).to be false
    expect(described_class.verify(key, payload, "abc")).to be false
  end

  it "accepts a non-hex key as raw bytes" do
    signature = described_class.sign("shared secret", payload)

    expect(described_class.verify("shared secret", payload, signature)).to be true
  end

  it "refuses to sign without a key" do
    expect { described_class.sign(nil, payload) }
      .to raise_error(Feedjira::AttachmentLedger::MaterialError, /signing key/)
  end

  it "generates distinct keys" do
    expect(described_class.generate_key).not_to eq described_class.generate_key
  end
end
