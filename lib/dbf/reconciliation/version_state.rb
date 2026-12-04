# frozen_string_literal: true

module DBF
  module Reconciliation
    # Mutable state of one reconciliation version. It holds the postings that
    # make up the current detail and the exact group totals they sum to, so a
    # correction can reverse the old posting and apply the new one in the same
    # version even when the currency, product, or reported/empty status moved.
    class VersionState
      attr_reader :version, :postings, :groups

      def initialize(version)
        @version = version
        @postings = []
        @groups = Hash.new { |hash, key| hash[key] = empty_totals(key) }
        @segment_refs = Hash.new(0)
      end

      # @param posting [DBF::Reconciliation::Posting]
      def apply(posting)
        @postings << posting
        track_segment(posting.source, 1)
        adjust(posting.group_key, posting.amount, posting.reported ? 1 : 0, posting.reported ? 0 : 1)
      end

      # Cancels one previously applied posting, subtracting exactly what it
      # contributed from the same group and releasing its DBF segment.
      #
      # @param posting [DBF::Reconciliation::Posting]
      def reverse(posting)
        @postings.delete(posting)
        track_segment(posting.source, -1)
        adjust(posting.group_key, negated(posting.amount), posting.reported ? -1 : 0, posting.reported ? 0 : -1)
      end

      # DBF segments currently backing this version, each counted as many
      # times as it has live postings. Same-day catch-up re-reads only these.
      #
      # @return [Array<DBF::Reconciliation::Segment>]
      def segments
        @segment_refs.keys
      end

      # @return [DBF::Reconciliation::VersionView]
      def to_view(published:)
        VersionView.new(@version, sorted_groups, @postings.dup, segments, published)
      end

      private

      def empty_totals(key)
        GroupTotals.new(key.currency, key.product, Rational(0, 1), 0, 0)
      end

      def track_segment(source, delta)
        return unless source

        segment = source.segment
        @segment_refs[segment] += delta
        @segment_refs.delete(segment) if @segment_refs[segment].zero?
      end

      def adjust(key, amount_delta, reported_delta, missing_delta)
        current = @groups[key]
        @groups[key] = GroupTotals.new(
          current.currency,
          current.product,
          current.amount + (amount_delta || 0),
          current.reported_count + reported_delta,
          current.missing_count + missing_delta
        )
      end

      def negated(amount)
        amount && -amount
      end

      # A group whose postings all moved away is empty and drops out of the
      # detail; a group with a reported zero still has entries and stays.
      def sorted_groups
        @groups.values
          .reject { |totals| totals.reported_count.zero? && totals.missing_count.zero? }
          .sort_by { |totals| [totals.currency, totals.product] }
      end
    end
  end
end
