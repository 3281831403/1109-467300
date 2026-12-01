# frozen_string_literal: true

require_relative '../spec_helper'
require_relative '../support/move_table_fixture_builder'

describe Creek::MoveTable::CellRef do
  describe '.parse_reference' do
    it 'parses relative and absolute A1 references' do
      ref = described_class.parse_reference('$G6')
      expect(ref.column).to eq('G')
      expect(ref.row).to eq(6)
      expect(ref.column_absolute).to be(true)
      expect(ref.row_absolute).to be(false)
      expect(ref.to_formula).to eq('$G6')

      ref = described_class.parse_reference('F20')
      expect(ref.column_absolute).to be(false)
      expect(ref.row_absolute).to be(false)
      expect(ref.to_formula).to eq('F20')

      ref = described_class.parse_reference('Lists!$B$2')
      expect(ref.sheet).to eq('Lists')
      expect(ref.column).to eq('B')
      expect(ref.row).to eq(2)
      expect(ref.to_formula).to eq('Lists!$B$2')
    end

    it 'converts column letters and shifts honoring absolute flags' do
      expect(described_class.column_letters_to_index('A')).to eq(1)
      expect(described_class.column_letters_to_index('G')).to eq(7)
      expect(described_class.column_letters_to_index('Z')).to eq(26)
      expect(described_class.column_letters_to_index('AA')).to eq(27)
      expect(described_class.column_index_to_letters(27)).to eq('AA')

      anchor = described_class.parse_reference('G6')
      shifted = anchor.shift(0, 14)
      expect(shifted.key).to eq('G20')

      indirect_ref = described_class.parse_reference('$F6')
      shifted = indirect_ref.shift(0, 14)
      expect(shifted.to_formula).to eq('$F20')
      expect(shifted.column_absolute).to be(true)

      fully_absolute = described_class.parse_reference('$F$6')
      expect(fully_absolute.shift(3, 9).to_formula).to eq('$F$6')
    end
  end

  describe '.references_in' do
    it 'finds every reference with offsets in a formula' do
      tokens = described_class.references_in('INDIRECT($G6)')
      expect(tokens.size).to eq(1)
      expect(tokens.first.text).to eq('$G6')
      expect(tokens.first.begin_index).to eq(9)
      expect(tokens.first.reference.key).to eq('G6')

      refs = described_class.references_in('Lists!$D$2:$D$3')
      expect(refs.map { |token| token.reference.key }).to eq(%w[D2 D3])
    end
  end

  describe '.parse_range and .expand_range' do
    it 'expands a rectangle into individual cells' do
      cells = described_class.expand_range('$D$7:$D$8', '规则样例')
      expect(cells.map(&:qualified_key)).to eq(['规则样例!D7', '规则样例!D8'])

      cells = described_class.expand_range('Lists!A2:A4')
      expect(cells.map(&:qualified_key)).to eq(%w[Lists!A2 Lists!A3 Lists!A4])
    end

    it 'treats a single cell as a one-cell range' do
      range = described_class.parse_range('名单副本!$A$1', '移库表')
      expect(range.first.key).to eq('A1')
      expect(range.last.key).to eq('A1')
    end
  end

  describe '.split_top_level_commas' do
    it 'splits union ranges without touching commas inside quotes' do
      expect(described_class.split_top_level_commas('Lists!$A$1,Lists!$A$3')).to eq(['Lists!$A$1', 'Lists!$A$3'])
      expect(described_class.split_top_level_commas('"是,否"')).to eq(['"是,否"'])
    end
  end

  describe 'ValidationRule anchor shifting across sqref fragments' do
    let(:model_sheet) { '移库表' }

    it 'shifts the relative formula from the original anchor to each fragment' do
      rule = Creek::MoveTable::ValidationRule.new(
        sheet_name: model_sheet,
        sqref: 'G6 G20',
        formula1: 'INDIRECT(F6)'
      )
      expect(rule.anchor.key).to eq('G6')
      g6 = rule.target_cells.find { |ref| ref.key == 'G6' }
      g20 = rule.target_cells.find { |ref| ref.key == 'G20' }
      expect(rule.effective_formula(g6)).to eq('INDIRECT(F6)')
      expect(rule.effective_formula(g20)).to eq('INDIRECT(F20)')
    end

    it 'shifts rows while keeping an absolute column anchor stable' do
      rule = Creek::MoveTable::ValidationRule.new(
        sheet_name: model_sheet,
        sqref: 'F6 F12',
        formula1: 'INDIRECT($G6)'
      )
      f12 = rule.target_cells.find { |ref| ref.key == 'F12' }
      expect(rule.effective_formula(f12)).to eq('INDIRECT($G12)')
    end

    it 'expands range fragments cell by cell with the same origin' do
      rule = Creek::MoveTable::ValidationRule.new(
        sheet_name: model_sheet,
        sqref: 'G6:G7',
        formula1: 'INDIRECT(F6)'
      )
      keys = rule.target_cells.map(&:key)
      expect(keys).to eq(%w[G6 G7])
      g7 = rule.target_cells.find { |ref| ref.key == 'G7' }
      expect(rule.effective_formula(g7)).to eq('INDIRECT(F7)')
    end
  end

  describe 'ListSource.classify' do
    it 'classifies direct lists, ranges, names and INDIRECT' do
      expect(Creek::MoveTable::ListSource.classify('"是,否"')).to be_a(Creek::MoveTable::ListSource::Direct)
      expect(Creek::MoveTable::ListSource.classify('Lists!$D$2:$D$3')).to be_a(Creek::MoveTable::ListSource::Range)
      expect(Creek::MoveTable::ListSource.classify('PlantAlpha')).to be_a(Creek::MoveTable::ListSource::Name)
      source = Creek::MoveTable::ListSource.classify('INDIRECT($G6)')
      expect(source).to be_a(Creek::MoveTable::ListSource::Indirect)
      expect(source.argument).to eq('$G6')
      expect(source.argument_is_literal).to be(false)

      leading_equals = Creek::MoveTable::ValidationRule.new(
        sheet_name: '移库表', sqref: 'F6', formula1: '=INDIRECT($G6)'
      )
      expect(leading_equals.formula1).to eq('INDIRECT($G6)')
      expect(leading_equals.source_for(leading_equals.target_cells.first)).to be_a(Creek::MoveTable::ListSource::Indirect)
    end
  end
end
