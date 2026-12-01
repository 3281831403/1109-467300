# frozen_string_literal: true

require "set"
require "numo/narray/alt"

# Ensure the Rover types referenced by the engine are available even when the
# errata entry point is required directly (without +require "rover-df"+).
require_relative "data_frame"
require_relative "vector"

require_relative "errata/cell_ref"
require_relative "errata/exact_value"
require_relative "errata/shard"
require_relative "errata/window"
require_relative "errata/work_order"
require_relative "errata/issue"
require_relative "errata/result"
require_relative "errata/solver"
require_relative "errata/archive"
require_relative "errata/volume"

module Rover
  # Consolidated-volume errata reconciliation (合卷勘误核回原分片).
  #
  # The engine merges sample windows that reference real Rover shard cells,
  # solves a work order's seals, absolute targets and exact inter-cell
  # differences with exact arithmetic, verifies every target against the
  # declared original type, and only then writes the validated plan back to
  # the original shard frames.
  module Errata
    # Build a {ConsolidatedVolume} from a hash-friendly description and
    # reconcile the work order in one call. Accepts either keyword arguments
    # or a single spec hash carrying +:shards+, +:windows+ and +:order+ (with
    # common aliases such as +:sheets+ and +:work_order+).
    #
    # @example
    #   result = Rover::Errata.reconcile(
    #     shards: {"u64" => uint_frame, "f64" => float_frame},
    #     windows: [
    #       {id: "W1", entries: [
    #         {id: "l1", reading: ["u64", "b", 0], baseline: ["u64", "a", 0], delta: 1}
    #       ]},
    #       {id: "W2", entries: [
    #         {id: "l1", reading: ["f64", "c", 0], baseline: ["u64", "b", 0], delta: -1}
    #       ]}
    #     ],
    #     order: {
    #       sealed: [["u64", "a", 0]],
    #       corrections: [
    #         {type: :difference, left: ["u64", "b", 0], right: ["u64", "a", 0], delta: 3, window: "W1"},
    #         {type: :difference, left: ["f64", "c", 0], right: ["u64", "b", 0], delta: -1, window: "W2"}
    #       ]
    #     }
    #   )
    #   result.accepted? # => false for the 2**63+2 float case
    def self.reconcile(spec = nil, shards: nil, windows: [], order: nil, apply: false, **_extra)
      if spec.is_a?(Hash) && shards.nil? && order.nil?
        shards = spec[:shards] || spec["shards"] || spec[:tables] || spec["tables"]
        windows = spec[:windows] || spec["windows"] || spec[:sheets] || spec["sheets"] || windows
        order = spec[:order] || spec["order"] || spec[:work_order] || spec["work_order"] || spec[:wo]
        apply = spec[:apply] || apply
      end

      volume = ConsolidatedVolume.new(shards: shards, windows: windows)
      work_order = WorkOrder.coerce(order)
      result = volume.reconcile(work_order)
      result.apply! if apply && result.accepted?
      result
    end

    # Build a volume without reconciling, for callers that want to inspect
    # occurrences/archive or run several errata rounds against the same shards.
    def self.volume(shards:, windows: [])
      ConsolidatedVolume.new(shards: shards, windows: windows)
    end

    # Entry point matching the task's "勘误一起核回" wording.
    def self.reconcile_errata(spec = nil, **options)
      reconcile(spec, **options)
    end
  end

  # Top-level convenience on the Rover namespace.
  def self.reconcile_errata(spec = nil, **options)
    Errata.reconcile(spec, **options)
  end
end

# Short aliases for the main domain types.
module Rover
  module Errata
    Volume = ConsolidatedVolume
    Window = SampleWindow
    Cell = CellRef
    Order = WorkOrder
    Result = ReconciliationResult
    Conflict = Issue
    Rejection = Issue
    Engine = Reconciler
  end

  Reconciler = Errata::Reconciler
  WorkOrder = Errata::WorkOrder
  ConsolidatedVolume = Errata::ConsolidatedVolume
  SampleWindow = Errata::SampleWindow
  CellRef = Errata::CellRef
  ErrataResult = Errata::ReconciliationResult
end
