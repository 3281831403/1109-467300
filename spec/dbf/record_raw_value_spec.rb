# frozen_string_literal: true

require 'spec_helper'

RSpec.describe 'DBF::Record raw cell access' do
  describe '#raw_value' do
    let(:table) { DBF::Table.new fixture('dbase_83.dbf') }

    it 'returns the undecoded bytes of a column' do
      record = table.record(0)
      raw = record.raw_value(0)
      expect(raw).to be_a(String)
      expect(raw.encoding).to eq Encoding::ASCII_8BIT
    end

    it 'returns nil for a column position outside the table' do
      expect(table.record(0).raw_value(999)).to be_nil
    end

    it 'computes offsets when the context has no precomputed offsets' do
      columns = table.record_context.columns
      context = DBF::RecordContext.new(columns, table.version, nil, nil)
      expected = columns[0].length
      expect(context.column_offset(1)).to eq expected
      expect(context.column_at(1)).to eq columns[1]
    end
  end
end
