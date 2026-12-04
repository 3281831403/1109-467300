# frozen_string_literal: true

require 'spec_helper'
require_relative 'dbf_forge'

RSpec.describe DBF::Reconciliation::DbfReader do
  include DbfForge

  let(:columns) do
    [
      column('CUR', 'C', 3),
      column('PRD', 'C', 6),
      column('AMT', amount_type, amount_length, amount_decimal)
    ]
  end

  let(:table_object) do
    table(version: table_version, columns:, records:, name: volume)
  end

  let(:reader) { described_class.new(table_object) }
  let(:entries) { reader.entries(currency: 'CUR', product: 'PRD', amount: 'AMT') }

  shared_examples 'an exact amount reader' do
    it 'keeps the amount as an exact Rational' do
      entry = entries.first
      expect(entry.amount).to eq expected_amount
      expect(entry.amount).to be_a(Rational)
    end

    it 'marks the row as reported with a traceable source' do
      entry = entries.first
      expect(entry.reported).to be true
      expect(entry.source).to have_attributes(
        table_name: volume, row_index: 0, column: 'AMT', type: amount_type
      )
    end
  end

  describe 'FoxPro Currency (Y) volume' do
    let(:table_version) { 0xfb }
    let(:volume) { 'A' }
    let(:amount_type) { 'Y' }
    let(:amount_length) { 8 }
    let(:amount_decimal) { 4 }

    context 'with a value beyond Float precision' do
      let(:records) do
        [record(['CNY'.ljust(3), 'G1'.ljust(6), currency_cell(9_007_199_254_740_993)])]
      end
      let(:expected_amount) { Rational(9_007_199_254_740_993, 10_000) }

      include_examples 'an exact amount reader'

      it 'preserves the integer that Float would round' do
        expect(entries.first.amount.to_f).to eq 900_719_925_474.0992
        expect(entries.first.amount * 10_000).to eq 9_007_199_254_740_993
      end
    end

    context 'with a negative value' do
      let(:records) do
        [record(['CNY'.ljust(3), 'G1'.ljust(6), currency_cell(-25_000)])]
      end
      let(:expected_amount) { Rational(-25_000, 10_000) }

      include_examples 'an exact amount reader'
    end

    context 'with an all-space cell' do
      let(:records) do
        [record(['USD'.ljust(3), 'G2'.ljust(6), blank_cell(8)])]
      end

      it 'reads a missing report rather than unpacking the spaces' do
        entry = entries.first
        expect(entry.amount).to be_nil
        expect(entry.reported).to be false
        expect(entry).to be_missing
      end
    end

    context 'with an explicit zero' do
      let(:records) do
        [record(['USD'.ljust(3), 'G2'.ljust(6), currency_cell(0)])]
      end

      it 'reads a reported zero, distinct from a missing report' do
        entry = entries.first
        expect(entry.amount).to eq Rational(0)
        expect(entry.reported).to be true
        expect(entry).to_not be_missing
      end
    end
  end

  describe 'dBase Number (N) volume' do
    let(:table_version) { 0x03 }
    let(:volume) { 'B' }
    let(:amount_type) { 'N' }
    let(:amount_length) { 20 }
    let(:amount_decimal) { 4 }

    context 'with a fixed-point value that names its decimal point' do
      let(:records) do
        [record(['CNY'.ljust(3), 'G1'.ljust(6), number_cell('-900719925474.0992', 20)])]
      end
      let(:expected_amount) { Rational('-900719925474.0992') }

      include_examples 'an exact amount reader'
    end

    context 'with an implicit decimal point from the column definition' do
      let(:records) do
        [record(['CNY'.ljust(3), 'G3'.ljust(6), number_cell('314', 20)])]
      end
      let(:expected_amount) { Rational('0.0314') }

      include_examples 'an exact amount reader'
    end

    context 'with a decimal count of zero' do
      let(:amount_decimal) { 0 }
      let(:records) do
        [record(['CNY'.ljust(3), 'G3'.ljust(6), number_cell('42', 20)])]
      end

      it 'keeps a whole-number Rational' do
        expect(entries.first.amount).to eq Rational(42)
      end
    end

    context 'with an all-space cell' do
      let(:records) do
        [record(['CNY'.ljust(3), 'G3'.ljust(6), blank_cell(20)])]
      end

      it 'reads a missing report' do
        expect(entries.first).to have_attributes(amount: nil, reported: false)
      end
    end
  end

  describe 'deleted rows and lookup' do
    let(:table_version) { 0xfb }
    let(:volume) { 'A' }
    let(:amount_type) { 'Y' }
    let(:amount_length) { 8 }
    let(:amount_decimal) { 4 }
    let(:records) do
      [
        record(['CNY'.ljust(3), 'G1'.ljust(6), currency_cell(10_000)]),
        record(['CNY'.ljust(3), 'G2'.ljust(6), currency_cell(20_000)], deleted: true)
      ]
    end

    it 'skips deleted rows' do
      expect(entries.map { |entry| entry.product }).to eq ['G1']
    end

    it 'returns nil for a deleted row looked up directly' do
      expect(reader.entry_at(1, currency: 'CUR', product: 'PRD', amount: 'AMT')).to be_nil
    end

    it 'raises for an unknown column name' do
      expect { reader.entries(currency: 'CUR', product: 'PRD', amount: 'NOPE') }
        .to raise_error(ArgumentError, /unknown column/)
    end

    it 'leaves the ordinary DBF read port working' do
      expect(table_object.record(0)['AMT']).to eq 1.0
    end
  end
end
