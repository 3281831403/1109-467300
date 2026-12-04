# frozen_string_literal: true

module RDF
  module Reconciliation
    ##
    # Keeps the physical RDF repository aligned with ledger lifecycle actions
    # that must change graph evidence.
    #
    # Revocation is deliberately NOT synced as a deletion: the raw monitoring
    # graph keeps the literal after an audit revocation, which is exactly why
    # graph presence cannot decide billing validity. A type revision, by
    # contrast, must make the graph's real original term the revised term, so
    # the old statement is removed and the revised one inserted.
    class RepositorySync
      ##
      # Ensures the occurrence's anchored statement exists in its named graph.
      #
      # @param repository [RDF::Repository]
      # @param occurrence [Occurrence]
      # @return [Boolean] true when a new statement was inserted
      def self.upsert!(repository, occurrence)
        statement = occurrence.statement
        return false if repository.has_statement?(statement)

        repository << statement
        true
      end

      ##
      # Replaces the occurrence's previous term statement with its current
      # revised statement in the same named graph.
      #
      # @param repository [RDF::Repository]
      # @param occurrence [Occurrence] the revised occurrence
      # @param previous_term [RDF::Literal] the term before revision
      # @return [void]
      def self.replace_term!(repository, occurrence, previous_term)
        old_statement = RDF::Statement.new(
          occurrence.subject, occurrence.predicate, previous_term, graph_name: occurrence.graph
        )
        repository.delete(old_statement) if repository.has_statement?(old_statement)
        upsert!(repository, occurrence)
      end

      ##
      # Loads all active occurrences into the repository (idempotent).
      #
      # @param repository [RDF::Repository]
      # @param occurrences [Array<Occurrence>]
      # @return [Integer] number of inserted statements
      def self.sync_all!(repository, occurrences)
        occurrences.count { |occurrence| upsert!(repository, occurrence) }
      end
    end
  end
end
