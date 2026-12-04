# frozen_string_literal: true

module Bunny
  module Replay
    # One real arrival ("真来件") in the archived queue.
    #
    # Two arrivals with identical bodies are still separate tickets: identity is
    # the ticket id, never the body. Expiry is the earlier of the message's own
    # +expiration+ property and the queue's lifetime, both measured from the
    # original enqueue time. A ticket requeued under its original id keeps that
    # original deadline; re-enqueue never restarts the clock.
    class MessageRecord
      attr_reader :ticket_id, :queue, :body, :enqueued_at,
                  :queue_ttl, :arrival_seq

      # @param ticket_id [Object] unique identity of this arrival
      # @param queue [String, Symbol] queue identity
      # @param properties [Hash, Bunny::MessageProperties] archived basic properties
      # @param body [Object] archived payload
      # @param enqueued_at [Numeric, Time] original enqueue time
      # @param queue_ttl [Numeric] queue lifetime in the same unit as the
      #   message +expiration+ (milliseconds for Time clocks)
      # @param arrival_seq [Integer] arrival order in the queue
      def initialize(ticket_id:, queue:, properties: {}, body: nil,
                     enqueued_at:, queue_ttl: nil, arrival_seq: nil)
        @ticket_id   = ticket_id
        @queue       = queue
        @body        = body
        @enqueued_at = enqueued_at
        @queue_ttl   = queue_ttl
        @arrival_seq = arrival_seq
        @properties  =
          if properties.is_a?(Bunny::MessageProperties)
            properties
          else
            Bunny::MessageProperties.new(properties || {})
          end
      end

      # @return [Bunny::MessageProperties] archived properties
      attr_reader :properties

      # @return [Integer, nil] message TTL in milliseconds, per AMQP expiration
      def message_ttl
        raw = properties.expiration
        return nil if raw.nil?

        Integer(raw)
      rescue ArgumentError
        raise ReplayError, "ticket #{ticket_id.inspect} has a non-numeric expiration #{raw.inspect}"
      end

      # @return [Numeric, nil] earliest deadline, nil when nothing limits the ticket
      def deadline
        @deadline ||= self.class.deadline_for(@enqueued_at, message_ttl, @queue_ttl)
      end

      # Boundary rule: at the deadline instant the ticket is already expired,
      # so an expiry and a retrieval sharing one timestamp never depend on
      # input arrival order. A nil clock cannot prove expiry, which matters
      # for cross-feed operations whose absolute time is not comparable.
      def expired?(at)
        return false if at.nil? || deadline.nil?

        deadline <= at
      end

      def to_h
        {
          ticket_id: ticket_id,
          queue: queue,
          body: body,
          enqueued_at: enqueued_at,
          queue_ttl: queue_ttl,
          deadline: deadline,
          properties: properties.to_hash
        }
      end

      # Computes the effective deadline from the original enqueue time, taking
      # the earlier of the message TTL and the queue TTL.
      def self.deadline_for(enqueued_at, message_ttl, queue_ttl)
        ttl = [message_ttl, queue_ttl].compact.min
        return nil if ttl.nil?

        if enqueued_at.is_a?(Time)
          enqueued_at + (ttl / 1000.0)
        else
          enqueued_at + ttl
        end
      end
    end
  end
end
