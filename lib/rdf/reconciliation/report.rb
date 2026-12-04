# frozen_string_literal: true

module RDF
  module Reconciliation
    ##
    # An immutable published reconciliation report version.
    #
    # A report pins the graph groups it queries, the selection policy and the
    # ledger sequence state at publication. Its {ReconciliationResult} is a
    # frozen value, so later revocations/revisions produce a new version while
    # already published reports keep their original numbers, groups and terms
    # ("旧值不动").
    class Report
      attr_reader :id, :version, :parent_id, :published_at, :graph_groups,
                  :policy, :as_of_seq, :result, :note, :kind, :delta_summary

      def initialize(id:, result:, graph_groups:, policy: SelectionPolicy.default,
                     version: 1, parent_id: nil, published_at: nil, note: nil,
                     kind: :full, delta_summary: nil, as_of_seq: nil)
        @id = id.to_s
        @version = version.to_i
        @parent_id = parent_id
        @published_at = published_at || Time.now.utc.iso8601
        @graph_groups = Array(graph_groups).map(&:to_s).freeze
        @policy = policy
        @as_of_seq = as_of_seq || result.as_of_seq
        @result = result
        @note = note
        @kind = kind
        @delta_summary = delta_summary
        freeze
      end

      def included
        @result.included_groups
      end

      def excluded
        @result.excluded_entries
      end

      def fingerprint
        @result.fingerprint
      end

      def to_h
        {
          id: @id,
          version: @version,
          parent_id: @parent_id,
          published_at: @published_at,
          graph_groups: @graph_groups,
          policy: @policy.allowed_local_names ? "fixed_point" : "exact_common_basis",
          as_of_seq: @as_of_seq,
          kind: @kind.to_s,
          note: @note,
          delta_summary: @delta_summary,
          result: @result.to_h
        }
      end

      def to_json(*args)
        JSON.generate(to_h, *args)
      end
    end

    ##
    # Publishes and retains report versions against a {Ledger} and
    # {Reconciler}. Supports full publication of a frozen old version and
    # incremental new versions built from a delta batch without rescanning all
    # graphs.
    class ReportService
      attr_reader :ledger, :reconciler, :registry, :repository, :reports

      def initialize(ledger:, reconciler: nil, registry: nil, repository: nil)
        @ledger = ledger
        @registry = registry || GraphRegistry.new
        @reconciler = reconciler || Reconciler.new(registry: @registry)
        @repository = repository
        @reports = {}
        @latest = {}
        @versions_by_id = Hash.new(0)
      end

      ##
      # Publishes a full report version from the ledger state at `as_of`.
      #
      # @param id [String] report identifier (a new version reuses the family id)
      # @param graph_groups [Array<String>] graph group names queried by this report
      # @param policy [SelectionPolicy]
      # @param as_of [Integer, nil]
      # @param parent_id [String, nil]
      # @return [Report]
      def publish(id:, graph_groups:, policy: SelectionPolicy.default, as_of: nil,
                  parent_id: nil, note: nil, repository: @repository)
        snapshot = @ledger.snapshot(as_of)
        result = @reconciler.reconcile(
          snapshot, graph_groups: graph_groups, policy: policy, repository: repository
        )
        version = next_version_number(id)
        report = Report.new(
          id: id, version: version, parent_id: parent_id, graph_groups: graph_groups,
          policy: policy, as_of_seq: snapshot.seq, result: result, note: note, kind: :full
        )
        store(report)
        report
      end

      ##
      # Applies a delta batch to the ledger and publishes the next version using
      # incremental partition reuse.
      #
      # @param id [String] report family id
      # @param parent [String, Report] parent report (defaults to latest for `id`)
      # @param delta [Hash, Array<Hash>] delta batch document/records
      # @param graph_groups [Array<String>]
      # @param policy [SelectionPolicy]
      # @return [Report]
      def publish_delta(id:, delta:, graph_groups:, parent: nil,
                        policy: SelectionPolicy.default, note: nil,
                        repository: @repository)
        parent_report = resolve_parent(id, parent)
        changed_ids = @ledger.apply_delta(delta)
        snapshot = @ledger.snapshot
        result = @reconciler.reconcile_delta(
          previous: parent_report.result, changed_ids: changed_ids, snapshot: snapshot,
          graph_groups: graph_groups, policy: policy, repository: repository
        )
        version = next_version_number(id)
        report = Report.new(
          id: id, version: version, parent_id: parent_report.id, graph_groups: graph_groups,
          policy: policy, as_of_seq: snapshot.seq, result: result, note: note, kind: :incremental,
          delta_summary: { changed_occurrence_ids: changed_ids.sort,
                           incremental_touched: result.build_stats[:occurrences_considered] }
        )
        store(report)
        report
      end

      def report(id, version: nil)
        return @reports["#{id}@v#{version}"] if version

        @latest[id.to_s] || @reports[id.to_s] ||
          raise(UnknownReportError, "unknown report #{id.inspect}")
      end

      def version(id, number)
        @reports["#{id}@v#{number}"] || raise(UnknownReportError, "unknown report #{id} v#{number}")
      end

      def latest(id)
        @latest[id.to_s] || raise(UnknownReportError, "no report family #{id.inspect}")
      end

      def all
        @reports.values.uniq.sort_by { |r| [r.id, r.version] }
      end

      private

      def store(report)
        @reports["#{report.id}@v#{report.version}"] = report
        @latest[report.id] = report
        report
      end

      def next_version_number(id)
        @versions_by_id[id.to_s] += 1
      end

      def resolve_parent(id, parent)
        return parent if parent.is_a?(Report)
        return report(parent) if parent

        latest(id)
      end
    end

    class UnknownReportError < StandardError; end
  end
end
