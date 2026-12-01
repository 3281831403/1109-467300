# frozen_string_literal: true

require './spec/spec_helper'

describe Creek::CacheAudit do
  let(:detail_approved) do
    [
      { ref: 'A2', value: '10' },
      { ref: 'A3', value: '20' },
      { ref: 'B2', value: '10',
        formula: { type: 'shared', si: '0', ref: 'B2:B3', text: 'A2' } },
      { ref: 'B3', value: '20', formula: { type: 'shared', si: '0' } }
    ]
  end

  let(:summary_approved) do
    [
      { ref: 'C1', value: '20', formula: { text: 'Detail!B3' } },
      { ref: 'C2', value: '10', formula: { text: 'Detail!B2' } }
    ]
  end

  let(:detail_revised) do
    [
      { ref: 'A2', value: '10' },
      { ref: 'A3', value: '25' },
      { ref: 'B2', value: '10',
        formula: { type: 'shared', si: '0', ref: 'B2:B3', text: 'A2' } },
      { ref: 'B3', value: '20', formula: { type: 'shared', si: '0' } }
    ]
  end

  let(:summary_revised) do
    [
      { ref: 'C1', value: '20', formula: { text: 'Detail!B3' } },
      { ref: 'C2', value: '10', formula: { text: 'Detail!B2' } }
    ]
  end

  def audit_for(approved_sheets, revised_sheets)
    Dir.mktmpdir('creek-cache-audit') do |dir|
      approved_path = File.join(dir, 'approved.xlsx')
      revised_path = File.join(dir, 'revised.xlsx')
      WorkbookBuilder.new(approved_sheets).write_to(approved_path)
      WorkbookBuilder.new(revised_sheets).write_to(revised_path)
      approved_book = Creek::Book.new(approved_path)
      revised_book = Creek::Book.new(revised_path)
      result = yield(approved_book, revised_book)
      approved_book.close
      revised_book.close
      result
    end
  end

  describe 'the shared-formula evidence chain' do
    let(:audit) do
      audit_for(
        { 'Detail' => detail_approved, 'Summary' => summary_approved },
        { 'Detail' => detail_revised, 'Summary' => summary_revised }
      ) { |approved, revised| described_class.audit(approved, revised) }
    end

    it 'keeps caches whose dependency chain is untouched' do
      expect(audit.verdict('Detail', 'B2')).to be_valid
      expect(audit.verdict('Summary', 'C2')).to be_valid
      expect(audit.valid_findings.map(&:key))
        .to contain_exactly('Detail!B2', 'Summary!C2')
    end

    it 'flags the shared member whose translated reference changed' do
      finding = audit.verdict('Detail', 'B3')
      expect(finding).to be_stale
      expect(finding.evidence).to eq(['Detail!B3', 'Detail!A3'])
    end

    it 'carries the evidence through the cross-sheet summary cell' do
      finding = audit.verdict('Summary', 'C1')
      expect(finding).to be_stale
      expect(finding.evidence).to eq(
        ['Summary!C1', 'Detail!B3', 'Detail!A3']
      )
      expect(finding.approved_cache).to eq('20')
      expect(finding.revised_cache).to eq('20')
    end

    it 'is reachable through the Book convenience entry point' do
      audit_for(
        { 'Detail' => detail_approved, 'Summary' => summary_approved },
        { 'Detail' => detail_revised, 'Summary' => summary_revised }
      ) do |approved, revised|
        result = approved.cache_audit(revised)
        expect(result).to be_a(described_class)
        expect(result.verdict('Summary', 'C1')).to be_stale
      end
    end

    it 'still serves cached values through the row-based entry point' do
      audit_for(
        { 'Detail' => detail_approved, 'Summary' => summary_approved },
        { 'Detail' => detail_revised, 'Summary' => summary_revised }
      ) do |approved, _revised|
        sheet = approved.sheets.find { |candidate| candidate.name == 'Detail' }
        rows = sheet.rows.to_a
        cell = rows.find { |row| row['B3'] }
        expect(cell['B3']).to eq(20.0)
      end
    end
  end

  describe 'missing cached values' do
    it 'distinguishes an absent cache from a changed dependency' do
      revised_summary = [
        { ref: 'C1', value: '20', formula: { text: 'Detail!B3' } },
        { ref: 'C2', formula: { text: 'Detail!B2' } }
      ]
      audit = audit_for(
        { 'Detail' => detail_approved, 'Summary' => summary_approved },
        { 'Detail' => detail_revised, 'Summary' => revised_summary }
      ) { |approved, revised| described_class.audit(approved, revised) }

      stale = audit.verdict('Detail', 'B3')
      missing = audit.verdict('Summary', 'C2')

      expect(stale).to be_stale
      expect(stale.reason_codes).to eq([])
      expect(missing).to be_error
      expect(missing.reason_codes).to eq([:missing_cache])
      expect(missing.reasons).to include(a_string_matching(/no cached value/))
      expect(missing.evidence).to eq([])
    end

    it 'reports a missing cache on the approved side as well' do
      approved_detail = detail_approved.map do |cell|
        cell[:ref] == 'B2' ? cell.merge(value: nil) : cell
      end
      audit = audit_for(
        { 'Detail' => approved_detail, 'Summary' => summary_approved },
        { 'Detail' => detail_approved, 'Summary' => summary_approved }
      ) { |approved, revised| described_class.audit(approved, revised) }

      expect(audit.verdict('Detail', 'B2')).to be_error
      expect(audit.verdict('Detail', 'B2').reason_codes).to eq([:missing_cache])
    end

    it 'treats an empty cached value node as a missing cache' do
      approved_detail = detail_approved.map do |cell|
        cell[:ref] == 'B2' ? cell.merge(value: '') : cell
      end
      audit = audit_for(
        { 'Detail' => approved_detail, 'Summary' => summary_approved },
        { 'Detail' => detail_approved, 'Summary' => summary_approved }
      ) { |approved, revised| described_class.audit(approved, revised) }

      expect(audit.verdict('Detail', 'B2').reason_codes).to eq([:missing_cache])
    end

    it 'propagates error reasons up the dependency chain' do
      revised_summary = [
        { ref: 'C1', value: '20', formula: { text: 'Detail!B3' } },
        { ref: 'C2', value: '10', formula: { text: 'Detail!B2' } }
      ]
      revised_detail = detail_revised.map do |cell|
        cell[:ref] == 'B3' ? cell.merge(value: nil) : cell
      end
      audit = audit_for(
        { 'Detail' => detail_approved, 'Summary' => summary_approved },
        { 'Detail' => revised_detail, 'Summary' => revised_summary }
      ) { |approved, revised| described_class.audit(approved, revised) }

      expect(audit.verdict('Detail', 'B3')).to be_error
      expect(audit.verdict('Summary', 'C1').reason_codes).to include(:missing_cache)
      expect(audit.verdict('Summary', 'C1')).to be_error
    end
  end

  describe 'error reasons' do
    it 'rejects formulas outside the supported scope' do
      extra = { ref: 'D1', value: '35', formula: { text: 'SUM(A2:A3)' } }
      audit = audit_for(
        { 'Detail' => detail_approved + [extra] },
        { 'Detail' => detail_revised + [extra] }
      ) { |approved, revised| described_class.audit(approved, revised) }
      finding = audit.verdict('Detail', 'D1')
      expect(finding).to be_error
      expect(finding.reason_codes).to eq([:unsupported_formula])
    end

    it 'rejects array and data-table formulas' do
      extra = { ref: 'D1', value: '1',
                formula: { text: 'A2+A3', type: 'array', ref: 'D1:D2' } }
      audit = audit_for(
        { 'Detail' => detail_approved + [extra] },
        { 'Detail' => detail_revised + [extra] }
      ) { |approved, revised| described_class.audit(approved, revised) }
      expect(audit.verdict('Detail', 'D1').reason_codes)
        .to eq([:unsupported_formula])
    end

    it 'reports references to missing cells or sheets' do
      extra = { ref: 'D1', value: '1', formula: { text: 'Other!Z9+1' } }
      audit = audit_for(
        { 'Detail' => detail_approved + [extra] },
        { 'Detail' => detail_revised + [extra] }
      ) { |approved, revised| described_class.audit(approved, revised) }
      finding = audit.verdict('Detail', 'D1')
      expect(finding).to be_error
      expect(finding.reason_codes).to eq([:missing_reference])
    end

    it 'reports circular references on every participating cell' do
      circular_detail = [
        { ref: 'A1', value: '1', formula: { text: 'B1' } },
        { ref: 'B1', value: '1', formula: { text: 'A1' } }
      ]
      audit = audit_for(
        { 'Detail' => circular_detail },
        { 'Detail' => circular_detail }
      ) { |approved, revised| described_class.audit(approved, revised) }

      expect(audit.verdict('Detail', 'A1').reason_codes)
        .to eq([:circular_reference])
      expect(audit.verdict('Detail', 'B1').reason_codes)
        .to eq([:circular_reference])
    end

    it 'treats a changed formula text as stale even when inputs are equal' do
      approved = detail_approved + [
        { ref: 'D1', value: '11', formula: { text: 'A2+1' } }
      ]
      revised = detail_revised + [
        { ref: 'D1', value: '11', formula: { text: 'A2+2' } }
      ]
      audit = audit_for({ 'Detail' => approved }, { 'Detail' => revised }) do |a, r|
        described_class.audit(a, r)
      end
      finding = audit.verdict('Detail', 'D1')
      expect(finding).to be_stale
      expect(finding.evidence).to eq(['Detail!D1'])
    end

    it 'accepts constant-only arithmetic formulas' do
      approved = [{ ref: 'D1', value: '3', formula: { text: '1+2' } }]
      revised = [{ ref: 'D1', value: '3', formula: { text: '1+2' } }]
      audit = audit_for({ 'Detail' => approved }, { 'Detail' => revised }) do |a, r|
        described_class.audit(a, r)
      end
      expect(audit.verdict('Detail', 'D1')).to be_valid
    end

    it 'reports a cell missing from the revised layout' do
      revised_summary = [
        { ref: 'C1', value: '20', formula: { text: 'Detail!B3' } }
      ]
      audit = audit_for(
        { 'Detail' => detail_approved, 'Summary' => summary_approved },
        { 'Detail' => detail_revised, 'Summary' => revised_summary }
      ) { |approved, revised| described_class.audit(approved, revised) }
      finding = audit.verdict('Summary', 'C2')
      expect(finding).to be_error
      expect(finding.reason_codes).to eq([:layout_mismatch])
    end
  end

  describe 'absolute and relative shared formula coordinates' do
    it 'holds absolute columns fixed while relative rows shift' do
      master = [
        { ref: 'A2', value: '2' },
        { ref: 'A3', value: '3' },
        { ref: 'B2', value: '4',
          formula: { type: 'shared', si: '0', ref: 'B2:B3', text: '$A2*2' } },
        { ref: 'B3', value: '6', formula: { type: 'shared', si: '0' } }
      ]
      revised = [
        { ref: 'A2', value: '2' },
        { ref: 'A3', value: '9' },
        { ref: 'B2', value: '4',
          formula: { type: 'shared', si: '0', ref: 'B2:B3', text: '$A2*2' } },
        { ref: 'B3', value: '6', formula: { type: 'shared', si: '0' } }
      ]
      audit = audit_for({ 'Detail' => master }, { 'Detail' => revised }) do |a, r|
        described_class.audit(a, r)
      end

      expect(audit.verdict('Detail', 'B2')).to be_valid
      expect(audit.verdict('Detail', 'B3').evidence)
        .to eq(['Detail!B3', 'Detail!A3'])
    end
  end
end
