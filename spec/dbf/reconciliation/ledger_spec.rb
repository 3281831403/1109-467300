# frozen_string_literal: true

require 'spec_helper'

RSpec.describe DBF::Reconciliation::Ledger do
  R = DBF::Reconciliation

  def source(volume, row, column = 'AMT', type = 'Y')
    R::Source.new(volume, row, column, type)
  end

  def entry(currency:, product:, amount: nil, reported: nil, source: nil)
    R::Entry.build(currency:, product:, amount:, reported:, source:)
  end

  def manifest(id:, version:, revision:, entries:, replaces: nil, arrived_on: nil)
    R::Manifest.build(id:, version:, revision:, entries:, replaces:, arrived_on:)
  end

  let(:ledger) { described_class.new }

  describe 'exact same-group difference across the two volume types' do
    let(:a_amount) { Rational(9_007_199_254_740_993, 10_000) }
    let(:b_amount) { Rational('-900719925474.0992') }

    before do
      a = entry(currency: 'CNY', product: 'G1', amount: a_amount, source: source('A', 0))
      b = entry(currency: 'CNY', product: 'G1', amount: b_amount, source: source('B', 0, 'AMT', 'N'))
      ledger.submit(manifest(id: 'A', version: 'old', revision: 1, entries: [a]))
      ledger.submit(manifest(id: 'B', version: 'old', revision: 1, entries: [b]))
    end

    it 'sums to exactly 0.0001 instead of a Float artifact' do
      totals = ledger.group_totals('old', currency: 'CNY', product: 'G1')
      expect(totals.amount).to eq Rational(1, 10_000)
      expect(totals.amount.to_f).to eq 0.0001
      expect(totals.reported_count).to eq 2
      expect(totals.missing_count).to eq 0
    end

    it 'keys the group by currency and product' do
      expect(ledger.totals('old').map { |row| [row.currency, row.product] }).to eq [['CNY', 'G1']]
    end
  end

  describe 'the out-of-order correction scenario' do
    let(:a1) do
      entry(currency: 'CNY', product: 'G1',
            amount: Rational(9_007_199_254_740_993, 10_000), source: source('A', 0))
    end
    let(:b1) do
      entry(currency: 'CNY', product: 'G1',
            amount: Rational('-900719925474.0992'), source: source('B', 0, 'AMT', 'N'))
    end

    before do
      ledger.submit(manifest(id: 'A', version: 'old', revision: 1, entries: [a1]))
      ledger.submit(manifest(id: 'B', version: 'old', revision: 1, entries: [b1]))
    end

    # v3 changes an empty value to a reported zero in the moved group.
    let(:v3) do
      moved_zero = entry(currency: 'USD', product: 'G1', amount: 0, source: source('A', 2))
      manifest(id: 'A', version: 'new', revision: 3, entries: [moved_zero], replaces: ['A', 2])
    end

    # v2 moves A to another currency and turns the report into a missing one.
    let(:v2) do
      moved_missing = entry(currency: 'USD', product: 'G1', reported: false, source: source('A', 1))
      manifest(id: 'A', version: 'new', revision: 2, entries: [moved_missing], replaces: ['A', 1])
    end

    it 'holds the future v3 until v2 arrives' do
      receipt = ledger.submit(v3)
      expect(receipt.status).to eq :pending
      expect(receipt.blocked_by).to eq [['A', 2]]
      expect(ledger.pending_manifests.map(&:key)).to include ['A', 3]
    end

    it 'publishes v2 then v3 in chain order once the gap fills' do
      ledger.submit(v3)
      receipt = ledger.submit(v2)
      expect(receipt.status).to eq :applied

      applied = ledger.receipts.select(&:applied?)
      chain = applied.select { |r| r.manifest_id == 'A' }.map(&:revision)
      expect(chain).to eq [1, 2, 3]
    end

    it 'leaves only the negative B contribution in the original group when v2 publishes' do
      ledger.submit(v3)
      ledger.submit(v2)
      v2_view = ledger.history('new').first

      original_group = ledger.group_totals('old', currency: 'CNY', product: 'G1')
      expect(original_group.amount).to eq Rational('-900719925474.0992')
      expect(original_group.reported_count).to eq 1

      new_group = v2_view.groups.find { |row| row.currency == 'USD' && row.product == 'G1' }
      expect(new_group.missing_count).to eq 1
      expect(new_group.reported_count).to eq 0
    end

    it 'turns the new group into a reported zero when v3 publishes' do
      ledger.submit(v3)
      ledger.submit(v2)
      v3_view = ledger.history('new').last
      new_group = v3_view.groups.find { |row| row.currency == 'USD' && row.product == 'G1' }
      expect(new_group.amount).to eq Rational(0)
      expect(new_group.reported_count).to eq 1
      expect(new_group.missing_count).to eq 0
    end

    it 'keeps the original 0.0001 and both original postings queryable' do
      ledger.submit(v3)
      ledger.submit(v2)

      historical_view = ledger.history('old').find do |view|
        group = view.groups.find { |row| row.currency == 'CNY' && row.product == 'G1' }
        group&.reported_count == 2
      end
      original = historical_view.groups.find { |row| row.currency == 'CNY' && row.product == 'G1' }
      expect(original.amount).to eq Rational(1, 10_000)
      expect(original.reported_count).to eq 2

      origin_postings = ledger.audit.select { |posting| posting.revision == 1 && posting.reversal.nil? }
      expect(origin_postings.size).to eq 2
      expect(origin_postings.map(&:source)).to contain_exactly(a1.source, b1.source)
    end

    it 'ignores a repeated delivery of the same revision' do
      ledger.submit(v3)
      ledger.submit(v2)
      postings_before = ledger.audit.size

      repeat = manifest(id: 'A', version: 'new', revision: 3,
                        entries: v3.entries, replaces: ['A', 2], arrived_on: '2026-12-06')
      receipt = ledger.submit(repeat)
      expect(receipt.status).to eq :duplicate
      expect(ledger.audit.size).to eq postings_before
    end
  end

  describe 'revision chains with gaps' do
    it 'posts a back-filled chain in revision order' do
      e1 = entry(currency: 'C', product: 'P', amount: 1, source: source('A', 0))
      e2 = entry(currency: 'C', product: 'P', amount: 2, source: source('A', 1))
      e3 = entry(currency: 'C', product: 'P', amount: 3, source: source('A', 2))
      m1 = manifest(id: 'X', version: 'v', revision: 1, entries: [e1])
      m3 = manifest(id: 'X', version: 'v', revision: 3, entries: [e3], replaces: ['X', 2])
      m2 = manifest(id: 'X', version: 'v', revision: 2, entries: [e2], replaces: ['X', 1])

      expect(ledger.submit(m3).status).to eq :pending
      expect(ledger.submit(m1).status).to eq :applied
      expect(ledger.submit(m2).status).to eq :applied

      expect(ledger.group_totals('v', currency: 'C', product: 'P').amount).to eq 3
      expect(ledger.receipts.select { |r| r.manifest_id == 'X' }.map(&:revision)).to eq [3, 1, 2, 3]
    end
  end

  describe 'conflicting content for one revision' do
    let(:m1) { manifest(id: 'X', version: 'v', revision: 1, entries: [entry(currency: 'C', product: 'P', amount: 100, source: source('A', 0))]) }
    let(:m2a) { manifest(id: 'X', version: 'v', revision: 2, entries: [entry(currency: 'C', product: 'P', amount: 110, source: source('A', 1))], replaces: ['X', 1]) }
    let(:m2b) { manifest(id: 'X', version: 'v', revision: 2, entries: [entry(currency: 'C', product: 'P', amount: 120, source: source('A', 2))], replaces: ['X', 1]) }
    let(:m3) { manifest(id: 'X', version: 'v', revision: 3, entries: [entry(currency: 'C', product: 'P', amount: 130, source: source('A', 3))], replaces: ['X', 2]) }

    before do
      ledger.submit(m1)
      ledger.submit(m2a)
    end

    it 'waits for sign-off and keeps the depending revision waiting' do
      expect(ledger.submit(m2b).status).to eq :conflict
      waiter = ledger.submit(m3)
      expect(waiter.status).to eq :pending
      expect(waiter.blocked_by).to eq [['X', 2]]
      expect(ledger.conflicts).to eq [['X', 2]]
      expect(ledger.candidates('X', 2).map(&:revision)).to all(eq(2))
    end

    it 'lets unrelated manifests keep posting' do
      ledger.submit(m2b)
      other = manifest(id: 'Y', version: 'v', revision: 1,
                       entries: [entry(currency: 'C', product: 'Q', amount: 5, source: source('B', 0, 'AMT', 'N'))])
      expect(ledger.submit(other).status).to eq :applied
    end

    it 'applies the approved candidate and then drains the waiting chain' do
      ledger.submit(m2b)
      ledger.submit(m3)
      receipt = ledger.sign_off('X', 2, m2b)
      expect(receipt.applied?).to be true
      expect(receipt.reversed.size).to eq 1
      expect(ledger.group_totals('v', currency: 'C', product: 'P').amount).to eq 130
      expect(ledger.conflicts).to be_empty
    end

    it 'rejects a sign-off for a revision without a conflict' do
      expect { ledger.sign_off('X', 9, m2a) }.to raise_error(ArgumentError, /no conflict/)
    end
  end

  describe 'receipts, audit, and segment targeting' do
    it 'traces each receipt back to its source locations' do
      e = entry(currency: 'C', product: 'P', amount: 9, source: source('A', 7))
      receipt = ledger.submit(manifest(id: 'X', version: 'v', revision: 1, entries: [e]))
      expect(receipt.sources).to eq [source('A', 7)]
      expect(receipt.reversed).to be_empty
    end

    it 'marks reversed postings with the manifest key that replaced them' do
      e1 = entry(currency: 'C', product: 'P', amount: 9, source: source('A', 0))
      e2 = entry(currency: 'D', product: 'P', amount: 1, source: source('A', 1))
      ledger.submit(manifest(id: 'X', version: 'v', revision: 1, entries: [e1]))
      ledger.submit(manifest(id: 'X', version: 'v', revision: 2, entries: [e2], replaces: ['X', 1]))

      reversed = ledger.audit.find(&:reversal)
      expect(reversed.reversal).to eq ['X', 2]
      expect(reversed.group_key).to eq R::GroupKey.new('C', 'P')
      expect(ledger.group_totals('v', currency: 'C', product: 'P')).to be_nil
      expect(ledger.segments('v')).to eq [R::Segment.new('A', 1)]
    end

    it 'records a missing posting as such while a zero stays reported' do
      missing = entry(currency: 'C', product: 'P', reported: false, source: source('A', 0))
      zero = entry(currency: 'C', product: 'Q', amount: 0, source: source('A', 1))
      ledger.submit(manifest(id: 'X', version: 'v', revision: 1, entries: [missing, zero]))

      postings = ledger.audit
      expect(postings.find { |posting| posting.product == 'P' }).to be_missing
      expect(postings.find { |posting| posting.product == 'Q' }).to_not be_missing
    end

    it 'exposes the segments a pending manifest would touch' do
      future = manifest(id: 'X', version: 'v', revision: 2,
                        entries: [entry(currency: 'C', product: 'P', amount: 1, source: source('A', 4))],
                        replaces: ['X', 1])
      expect(ledger.affected_segments(future)).to eq [R::Segment.new('A', 4)]
    end
  end
end
