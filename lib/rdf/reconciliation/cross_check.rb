# frozen_string_literal: true

module RDF
  module Reconciliation
    ##
    # Reconciles the audit ledger against the physical RDF repository.
    #
    # The repository deduplicates identical quads and keeps statements after an
    # audit revocation, so a graph scan is not a billing source of truth. This
    # check makes the gap explicit:
    #
    # * `shared_statements` lists one physical statement backed by several
    #   original occurrence numbers (dual-source identical submission).
    # * `missing_in_repo` lists active occurrences whose anchored statement is
    #   absent from the repository.
    # * `repo_only` lists physical statements in scope with no ledger anchor.
    # * `revoked_still_present` lists revoked occurrences whose literal still
    #   physically exists (expected: revocation is an audit/billing action and
    #   does not rewrite the raw monitoring graph).
    class CrossCheck
      attr_reader :physical_statement_count, :matched_count,
                  :shared_statements, :missing_in_repo, :repo_only,
                  :revoked_still_present, :occurrence_count

      def initialize(repository:, occurrences:, scope_graphs:)
        @repository = repository
        @occurrences = Array(occurrences)
        @scope_graphs = Array(scope_graphs).map(&:to_s).to_set

        physical = collect_physical_statements
        @physical_statement_count = physical.size

        anchor_groups = @occurrences.group_by { |o| anchor_key(o) }
        anchor_keys = anchor_groups.keys.to_set
        physical_keys = physical.map { |stmt| statement_key(stmt) }

        @matched_count = @occurrences.count { |o| repository.has_statement?(o.statement) }
        @missing_in_repo = @occurrences.reject { |o| repository.has_statement?(o.statement) }

        @repo_only = physical.reject { |stmt| anchor_keys.include?(statement_key(stmt)) }

        @shared_statements = anchor_groups
          .select { |_key, occs| occs.size > 1 }
          .map do |key, occs|
            {
              graph: key[0],
              statement: key[1..].join(" "),
              physical_statements: physical_keys.count { |pk| pk == key },
              occurrence_ids: occs.map(&:id),
              sources: occs.map(&:source)
            }
          end

        @revoked_still_present = @occurrences
          .select(&:revoked?)
          .select { |o| repository.has_statement?(o.statement) }
          .map { |o| { occurrence_id: o.id, graph: o.graph.to_s, reason: o.revoke_reason } }

        @occurrence_count = @occurrences.size
      end

      def consistent?
        @missing_in_repo.empty? && @repo_only.empty?
      end

      def to_h
        {
          occurrence_count: @occurrence_count,
          physical_statement_count: @physical_statement_count,
          matched_occurrences: @matched_count,
          shared_statements: @shared_statements,
          missing_in_repo: @missing_in_repo.map(&:id),
          repo_only_statements: @repo_only.map { |st| st.to_s },
          revoked_still_present: @revoked_still_present
        }
      end

      private

      def collect_physical_statements
        statements = []
        @repository.each do |statement|
          graph_name = statement.graph_name ? statement.graph_name.to_s : nil
          statements << statement if graph_name && @scope_graphs.include?(graph_name)
        end
        statements
      end

      def anchor_key(occurrence)
        [
          occurrence.graph.to_s,
          occurrence.subject.to_s,
          occurrence.predicate.to_s,
          occurrence.term.datatype ? occurrence.term.datatype.to_s : RDF::XSD.string.to_s,
          occurrence.term.value.to_s,
          occurrence.term.language.to_s
        ]
      end

      def statement_key(statement)
        object = statement.object
        [
          statement.graph_name ? statement.graph_name.to_s : nil,
          statement.subject.to_s,
          statement.predicate.to_s,
          object.respond_to?(:datatype) && object.datatype ? object.datatype.to_s : (object.respond_to?(:language) ? object.language.to_s : nil),
          object.respond_to?(:value) ? object.value.to_s : object.to_s,
          object.respond_to?(:language) ? object.language.to_s : nil
        ]
      end
    end
  end
end
