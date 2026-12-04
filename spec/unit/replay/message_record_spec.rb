require "spec_helper"
require "bunny/replay"

module Bunny
  module Replay
    describe MessageRecord do
      def record(ticket_id:, enqueued_at:, expiration: nil, queue_ttl: nil, queue: "cabinet")
        MessageRecord.new(
          ticket_id: ticket_id,
          queue: queue,
          properties: { expiration: expiration },
          enqueued_at: enqueued_at,
          queue_ttl: queue_ttl,
          arrival_seq: 0
        )
      end

      it "reads expiration through Bunny::MessageProperties" do
        message = record(ticket_id: "A", enqueued_at: 0, expiration: "10")
        expect(message.properties).to be_a(Bunny::MessageProperties)
        expect(message.message_ttl).to eq 10
        expect(message.deadline).to eq 10
      end

      it "takes the earlier of the message TTL and the queue TTL" do
        message = record(ticket_id: "A", enqueued_at: 0, expiration: "10", queue_ttl: 4)
        expect(message.deadline).to eq 4
      end

      it "prefers the message TTL when it is shorter" do
        message = record(ticket_id: "A", enqueued_at: 0, expiration: "3", queue_ttl: 10)
        expect(message.deadline).to eq 3
      end

      it "has no deadline when neither TTL is present" do
        message = record(ticket_id: "C", enqueued_at: 2)
        expect(message.deadline).to be_nil
        expect(message.expired?(999)).to be false
      end

      it "treats the deadline instant itself as expired" do
        message = record(ticket_id: "B", enqueued_at: 1, expiration: "3")
        expect(message.expired?(3.9)).to be false
        expect(message.expired?(4)).to be true
      end

      it "never treats an incomparable nil clock as expired" do
        message = record(ticket_id: "B", enqueued_at: 1, expiration: "3")
        expect(message.expired?(nil)).to be false
      end

      it "keeps Time-based clocks in seconds while TTL stays in milliseconds" do
        message = record(ticket_id: "T", enqueued_at: Time.at(1000), expiration: "500")
        expect(message.deadline).to eq Time.at(1000.5)
      end

      it "treats identical bodies as separate tickets by identity" do
        first  = MessageRecord.new(ticket_id: "M-1", queue: "q", body: "same",
                                   enqueued_at: 0, arrival_seq: 0)
        second = MessageRecord.new(ticket_id: "M-2", queue: "q", body: "same",
                                   enqueued_at: 1, arrival_seq: 1)
        expect(first.ticket_id).not_to eq second.ticket_id
      end

      it "rejects a non-numeric expiration with a replay-specific error" do
        message = record(ticket_id: "A", enqueued_at: 0, expiration: "soon")
        expect { message.message_ttl }.to raise_error(ReplayError, /non-numeric expiration/)
      end
    end
  end
end
