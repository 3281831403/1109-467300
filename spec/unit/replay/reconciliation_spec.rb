require "spec_helper"
require "bunny/replay"

module Bunny
  module Replay
    describe Reconciliation do
      def ticket(ticket_id, enqueued_at, expiration: nil, seq:)
        MessageRecord.new(ticket_id: ticket_id, queue: "cabinet",
                          properties: { expiration: expiration },
                          enqueued_at: enqueued_at, arrival_seq: seq)
      end

      def op(feed, seq, kind, ticket_id, **extra)
        Operation.new(kind: kind, ticket_id: ticket_id, queue: "cabinet",
                      seq: seq, feed: feed, **extra)
      end

      let(:records) do
        [
          ticket("A", 0, expiration: "10", seq: 1),
          ticket("B", 1, expiration: "3", seq: 2),
          ticket("C", 2, seq: 3)
        ]
      end

      describe "cross-feed duplicate reports" do
        let(:feed_one) do
          MonitorFeed.new("one", [
            op("one", 1, :get, "A", at: 5, delivery_tag: 11, channel: 1, global_event_id: "G-7")
          ])
        end

        let(:feed_two) do
          MonitorFeed.new("two", [
            op("two", 9, :get, "A", at: nil, delivery_tag: 11, channel: 1, global_event_id: "G-7")
          ])
        end

        it "collapses reports sharing the archiver global event id" do
          merge = Reconciliation.new(feeds: [feed_one, feed_two], records: records)
          merged = merge.merged_operations("cabinet")
          expect(merged.size).to eq 1
          expect(merged.first[:reported_by].map { |source| source[:feed] }).to match_array %w[one two]
          expect(merge.scenarios("cabinet").size).to eq 1
        end

        it "rejects conflicting operations carrying the same global event id" do
          feed_two = MonitorFeed.new("two", [
            op("two", 9, :requeue, "A", at: nil, global_event_id: "G-7")
          ])
          expect do
            Reconciliation.new(feeds: [feed_one, feed_two], records: records)
          end.to raise_error(ReplayError, /conflicting operations/)
        end
      end

      describe "partial ordering across incomparable clocks" do
        # Feed one sees a t=5 get that takes A but never logs a requeue in the
        # window. Feed two sees a t=10 get. Their absolute clocks are only
        # partially comparable, so either get may come first; both feed orders
        # must stay intact and no sort may use input arrival time.
        let(:feed_one) do
          MonitorFeed.new("one", [
            op("one", 1, :get, nil, at: 5)
          ])
        end

        let(:feed_two) do
          MonitorFeed.new("two", [
            op("two", 1, :get, nil, at: 10)
          ])
        end

        subject { Reconciliation.new(feeds: [feed_one, feed_two], records: records) }

        it "enumerates every feed-order-compatible interleaving" do
          orders = subject.scenarios("cabinet").map do |scenario|
            scenario.order.map { |operation| "#{operation.feed}##{operation.seq}" }
          end
          expect(orders).to contain_exactly(["one#1", "two#1"], ["two#1", "one#1"])
        end

        it "keeps B expired and C retrieved certain while A stays undetermined" do
          conclusions = subject.conclusions("cabinet")
          expect(conclusions[:certain_expired_removed]).to eq %w[B]
          expect(conclusions[:certain_retrieved]).to eq %w[C]
          expect(conclusions[:certain_occupying]).to eq []
          expect(conclusions[:undetermined]).to eq %w[A]
          expect(conclusions[:scenario_count]).to eq 2
        end

        it "keeps a never-touched ticket in the certain occupancy set" do
          feed_one = MonitorFeed.new("one", [op("one", 1, :get, nil, at: 0)])
          merge = Reconciliation.new(feeds: [feed_one], records: records)
          conclusions = merge.conclusions("cabinet")
          expect(conclusions[:certain_occupying]).to eq %w[B C]
        end

        it "rejects cross-feed constraints that form a cycle" do
          expect do
            Reconciliation.new(
              feeds: [feed_one, feed_two], records: records,
              constraints: [
                { after_feed: "one", after_seq: 1, before_feed: "two", before_seq: 1 },
                { after_feed: "two", after_seq: 1, before_feed: "one", before_seq: 1 }
              ]
            )
          end.to raise_error(ReplayError, /cycle/)
        end

        it "reports the different occupancies at an undetermined boundary" do
          occupancy = subject.occupancy_after_feed_seq("cabinet", "one", 1)
          expect(occupancy[:certain]).to be false
          expect(occupancy[:possible_occupancies]).to contain_exactly(0, 2)
        end

        it "records interleavings that contradict the signed FIFO receipts" do
          feed_one = MonitorFeed.new("one", [op("one", 1, :get, "A", at: 5)])
          merge = Reconciliation.new(feeds: [feed_one, feed_two], records: records)
          merge.scenarios("cabinet")
          expect(merge.incompatible_orders("cabinet").map { |entry| entry[:reason] })
            .to include(a_string_matching(/queue is empty/))
        end

        it "fails loudly when every interleaving contradicts the receipts" do
          feed_one = MonitorFeed.new("one", [op("one", 1, :get, "A", at: 5)])
          feed_two = MonitorFeed.new("two", [op("two", 1, :get, "A", at: 5)])
          merge = Reconciliation.new(feeds: [feed_one, feed_two], records: records)
          expect { merge.conclusions("cabinet") }
            .to raise_error(ReplayError, /no replay .* compatible/)
        end

        it "accepts an explicit cross-feed constraint and narrows to one order" do
          feed_one = MonitorFeed.new("one", [
            op("one", 1, :get, "A", at: 5, delivery_tag: 11, channel: 1),
            op("one", 2, :requeue, "A", at: 7)
          ])
          constrained = Reconciliation.new(
            feeds: [feed_one, feed_two], records: records,
            constraints: [{ after_feed: "one", after_seq: 2, before_feed: "two", before_seq: 1 }]
          )
          expect(constrained.scenarios("cabinet").size).to eq 1
          conclusions = constrained.conclusions("cabinet")
          expect(conclusions[:certain_expired_removed]).to eq %w[A B]
          expect(constrained.occupancy_after_feed_seq("cabinet", "two", 1)[:occupancy]).to eq 0
        end
      end

      describe "dead-letter evidence against the t=10 retrieval" do
        let(:feed_one) do
          MonitorFeed.new("one", [
            op("one", 1, :get, "A", at: 5, delivery_tag: 11, channel: 1),
            op("one", 2, :requeue, "A", at: 7),
            op("one", 3, :get, "C", at: 10, delivery_tag: 12, channel: 1, global_event_id: "G-10")
          ])
        end

        let(:feed_two) do
          MonitorFeed.new("two", [
            # Timing against the t=10 get is not directly comparable.
            op("two", 1, :dead_letter_observation, "A", at: nil),
            op("two", 2, :dead_letter_observation, "B", at: nil)
          ])
        end

        it "withholds the receipt until real arrival evidence lands after the removal" do
          merge = Reconciliation.new(feeds: [feed_one, feed_two], records: records)
          conclusions = merge.conclusions("cabinet")
          expect(conclusions[:dead_letter_receipts]).to eq []
          expect(conclusions[:observations_without_arrival]).to match_array %w[A B]
        end

        it "treats an arrival in the same commit as evidence only after removal" do
          feed_two = MonitorFeed.new("two", [
            op("two", 1, :dead_letter_observation, "B", at: nil),
            op("two", 2, :dead_letter_arrival, "A", at: nil)
          ])
          merge = Reconciliation.new(
            feeds: [feed_one, feed_two], records: records,
            constraints: [{ after_feed: "one", after_seq: 3, before_feed: "two", before_seq: 2 }]
          )
          conclusions = merge.conclusions("cabinet")
          expect(conclusions[:dead_letter_receipts]).to eq %w[A]
          expect(conclusions[:observations_without_arrival]).to eq %w[B]
        end
      end

      describe "feed validation" do
        it "rejects a feed whose operations are not ordered by seq" do
          expect do
            MonitorFeed.new("broken", [
              op("broken", 2, :get, "A", at: 1),
              op("broken", 1, :get, "B", at: 2)
            ])
          end.to raise_error(ReplayError, /not ordered by seq/)
        end
      end
    end
  end
end
