# frozen_string_literal: true

require "json"

module RDF
  module Reconciliation
    ##
    # Immutable reconciliation output for one report query.
    #
    # Holds the included value groups (billing merge result) and the excluded
    # entries (revoked / out-of-scope graph group / type-policy / unparseable),
    # plus graph and segment breakdowns, a stable fingerprint for comparing
    # ingestion orders and incremental vs full builds, and an optional
    # repository cross-check.
    class ReconciliationResult
      attr_reader :groups, :excluded, :scope_graphs, :graph_group_names,
                  :as_of_seq, :policy_name, :generated_at, :cross_check, :build_stats

      def initialize(groups:, excluded:, scope_graphs: [], graph_group_names: [],
                     as_of_seq: nil, policy_name: "default", generated_at: nil,
                     cross_check: nil, build_stats: {})
        @groups = Array(groups).sort_by(&:key).freeze
        @excluded = Array(excluded).freeze
        @scope_graphs = Array(scope_graphs).map(&:to_s).freeze
        @graph_group_names = Array(graph_group_names).freeze
        @as_of_seq = as_of_seq
        @policy_name = policy_name
        @generated_at = generated_at || Time.now.utc.iso8601
        @cross_check = cross_check
        @build_stats = build_stats.freeze

        @group_key_by_occurrence = {}
        @groups.each do |group|
          group.members.each { |occurrence| @group_key_by_occurrence[occurrence.id] = group.key }
        end
        @excluded_by_id = @excluded.each_with_object({}) { |entry, hash| hash[entry.id] = entry }
        freeze
      end

      def group_count
        @groups.size
      end

      def included_count
        @groups.sum(&:count)
      end

      def excluded_count
        @excluded.size
      end

      def occurrence_count
        included_count + excluded_count
      end

      ##
      # The included (包含) graph-group reconciliation view: value groups that
      # feed billing.
      #
      # @return [Array<ValueGroup>]
      def included_groups
        @groups
      end
      alias included_reconciliation groups

      ##
      # The excluded (排除) graph-group reconciliation view: every occurrence
      # in scope that is not billable, with its reason and original evidence.
      #
      # @return [Array<ExcludedEntry>]
      def excluded_entries
        @excluded
      end
      alias excluded_reconciliation excluded

      ##
      # Placement of an occurrence id in the included groups, or `nil`.
      #
      # @param occurrence_id [String]
      # @return [ValueKey, nil]
      def placement_key(occurrence_id)
        @group_key_by_occurrence[occurrence_id.to_s]
      end

      def group_for(occurrence_id)
        key = placement_key(occurrence_id)
        key && @groups.find { |group| group.key == key }
      end

      def excluded_for(occurrence_id)
        @excluded_by_id[occurrence_id.to_s]
      end

      ##
      # Per-named-graph segment of the result.
      #
      # @return [Hash<String, Hash>]
      def by_graph
        sections = Hash.new { |hash, graph| hash[graph] = { included: [], excluded: [] } }
        @groups.each do |group|
          group.members.each { |occurrence| sections[occurrence.graph.to_s][:included] << occurrence }
        end
        @excluded.each { |entry| sections[entry.graph][:excluded] << entry }
        sections.sort.to_h
      end

      ##
      # 分段汇总: per ingestion segment counts and value-group counts.
      #
      # @return [Hash<String, Hash>]
      def segment_summary
        segments = {}
        @groups.each do |group|
          group.members.each do |occurrence|
            segment = occurrence.segment || "(unsegmented)"
            bucket = segments[segment] ||= { included_count: 0, excluded_count: 0, groups: Hash.new(0) }
            bucket[:included_count] += 1
            bucket[:groups][group.key.label] += 1
          end
        end
        @excluded.each do |entry|
          segment = entry.occurrence.segment || "(unsegmented)"
          bucket = segments[segment] ||= { included_count: 0, excluded_count: 0, groups: Hash.new(0) }
          bucket[:excluded_count] += 1
        end
        segments.sort.to_h.transform_values do |bucket|
          bucket.merge(groups: bucket[:groups].sort.to_h)
        end
      end

      ##
      # Stable canonical fingerprint over group keys, member provenance and
      # exclusion reasons. Order of groups/members is canonicalized so results
      # from different ingestion orders or full vs incremental builds match.
      #
      # @return [String]
      def fingerprint
        payload = {
          as_of_seq: @as_of_seq,
          groups: @groups.map do |group|
            [
              group.key.value.is_a?(Rational) ? group.key.value.to_s : group.key.value.to_s,
              group.members.map { |o| [o.id, o.graph.to_s, o.term_signature, o.status.to_s, o.revision] }
            ]
          end,
          excluded: @excluded
            .map { |e| [e.id, e.reason.to_s, e.graph, e.occurrence.term_signature, e.occurrence.revision] }
            .sort
        }
        JSON.generate(payload)
      end

      ##
      # The shift-visible evidence trail for every in-scope occurrence: the
      # preserved current term, revision chain (previous terms), revocation
      # state/timestamps and provenance. This is the evidence that must move
      # together with group counts and each graph's real term when a type is
      # revised or an occurrence is revoked.
      #
      # @return [Array<Hash>]
      def evidence_trail
        occurrences = @groups.flat_map(&:members) + @excluded.map(&:occurrence)
        occurrences.sort_by { |occurrence| [occurrence.graph.to_s, occurrence.id] }.map do |occurrence|
          {
            occurrence_id: occurrence.id,
            source: occurrence.source,
            graph: occurrence.graph.to_s,
            shift: occurrence.shift,
            segment: occurrence.segment,
            status: occurrence.status.to_s,
            revision: occurrence.revision,
            current_term: {
              lexical: occurrence.term.value.to_s,
              datatype: occurrence.term.datatype ? occurrence.term.datatype.to_s : RDF::XSD.string.to_s
            },
            submitted_at: occurrence.submitted_at,
            updated_at: occurrence.updated_at,
            revoked_at: occurrence.revoked_at,
            revoke_reason: occurrence.revoke_reason,
            revision_reason: occurrence.revision_reason,
            previous_terms: occurrence.term_history.map do |term|
              { lexical: term.value.to_s,
                datatype: term.datatype ? term.datatype.to_s : RDF::XSD.string.to_s }
            end,
            makeup_of: occurrence.makeup_of
          }
        end
      end

      def to_h
        {
          generated_at: @generated_at,
          as_of_seq: @as_of_seq,
          graph_group_names: @graph_group_names,
          scope_graphs: @scope_graphs,
          policy: @policy_name,
          stats: {
            group_count: group_count,
            included_occurrences: included_count,
            excluded_occurrences: excluded_count,
            total_occurrences: occurrence_count
          },
          build_stats: @build_stats,
          groups: @groups.map(&:to_h),
          excluded: @excluded.map(&:to_h),
          evidence_trail: evidence_trail,
          segment_summary: segment_summary,
          by_graph: by_graph.transform_values do |section|
            {
              included_occurrence_ids: section[:included].map(&:id),
              excluded_occurrence_ids: section[:excluded].map(&:id),
              excluded_reasons: section[:excluded].map { |e| [e.id, e.reason.to_s] }
            }
          end,
          cross_check: @cross_check&.to_h
        }
      end

      def to_json(*args)
        JSON.generate(to_h, *args)
      end
    end
  end
end
