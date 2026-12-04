# frozen_string_literal: true

require 'spec_helper'

RSpec.describe 'DBF::Reconciliation value objects' do
  describe DBF::Reconciliation::Entry do
    describe '.build' do
      it 'accepts an exact Rational amount' do
        entry = described_class.build(currency: 'CNY', product: 'G1', amount: Rational(3, 2))
        expect(entry.amount).to eq Rational(3, 2)
        expect(entry.reported).to be true
      end

      it 'coerces an Integer amount to a Rational' do
        entry = described_class.build(currency: 'CNY', product: 'G1', amount: 7)
        expect(entry.amount).to eq Rational(7)
      end

      it 'rejects a Float amount so precision cannot sneak in' do
        expect { described_class.build(currency: 'CNY', product: 'G1', amount: 0.0001) }
          .to raise_error(ArgumentError, /Integer, Rational/)
      end

      it 'treats a nil amount without a flag as a missing report' do
        entry = described_class.build(currency: 'CNY', product: 'G1')
        expect(entry.amount).to be_nil
        expect(entry.reported).to be false
        expect(entry).to be_missing
      end

      it 'allows an explicit missing report with a source' do
        source = DBF::Reconciliation::Source.new('A', 1, 'AMT', 'Y')
        entry = described_class.build(currency: 'USD', product: 'G1', reported: false, source:)
        expect(entry).to be_missing
        expect(entry.source).to eq source
      end

      it 'keeps a reported zero distinct from a missing report' do
        entry = described_class.build(currency: 'USD', product: 'G1', amount: 0)
        expect(entry.amount).to eq Rational(0)
        expect(entry.reported).to be true
        expect(entry).to_not be_missing
      end

      it 'rejects a reported entry without an amount' do
        expect { described_class.build(currency: 'USD', product: 'G1', amount: nil, reported: true) }
          .to raise_error(ArgumentError, /missing entry cannot be reported/)
      end

      it 'rejects an unreported entry carrying an amount' do
        expect { described_class.build(currency: 'USD', product: 'G1', amount: 1, reported: false) }
          .to raise_error(ArgumentError, /reported entry needs an amount/)
      end

      it 'exposes its group key' do
        entry = described_class.build(currency: 'USD', product: 'G1', amount: 1)
        expect(entry.group_key).to eq DBF::Reconciliation::GroupKey.new('USD', 'G1')
      end
    end
  end

  describe DBF::Reconciliation::Manifest do
    let(:entries) do
      [DBF::Reconciliation::Entry.build(currency: 'CNY', product: 'G1', amount: 1)]
    end

    it 'builds an origin revision without a replacement' do
      manifest = described_class.build(id: 'A', version: 'v1', revision: 1, entries:)
      expect(manifest).to be_origin
      expect(manifest.key).to eq ['A', 1]
      expect(manifest.replaces_key).to be_nil
    end

    it 'builds a replacement revision naming the old id and revision' do
      manifest = described_class.build(
        id: 'A', version: 'v2', revision: 2, entries:, replaces: ['A', 1]
      )
      expect(manifest).to_not be_origin
      expect(manifest.replaces_key).to eq ['A', 1]
    end

    it 'treats a re-delivery with the same payload as identical regardless of arrival day' do
      first = described_class.build(id: 'A', version: 'v2', revision: 2, entries:,
                                    replaces: ['A', 1], arrived_on: '2026-12-05')
      redelivery = described_class.build(id: 'A', version: 'v2', revision: 2, entries:,
                                         replaces: ['A', 1], arrived_on: '2026-12-06')
      expect(first.same_content?(redelivery)).to be true
    end

    it 'spots different content for the same revision' do
      changed_entries = [DBF::Reconciliation::Entry.build(currency: 'USD', product: 'G1', amount: 1)]
      first = described_class.build(id: 'A', version: 'v2', revision: 2, entries:, replaces: ['A', 1])
      other = described_class.build(id: 'A', version: 'v2', revision: 2,
                                    entries: changed_entries, replaces: ['A', 1])
      expect(first.same_content?(other)).to be false
    end
  end

  describe DBF::Reconciliation::Source do
    it 'derives its segment from table and row' do
      source = described_class.new('A.dbf', 4, 'AMT', 'Y')
      expect(source.segment).to eq DBF::Reconciliation::Segment.new('A.dbf', 4)
    end
  end
end
