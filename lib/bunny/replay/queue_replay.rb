# frozen_string_literal: true

require "set"

module Bunny
  module Replay
    # Replays one archived queue under the confirmed FIFO rules.
    #
    # Expiry semantics:
    # - a ticket past its deadline but still behind another ticket is marked
    #   expired yet keeps occupying the queue
    # - only a local +get+ or +consumer_delivery+ (or an archived +expire+)
    #   removes expired head tickets, in order, before any live head can be
    #   handed out
    # - requeue under the original ticket restores the original position and
    #   keeps the original deadline
    # - occupancy counts only the waiting physical queue; delivered-but-
    #   unacknowledged tickets are tracked separately and never counted
    # - a dead-letter receipt needs real arrival evidence; TTL expiry alone
    #   never proves that the ticket reached the dead-letter queue
    class QueueReplay
      attr_reader :queue, :records, :operations, :events, :transitions

      # @param queue [String, Symbol] queue identity
      # @param records [Array<MessageRecord>] real arrivals, FIFO order
      # @param operations [Array<Operation>] local operations, seq order
      def initialize(queue:, records:, operations: [])
        @queue      = queue
        @records    = records.sort_by { |record| [record.arrival_seq || Float::INFINITY, record.enqueued_at] }
        # The caller supplies the authoritative order; per-feed seq values are
        # not comparable across feeds and must never be re-sorted here.
        @operations = operations.dup
        validate_inputs!

        @tickets     = @records.each_with_object({}) { |record, acc| acc[record.ticket_id] = record }
        @physical    = []
        @delivered   = {}
        @events      = []
        @transitions = []
        @expired_removed   = {}
        @retrievals        = {}
        @requeues          = Hash.new { |hash, key| hash[key] = [] }
        @dl_arrivals       = {}
        @dl_observations   = []

        run
      end

      # Tickets physically removed by an expiry sweep at the head. Removal does
      # not by itself prove dead-letter arrival.
      def expired_removed
        @expired_removed.keys
      end

      # Tickets actually handed to a local get/consumer action, in event order.
      def retrieved_tickets
        @retrievals.keys
      end

      # Tickets with real dead-letter arrival evidence.
      def dead_letter_receipt
        @dl_arrivals.keys
      end

      # Dead-letter observations lacking local arrival evidence.
      def dead_letter_observations
        @dl_observations.dup
      end

      # Current occupancy of the waiting physical queue, expired tickets included.
      def occupancy
        @physical.size
      end

      # Tickets currently delivered without a recorded requeue. Not counted in
      # occupancy.
      def delivered_unacked
        @delivered.keys
      end

      # Snapshot against a comparable absolute clock.
      def snapshot_at(at)
        rebuild_snapshot(at) { |transition| !transition[:at].nil? && transition[:at] <= at }.merge(at: at, seq: nil)
      end

      # Snapshot against one feed's seq when absolute timestamps cannot be
      # compared.
      def snapshot_after_seq(seq)
        rebuild_snapshot(nil) { |transition| !transition[:seq].nil? && transition[:seq] <= seq }.merge(at: nil, seq: seq)
      end

      # Snapshot after the first +step+ operations in this exact replay order.
      # Used by Reconciliation where merged nodes carry more than one feed seq.
      def snapshot_after_step(step)
        rebuild_snapshot(nil) { |transition| transition[:op_index].nil? || transition[:op_index] < step }
          .merge(at: nil, seq: nil, step: step)
      end

      # Human-readable audit trail of the replay.
      def audit_lines
        @events.map do |event|
          detail = event[:detail]
          suffix = detail.empty? ? "" : " #{detail.map { |key, value| "#{key}=#{value}" }.join(" ")}"
          clock  = event[:at].nil? ? "seq=#{event[:seq]}" : "t=#{event[:at]}"
          "#{clock} #{event[:kind]} ticket=#{event[:ticket_id]}#{suffix}"
        end
      end

      private

      def validate_inputs!
        ids = @records.map(&:ticket_id)
        raise ReplayError, "duplicate ticket ids in queue #{queue.inspect}" unless ids.uniq.size == ids.size

        @records.each do |record|
          raise ReplayError, "record #{record.ticket_id.inspect} belongs to another queue" unless record.queue == queue
        end
        @operations.each do |operation|
          raise ReplayError, "operation belongs to another queue" unless operation.queue == queue
        end
      end

      def run
        @records.each do |record|
          @physical << record.ticket_id
          @transitions << { at: record.enqueued_at, seq: nil, op_index: nil, type: :enqueue,
                            ticket_id: record.ticket_id, position: @physical.size - 1 }
        end

        @operations.each_with_index { |operation, index| apply(operation, index) }
      end

      def apply(operation, op_index)
        case operation.kind
        when :expire then apply_expire(operation, op_index)
        when :requeue then apply_requeue(operation, op_index)
        when :dead_letter_arrival then apply_dead_letter_arrival(operation, op_index)
        when :dead_letter_observation then apply_dead_letter_observation(operation, op_index)
        else
          apply_retrieval(operation, op_index) if operation.local_retrieval?
        end
      end

      def apply_expire(operation, op_index)
        flush_expired_heads(operation, op_index)
        return if @expired_removed.key?(operation.ticket_id)

        ticket = fetch_ticket(operation.ticket_id)
        unless @physical.first == ticket.ticket_id
          raise ReplayError, "archived expiry of #{ticket.ticket_id.inspect} is not at the queue head"
        end
        unless ticket.expired?(clock_of(operation))
          raise ReplayError, "archived expiry of #{ticket.ticket_id.inspect} precedes its deadline #{ticket.deadline.inspect}"
        end

        remove_head(operation, op_index, :expiry_removal, expired: true)
      end

      def apply_retrieval(operation, op_index)
        flush_expired_heads(operation, op_index)
        if @physical.empty?
          if operation.ticket_id
            raise ReplayError, "retrieval log names #{operation.ticket_id.inspect} but the queue is empty at seq=#{operation.seq}"
          end

          @events << event_for(operation, :empty_get, {})
          return
        end

        head_id = @physical.first
        if operation.ticket_id && operation.ticket_id != head_id
          raise ReplayError, "retrieval log names #{operation.ticket_id.inspect} but FIFO head is #{head_id.inspect}"
        end

        position = @physical.index(head_id)
        @physical.shift
        @delivered[head_id] = { delivery_tag: operation.delivery_tag,
                                channel: operation.channel, position: position, since: operation }
        @retrievals[head_id] = event_for(operation, :retrieval, delivery_tag: operation.delivery_tag,
                                         channel: operation.channel, redelivered: @requeues.key?(head_id))
        @transitions << transition_for(operation, op_index, :remove, head_id, reason: :retrieval)
      end

      def apply_requeue(operation, op_index)
        ticket = fetch_ticket(operation.ticket_id)
        delivery = @delivered.delete(ticket.ticket_id)
        if delivery.nil?
          raise ReplayError, "requeue of #{ticket.ticket_id.inspect} without an outstanding delivery"
        end

        position = [delivery[:position], @physical.size].min
        @physical.insert(position, ticket.ticket_id)
        @requeues[ticket.ticket_id] << event_for(operation, :requeue, position: position,
                                                 deadline_kept: ticket.deadline)
        @transitions << transition_for(operation, op_index, :requeue, ticket.ticket_id, position: position)
      end

      def apply_dead_letter_arrival(operation, op_index)
        ticket = fetch_ticket(operation.ticket_id)
        # Unacked deliveries are already physically removed from the cabinet;
        # only a ticket still waiting in the queue makes the evidence premature.
        if @physical.include?(ticket.ticket_id)
          raise ReplayError, "dead-letter arrival of #{ticket.ticket_id.inspect} precedes its physical removal"
        end

        @dl_arrivals[ticket.ticket_id] ||= event_for(operation, :dead_letter_arrival,
                                                     global_event_id: operation.global_event_id)
        @transitions << transition_for(operation, op_index, :dead_letter, ticket.ticket_id)
      end

      def apply_dead_letter_observation(operation, op_index)
        @dl_observations << event_for(operation, :dead_letter_observation,
                                      global_event_id: operation.global_event_id)
        @transitions << transition_for(operation, op_index, :observe, operation.ticket_id)
      end

      # Deterministic head sweep: every head ticket whose deadline has passed
      # is removed before the local head action proceeds. The <= boundary
      # makes same-timestamp expiry independent of input arrival order.
      def flush_expired_heads(operation, op_index)
        while (ticket_id = @physical.first) && @tickets.fetch(ticket_id).expired?(clock_of(operation))
          remove_head(operation, op_index, :expiry_removal, swept_before: operation.kind)
        end
      end

      def remove_head(operation, op_index, kind, detail)
        ticket_id = @physical.shift
        event = event_for(operation, kind, detail, ticket_id)
        @expired_removed[ticket_id] ||= event
        @transitions << transition_for(operation, op_index, :remove, ticket_id, reason: :expiry)
        event
      end

      def fetch_ticket(ticket_id)
        @tickets.fetch(ticket_id) do
          raise ReplayError, "unknown ticket #{ticket_id.inspect} in queue #{queue.inspect}"
        end
      end

      def clock_of(operation)
        operation.at
      end

      def event_for(operation, kind, detail = {}, ticket_id = operation.ticket_id)
        event = { at: operation.at, seq: operation.seq, kind: kind,
                  ticket_id: ticket_id, queue: queue,
                  feed: operation.feed, detail: detail.compact }
        @events << event
        event
      end

      def transition_for(operation, op_index, type, ticket_id, extra = {})
        { at: operation.at, seq: operation.seq, op_index: op_index, type: type,
          ticket_id: ticket_id, position: @physical.index(ticket_id) }.merge(extra)
      end

      def rebuild_snapshot(clock)
        physical = []
        delivered = {}
        selected = @transitions.select { |transition| yield(transition) }

        selected.each do |transition|
          case transition[:type]
          when :enqueue then physical << transition[:ticket_id]
          when :remove
            physical.delete(transition[:ticket_id])
            delivered[transition[:ticket_id]] = true if transition[:reason] == :retrieval
          when :requeue
            delivered.delete(transition[:ticket_id])
            physical.insert([transition[:position], physical.size].min, transition[:ticket_id])
          end
        end

        entries = physical.map do |ticket_id|
          record = @tickets.fetch(ticket_id)
          status = clock.nil? ? :unknown_clock : (record.expired?(clock) ? :expired_occupying : :alive)
          { ticket_id: ticket_id, status: status, deadline: record.deadline }
        end

        {
          queue: queue,
          physical: entries,
          occupancy: entries.size,
          expired_occupying: entries.count { |entry| entry[:status] == :expired_occupying },
          delivered_unacked: delivered.keys
        }
      end
    end
  end
end
