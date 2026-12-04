# frozen_string_literal: true

module DBF
  module Reconciliation
    # Public incremental reconciliation entry point. Manifests (入仓单) are
    # submitted in arrival order; the ledger decides whether each revision can
    # post, must wait for a missing earlier revision, or is held as a
    # duplicate/conflict. Accepted postings accumulate in per-version detail
    # with exact Rational amounts.
    #
    # Every applied manifest is a publication: a checkpoint of each affected
    # version is appended to its history, so the state "when revision 2 was
    # published" stays queryable after revision 3 later posts into the same
    # version.
    class Ledger
      def initialize
        @tracker = RevisionTracker.new
        @states = Hash.new { |hash, version| hash[version] = VersionState.new(version) }
        @posting_index = Hash.new { |hash, key| hash[key] = [] }
        @audit = []
        @checkpoints = Hash.new { |hash, version| hash[version] = [] }
        @receipts = []
      end

      # Submits one manifest and returns its Receipt. Chained revisions whose
      # gap just filled post in the same call, in revision order, and each one
      # gets its own applied receipt and version checkpoint.
      #
      # @param manifest [DBF::Reconciliation::Manifest]
      # @return [DBF::Reconciliation::Receipt]
      def submit(manifest)
        events = []
        status, blocked = @tracker.register(manifest) { |event| events << event }
        results = process(events)
        receipt_for(manifest, status, blocked, results)
      end

      # Resolves a conflict by approving one candidate revision.
      #
      # @param id [String] manifest id
      # @param revision [Integer] contested revision number
      # @param chosen [DBF::Reconciliation::Manifest] candidate to approve
      # @return [DBF::Reconciliation::Receipt]
      def sign_off(id, revision, chosen)
        events = []
        status, blocked = @tracker.sign_off(id, revision, chosen) { |event| events << event }
        results = process(events)
        receipt_for(chosen, status, blocked, results)
      end

      # Live view of one inbound version (入仓版本), reflecting every accepted
      # correction so far.
      #
      # @param version [Object]
      # @return [DBF::Reconciliation::VersionView]
      def version_view(version)
        @states[version].to_view(published: !@checkpoints[version].empty?)
      end

      # @param version [Object]
      # @return [Array<DBF::Reconciliation::GroupTotals>]
      def totals(version)
        version_view(version).groups
      end

      # @param version [Object]
      # @param currency [String]
      # @param product [String]
      # @return [DBF::Reconciliation::GroupTotals, nil]
      def group_totals(version, currency:, product:)
        totals(version).find do |totals_row|
          totals_row.currency == currency && totals_row.product == product
        end
      end

      # The published views of a version, one per applied manifest, oldest
      # first. This is how a state seen at an earlier publication stays
      # queryable after a later correction posts into the same version.
      #
      # @param version [Object]
      # @return [Array<DBF::Reconciliation::VersionView>]
      def history(version)
        @checkpoints[version].dup
      end

      # Every posting ever accepted, including reversed ones; a reversed
      # posting carries the manifest key that cancelled it in #reversal.
      #
      # @return [Array<DBF::Reconciliation::Posting>]
      def audit
        @audit.dup
      end

      # @return [Array<DBF::Reconciliation::Receipt>]
      def receipts
        @receipts.dup
      end

      # Manifests held because their revision chain is not complete.
      def pending_manifests
        @tracker.pending_manifests
      end

      # @return [Array<Array(String, Integer)>] contested revision keys
      def conflicts
        @tracker.conflicted_keys
      end

      # @param id [String]
      # @param revision [Integer]
      # @return [Array<DBF::Reconciliation::Manifest>]
      def candidates(id, revision)
        @tracker.candidates([id, revision])
      end

      # DBF segments (table + row) backing a version, so same-day catch-up
      # only re-reads the account segments a new manifest touched.
      #
      # @param version [Object]
      # @return [Array<DBF::Reconciliation::Segment>]
      def segments(version)
        version_view(version).segments
      end

      # The segments a not-yet-posted manifest would touch once accepted.
      #
      # @param manifest [DBF::Reconciliation::Manifest]
      # @return [Array<DBF::Reconciliation::Segment>]
      def affected_segments(manifest)
        manifest.entries.filter_map { |entry| entry.source&.segment }.uniq
      end

      private

      # Applies the tracker events, checkpoints each affected version after
      # every publication, and collects each manifest's sources.
      def process(events)
        events.each_with_object(empty_results) do |event, results|
          case event
          in [:apply, manifest]
            apply_event(manifest, results)
          in [:replace, old_manifest, new_manifest]
            replace_event(old_manifest, new_manifest, results)
          end
        end
      end

      def apply_event(manifest, results)
        results[manifest.key][:sources].concat(apply_manifest(manifest))
        checkpoint(manifest.version)
      end

      def replace_event(old_manifest, new_manifest, results)
        results[new_manifest.key][:reversed].concat(replace_manifest(old_manifest, new_manifest))
        results[new_manifest.key][:sources].concat(apply_manifest(new_manifest))
        [old_manifest.version, new_manifest.version].uniq.each { |version| checkpoint(version) }
      end

      def empty_results
        Hash.new { |hash, key| hash[key] = {reversed: [], sources: []} }
      end

      def checkpoint(version)
        @checkpoints[version] << @states[version].to_view(published: true)
      end

      def receipt_for(manifest, status, blocked, results)
        detail = results[manifest.key]
        receipt = Receipt.new(
          manifest.id, manifest.revision, manifest.version, status,
          detail[:reversed], detail[:sources], blocked
        )
        @receipts << receipt
        append_drained_receipts(manifest, results)
        receipt
      end

      def append_drained_receipts(primary, results)
        results.each_key do |key|
          next if key == primary.key

          drained = @tracker.manifest(key)
          detail = results[key]
          @receipts << Receipt.new(
            drained.id, drained.revision, drained.version, :applied,
            detail[:reversed], detail[:sources], []
          )
        end
      end

      def apply_manifest(manifest)
        manifest.entries.map do |entry|
          posting = Posting.new(
            manifest.id, manifest.revision, entry.currency, entry.product,
            entry.amount, entry.reported, entry.source, nil
          )
          @states[manifest.version].apply(posting)
          @posting_index[manifest.key] << posting
          @audit << posting
          entry.source
        end.compact
      end

      def replace_manifest(old_manifest, new_manifest)
        old_postings = @posting_index.delete(old_manifest.key) || []
        old_postings.map do |posting|
          @states[old_manifest.version].reverse(posting)
          @audit << posting.with(reversal: new_manifest.key)
          posting.source
        end.compact
      end
    end
  end
end
