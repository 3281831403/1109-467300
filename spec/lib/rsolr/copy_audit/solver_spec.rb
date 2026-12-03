require 'spec_helper'

RSpec.describe RSolr::CopyAudit::Solver do
  let(:versions) do
    [
      RSolr::CopyAudit::RuleVersion.new(
        id: 'v1',
        rules: [
          RSolr::CopyAudit::Rule.new(number: 1, source: 'title_*', dest: 'search_*', max_chars: 2),
          RSolr::CopyAudit::Rule.new(number: 2, source: 'search_*', dest: 'trace_*')
        ]
      ),
      RSolr::CopyAudit::RuleVersion.new(
        id: 'v2',
        rules: [
          RSolr::CopyAudit::Rule.new(number: 1, source: 'name_*', dest: 'search_*', max_chars: 2)
        ]
      )
    ]
  end

  let(:solver) { described_class.new(versions: versions) }

  describe 'a retained input document' do
    let(:input) { { 'title_en' => %w[AB-one AB-two], 'search_en' => ['AB'] } }

    let(:exports) do
      [
        RSolr::CopyAudit::Export.new(
          name: 'full',
          fields: %w[search_en trace_en],
          multisets: { 'search_en' => %w[AB AB AB], 'trace_en' => ['AB'] },
          evidence: [{ id: 'input:title_en#0', field: 'title_en', value: 'AB-one' }],
          input: input
        )
      ]
    end

    it 'accepts the version whose reconstruction matches the full multiset' do
      solution = solver.solve(exports)
      expect(solution.feasible_versions).to eq ['v1']
      expect(solution).to be_feasible
      expect(solution.per_export['full']['v2'][:feasible]).to be false
    end

    it 'names necessary and possible sources for each observed value' do
      solution = solver.solve(exports)
      search = solution.explanations.detect { |item| item.field == 'search_en' }
      expect(search.observed_count).to eq 3
      expect(search.possible).to contain_exactly(
        'direct:search_en',
        'copy:rule1:title_en->search_en'
      )
      # The retained document fixes the assignment: both origins are
      # physically present, so both are necessary.
      expect(search.necessary).to contain_exactly(
        'direct:search_en',
        'copy:rule1:title_en->search_en'
      )
    end

    it 'honours trustworthy occurrence evidence against the reconstruction' do
      exports.first.evidence << { id: 'copy:search_en#1', field: 'search_en', value: 'XX' }
      solution = solver.solve(exports)
      expect(solution.per_export['full']['v1'][:feasible]).to be false
      expect(solution.per_export['full']['v1'][:reasons].join).to include('evidence')
    end

    it 'rejects a multiset that the retained document cannot produce' do
      bad = RSolr::CopyAudit::Export.new(
        name: 'full', fields: ['search_en'],
        multisets: { 'search_en' => %w[AB AB AB AB] }, input: input
      )
      solution = solver.solve([bad])
      expect(solution.feasible_versions).to be_empty
      expect(solution.conflicts.map(&:kind)).to include(:no_shared_version)
    end
  end

  describe 'partial exports without input documents' do
    let(:exports) do
      [
        RSolr::CopyAudit::Export.new(
          name: 'east',
          fields: ['search_en'],
          multisets: { 'search_en' => %w[AB AB] },
          known_fields: ['title_en']
        ),
        RSolr::CopyAudit::Export.new(
          name: 'west',
          fields: ['search_en'],
          lower_bounds: { 'search_en' => { 'AB' => 1 } },
          known_fields: ['name_en']
        )
      ]
    end

    it 'shares one rule version across the whole batch' do
      solution = solver.solve(exports)
      expect(solution.feasible_versions).to contain_exactly('v1', 'v2')
      expect(solution).to be_feasible
    end

    it 'limits possible producers to the fields the export knows about' do
      solution = solver.solve(exports)
      east = solution.explanations.detect { |item| item.export == 'east' }
      expect(east.possible).to contain_exactly(
        'direct:search_en', 'copy:rule1:title_en->search_en'
      )
      expect(east.possible).not_to include('copy:rule1:name_en->search_en')
    end

    it 'uses copy evidence to force one version when direct observations cannot' do
      exports[0].evidence << { id: 'copy:search_en#0', field: 'search_en', value: 'AB' }
      solution = solver.solve(exports)
      expect(solution.per_export['east']['v1'][:feasible]).to be true
      expect(solution.per_export['east']['v2'][:feasible]).to be false
      expect(solution.feasible_versions).to eq ['v1']
    end

    it 'reports an explicit conflict when each export passes a different version' do
      title_claim = RSolr::CopyAudit::Export.new(
        name: 'east-only', fields: ['search_en'],
        multisets: { 'search_en' => ['AB'] }, known_fields: ['title_en'],
        evidence: [{ id: 'copy:search_en#0', field: 'search_en', value: 'AB' }]
      )
      name_claim = RSolr::CopyAudit::Export.new(
        name: 'west-only', fields: ['search_en'],
        multisets: { 'search_en' => ['AB'] }, known_fields: ['name_en'],
        evidence: [{ id: 'copy:search_en#0', field: 'search_en', value: 'AB' }]
      )
      solution = solver.solve([title_claim, name_claim])
      expect(solution.feasible_versions).to be_empty
      expect(solution.conflicts.map(&:kind)).to include(:no_shared_version)
      expect(solution.conflicts.first.detail).to include('east-only', 'west-only')
    end

    it 'keeps indistinguishable candidate sources instead of naming a missing one' do
      ambiguous = RSolr::CopyAudit::Export.new(
        name: 'short', fields: ['search_en'],
        multisets: { 'search_en' => ['AB'] }, known_fields: ['title_en']
      )
      solution = solver.solve([ambiguous])
      explanation = solution.explanations.first
      expect(explanation.indistinguishable_candidates).to contain_exactly(
        'direct:search_en', 'copy:rule1:title_en->search_en'
      )
      expect(explanation.necessary).to include('direct:search_en')
    end

    it 'flags directly contradictory occurrence evidence across exports' do
      exports[0].evidence = [{ id: 'copy:search_en#0', field: 'search_en', value: 'AB' }]
      exports[1].evidence = [{ id: 'copy:search_en#0', field: 'search_en', value: 'ZZ' }]
      solution = solver.solve(exports)
      expect(solution.conflicts.map(&:kind)).to include(:evidence_conflict)
    end

    it 'does not constrain fields outside the declared scope' do
      input = { 'search_en' => ['AB'] }
      scoped = RSolr::CopyAudit::Export.new(
        name: 'narrow', fields: ['trace_en'],
        multisets: { 'trace_en' => ['AB'] }, input: input
      )
      solution = solver.solve([scoped])
      expect(solution.feasible_versions).to contain_exactly('v1')
    end
  end
end
