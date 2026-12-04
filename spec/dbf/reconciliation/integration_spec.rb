# frozen_string_literal: true

require 'spec_helper'
require_relative 'dbf_forge'

# End-to-end migration reconciliation: two forged DBF volumes (a FoxPro
# Currency volume and a dBase Number volume) are read through the ordinary
# DBF::Table port, then corrected through the revision chain.
RSpec.describe 'DBF reconciliation integration' do
  include DbfForge

  R = DBF::Reconciliation

  def currency_table(name, rows)
    columns = [column('CUR', 'C', 3), column('PRD', 'C', 6), column('AMT', 'Y', 8, 4)]
    records = rows.map do |cur, prd, value|
      cell = value.nil? ? blank_cell(8) : currency_cell(value)
      record([cur.ljust(3), prd.ljust(6), cell])
    end
    table(version: 0xfb, columns:, records:, name:)
  end

  def number_table(name, rows)
    columns = [column('CUR', 'C', 3), column('PRD', 'C', 6), column('AMT', 'N', 20, 4)]
    records = rows.map do |cur, prd, text|
      record([cur.ljust(3), prd.ljust(6), number_cell(text, 20)])
    end
    table(version: 0x03, columns:, records:, name:)
  end

  def reader_entries(table_object)
    R::DbfReader.new(table_object).entries(currency: 'CUR', product: 'PRD', amount: 'AMT')
  end

  it 'reconciles both volumes exactly and applies the out-of-order corrections' do
    ledger = R::Ledger.new
    submit_volumes(ledger)
    expect_original_difference(ledger)
    expect_future_revision_waits(ledger)
    expect_chain_publications(ledger)
    expect_historical_and_live_views(ledger)
  end

  def submit_volumes(ledger)
    volume_a = currency_table('A', [['CNY', 'G1', 9_007_199_254_740_993]])
    volume_b = number_table('B', [['CNY', 'G1', '-900719925474.0992']])
    ledger.submit(R::Manifest.build(id: 'A', version: 'old', revision: 1, entries: reader_entries(volume_a)))
    ledger.submit(R::Manifest.build(id: 'B', version: 'old', revision: 1, entries: reader_entries(volume_b)))
  end

  def expect_original_difference(ledger)
    original = ledger.group_totals('old', currency: 'CNY', product: 'G1')
    expect(original.amount).to eq Rational(1, 10_000)
    expect(original.reported_count).to eq 2
    expect(original.missing_count).to eq 0
  end

  def expect_future_revision_waits(ledger)
    v3_rows = currency_table('A', [['USD', 'G1', 0]])
    v3 = R::Manifest.build(id: 'A', version: 'new', revision: 3,
                           entries: reader_entries(v3_rows), replaces: ['A', 2])
    expect(ledger.submit(v3).status).to eq :pending
  end

  def expect_chain_publications(ledger)
    v2_table = currency_table('A', [['USD', 'G1', nil]])
    v2 = R::Manifest.build(id: 'A', version: 'new', revision: 2,
                           entries: reader_entries(v2_table), replaces: ['A', 1])
    expect(ledger.submit(v2).status).to eq :applied

    published_v2 = ledger.history('new').first.groups.first
    expect(published_v2).to have_attributes(currency: 'USD', product: 'G1',
                                            reported_count: 0, missing_count: 1)

    published_v3 = ledger.history('new').last.groups.first
    expect(published_v3).to have_attributes(currency: 'USD', product: 'G1',
                                            reported_count: 1, missing_count: 0)
    expect(published_v3.amount).to eq Rational(0)
  end

  def expect_historical_and_live_views(ledger)
    historical_group = ledger.history('old').map(&:groups).flatten.find do |group|
      group.reported_count == 2
    end
    expect(historical_group.amount).to eq Rational(1, 10_000)
    expect(ledger.segments('old')).to eq [R::Segment.new('B', 0)]
    expect(ledger.segments('new')).to eq [R::Segment.new('A', 0)]
  end

  it 'keeps the ordinary DBF read port on its normal Float values' do
    volume_a = currency_table('A', [['CNY', 'G1', 9_007_199_254_740_993]])
    expect(volume_a.record(0)['AMT']).to eq 900_719_925_474.0992
  end
end
