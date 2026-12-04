require "spec_helper"
require "bunny/replay"

module Bunny
  module Replay
    describe QueueReplay do
      def ticket(ticket_id, enqueued_at, expiration: nil, queue_ttl: nil, seq:)
        MessageRecord.new(
          ticket_id: ticket_id,
          queue: "cabinet",
          properties: { expiration: expiration },
          body: "body-#{ticket_id}",
          enqueued_at: enqueued_at,
          queue_ttl: queue_ttl,
          arrival_seq: seq
        )
      end

      def op(kind, ticket_id, seq, at:, **extra)
        Operation.new(kind: kind, ticket_id: ticket_id, queue: "cabinet",
                      seq: seq, at: at, feed: "local", **extra)
      end

      # A t=0 deadline 10, B t=1 deadline 4, C without a deadline.
      let(:records) do
        [
          ticket("A", 0, expiration: "10", seq: 1),
          ticket("B", 1, expiration: "3", seq: 2),
          ticket("C", 2, seq: 3)
        ]
      end

      describe "the archived worked example" do
        let(:operations) do
          [
            op(:get, "A", 1, at: 5, delivery_tag: 11, channel: 1),
            op(:requeue, "A", 2, at: 7),
            op(:get, "C", 3, at: 10, delivery_tag: 12, channel: 1),
            op(:dead_letter_arrival, "A", 4, at: 10, note: "DLQ"),
            op(:dead_letter_observation, "B", 5, at: 10)
          ]
        end

        subject { QueueReplay.new(queue: "cabinet", records: records, operations: operations) }

        it "keeps an expired ticket occupying the queue while it sits behind the head" do
          snapshot = subject.snapshot_at(4.9)
          expect(snapshot[:occupancy]).to eq 3
          expect(snapshot[:physical].map { |entry| entry[:ticket_id] }).to eq %w[A B C]
          expect(snapshot[:expired_occupying]).to eq 1
          expect(snapshot[:physical].find { |entry| entry[:ticket_id] == "B" }[:status]).to eq :expired_occupying
        end

        it "hands out only the live head at t=5 and excludes unacked from occupancy" do
          snapshot = subject.snapshot_at(5)
          expect(snapshot[:occupancy]).to eq 2
          expect(snapshot[:delivered_unacked]).to eq %w[A]
          expect(subject.retrieved_tickets).to include("A")
        end

        it "restores A to the head at t=7 without restarting its deadline" do
          snapshot = subject.snapshot_at(7)
          expect(snapshot[:physical].map { |entry| entry[:ticket_id] }).to eq %w[A B C]
          expect(snapshot[:delivered_unacked]).to eq []
          requeue_event = subject.events.find { |event| event[:kind] == :requeue }
          expect(requeue_event[:detail][:deadline_kept]).to eq 10
        end

        it "sweeps expired heads A and B at t=10 before delivering C" do
          expect(subject.expired_removed).to eq %w[A B]
          expect(subject.retrieved_tickets).to eq %w[A C]
          expect(subject.snapshot_at(10)[:occupancy]).to eq 0
          sweep = subject.events.select { |event| event[:kind] == :expiry_removal }
          expect(sweep.map { |event| event[:ticket_id] }).to eq %w[A B]
          expect(sweep.all? { |event| event[:detail][:swept_before] == :get }).to be true
        end

        it "issues a dead-letter receipt only for A with real arrival evidence" do
          expect(subject.dead_letter_receipt).to eq %w[A]
          expect(subject.dead_letter_observations.map { |event| event[:ticket_id] }).to eq %w[B]
        end

        it "produces a readable audit trail" do
          line = subject.audit_lines.find { |text| text.include?("expiry_removal ticket=B") }
          expect(line).to start_with("t=10")
          expect(line).to include("swept_before=get")
        end
      end

      describe "deadline and FIFO rules" do
        it "uses the queue TTL when it is shorter than the message TTL" do
          records = [ticket("Q", 0, expiration: "10", queue_ttl: 4, seq: 1)]
          replay = QueueReplay.new(queue: "cabinet", records: records,
                                   operations: [op(:get, nil, 1, at: 4)])
          expect(replay.expired_removed).to eq %w[Q]
          expect(replay.retrieved_tickets).to eq []
        end

        it "does not sweep an expired ticket that is not at the head" do
          operations = [op(:get, "A", 1, at: 5)]
          replay = QueueReplay.new(queue: "cabinet", records: records, operations: operations)
          expect(replay.expired_removed).to eq []
          expect(replay.retrieved_tickets).to eq %w[A]
        end

        it "treats consumer delivery as a head sweep" do
          operations = [
            op(:consumer_delivery, nil, 1, at: 10, delivery_tag: 21, channel: 2)
          ]
          replay = QueueReplay.new(queue: "cabinet", records: records, operations: operations)
          expect(replay.expired_removed).to eq %w[A B]
          expect(replay.retrieved_tickets).to eq %w[C]
        end

        it "makes same-timestamp expiry independent of input operation order" do
          by_expire_first = QueueReplay.new(
            queue: "cabinet", records: records,
            operations: [op(:expire, "A", 1, at: 10), op(:get, "C", 2, at: 10)]
          )
          by_get_first = QueueReplay.new(
            queue: "cabinet", records: records,
            operations: [op(:get, "C", 1, at: 10), op(:expire, "A", 2, at: 10)]
          )
          expect(by_get_first.expired_removed).to eq by_expire_first.expired_removed
          expect(by_get_first.retrieved_tickets).to eq %w[C]
        end

        it "rejects a retrieval log naming a ticket that is not the FIFO head" do
          expect do
            QueueReplay.new(queue: "cabinet", records: records,
                            operations: [op(:get, "B", 1, at: 2)])
          end.to raise_error(ReplayError, /FIFO head/)
        end

        it "rejects a requeue without an outstanding delivery" do
          expect do
            QueueReplay.new(queue: "cabinet", records: records,
                            operations: [op(:requeue, "A", 1, at: 3)])
          end.to raise_error(ReplayError, /without an outstanding delivery/)
        end

        it "rejects dead-letter arrival evidence earlier than the physical removal" do
          expect do
            QueueReplay.new(queue: "cabinet", records: records,
                            operations: [op(:dead_letter_arrival, "A", 1, at: 2)])
          end.to raise_error(ReplayError, /precedes its physical removal/)
        end

        it "accepts dead-letter arrival evidence for a ticket already delivered unacked" do
          replay = QueueReplay.new(
            queue: "cabinet", records: records,
            operations: [
              op(:get, "A", 1, at: 5, delivery_tag: 11, channel: 1),
              op(:dead_letter_arrival, "A", 2, at: 6)
            ]
          )
          expect(replay.dead_letter_receipt).to eq %w[A]
          expect(replay.delivered_unacked).to eq %w[A]
        end

        it "does not treat an operation without a comparable clock as an expiry trigger" do
          replay = QueueReplay.new(
            queue: "cabinet", records: records,
            operations: [op(:get, nil, 1, at: nil)]
          )
          expect(replay.expired_removed).to eq []
          expect(replay.retrieved_tickets).to eq %w[A]
        end

        it "rejects an archived expiry of a ticket that is not at the head" do
          expect do
            QueueReplay.new(queue: "cabinet", records: records,
                            operations: [op(:expire, "B", 1, at: 4)])
          end.to raise_error(ReplayError, /not at the queue head/)
        end
      end
    end
  end
end
