# frozen_string_literal: true

require 'spec_helper'

RSpec.describe RSolr::AtomicUpdateBatch do
  subject(:batch) { described_class.new }

  def messages
    batch.deliveries.map { |delivery| delivery[:message] }
  end

  describe '#add_order' do
    it 'rejects a non-hash order' do
      expect { batch.add_order(nil) }.to raise_error(ArgumentError, /must be a Hash/)
    end

    it 'rejects an order without the id field' do
      expect { batch.add_order(quantity: { inc: 1 }) }.to raise_error(ArgumentError, /missing the :id field/)
    end

    it 'rejects two verbs on one field in the same order' do
      expect do
        batch.add_order(id: 'p1', quantity: { inc: 1, set: 2 })
      end.to raise_error(ArgumentError, /more than one verb/)
    end

    it 'rejects an unsupported verb' do
      expect do
        batch.add_order(id: 'p1', quantity: { bump: 1 })
      end.to raise_error(ArgumentError, /unsupported atomic verb/)
    end

    it 'rejects a non-numeric inc value' do
      expect do
        batch.add_order(id: 'p1', quantity: { inc: 'two' })
      end.to raise_error(ArgumentError, /numeric value/)
    end
  end

  describe '#deliveries' do
    it 'cuts a new segment whenever the same field gets another verb' do
      batch.add_order(id: 'p1', quantity: { inc: 2 })
      batch.add_order(id: 'p1', quantity: { set: 7 })
      batch.add_order(id: 'p1', quantity: { inc: -1 })

      expect(messages).to eq [
        { id: 'p1', quantity: { inc: 2 } },
        { id: 'p1', quantity: { set: 7 } },
        { id: 'p1', quantity: { inc: -1 } }
      ]
    end

    it 'merges adjacent inc verbs into a single summed inc' do
      batch.add_order(id: 'p1', quantity: { inc: 2 })
      batch.add_order(id: 'p1', quantity: { inc: 3 })

      expect(messages).to eq [{ id: 'p1', quantity: { inc: 5 } }]
    end

    it 'merges adjacent add verbs while keeping append order' do
      batch.add_order(id: 'p1', tags: { add: 'a' })
      batch.add_order(id: 'p1', tags: { add: ['b', 'c'] })

      expect(messages).to eq [{ id: 'p1', tags: { add: %w[a b c] } }]
    end

    it 'merges adjacent remove verbs into the union of listed values' do
      batch.add_order(id: 'p1', tags: { remove: 'a' })
      batch.add_order(id: 'p1', tags: { remove: %w[a b] })

      expect(messages).to eq [{ id: 'p1', tags: { remove: %w[a b] } }]
    end

    it 'never merges a set with a following operation' do
      batch.add_order(id: 'p1', quantity: { set: 7 })
      batch.add_order(id: 'p1', quantity: { inc: -1 })

      expect(messages).to eq [
        { id: 'p1', quantity: { set: 7 } },
        { id: 'p1', quantity: { inc: -1 } }
      ]
    end

    it 'co-locates different fields of one order in a single message' do
      batch.add_order(id: 'p1', quantity: { inc: 2 }, tags: { remove: 'a' })

      expect(messages).to eq [{ id: 'p1', quantity: { inc: 2 }, tags: { remove: ['a'] } }]
    end

    it 'cuts a segment when the receiving point changes, even with free fields' do
      batch.add_order(id: 'p1', update_path: 'alpha', quantity: { inc: 2 })
      batch.add_order(id: 'p1', update_path: 'beta', quantity: { inc: 3 })

      expect(batch.deliveries.map { |delivery| [delivery[:path], delivery[:message]] }).to eq [
        ['alpha', { id: 'p1', quantity: { inc: 2 } }],
        ['beta', { id: 'p1', quantity: { inc: 3 } }]
      ]
    end

    it 'reopens co-location when the receiving point returns' do
      batch.add_order(id: 'p1', update_path: 'alpha', quantity: { inc: 2 })
      batch.add_order(id: 'p1', update_path: 'beta', tags: { add: 'a' })
      batch.add_order(id: 'p1', update_path: 'alpha', tags: { remove: 'b' })

      expect(batch.deliveries.map { |delivery| delivery[:path] }).to eq %w[alpha beta alpha]
    end

    it 'keeps documents in separate segments and never reads other fields' do
      batch.add_order(id: 'p1', quantity: { inc: 1 })
      batch.add_order(id: 'p2', quantity: { set: 9 })

      expect(messages).to eq [
        { id: 'p1', quantity: { inc: 1 } },
        { id: 'p2', quantity: { set: 9 } }
      ]
      expect(messages).to all(satisfy { |message| !message.key?(:tags) })
    end

    it 'uses a nil path when an order names no receiving point' do
      batch.add_order(id: 'p1', quantity: { set: 1 })
      expect(batch.deliveries.first[:path]).to be_nil
    end

    it 'honors a custom id field' do
      custom = described_class.new(id_field: :part_id)
      custom.add_order(part_id: 'p1', quantity: { inc: 1 })
      expect(messages_for(custom)).to eq [{ part_id: 'p1', quantity: { inc: 1 } }]
    end

    def messages_for(batch)
      batch.deliveries.map { |delivery| delivery[:message] }
    end
  end

  describe '#manifest' do
    it 'records which original actions were merged and where orders split' do
      batch.add_order(id: 'p1', update_path: 'alpha', quantity: { inc: 2 }, tags: { remove: 'a' })
      batch.add_order(id: 'p1', update_path: 'alpha', quantity: { set: 7 })
      batch.add_order(id: 'p1', update_path: 'beta', tags: { add: 'a' })
      batch.add_order(id: 'p1', update_path: 'beta', quantity: { inc: -1 })

      expect(batch.manifest).to eq [
        { order: 0, id: 'p1', path: 'alpha',
          segments: [{ segment: 0, path: 'alpha',
                       changes: [[:quantity, :inc], [:tags, :remove]], merged_orders: [] }] },
        { order: 1, id: 'p1', path: 'alpha',
          segments: [{ segment: 1, path: 'alpha',
                       changes: [[:quantity, :set]], merged_orders: [] }] },
        { order: 2, id: 'p1', path: 'beta',
          segments: [{ segment: 2, path: 'beta',
                       changes: [[:tags, :add]], merged_orders: [3] }] },
        { order: 3, id: 'p1', path: 'beta',
          segments: [{ segment: 2, path: 'beta',
                       changes: [[:quantity, :inc]], merged_orders: [2] }] }
      ]
    end
  end
end
