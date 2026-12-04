# frozen_string_literal: true

module RDF
  module Reconciliation
    ##
    # One merged quantity group: all active, in-scope occurrences whose exact
    # common-basis key is equal.
    #
    # The group keeps every original {Occurrence} (and therefore the original
    # RDF term, named graph and occurrence number); it never collapses the
    # evidence into a bare number.
    class ValueGroup
      attr_reader :key, :members

      def initialize(key, members)
        @key = key.is_a?(ValueKey) ? key : ValueKey.new(key)
        @members = Array(members).sort_by { |occurrence| [occurrence.graph.to_s, occurrence.id] }.freeze
        freeze
      end

      def count
        @members.size
      end
      alias_method :size, :count

      def occurrence_ids
        @members.map(&:id)
      end

      ##
      # The preserved original terms, in member order.
      #
      # @return [Array<RDF::Literal>]
      def terms
        @members.map(&:term)
      end

      ##
      # Distinct named graphs contributing to this group.
      #
      # @return [Array<String>]
      def graphs
        @members.map { |o| o.graph.to_s }.uniq.sort
      end

      ##
      # Datatype local names represented in the group.
      #
      # @return [Array<String>]
      def datatypes
        @members.map { |o| o.term.datatype.to_s.split(%r{[#/]}).last }.uniq.sort
      end

      ##
      # Counts per ingestion segment (分段汇总).
      #
      # @return [Hash<String, Integer>]
      def segment_counts
        @members.group_by { |o| o.segment || "(unsegmented)" }
                .transform_values(&:size)
                .sort.to_h
      end

      ##
      # Counts per named graph.
      #
      # @return [Hash<String, Integer>]
      def graph_counts
        @members.group_by { |o| o.graph.to_s }
                .transform_values(&:size)
                .sort.to_h
      end

      def to_h
        {
          key: @key.value.is_a?(Rational) ? @key.value.to_s : @key.value.to_s,
          key_label: @key.label,
          exact_rational: @key.value.is_a?(Rational) ? @key.value.to_s : nil,
          count: count,
          datatypes: datatypes,
          graphs: graphs,
          segment_counts: segment_counts,
          graph_counts: graph_counts,
          occurrences: @members.map(&:to_h)
        }
      end
    end

    ##
    # An occurrence that did not enter the included billing view, together with
    # the machine-readable reason and its preserved evidence.
    class ExcludedEntry
      attr_reader :occurrence, :reason, :detail, :key

      def initialize(occurrence, reason, detail: nil, key: nil)
        @occurrence = occurrence
        @reason = reason.to_sym
        @detail = detail
        @key = key
        freeze
      end

      def id
        @occurrence.id
      end

      def graph
        @occurrence.graph.to_s
      end

      def term
        @occurrence.term
      end

      def to_h
        {
          occurrence_id: @occurrence.id,
          reason: @reason.to_s,
          detail: @detail,
          graph: @occurrence.graph.to_s,
          source: @occurrence.source,
          shift: @occurrence.shift,
          segment: @occurrence.segment,
          key_label: @key&.label,
          term: {
            lexical: @occurrence.term.value.to_s,
            datatype: @occurrence.term.datatype&.to_s
          },
          status: @occurrence.status.to_s,
          revision: @occurrence.revision,
          revoked_at: @occurrence.revoked_at,
          revoke_reason: @occurrence.revoke_reason,
          revision_reason: @occurrence.revision_reason
        }
      end
    end
  end
end
