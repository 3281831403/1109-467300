require 'spec_helper'
require 'json'
require 'rsolr/json'

RSpec.describe 'RSolr add-message round trip into CopyAudit' do
  let(:rules) do
    [
      { number: 1, source: 'title_*', dest: 'search_*', max_chars: 2 },
      { number: 2, source: 'search_*', dest: 'trace_*' },
      { number: 9, source: 'unused_*', dest: 'nowhere_*' }
    ]
  end

  it 'audits the exact document RSolr serialized against a stored response doc' do
    original = {
      'id' => 'doc-1',
      'title_en' => %w[AB-one AB-two],
      'search_en' => ['AB']
    }

    # Ordinary RSolr add-message generation; the parsed payload is the
    # archived "document actually sent". RSolr wraps it in an add
    # envelope and collapses one-element arrays to scalars, so the
    # offline tool unwraps the one document it audits.
    payload = JSON.parse(RSolr::JSON::Generator.new.add(original)).first
    expect(payload).to eq(
      'id' => 'doc-1',
      'title_en' => %w[AB-one AB-two],
      'search_en' => 'AB'
    )

    # Stored fields as they come back from the read interface, with the
    # total column one copy short.
    stored = {
      'id' => 'doc-1',
      'search_en' => %w[AB AB],
      'trace_en' => ['AB']
    }

    report = RSolr::CopyAudit.audit(payload, rules: rules, stored: stored)

    expect(report.rules_used).to eq [1, 2]
    expect(report.provenance('search_en', 'AB').length).to eq 3
    expect(report.provenance('trace_en', 'AB').map { |entry| entry[:origin] }).to eq [:copy]

    short = report.reconciliations.detect { |entry| entry.field == 'search_en' }
    expect(short.status).to eq :short
    expect(short.shortfall).to eq 1

    # The stored id field is an untouched pass-through and matches.
    id_entry = report.reconciliations.detect { |entry| entry.field == 'id' }
    expect(id_entry.status).to eq :match
  end

  it 'accepts an RSolr::Document built the same way the client builds one' do
    document = RSolr::Document.new(
      'title_en' => %w[AB-one AB-two],
      'search_en' => ['AB']
    )
    payload = JSON.parse(RSolr::JSON::Generator.new.add(document)).first

    report = RSolr::CopyAudit.audit(payload, rules: rules)
    expect(report.expected_multiset('search_en')).to eq %w[AB AB AB]
    expect(report.expected_multiset('trace_en')).to eq ['AB']
  end
end
