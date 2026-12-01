# frozen_string_literal: true

require_relative "issue"

module Rover
  module Errata
    # Outcome of reconciling one {WorkOrder} against a {ConsolidatedVolume}.
    #
    # * +accepted+ - every directive holds exactly, every target is
    #   representable in its cell's declared type; {#apply!} writes the plan.
    # * +rejected+ - at least one hard conflict; no shard was modified.
    #   {#issues} lists windows, cells and reasons.
    # * +pending+  - an under-anchored segment has several legal original
    #   values; human verification is required and nothing is written.
    class ReconciliationResult
      STATUSES = [:accepted, :rejected, :pending].freeze

      attr_reader :status, :volume, :order, :issues, :segments, :writes, :assignments, :started_at

      def initialize(status:, volume:, order:, issues: [], segments: [], writes: [], assignments: {}, started_at: Time.now)
        unless STATUSES.include?(status)
          raise ArgumentError, "Unknown status #{status.inspect}"
        end
        @status = status
        @volume = volume
        @order = order
        @issues = issues
        @segments = segments
        @writes = writes
        @assignments = assignments # CellRef => Rational solved value
        @started_at = started_at
        @applied = false
      end

      def accepted?
        @status == :accepted
      end

      def rejected?
        @status == :rejected
      end

      def pending?
        @status == :pending
      end

      def signable?
        accepted?
      end

      def ok?
        accepted?
      end

      alias success? accepted?

      # Aliases used by callers that think in terms of conflicts/errors.
      def conflicts
        @issues
      end
      alias rejections issues
      alias errors issues

      def applied?
        @applied
      end

      # The write-back plan as a +{CellRef => exact Rational}+ hash containing
      # only cells whose value actually changes.
      def plan
        @writes.each_with_object({}) { |write, hash| hash[write.ref] = write.value }
      end

      # Apply the validated plan to the real shard frames. This is only possible
      # for an accepted result; reconciliation itself never mutates shards.
      def apply!
        unless accepted?
          raise Error, "Cannot apply a #{@status} reconciliation; resolve #{@issues.size} issue(s) first"
        end
        @writes.each do |write|
          shard = @volume.shard(write.ref.shard)
          shard.write_exact!(write.ref, write.value)
        end
        @applied = true
        self
      end

      # Recompute every sample window difference from the reopened shard cells
      # and compare against the approved directives.
      def verify!
        @volume.verify_result(self)
      end

      def to_h
        {
          status: @status,
          order_id: @order&.id,
          issues: @issues.map(&:to_h),
          pending_segments: @segments.map(&:to_h),
          writes: @writes.map(&:to_h)
        }
      end

      def inspect
        "#<Rover::Errata::ReconciliationResult #{@status} issues=#{@issues.size} pending=#{@segments.size} writes=#{@writes.size}>"
      end
    end
  end
end
