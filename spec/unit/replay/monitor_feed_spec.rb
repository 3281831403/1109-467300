require "spec_helper"
require "bunny/replay"

module Bunny
  module Replay
    describe MonitorFeed do
      def op(seq, queue = "cabinet")
        Operation.new(kind: :get, ticket_id: "A-#{seq}", queue: queue, seq: seq, feed: "one")
      end

      it "keeps the given feed order" do
        feed = MonitorFeed.new("one", [op(1), op(2)])
        expect(feed.operations.map(&:seq)).to eq [1, 2]
      end

      it "rejects duplicate seq values" do
        expect { MonitorFeed.new("one", [op(1), op(1)]) }
          .to raise_error(ReplayError, /duplicate seq/)
      end

      it "rejects operations out of seq order" do
        expect { MonitorFeed.new("one", [op(2), op(1)]) }
          .to raise_error(ReplayError, /not ordered by seq/)
      end

      it "filters operations by explicit queue identity" do
        feed = MonitorFeed.new("one", [op(1, "cabinet"), op(2, "other")])
        expect(feed.for_queue("cabinet").map(&:queue)).to eq ["cabinet"]
      end

      it "indexes the archiver global event id separately from delivery tags" do
        tagged = Operation.new(kind: :get, ticket_id: "A", queue: "cabinet",
                               seq: 1, delivery_tag: 42, channel: 1,
                               global_event_id: "G-1", feed: "one")
        feed = MonitorFeed.new("one", [tagged])
        expect(feed.by_global_event_id["G-1"].delivery_tag).to eq 42
      end
    end
  end
end
