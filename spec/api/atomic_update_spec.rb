# frozen_string_literal: true

require 'spec_helper'

RSpec.describe 'atomic update batching over RSolr::Client' do
  let(:stubs) { Faraday::Adapter::Test::Stubs.new }
  let(:client) do
    RSolr::Client.new(nil, url: 'http://localhost:9999/solr', adapter: [:test, stubs])
  end

  # One document: quantity inc 2, set 7, inc -1; tags remove a then add a.
  # The remove is served at "alpha", the add (and the final inc) at "beta".
  let(:orders) do
    [
      { id: 'part-1', update_path: 'update/alpha', quantity: { inc: 2 }, tags: { remove: 'a' } },
      { id: 'part-1', update_path: 'update/alpha', quantity: { set: 7 } },
      { id: 'part-1', update_path: 'update/beta', tags: { add: 'a' } },
      { id: 'part-1', update_path: 'update/beta', quantity: { inc: -1 } }
    ]
  end

  let(:planned_messages) do
    batch = RSolr::AtomicUpdateBatch.new
    orders.each { |order| batch.add_order(order) }
    batch
  end

  def wire_receiving_point(stubs, stand_in, path, wire_calls)
    stubs.post("/solr/#{path}") do |env|
      message = JSON.parse(env.body)
      document = message.is_a?(Array) ? message.first : message
      delivery = stand_in.receive(id: document['id'], path: path, message: symbolize(document))
      wire_calls << {
        path: path,
        status: 200,
        content_type: env.request_headers['Content-Type'],
        body: env.body,
        logged_json: delivery.json
      }
      [200, { 'Content-Type' => 'application/json' }, +'{"responseHeader":{"status":0}}']
    end
  end

  def symbolize(value)
    JSON.parse(JSON.generate(value), symbolize_names: true)
  end

  [
    { tags: %w[a b a], expected_after_remove: ['b'], expected_final: %w[b a] },
    { tags: %w[c], expected_after_remove: ['c'], expected_final: %w[c a] }
  ].each do |sample|
    context "with starting tags #{sample[:tags].inspect}" do
      [nil, 0, 5, 100].each do |starting_quantity|
        it "drives every planned update through RSolr and ends at quantity 6 from #{starting_quantity.inspect}" do
          seed = { 'part-1' => { tags: sample[:tags], untouched: 'kept' } }
          seed['part-1'][:quantity] = starting_quantity unless starting_quantity.nil?
          stand_in = RSolr::LedgerDouble.new(seed)
          wire_calls = []
          checkpoint_calls = []

          wire_receiving_point(stubs, stand_in, 'update/alpha', wire_calls)
          wire_receiving_point(stubs, stand_in, 'update/beta', wire_calls)

          # A real, separate receiving point used only to observe mid-flight state.
          stubs.post('/solr/update/checkpoint') do |_env|
            observation = stand_in.checkpoint('between-remove-and-add', 'part-1')
            checkpoint_calls << observation
            [200, { 'Content-Type' => 'application/json' }, +'{"responseHeader":{"status":0}}']
          end

          planned_messages.deliveries.each do |delivery|
            client.update(
              path: delivery[:path],
              data: JSON.generate(delivery[:message]),
              params: { wt: :json }
            )
            client.post('update/checkpoint') if delivery[:segment] == 1
          end
          stubs.verify_stubbed_calls

          # The two alpha segments, one checkpoint call, then the beta segment.
          expect(wire_calls.map { |call| call[:path] }).to eq %w[update/alpha update/alpha update/beta]
          expect(checkpoint_calls.length).to eq 1

          # Every delivery signs 200 with JSON, and the wire body equals the
          # exact JSON the local stand-in logged for that same delivery.
          expect(wire_calls).to all(
            include(status: 200, content_type: 'application/json')
          )
          wire_calls.each do |call|
            expect(JSON.parse(call[:body])).to eq(JSON.parse(call[:logged_json]))
          end
          expect(stand_in.deliveries.map { |delivery| [delivery.path, delivery.status] }).to eq [
            ['update/alpha', 200], ['update/alpha', 200], ['update/beta', 200]
          ]
          expect(stand_in.deliveries.map { |delivery| JSON.parse(delivery.json) }).to eq [
            { 'id' => 'part-1', 'quantity' => { 'inc' => 2 }, 'tags' => { 'remove' => ['a'] } },
            { 'id' => 'part-1', 'quantity' => { 'set' => 7 } },
            { 'id' => 'part-1', 'tags' => { 'add' => ['a'] }, 'quantity' => { 'inc' => -1 } }
          ]

          # Checkpoint: remove is visible, the add is not, and quantity changes
          # scheduled after this point have not appeared early.
          checkpoint = checkpoint_calls.first.ledger
          expect(checkpoint[:tags]).to eq sample[:expected_after_remove]
          expect(checkpoint[:quantity]).to eq 7
          expect(checkpoint[:quantity]).not_to eq 6
          expect(checkpoint[:untouched]).to eq 'kept'

          # Final state: any old quantity becomes 6; tags end in the agreed order.
          final = stand_in.ledger_for('part-1')
          expect(final[:quantity]).to eq 6
          expect(final[:tags]).to eq sample[:expected_final]
          expect(final[:untouched]).to eq 'kept'
        end
      end
    end
  end

  describe RSolr::Client do
    describe '#atomic_update_batch' do
      it 'sends one JSON update per planned segment and returns the manifest' do
        stand_in = RSolr::LedgerDouble.new('part-1' => { quantity: 0, tags: %w[a b a] })
        received = []
        stubs.post(%r{\A/solr/update/}) do |env|
          document = JSON.parse(env.body)
          document = document.first if document.is_a?(Array)
          stand_in.receive(id: document['id'], path: env.url.path.sub('/solr/', ''),
                           message: symbolize(document))
          received << { path: env.url.path.sub('/solr/', ''), body: env.body,
                        query: env.url.query, content_type: env.request_headers['Content-Type'] }
          [200, {}, +'{}']
        end

        batch = client.atomic_update_batch(orders, params: { commitWithin: 1000 })
        stubs.verify_stubbed_calls

        expect(received.length).to eq 3
        expect(received.map { |call| call[:path] }).to eq %w[update/alpha update/alpha update/beta]
        expect(received).to all(include(content_type: 'application/json'))
        expect(received.map { |call| URI.decode_www_form(call[:query]).to_h }).to all(
          eq('wt' => 'json', 'commitWithin' => '1000')
        )
        expect(received.map { |call| JSON.parse(call[:body]) }).to eq [
          { 'id' => 'part-1', 'quantity' => { 'inc' => 2 }, 'tags' => { 'remove' => ['a'] } },
          { 'id' => 'part-1', 'quantity' => { 'set' => 7 } },
          { 'id' => 'part-1', 'tags' => { 'add' => ['a'] }, 'quantity' => { 'inc' => -1 } }
        ]

        expect(batch).to be_a(RSolr::AtomicUpdateBatch)
        expect(batch.manifest.map { |entry| entry[:order] }).to eq [0, 1, 2, 3]
        merged = batch.manifest.find { |entry| entry[:order] == 2 }[:segments].first
        expect(merged[:merged_orders]).to eq [3]

        expect(stand_in.ledger_for('part-1')[:quantity]).to eq 6
        expect(stand_in.ledger_for('part-1')[:tags]).to eq %w[b a]
      end

      it 'falls back to the client update path when an order names no receiving point' do
        stubs.post('/solr/update') { [200, {}, +'{}'] }
        client.atomic_update_batch([{ id: 'part-1', quantity: { set: 1 } }])
        stubs.verify_stubbed_calls
      end
    end
  end
end
