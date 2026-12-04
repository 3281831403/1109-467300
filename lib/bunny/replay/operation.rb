# frozen_string_literal: true

module Bunny
  module Replay
    # A single archived operation with an explicit queue identity.
    #
    # +kind+ is one of:
    # - +:get+            local basic.get retrieval ("取数")
    # - +:consumer_delivery+ local consumer push at the head ("扫头")
    # - +:requeue+        a previously delivered ticket is put back in its
    #                     original position under the original ticket
    # - +:expire+         archived head expiry removal
    # - +:dead_letter_arrival+ evidence that a ticket really arrived in the
    #                          dead-letter queue
    # - +:dead_letter_observation+ cross-feed observation of a dead letter
    #                              without local arrival evidence
    #
    # +seq+ is the reliable per-feed order. +at+ is an absolute timestamp that
    # only carries ordering guarantees inside the same feed. +global_event_id+
    # is the archiver's global operation event number, which may be reported by
    # both feeds for the same retrieval and must not be confused with the
    # per-channel +delivery_tag+.
    class Operation
      KINDS = %i[
        get
        consumer_delivery
        requeue
        expire
        dead_letter_arrival
        dead_letter_observation
      ].freeze

      attr_reader :kind, :ticket_id, :queue, :at, :seq,
                  :delivery_tag, :channel, :global_event_id, :feed, :note

      def initialize(kind:, ticket_id:, queue:, at: nil, seq:,
                     delivery_tag: nil, channel: nil,
                     global_event_id: nil, feed: nil, note: nil)
        raise ReplayError, "unknown operation kind #{kind.inspect}" unless KINDS.include?(kind)

        @kind            = kind
        @ticket_id       = ticket_id
        @queue           = queue
        @at              = at
        @seq             = seq
        @delivery_tag    = delivery_tag
        @channel         = channel
        @global_event_id = global_event_id
        @feed            = feed
        @note            = note
      end

      def local_retrieval?
        kind == :get || kind == :consumer_delivery
      end

      def head_action?
        local_retrieval? || kind == :expire
      end

      def to_h
        {
          kind: kind,
          ticket_id: ticket_id,
          queue: queue,
          at: at,
          seq: seq,
          delivery_tag: delivery_tag,
          channel: channel,
          global_event_id: global_event_id,
          feed: feed,
          note: note
        }.compact
      end
    end
  end
end
