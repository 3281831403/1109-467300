require 'spec_helper'

RSpec.describe RSolr::CopyAudit::Auditor do
  let(:rules) do
    [
      { number: 1, source: 'title_*', dest: 'search_*', max_chars: 2 },
      { number: 2, source: 'search_*', dest: 'trace_*' },
      { number: 3, source: 'name_*', dest: 'search_*', max_chars: 2 }
    ]
  end

  let(:input) do
    {
      'title_en' => %w[AB-one AB-two],
      'search_en' => ['AB']
    }
  end

  let(:auditor) { described_class.new(rules: rules) }

  it 'gives search_en=AB three physical origins with concrete input indices' do
    report = auditor.audit(input)

    origins = report.provenance('search_en', 'AB')
    expect(origins.length).to eq 3
    expect(origins.select { |entry| entry[:origin] == :direct }).to contain_exactly(
      include(field: 'search_en', value: 'AB', index: 0, occurrence_id: 'input:search_en#0')
    )

    copies = origins.select { |entry| entry[:origin] == :copy }
    expect(copies.map { |entry| entry[:rule_number] }).to all eq 1
    expect(copies).to contain_exactly(
      include(source_field: 'title_en', source_index: 0, source_value: 'AB-one',
              source_occurrence_id: 'input:title_en#0'),
      include(source_field: 'title_en', source_index: 1, source_value: 'AB-two',
              source_occurrence_id: 'input:title_en#1')
    )
  end

  it 'copies only direct search inputs into trace and never chains generated copies' do
    report = auditor.audit(input)

    trace = report.occurrences_for('trace_en', 'AB')
    expect(trace.length).to eq 1
    expect(trace.first.origin).to eq :copy
    expect(trace.first.rule_number).to eq 2
    expect(trace.first.source_occurrence_id).to eq 'input:search_en#0'

    # The two copies rule 1 made into search_en must not reappear in trace.
    expect(report.expected_multiset('trace_en')).to eq %w[AB]
  end

  it 'lists only rules that actually participated in this document' do
    report = auditor.audit(input)
    expect(report.rules_used).to eq [1, 2]
  end

  it 'counts a direct write to the target field as a genuine origin' do
    report = auditor.audit({ 'search_en' => ['AB'] })
    expect(report.occurrences_for('search_en', 'AB').map(&:origin)).to include(:direct)
  end

  it 'reconciles a stored total column that lost one copy without naming a culprit' do
    report = auditor.audit(input, stored: { 'search_en' => %w[AB AB], 'trace_en' => ['AB'] })

    search = report.reconciliations.detect { |item| item.field == 'search_en' && item.value == 'AB' }
    expect(search.status).to eq :short
    expect(search.expected_count).to eq 3
    expect(search.actual_count).to eq 2
    expect(search.shortfall).to eq 1
    expect(search.direct_count).to eq 1
    expect(search.copy_count).to eq 2

    trace = report.reconciliations.detect { |item| item.field == 'trace_en' }
    expect(trace.status).to eq :match
    expect(report.shortfalls.map(&:field)).to eq ['search_en']
  end

  it 'flags a surplus when the stored column holds more than reconstructed' do
    report = auditor.audit(input, stored: { 'search_en' => %w[AB AB AB AB] })
    search = report.reconciliations.detect { |item| item.field == 'search_en' }
    expect(search.status).to eq :surplus
    expect(search.surplus).to eq 1
  end

  it 'supports suffix wildcards and reuses the captured head in the target name' do
    suffix_rules = [{ number: 1, source: '*_en', dest: 'trace_*' }]
    report = described_class.new(rules: suffix_rules).audit({ 'title_en' => ['AB-one'] })
    expect(report.expected_multiset('trace_title')).to eq ['AB-one']
  end

  it 'treats a single scalar value the same as a one-element array' do
    report = auditor.audit({ 'title_en' => 'AB-one' })
    expect(report.input_occurrences.map { |occ| [occ.field, occ.value, occ.index] })
      .to eq [['title_en', 'AB-one', 0]]
  end

  it 'keeps duplicate values as distinct occurrences rather than deduping' do
    report = auditor.audit({ 'title_en' => %w[AB AB] })
    copies = report.occurrences_for('search_en', 'AB')
    expect(copies.length).to eq 2
    expect(copies.map { |occ| occ.source_index }).to eq [0, 1]
  end

  it 'reconstructs the full stored multiset per output field' do
    report = auditor.audit(input)
    expect(report.expected_multiset('search_en').sort).to eq %w[AB AB AB]
    expect(report.expected_multiset('title_en')).to eq %w[AB-one AB-two]
  end
end
