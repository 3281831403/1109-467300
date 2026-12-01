# frozen_string_literal: true

require 'spec_helper'

describe Roo::Excelx::HyperlinkAudit do
  FIXTURE = File.expand_path('../../../../test/files/hyperlink-audit.xlsx', __dir__)

  let(:book) { Roo::Excelx.new(FIXTURE) }
  let(:audit) { book.hyperlink_audit('Audit') }
  let(:window) { audit.window('A1:D3') }

  describe 'declaration parsing' do
    it 'keeps every declaration in original document order with its own identity' do
      expect(audit.declarations.map(&:index)).to eq [1, 2, 3, 4]
      expect(audit.declarations.map(&:ref)).to eq ['A1:C3', 'B1:D2', 'B2:C3', 'B2']
      expect(audit.declarations.map(&:rid)).to eq %w[rId1 rId2 rId3 rId9]
    end

    it 'resolves r:id only against the same sheet relationship file' do
      expect(audit.declaration_at_position(1).target).to eq(
        'https://supply.example.test/instructions/supplier-A'
      )
      expect(audit.declaration_at_position(2).target).to eq(
        'https://supply.example.test/instructions/supplier-B'
      )
      expect(audit.declaration_at_position(3).target).to eq(
        'https://supply.example.test/instructions/supplier-A'
      )
    end

    it 'treats equal targets as different origins' do
      first = audit.declaration_at_position(1)
      third = audit.declaration_at_position(3)
      expect(first.target).to eq third.target
      expect(first).not_to eq third
      expect(first.index).not_to eq third.index
      expect(first.ref).not_to eq third.ref
    end
  end

  describe 'window coverage A1:D3' do
    it 'reports the net cells actually governed by each declaration' do
      expect(window.counts).to eq(1 => 3, 2 => 4, 3 => 4, 4 => 0)

      rows = window.coverage
      expect(rows.map(&:index)).to eq [1, 2, 3, 4]
      expect(rows[0].covered).to eq 3
      expect(rows[1].covered).to eq 4
      expect(rows[2].covered).to eq 4
      expect(rows[3].covered).to eq 0
    end

    it 'reports raw geometric overlap separately from overridden coverage' do
      by_index = window.coverage.each_with_object({}) { |row, hash| hash[row.index] = row }
      expect(by_index[1].claimed).to eq 9  # A1:C3 inside A1:D3
      expect(by_index[2].claimed).to eq 6  # B1:D2 inside A1:D3
      expect(by_index[3].claimed).to eq 4  # B2:C3
      expect(by_index[4].claimed).to eq 1  # B2
    end

    it 'leaves D3 without any link' do
      expect(book.hyperlink(3, 4, 'Audit')).to be_nil
      expect(window.cell_at('D3')).to be_nil
      expect(window.unlinked_coordinates.map { |coord| [coord.row, coord.column] }).to include([3, 4])
    end

    it 'matches the three-declaration scenario before the expired declaration is added' do
      three = Roo::Excelx::HyperlinkAudit.new(audit.declarations.first(3), sheet_name: 'Audit')
      three_window = three.window('A1:D3')
      expect(three_window.counts).to eq(1 => 3, 2 => 4, 3 => 4)

      b2_trace = three.trace('B2')
      expect(b2_trace[:effective].index).to eq 3
      expect(b2_trace[:declarations].map(&:index)).to eq [1, 2, 3]
    end
  end

  describe 'cell provenance at B2' do
    it 'shows the last resolvable covering declaration as the effective one' do
      effective = audit.at('B2')
      expect(effective.index).to eq 3
      expect(effective.ref).to eq 'B2:C3'
      expect(effective.target).to eq 'https://supply.example.test/instructions/supplier-A'
    end

    it 'lists every declaration passing through the cell, including the expired one' do
      passers = audit.declarations_at('B2')
      expect(passers.map(&:index)).to eq [1, 2, 3, 4]
      expect(passers.map(&:ref)).to eq ['A1:C3', 'B1:D2', 'B2:C3', 'B2']

      trace = audit.trace(2, 2)
      expect(trace[:effective].index).to eq 3
      expect(trace[:declarations].map(&:index)).to eq [1, 2, 3, 4]
    end

    it 'keeps the original single-cell read on the previous valid link after the broken overlay' do
      expect(book.hyperlink(2, 2, 'Audit')).to eq(
        'https://supply.example.test/instructions/supplier-A'
      )
      expect(audit.at(2, 2).index).to eq 3
    end
  end

  describe 'expired relationships' do
    it 'lists the missing relationship at its original position without treating it as coverage' do
      broken = audit.broken_declarations
      expect(broken.size).to eq 1
      expired = broken.first
      expect(expired.index).to eq 4
      expect(expired.ref).to eq 'B2'
      expect(expired.rid).to eq 'rId9'
      expect(expired.resolved?).to be false
      expect(expired.broken?).to be true
      expect(expired.target).to be_nil
      expect(window.counts[4]).to eq 0
    end

    it 'does not resolve the same rId from another worksheet' do
      other = book.hyperlink_audit('Other')
      other_declaration = other.declarations.first
      expect(other_declaration.rid).to eq 'rId1'
      expect(other_declaration.target).to eq 'https://other.example.test/rid1-on-other-sheet'

      audit_rid1 = audit.declaration_at_position(1)
      expect(audit_rid1.rid).to eq 'rId1'
      expect(audit_rid1.target).to eq 'https://supply.example.test/instructions/supplier-A'
    end
  end

  describe 'large ranges without coordinate expansion' do
    let(:bulk) { book.hyperlink_audit('Bulk') }

    it 'computes coverage across more than a thousand columns arithmetically' do
      bulk_window = bulk.window('A1:BER200')
      expect(bulk_window.range.column_count).to eq 1500
      expect(bulk_window.range.cell_count).to eq 300_000
      expect(bulk_window.counts).to eq(1 => 300_000)
    end

    it 'answers far-corner point lookups without materializing the range' do
      far_cell = bulk.at('BER200')
      expect(far_cell.index).to eq 1
      expect(far_cell.target).to eq 'https://supply.example.test/instructions/bulk-empty-rows'

      small_window = bulk.window('A1:D3')
      expect(small_window.counts).to eq(1 => 12)
    end
  end

  describe 'consistency with Roo original reads' do
    it 'agrees with single-cell hyperlink reads across the small window' do
      (1..3).each do |row|
        (1..4).each do |column|
          coordinate = "#{Roo::Utils.number_to_letter(column)}#{row}"
          expect(audit.at(coordinate)&.target).to eq(book.hyperlink(row, column, 'Audit'))
        end
      end
    end

    it 'agrees with row-by-row cell reads and their coordinates' do
      seen = {}
      book.sheet_for('Audit').each_row do |cells|
        cells.each do |cell|
          coordinate = cell.coordinate
          href = cell.value.is_a?(Roo::Link) ? cell.value.href : nil
          seen[[coordinate.row, coordinate.column]] = href
        end
      end

      (1..3).each do |row|
        (1..4).each do |column|
          expect(seen[[row, column]]).to eq(book.hyperlink(row, column, 'Audit'))
        end
      end
      expect(seen[[3, 4]]).to be_nil
    end
  end

  describe 'construction entry points' do
    it 'builds from a workbook and sheet name' do
      built = described_class.new(book, 'Audit')
      expect(built.sheet_name).to eq 'Audit'
      expect(built.counts('A1:D3')).to eq(1 => 3, 2 => 4, 3 => 4, 4 => 0)
    end

    it 'builds from a path' do
      built = described_class.new(FIXTURE, 'Audit')
      expect(built.declarations.size).to eq 4
      expect(built.at('B2').index).to eq 3
    end

    it 'builds from a Sheet object' do
      sheet = book.sheet_for('Audit')
      built = described_class.new(sheet)
      expect(built.sheet_name).to eq 'Audit'
      expect(built.window('A1:D3').counts).to eq(1 => 3, 2 => 4, 3 => 4, 4 => 0)
    end

    it 'exposes plain-data hash keys for reports' do
      report = window.to_h
      coverage = report[:coverage].first
      expect(coverage[:actual]).to eq 3
      expect(coverage[:gross]).to eq 9
      expect(audit.declarations.first.to_h[:valid]).to be true
      expect(audit.broken_declarations.first.to_h[:expired]).to be true
    end
  end

  describe Roo::Excelx::CellRange do
    it 'parses and intersects ranges arithmetically' do
      range = described_class.parse('A1:C3')
      expect(range.cell_count).to eq 9
      expect(range.contains?(2, 2)).to be true
      expect(range.contains?(4, 1)).to be false
      expect(range.intersection_count(described_class.parse('B1:D2'))).to eq 4
      expect(range.intersection(described_class.parse('D4:E5'))).to be_nil
    end
  end
end
