require "spec_helper"
require "bunny/replay"

module Bunny
  module Replay
    describe Operation do
      it "rejects an unknown operation kind" do
        expect do
          Operation.new(kind: :teleport, ticket_id: "A", queue: "cabinet", seq: 1)
        end.to raise_error(ReplayError, /unknown operation kind/)
      end

      it "recognizes local retrievals that may sweep expired heads" do
        get = Operation.new(kind: :get, ticket_id: "A", queue: "cabinet", seq: 1)
        push = Operation.new(kind: :consumer_delivery, ticket_id: "A", queue: "cabinet", seq: 2)
        expect(get).to be_local_retrieval
        expect(push).to be_head_action
        expect(push.delivery_tag).to be_nil
      end

      it "treats an archived expiry as a head action but not a retrieval" do
        expiry = Operation.new(kind: :expire, ticket_id: "A", queue: "cabinet", seq: 1)
        expect(expiry).to be_head_action
        expect(expiry).not_to be_local_retrieval
      end

      it "exposes the global event id and delivery tag as separate identities" do
        operation = Operation.new(kind: :get, ticket_id: "A", queue: "cabinet", seq: 1,
                                  delivery_tag: 7, channel: 3, global_event_id: "G-9")
        expect(operation.delivery_tag).to eq 7
        expect(operation.global_event_id).to eq "G-9"
        expect(operation.to_h[:channel]).to eq 3
      end
    end
  end
end
