# frozen_string_literal: true

require "json"

module RDF
  module Reconciliation
    ##
    # One audited original occurrence (原发生号) of a site reading.
    #
    # An occurrence is the audit identity behind an RDF statement. Several
    # occurrences may share the exact same `(subject, predicate, term, graph)`
    # statement when multiple sources submit identical readings; the RDF
    # repository stores that statement once while the audit ledger keeps one
    # `Occurrence` per original occurrence number.
    #
    # Occurrences are immutable value objects. A type/value revision of the
    # same original number produces a new `Occurrence` with `revision`
    # incremented and the previous term retained in `term_history`; revocation
    # produces a revoked copy. Report snapshots therefore keep the exact term
    # that was visible when the report was published.
    class Occurrence
      STATUSES = %i[active revoked].freeze

      ##
      # @return [String] original occurrence number (原发生号)
      attr_reader :id

      ##
      # @return [String] submitting source/site identifier
      attr_reader :source

      ##
      # @return [RDF::URI] named graph holding (or originally holding) the statement
      attr_reader :graph

      ##
      # @return [RDF::Resource] statement subject
      attr_reader :subject

      ##
      # @return [RDF::URI] statement predicate
      attr_reader :predicate

      ##
      # @return [RDF::Literal] the real original RDF term, with its datatype and lexical form
      attr_reader :term

      ##
      # @return [Symbol] `:active` or `:revoked`
      attr_reader :status

      ##
      # @return [Integer] revision number of this occurrence (0 = first submission)
      attr_reader :revision

      ##
      # @return [Integer] logical event sequence used for as-of snapshots
      attr_reader :seq

      attr_reader :submitted_at, :updated_at, :revoked_at, :revoke_reason, :revision_reason
      attr_reader :shift, :segment, :batch_id, :makeup_of
      attr_reader :term_history
      attr_reader :metadata

      def initialize(id:, source:, graph:, subject:, predicate:, term:,
                     status: :active, revision: 0, seq: 0,
                     submitted_at: nil, updated_at: nil,
                     revoked_at: nil, revoke_reason: nil,
                     revision_reason: nil, term_history: [],
                     shift: nil, segment: nil, batch_id: nil, makeup_of: nil,
                     metadata: {})
        raise ArgumentError, "occurrence id is required" if id.nil? || id.to_s.empty?
        raise ArgumentError, "term must be an RDF::Literal, got #{term.class}" unless term.is_a?(RDF::Literal)

        @id = id.to_s
        @source = source.to_s
        @graph = RDF::URI(graph)
        @subject = RDF::URI(subject)
        @predicate = RDF::URI(predicate)
        @term = term
        @status = status.to_sym
        @revision = revision.to_i
        @seq = seq.to_i
        @submitted_at = submitted_at
        @updated_at = updated_at || submitted_at
        @revoked_at = revoked_at
        @revoke_reason = revoke_reason
        @revision_reason = revision_reason
        @term_history = term_history.dup.freeze
        @shift = shift
        @segment = segment
        @batch_id = batch_id
        @makeup_of = makeup_of
        @metadata = metadata.dup.freeze
        freeze
      end

      def active?
        @status == :active
      end

      def revoked?
        @status == :revoked
      end

      ##
      # The RDF statement this occurrence anchors in its named graph.
      #
      # @return [RDF::Statement]
      def statement
        RDF::Statement.new(@subject, @predicate, @term, graph_name: @graph)
      end

      ##
      # Identity of the triple without the graph component. Two occurrences
      # with the same triple key in the same graph submit the same RDF
      # statement and collapse to one repository declaration.
      #
      # @return [Array(String, String, String, String, String)]
      def triple_key
        [
          @subject.to_s,
          @predicate.to_s,
          @term.datatype ? @term.datatype.to_s : RDF::XSD.string.to_s,
          @term.value.to_s,
          @term.language.to_s
        ].freeze
      end

      ##
      # Canonical fingerprint of the preserved term (datatype + lexical).
      #
      # @return [String]
      def term_signature
        "#{@term.datatype ? @term.datatype.to_s : RDF::XSD.string.to_s}#{@term.value}"
      end

      ##
      # Returns a revoked copy of this occurrence. The original term and all
      # provenance fields are preserved.
      #
      # @param at [String, nil]
      # @param reason [String, nil]
      # @param seq [Integer]
      # @return [Occurrence]
      def with_revocation(at: nil, reason: nil, seq: @seq)
        self.class.new(
          id: @id, source: @source, graph: @graph, subject: @subject,
          predicate: @predicate, term: @term, status: :revoked,
          revision: @revision, seq: seq, submitted_at: @submitted_at,
          updated_at: at || @updated_at, revoked_at: at || Time.now.utc.iso8601,
          revoke_reason: reason || @revoke_reason, revision_reason: @revision_reason,
          term_history: @term_history, shift: @shift, segment: @segment,
          batch_id: @batch_id, makeup_of: @makeup_of, metadata: @metadata
        )
      end

      ##
      # Returns a revised copy carrying the new real term. The previous term
      # is appended to `term_history` so published old versions stay
      # reproducible.
      #
      # @param new_term [RDF::Literal]
      # @param at [String, nil]
      # @param reason [String, nil]
      # @param seq [Integer]
      # @return [Occurrence]
      def with_revised_term(new_term, at: nil, reason: nil, seq: @seq)
        self.class.new(
          id: @id, source: @source, graph: @graph, subject: @subject,
          predicate: @predicate, term: new_term, status: @status,
          revision: @revision + 1, seq: seq, submitted_at: @submitted_at,
          updated_at: at || Time.now.utc.iso8601, revoked_at: @revoked_at,
          revoke_reason: @revoke_reason, revision_reason: reason || @revision_reason,
          term_history: @term_history + [@term], shift: @shift, segment: @segment,
          batch_id: @batch_id, makeup_of: @makeup_of, metadata: @metadata
        )
      end

      def ==(other)
        other.is_a?(Occurrence) && other.id == @id && other.seq == @seq &&
          other.status == @status && other.term_signature == term_signature
      end
      alias eql? ==

      def hash
        [@id, @seq, @status, term_signature].hash
      end

      def to_h
        {
          occurrence_id: @id,
          source: @source,
          graph: @graph.to_s,
          subject: @subject.to_s,
          predicate: @predicate.to_s,
          term: {
            lexical: @term.value.to_s,
            datatype: @term.datatype ? @term.datatype.to_s : RDF::XSD.string.to_s
          },
          status: @status.to_s,
          revision: @revision,
          seq: @seq,
          submitted_at: @submitted_at,
          updated_at: @updated_at,
          revoked_at: @revoked_at,
          revoke_reason: @revoke_reason,
          revision_reason: @revision_reason,
          previous_terms: @term_history.map { |t| { lexical: t.value.to_s, datatype: t.datatype&.to_s } },
          shift: @shift,
          segment: @segment,
          batch_id: @batch_id,
          makeup_of: @makeup_of,
          metadata: @metadata
        }
      end

      def to_json(*args)
        JSON.generate(to_h, *args)
      end

      def inspect
        "#<#{self.class} #{@id} #{@status} #{@term.inspect} graph=#{@graph}>"
      end

      ##
      # Builds an occurrence from a JSONL/JSON record. Terms are reconstructed
      # as the exact RDF literal class for their datatype so the real original
      # term (including arbitrary precision and binary doubles) is retained.
      #
      # @param record [Hash]
      # @return [Occurrence]
      def self.from_hash(record)
        record = deep_stringify_keys(record)
        term_record = record["term"] || {}
        lexical = term_record["lexical"] || record["value"]
        datatype = term_record["datatype"] || record["datatype"] || RDF::XSD.string.to_s
        term = RDF::Literal.new(lexical.to_s, datatype: RDF::URI(datatype))

        new(
          id: record["occurrence_id"] || record["id"],
          source: record["source"],
          graph: record["graph"],
          subject: record["subject"],
          predicate: record["predicate"],
          term: term,
          status: record.fetch("status", "active"),
          revision: record.fetch("revision", 0),
          seq: record.fetch("seq", 0),
          submitted_at: record["submitted_at"] || record["at"],
          updated_at: record["updated_at"] || record["at"],
          revoked_at: record["revoked_at"],
          revoke_reason: record["revoke_reason"] || record["reason"],
          revision_reason: record["revision_reason"],
          shift: record["shift"],
          segment: record["segment"],
          batch_id: record["batch_id"],
          makeup_of: record["makeup_of"],
          metadata: (record["metadata"] || {})
        )
      end

      def self.deep_stringify_keys(value)
        case value
        when Hash
          value.each_with_object({}) { |(key, val), hash| hash[key.to_s] = deep_stringify_keys(val) }
        when Array
          value.map { |item| deep_stringify_keys(item) }
        else
          value
        end
      end
    end
  end
end
