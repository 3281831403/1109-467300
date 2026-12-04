# frozen_string_literal: true

module RDF
  module Reconciliation
    ##
    # Builds reconciliation results from a ledger snapshot, a graph registry
    # and a selection policy.
    #
    # Grouping uses {ValueKey} exact common-basis keys instead of
    # `RDF::Literal` ordinary comparison. The ledger occurrence (with its
    # original term, graph and occurrence number) is the unit of reconciliation;
    # physical RDF statement counts are only used by {CrossCheck}.
    class Reconciler
      def initialize(registry: GraphRegistry.new, policy: SelectionPolicy.default)
        @registry = registry
        @policy = policy
      end

      attr_reader :registry, :policy

      ##
      # Full reconciliation over a ledger or snapshot.
      #
      # @param ledger_or_snapshot [Ledger, Snapshot]
      # @param graph_groups [Array<String>, nil] named graph groups in scope
      # @param graphs [Array<String>, nil] explicit graph URIs (added to scope)
      # @param policy [SelectionPolicy, nil] override the default policy
      # @param as_of [Integer, nil] logical sequence for ledger snapshots
      # @param repository [RDF::Repository, nil] when given, attach a cross-check
      # @return [ReconciliationResult]
      def reconcile(ledger_or_snapshot, graph_groups: nil, graphs: nil,
                    policy: nil, as_of: nil, repository: nil)
        snapshot = resolve_snapshot(ledger_or_snapshot, as_of)
        active_policy = policy || @policy
        scope = resolve_scope(graph_groups, graphs)
        classification = ->(graph) { @registry.classification_for(graph) }

        partition = partition(snapshot.values, scope, classification, active_policy)

        cross_check =
          if repository
            CrossCheck.new(repository: repository, occurrences: snapshot.values,
                           scope_graphs: scope)
          end

        ReconciliationResult.new(
          groups: partition[:groups],
          excluded: partition[:excluded],
          scope_graphs: scope.to_a.sort,
          graph_group_names: Array(graph_groups).map(&:to_s),
          as_of_seq: snapshot.respond_to?(:seq) ? snapshot.seq : nil,
          policy_name: policy ? "custom" : policy_name_for(active_policy),
          cross_check: cross_check,
          build_stats: { mode: :full, occurrences_considered: snapshot.size,
                         repository_statements_scanned: cross_check&.physical_statement_count || 0 }
        )
      end

      ##
      # Incremental reconciliation for a new report version.
      #
      # Starts from the previous frozen result's partition and recomputes only
      # the changed occurrence ids. Group membership for untouched occurrences
      # is reused; no graph or statement rescan is performed. The returned
      # result is structurally equal to a full `reconcile` over the current
      # snapshot (verified by `fingerprint` in the scenario suite).
      #
      # @param previous [ReconciliationResult]
      # @param changed_ids [Array<String>] occurrence ids touched by the delta
      # @param snapshot [Snapshot] current ledger snapshot
      # @param graph_groups [Array<String>, nil]
      # @param graphs [Array<String>, nil]
      # @param policy [SelectionPolicy, nil]
      # @param repository [RDF::Repository, nil] optional cross-check of the new state
      # @return [ReconciliationResult]
      def reconcile_delta(previous:, changed_ids:, snapshot:, graph_groups: nil,
                          graphs: nil, policy: nil, repository: nil)
        active_policy = policy || @policy
        scope = resolve_scope(graph_groups, graphs)
        classification = ->(graph) { @registry.classification_for(graph) }
        changed = Array(changed_ids).map(&:to_s).uniq
        changed_set = changed.to_set

        member_map = {}
        previous.groups.each do |group|
          survivors = group.members.reject { |o| changed_set.include?(o.id) }
          member_map[group.key] = survivors unless survivors.empty?
        end
        excluded = previous.excluded.reject { |entry| changed_set.include?(entry.id) }

        changed_occurrences = changed.map { |id| snapshot.occurrence(id) }.compact
        changed_partition = partition(changed_occurrences, scope, classification, active_policy)

        changed_partition[:groups].each do |group|
          member_map[group.key] ||= []
          member_map[group.key].concat(group.members)
        end
        excluded.concat(changed_partition[:excluded])

        groups = member_map.map { |key, members| ValueGroup.new(key, members) }
        excluded = excluded.sort_by { |entry| [entry.graph, entry.id] }

        cross_check =
          if repository
            CrossCheck.new(repository: repository, occurrences: snapshot.values,
                           scope_graphs: scope)
          end

        ReconciliationResult.new(
          groups: groups,
          excluded: excluded,
          scope_graphs: scope.to_a.sort,
          graph_group_names: Array(graph_groups).map(&:to_s),
          as_of_seq: snapshot.seq,
          policy_name: policy ? "custom" : policy_name_for(active_policy),
          cross_check: cross_check,
          build_stats: {
            mode: :incremental,
            occurrences_considered: changed.size,
            changed_occurrence_ids: changed.sort,
            untouched_groups_reused: previous.group_count,
            repository_statements_scanned: 0
          }
        )
      end

      ##
      # Partitions occurrences in scope into included {ValueGroup}s and
      # {ExcludedEntry}s.
      #
      # @param occurrences [Array<Occurrence>]
      # @param scope [Set<String>]
      # @param classification [#call] graph -> classification symbol
      # @param policy [SelectionPolicy]
      # @return [Hash] `:groups` and `:excluded`
      def partition(occurrences, scope, classification, policy)
        buckets = Hash.new { |hash, key| hash[key] = [] }
        excluded = []

        occurrences.each do |occurrence|
          graph_key = occurrence.graph.to_s
          next unless scope.include?(graph_key)

          reason = policy.exclusion_reason(occurrence, classification.call(graph_key))
          if reason
            key = safe_key(occurrence)
            excluded << ExcludedEntry.new(occurrence, reason, key: key)
          else
            key = ValueKey.for_term(occurrence.term)
            buckets[key] << occurrence
          end
        end

        groups = buckets.map { |key, members| ValueGroup.new(key, members) }
        excluded.sort_by! { |entry| [entry.graph, entry.id] }
        { groups: groups, excluded: excluded }
      end

      private

      def resolve_snapshot(ledger_or_snapshot, as_of)
        if ledger_or_snapshot.respond_to?(:snapshot)
          ledger_or_snapshot.snapshot(as_of)
        else
          ledger_or_snapshot
        end
      end

      def resolve_scope(graph_groups, graphs)
        scope = @registry.graph_scope(graph_groups) if graph_groups
        scope ||= Set.new
        Array(graphs).each { |graph| scope.add(RDF::URI(graph).to_s) }
        scope
      end

      def safe_key(occurrence)
        ValueKey.for_term(occurrence.term)
      rescue UnsupportedQuantityType, InvalidQuantityLexical
        nil
      end

      def policy_name_for(policy)
        policy.allowed_local_names ? "fixed_point" : "exact_common_basis"
      end
    end
  end
end
