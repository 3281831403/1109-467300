# frozen_string_literal: true

require 'spec_helper'

RSpec.describe RSolr::LedgerDouble do
  let(:double) { described_class.new('p1' => { quantity: 3, tags: %w[a b a], kept: 'untouched' }) }

  describe 'scalar verbs' do
    it 'applies set regardless of the previous value' do
      double.receive(id: 'p1', path: 'alpha', message: { id: 'p1', quantity: { set: 7 } })
      expect(double.ledger_for('p1')[:quantity]).to eq 7
    end

    it 'applies inc against the current ledger value' do
      double.receive(id: 'p1', path: 'alpha', message: { id: 'p1', quantity: { inc: 2 } })
      double.receive(id: 'p1', path: 'alpha', message: { id: 'p1', quantity: { inc: -1 } })
      expect(double.ledger_for('p1')[:quantity]).to eq 4
    end

    it 'treats a missing scalar as zero for inc' do
      fresh = described_class.new
      fresh.receive(id: 'p2', path: 'alpha', message: { id: 'p2', quantity: { inc: 2 } })
      expect(fresh.ledger_for('p2')[:quantity]).to eq 2
    end
  end

  describe 'ordered array verbs' do
    it 'add appends each listed value one at a time' do
      double.receive(id: 'p1', path: 'alpha', message: { id: 'p1', tags: { add: %w[c d] } })
      expect(double.ledger_for('p1')[:tags]).to eq %w[a b a c d]
    end

    it 'remove deletes every occurrence of each listed value' do
      double.receive(id: 'p1', path: 'alpha', message: { id: 'p1', tags: { remove: 'a' } })
      expect(double.ledger_for('p1')[:tags]).to eq ['b']
    end

    it 'set replaces the whole array' do
      double.receive(id: 'p1', path: 'alpha', message: { id: 'p1', tags: { set: %w[x y] } })
      expect(double.ledger_for('p1')[:tags]).to eq %w[x y]
    end
  end

  describe 'field preservation' do
    it 'leaves every field absent from the message alone' do
      double.receive(id: 'p1', path: 'alpha', message: { id: 'p1', quantity: { inc: 1 } })
      expect(double.ledger_for('p1')[:tags]).to eq %w[a b a]
      expect(double.ledger_for('p1')[:kept]).to eq 'untouched'
    end

    it 'works against every allowed starting sample without pre-reading it' do
      described_class.new('p1' => { tags: ['c'] }).tap do |stand_in|
        stand_in.receive(id: 'p1', path: 'alpha', message: { id: 'p1', tags: { remove: 'a' } })
        expect(stand_in.ledger_for('p1')[:tags]).to eq ['c']
      end
    end
  end

  describe '#receive logging' do
    it 'logs the signed status and the exact JSON body' do
      delivery = double.receive(
        id: 'p1', path: 'alpha',
        message: { id: 'p1', quantity: { inc: 2 }, tags: { remove: ['a'] } }
      )
      expect(delivery.status).to eq 200
      expect(delivery.path).to eq 'alpha'
      expect(JSON.parse(delivery.json)).to eq(
        'id' => 'p1', 'quantity' => { 'inc' => 2 }, 'tags' => { 'remove' => ['a'] }
      )
      expect(double.deliveries).to contain_exactly(delivery)
    end
  end

  describe '#checkpoint' do
    it 'captures an independent snapshot that later deliveries do not mutate' do
      double.receive(id: 'p1', path: 'alpha', message: { id: 'p1', tags: { remove: 'a' } })
      observation = double.checkpoint('after-remove', 'p1')
      double.receive(id: 'p1', path: 'beta', message: { id: 'p1', tags: { add: 'a' } })

      expect(observation.name).to eq 'after-remove'
      expect(observation.ledger[:tags]).to eq ['b']
      expect(double.ledger_for('p1')[:tags]).to eq %w[b a]
    end
  end
end
