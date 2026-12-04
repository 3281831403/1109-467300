# frozen_string_literal: true

module MARC
  module AccessCatalog
    # Append-only log of license decisions. Each event is hash-chained so
    # grants and revocations can be cited by receipt without trusting mutable
    # state. Only public-scope decisions live here; librarian access to the
    # internal catalog is role based and covers every occurrence.
    class LicenseLedger
      Event = Struct.new(:decision_id, :accession, :action, :scope, :at, :reason, :prev_digest, :digest, keyword_init: true)

      def initialize
        @events = []
      end

      def grant(accession, at:, decision_id: nil, scope: :public)
        append(accession, :grant, scope, at, nil, decision_id)
      end

      def revoke(accession, at:, reason:, decision_id: nil, scope: :public)
        append(accession, :revoke, scope, at, reason, decision_id)
      end

      def events
        @events.dup
      end

      def event(decision_id)
        @events.find { |e| e.decision_id == decision_id }
      end

      def decisions_for(accession)
        @events.select { |e| e.accession == accession }
      end

      # Is the occurrence publicly licensed at the given time? A grant counts
      # from its timestamp, a revocation from its timestamp (inclusive).
      def public?(accession, at = Time.now.utc)
        status(accession, at) == :granted
      end

      def status(accession, at = Time.now.utc)
        visible = decisions_for(accession).select { |e| e.scope == :public && e.at <= at }
        return :none if visible.empty?

        visible.last.action == :grant ? :granted : :revoked
      end

      def granted_at(accession)
        first_action(accession, :grant)
      end

      def revoked_at(accession)
        first_action(accession, :revoke)
      end

      def to_h
        {"events" => @events.map { |e| event_to_h(e) }}
      end

      # Rebuild a ledger from serialized events, reusing the stored hashes.
      def self.from_h(hash)
        ledger = new
        hash.fetch("events", []).each do |h|
          ledger.restore(h["decision_id"], h["accession"], h["action"].to_sym,
            h["scope"].to_sym, Time.parse(h["at"]), h["reason"], h["prev_digest"], h["digest"])
        end
        ledger
      end

      def restore(decision_id, accession, action, scope, at, reason, prev_digest, digest)
        @events << Event.new(
          decision_id: decision_id, accession: accession, action: action, scope: scope,
          at: at, reason: reason, prev_digest: prev_digest, digest: digest
        )
      end

      private

      def first_action(accession, action)
        e = @events.find { |ev| ev.accession == accession && ev.action == action && ev.scope == :public }
        e&.at
      end

      def append(accession, action, scope, at, reason, decision_id)
        at = Time.at(at.utc.to_i).utc if at.respond_to?(:utc)
        decision_id ||= "D-%04d" % (@events.length + 1)
        prev = @events.last&.digest || "sha256:" + ("0" * 64)
        payload = [decision_id, accession, action, scope, at.iso8601, reason, prev].join("|")
        digest = "sha256:" + Digest::SHA256.hexdigest(payload)
        event = Event.new(
          decision_id: decision_id, accession: accession, action: action, scope: scope,
          at: at, reason: reason, prev_digest: prev, digest: digest
        )
        @events << event
        event
      end

      def event_to_h(event)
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
