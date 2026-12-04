# frozen_string_literal: true

module RDF
  module Reconciliation
    ##
    # One immutable audit event in the occurrence ledger.
    class LedgerEvent
      TYPES = %i[submitted revoked revised].freeze

      attr_reader :seq, :event_id, :type, :occurrence_id, :at, :payload

      def initialize(type:, occurrence_id:, seq:, at: nil, event_id: nil, payload: {})
        unless TYPES.include?(type.to_sym)
          raise ArgumentError, "unknown ledger event type #{type.inspect}"
        end

        @type = type.to_sym
        @occurrence_id = occurrence_id.to_s
        @seq = seq.to_i
        @at = at
        @event_id = event_id || "#{@type}:#{@occurrence_id}:#{@seq}"
        @payload = payload
        freeze
      end

      def to_h
        {
          seq: @seq, event_id: @event_id, type: @type.to_s,
          occurrence_id: @occurrence_id, at: @at, payload: @payload
        }
      end
    end

    class DuplicateOccurrenceError < StandardError; end
    class DuplicateEventError < StandardError; end
    class UnknownOccurrenceError < StandardError; end

    ##
    # Append-only audit register of original occurrences and their lifecycle.
    #
    # The ledger is the source of truth for billing reconciliation: RDF
    # repository statements are deduplicated and physically linger after a
    # revocation, so graph scans cannot answer "which original occurrences are
    # still valid". The ledger records every submission, revocation and type
    # revision keyed by the original occurrence number.
    #
    # Events carry a logical `seq`. Bulk imports are rebuilt in `seq` order,
    # so feeding the same batch in different ingestion orders yields the same
    # state. Revocation is idempotent: repeating a revocation changes neither
    # state nor reconciliation output.
    class Ledger
      attr_reader :events

      def initialize
        @events = []
        @event_ids = {}
        @occurrences = {}
        @next_seq = 0
      end

      ##
      # Current effective occurrences keyed by occurrence id.
      #
      # @return [Hash{String => Occurrence}]
      def occurrences
        @occurrences.dup
      end

      def occurrence(id)
        @occurrences[id.to_s]
      end

      def ids
        @occurrences.keys
      end

      def current_seq
        @events.map(&:seq).max || 0
      end

      ##
      # @return [Array<Occurrence>] occurrences in the given named graph
      def by_graph(graph)
        graph_uri = RDF::URI(graph).to_s
        @occurrences.values.select { |o| o.graph.to_s == graph_uri }
      end

      ##
      # Records a new original occurrence.
      #
      # @param attrs [Hash] see {Occurrence#initialize}
      # @return [Occurrence]
      def submit(**attrs)
        id = attrs.fetch(:id).to_s
        existing = @occurrences[id]
        if existing
          return existing if same_submission?(existing, attrs)

          raise DuplicateOccurrenceError,
                "occurrence #{id} already registered with different content"
        end

        seq = attrs[:seq] || next_seq
        attrs.delete(:seq)
        occurrence = Occurrence.new(**attrs.merge(id: id, seq: seq, status: :active))
        append_event(LedgerEvent.new(
          type: :submitted, occurrence_id: id, seq: seq, at: occurrence.submitted_at,
          payload: { record: occurrence.to_h }
        ))
        @occurrences[id] = occurrence
        occurrence
      end

      ##
      # Revokes an original occurrence. Repeated calls are safe and do not
      # duplicate effects.
      #
      # @param id [String]
      # @param at [String, nil]
      # @param reason [String, nil]
      # @param event_id [String, nil]
      # @return [Array(Occurrence, Boolean)] the occurrence and whether this call changed state
      def revoke(id, at: nil, reason: nil, event_id: nil)
        occurrence = fetch!(id)
        return [occurrence, false] if occurrence.revoked?

        seq = next_seq
        updated = occurrence.with_revocation(at: at, reason: reason, seq: seq)
        append_event(LedgerEvent.new(
          type: :revoked, occurrence_id: id, seq: seq, at: at, event_id: event_id,
          payload: { reason: reason }
        ))
        @occurrences[id.to_s] = updated
        [updated, true]
      end

      ##
      # Records a type/value revision of the same original number. The revised
      # term becomes the effective term; the previous term is retained.
      #
      # @param id [String]
      # @param term [RDF::Literal] the revised real term
      # @param at [String, nil]
      # @param reason [String, nil]
      # @return [Occurrence]
      def revise(id, term:, at: nil, reason: nil)
        occurrence = fetch!(id)
        seq = next_seq
        updated = occurrence.with_revised_term(term, at: at, reason: reason, seq: seq)
        append_event(LedgerEvent.new(
          type: :revised, occurrence_id: id, seq: seq, at: at,
          payload: { datatype: term.datatype&.to_s, lexical: term.value.to_s, reason: reason }
        ))
        @occurrences[id.to_s] = updated
        updated
      end

      ##
      # Imports structured records (submissions and lifecycle events). Each
      # record is a Hash with an `"event"`/`"type"` discriminator; plain records
      # without a discriminator are treated as submissions.
      #
      # The whole event log is rebuilt in logical `seq` order, making the
      # result independent of ingestion order. Duplicate event ids are skipped
      # so retried batches stay idempotent.
      #
      # @param records [Array<Hash>]
      # @return [Array<String>] affected occurrence ids
      def import_records(records)
        records.each { |record| ingest_record(record) }
        rebuild!
        affected_ids(records)
      end

      ##
      # Applies a delta batch document (`{"changes" => [...]}` or an array of
      # records) and returns the affected occurrence ids.
      #
      # @param delta [Hash, Array<Hash>]
      # @return [Array<String>]
      def apply_delta(delta)
        records = delta.is_a?(Hash) ? delta.fetch("changes", delta.fetch("events", [])) : delta
        import_records(records)
      end

      ##
      # Frozen view of occurrence state as of a logical sequence number. Used
      # to pin published report versions to the event state at publication.
      #
      # @param seq [Integer, nil] nil means the current state
      # @return [Snapshot]
      def snapshot(seq = nil)
        if seq.nil? || seq >= current_seq
          return Snapshot.new(current_seq, @occurrences.dup, @events.dup)
        end

        events = @events.select { |e| e.seq <= seq }
        Snapshot.new(seq, fold_events(events), events)
      end

      ##
      # Rebuilds current occurrence state by replaying the full event log in
      # `seq` order.
      #
      # @return [void]
      def rebuild!
        @occurrences = fold_events(@events)
      end

      ##
      # IDs touched by a set of records (used by incremental report builds).
      #
      # @param records [Array<Hash>]
      # @return [Array<String>]
      def affected_ids(records)
        records.map { |r| r["occurrence_id"] || r[:occurrence_id] || r["id"] || r[:id] }
               .compact.map(&:to_s).uniq
      end

      private

      def next_seq
        @next_seq += 1
      end

      def append_event(event)
        if @event_ids.key?(event.event_id)
          raise DuplicateEventError, "duplicate ledger event #{event.event_id}"
        end

        @event_ids[event.event_id] = true
        @events << event
        @next_seq = [@next_seq, event.seq].max
        event
      end

      def fetch!(id)
        @occurrences[id.to_s] || raise(UnknownOccurrenceError, "unknown occurrence #{id.inspect}")
      end

      def same_submission?(existing, attrs)
        existing.source == attrs[:source].to_s &&
          existing.graph.to_s == RDF::URI(attrs[:graph]).to_s &&
          existing.subject.to_s == RDF::URI(attrs[:subject]).to_s &&
          existing.predicate.to_s == RDF::URI(attrs[:predicate]).to_s &&
          existing.term.value.to_s == attrs[:term].value.to_s &&
          existing.term.datatype&.to_s == attrs[:term].datatype&.to_s
      end

      def ingest_record(record)
        event_name = (record["event"] || record[:event] || record["type"] || record[:type] || "submitted").to_s
        record["seq"] ||= next_seq if record.is_a?(Hash) && !record.key?("seq") && !record.key?(:seq)

        case event_name
        when "submitted", "submit"
          occurrence = Occurrence.from_hash(record)
          event = LedgerEvent.new(
            type: :submitted, occurrence_id: occurrence.id, seq: occurrence.seq,
            at: occurrence.submitted_at, event_id: record["event_id"] || record[:event_id],
            payload: { record: occurrence.to_h }
          )
          append_event(event)
        when "revoked", "revoke"
          id = record["occurrence_id"] || record[:occurrence_id] || record["id"] || record[:id]
          event = LedgerEvent.new(
            type: :revoked, occurrence_id: id, seq: record["seq"] || record[:seq],
            at: record["at"] || record[:at] || record["revoked_at"] || record[:revoked_at],
            event_id: record["event_id"] || record[:event_id],
            payload: { reason: record["reason"] || record[:reason] || record["revoke_reason"] || record[:revoke_reason] }
          )
          append_event(event)
        when "revised", "revise"
          term_record = record["term"] || record[:term] || {}
          lexical = term_record["lexical"] || term_record[:lexical]
          datatype = term_record["datatype"] || term_record[:datatype] || RDF::XSD.string.to_s
          id = record["occurrence_id"] || record[:occurrence_id] || record["id"] || record[:id]
          event = LedgerEvent.new(
            type: :revised, occurrence_id: id, seq: record["seq"] || record[:seq],
            at: record["at"] || record[:at], event_id: record["event_id"] || record[:event_id],
            payload: {
              datatype: datatype.to_s, lexical: lexical.to_s,
              reason: record["reason"] || record[:reason] || record["revision_reason"] || record[:revision_reason]
            }
          )
          append_event(event)
        else
          raise ArgumentError, "unknown ledger record event #{event_name.inspect}"
        end
      rescue DuplicateEventError
        # Idempotent re-import of an already applied event batch.
      end

      def fold_events(events)
        state = {}
        events.sort_by { |e| [e.seq, e.event_id] }.each do |event|
          case event.type
          when :submitted
            next if state.key?(event.occurrence_id)

            record = event.payload[:record] || event.payload["record"]
            state[event.occurrence_id] = Occurrence.from_hash(record) if record
          when :revoked
            occurrence = state[event.occurrence_id]
            next unless occurrence&.active?

            state[event.occurrence_id] = occurrence.with_revocation(
              at: event.at, reason: event.payload[:reason], seq: event.seq
            )
          when :revised
            occurrence = state[event.occurrence_id]
            next unless occurrence

            term = RDF::Literal.new(event.payload[:lexical].to_s,
                                    datatype: RDF::URI(event.payload[:datatype]))
            state[event.occurrence_id] = occurrence.with_revised_term(
              term, at: event.at, reason: event.payload[:reason] || "type revision", seq: event.seq
            )
          end
        end
        state
      end
    end

    ##
    # Immutable as-of view of ledger state.
    class Snapshot
      attr_reader :seq, :occurrences, :events

      def initialize(seq, occurrences, events)
        @seq = seq
        @occurrences = occurrences.freeze
        @events = events.freeze
        freeze
      end

      def occurrence(id)
        @occurrences[id.to_s]
      end

      def values
        @occurrences.values
      end

      def size
        @occurrences.size
      end
    end
  end
end
