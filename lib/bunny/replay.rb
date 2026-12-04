# frozen_string_literal: true

require "bunny/message_properties"

module Bunny
  # Local, network-free replay of archived Bunny delivery logs.
  # See Bunny::Replay::QueueReplay and Bunny::Replay::Reconciliation.
  module Replay
    class ReplayError < StandardError; end
  end
end

require "bunny/replay/operation"
require "bunny/replay/message_record"
require "bunny/replay/monitor_feed"
require "bunny/replay/queue_replay"
require "bunny/replay/reconciliation"
