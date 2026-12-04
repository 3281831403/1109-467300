# frozen_string_literal: true

module MARC
  module AccessCatalog
    # Facade that ties the corpus, occurrence registry, license ledger,
    # signed snapshots and publication store together, and enforces what
    # each identity is allowed to read.
    class PublicCatalog
      attr_reader :corpus, :registry, :ledger, :publications, :receipts

      def self.from_jsonl(path, ledger: LicenseLedger.new, id_tag: "001")
        build(Corpus.load(path, id_tag: id_tag), ledger: ledger)
      end

      def self.build(corpus, ledger: LicenseLedger.new)
        catalog = new(corpus, ledger)
        corpus.each_candidate.with_index do |(record_id, field, field_index, value, provenance), idx|
          accession = "A-%03d" % (idx + 1)
          catalog.registry.register(
            accession: accession, record_id: record_id, tag: field.tag,
            field_index: field_index, value: value, provenance: provenance
          )
        end
        catalog
      end

      def initialize(corpus, ledger)
        @corpus = corpus
        @ledger = ledger
        @registry = OccurrenceRegistry.new
        @publications = PublicationStore.new
        @snapshots = {}
        @receipts = []
      end

      # ---------- licensing ----------

      def grant(accession, at:, decision_id: nil)
        require_occurrence!(accession)
        ledger.grant(accession, at: at, decision_id: decision_id)
      end

      # Apply a correction. Every already-published artifact that cites the
      # revoked occurrence is withdrawn and the snapshots carrying it are
      # listed for reissue. A signed receipt is returned.
      def revoke(accession, at:, reason:, decision_id: nil)
        require_occurrence!(accession)
        event = ledger.revoke(accession, at: at, reason: reason, decision_id: decision_id)
        affected = publications.referencing(accession)
        receipt = WithdrawalReceipt.new(
          receipt_id: "W-%04d" % (@receipts.length + 1),
          accession: accession,
          decision_id: event.decision_id,
          revoked_at: at,
          reason: reason,
          withdrawn_publication_ids: affected.map(&:id).sort,
          reissue_snapshot_ids: affected.map(&:snapshot_id).uniq.sort
        )
        affected.each { |publication| publication.withdraw(receipt.receipt_id) }
        @receipts << receipt
        receipt
      end

      # ---------- snapshots ----------

      def take_snapshot(id, at:)
        snapshot = Snapshot.build(id: id, at: at, ledger: ledger, registry: registry)
        @snapshots[snapshot.id] = snapshot
        publications.register_snapshot(snapshot)
        snapshot
      end

      def snapshot(id)
        @snapshots.fetch(id)
      end

      def snapshots
        @snapshots.values.dup
      end

      def publish_link(snapshot_id, record_id)
        publications.register_link(snapshot(snapshot_id), record_id)
      end

      # ---------- identity-aware reads ----------

      def list_publications(identity)
        identity.librarian? ? publications.all : publications.active
      end

      # Public readers are denied withdrawn artifacts with the signed
      # receipt; librarians may review the historical bytes.
      def read_publication(identity, publication_id)
        publication = publications[publication_id]
        if publication.withdrawn? && !identity.librarian?
          receipt = @receipts.find { |r| r.receipt_id == publication.withdrawn_receipt_id }
          raise ArtifactWithdrawn.new(receipt, publication_id)
        end
        publication.body
      end

      # The internal catalog: whole JSONL lines, read back verbatim.
      def internal_catalog(identity)
        authorize_librarian!(identity)
        corpus.entries.map do |entry|
          {
            "record_id" => entry.record_id,
            "raw_jsonl" => entry.raw_line,
            "line_digest" => entry.line_digest,
            "occurrences" => registry.for_record(entry.record_id).map(&:to_h)
          }
        end
      end

      def internal_record(identity, record_id)
        authorize_librarian!(identity)
        entry = corpus.entry_for(record_id)
        raise ArgumentError, "unknown record #{record_id}" unless entry

        {
          "record_id" => entry.record_id,
          "raw_jsonl" => entry.raw_line,
          "line_digest" => entry.line_digest,
          "occurrences" => registry.for_record(record_id).map(&:to_h)
        }
      end

      # Full MARC->Dublin Core mapping for internal (librarian) use.
      def internal_dublin_core(identity)
        authorize_librarian!(identity)
        corpus.entries.map do |entry|
          {"record_id" => entry.record_id, "dublin_core" => entry.record.to_dublin_core}
        end
      end

      # Public Dublin Core catalog at +at+: only licensed titles and subject
      # headings, merged on the normalized subject key.
      def public_dublin_core(at = Time.now.utc)
        view = Snapshot.build(id: "ephemeral-#{at.utc.to_i}", at: at, ledger: ledger, registry: registry)
        view.records.map do |record_view|
          next if record_view["title"].nil? && record_view["subjects"].empty?

          {
            "record_id" => record_view["record_id"],
            "title" => record_view["title"],
            "subject" => record_view["subjects"].map { |s| s["display"] }.uniq
          }
        end.compact
      end

      def current_snapshot(identity, at = Time.now.utc)
        visible = snapshots.select { |s| s.taken_at <= at }
        raise AccessDenied, "no published snapshot" if visible.empty?

        latest = visible.max_by(&:taken_at)
        latest
      end

      # Historical snapshots are retained for licensed review only.
      def read_snapshot(identity, snapshot_id)
        snapshot = snapshot(snapshot_id)
        unless identity.librarian? || snapshot == current_snapshot(identity)
          raise AccessDenied, "historical snapshot #{snapshot_id} restricted to librarians"
        end
        snapshot
      end

      # ---------- audit ----------

      # Hand an auditor the signed display of a public heading together with
      # the license decisions and byte-level provenance it is based on.
      def audit_heading(snapshot_id, key)
        snapshot = snapshot(snapshot_id)
        heading = snapshot.heading(key)
        raise ArgumentError, "heading #{key} not public in #{snapshot_id}" unless heading

        accession = heading["based_on_accession"]
        occurrence = registry[accession]
        {
          "snapshot_id" => snapshot.id,
          "snapshot_digest" => snapshot.digest,
          "key" => key,
          "display" => heading["display"],
          "based_on_accession" => accession,
          "license_decisions" => ledger.decisions_for(accession).map { |e| event_evidence(e) },
          "provenance" => occurrence.provenance.to_h,
          "provenance_verified" => verify_provenance(occurrence)
        }
      end

      # Re-parse the original JSONL line and recompute the field digest to
      # prove the displayed bytes come from the cited occurrence.
      def verify_provenance(occurrence)
        entry = corpus.entry_for(occurrence.record_id)
        field_hash = JSON.parse(entry.raw_line).fetch("fields")[occurrence.field_index]
        occurrence.provenance.verify(field_hash)
      end

      def receipt(receipt_id)
        @receipts.find { |r| r.receipt_id == receipt_id }
      end

      private

      def require_occurrence!(accession)
        registry[accession]
      end

      def authorize_librarian!(identity)
        raise AccessDenied, "librarian role required" unless identity.librarian?
      end

      def event_evidence(event)
        {
          "decision_id" => event.decision_id,
          "accession" => event.accession,
          "action" => event.action.to_s,
          "scope" => event.scope.to_s,
          "at" => event.at.iso8601,
          "reason" => event.reason,
          "prev_digest" => event.prev_digest,
          "digest" => event.digest
        }
      end
    end
  end
end
