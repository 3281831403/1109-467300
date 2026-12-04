# frozen_string_literal: true

require_relative "../spec_helper"
require "rdf/reconciliation"

module RDF
  module Reconciliation
    describe "GSB1109-PERSONAL-59473 reconciliation scenario" do
      DATA_DIR = File.expand_path("../../data/reconciliation", __dir__)

      describe "the realistic batch pack" do
        let(:pack) { FixturePack.new(DATA_DIR) }
        let(:names) { pack.registry.groups.map(&:name) }
        let(:reconciler) { Reconciler.new(registry: pack.registry) }
        let(:records) { BatchLoader.load_jsonl(File.join(DATA_DIR, "occurrences.jsonl")) }

        it "contains a large realistic batch with a tiny delta" do
          expect(records.size).to eq(172)
          expect(pack.delta["changes"].size).to eq(8)
          expect(pack.repository.count).to eq(171)
        end

        it "splits the boundary example into two groups with the double beside the integer" do
          result = reconciler.reconcile(pack.ledger.snapshot, graph_groups: names)
          key_2_pow_53 = result.groups.find { |g| g.key.value == Rational(9007199254740992) }
          key_2_pow_53_plus_1 = result.groups.find { |g| g.key.value == Rational(9007199254740993) }
          expect(key_2_pow_53.occurrence_ids).to include("O-1001", "O-1003", "O-4002")
          expect(key_2_pow_53_plus_1.occurrence_ids).to include("O-1002", "O-4001", "O-4003")
          zero_group = result.groups.find { |g| g.key.value == 0 }
          expect(zero_group.occurrence_ids).to include("O-1004", "O-1005")
        end

        it "is independent of ingestion order" do
          file_order = reconciler.reconcile(pack.ledger.snapshot, graph_groups: names)
          reversed_ledger = Ledger.new
          reversed_ledger.import_records(records.reverse)
          reversed_order = reconciler.reconcile(reversed_ledger.snapshot, graph_groups: names)
          expect(reversed_order.fingerprint).to eq(file_order.fingerprint)
        end

        it "rolls segmented summaries up to the whole result" do
          result = reconciler.reconcile(pack.ledger.snapshot, graph_groups: names)
          segments = records.group_by { |r| r["segment"] }
          segment_totals = segments.sum do |_segment, segment_records|
            segment_ledger = Ledger.new
            segment_ledger.import_records(segment_records)
            reconciler.reconcile(segment_ledger.snapshot, graph_groups: names).included_count
          end
          expect(segment_totals).to eq(result.included_count)
          expect(result.segment_summary.sum { |_k, bucket| bucket[:included_count] }).to eq(result.included_count)
        end

        it "publishes v1, then an incremental v2 whose fingerprint equals a full rebuild" do
          service = pack.service
          v1 = service.publish(id: "PACK-DAILY", graph_groups: names)
          BatchLoader.load_graph_files!(pack.repository, pack.delta["graph_files"].map { |n| File.join(DATA_DIR, n) })
          v2 = service.publish_delta(id: "PACK-DAILY", delta: pack.delta, graph_groups: names, repository: nil)
          full = reconciler.reconcile(pack.ledger.snapshot, graph_groups: names)

          expect(v2.fingerprint).to eq(full.fingerprint)
          expect(v2.result.build_stats[:occurrences_considered]).to eq(8)
          expect(v2.result.build_stats[:repository_statements_scanned]).to eq(0)
          expect(service.version("PACK-DAILY", 1).fingerprint).to eq(v1.fingerprint)

          expect(v2.result.excluded_for("O-2001").reason).to eq(:revoked)
          make_up = v2.result.group_for("O-2003")
          expect(make_up.key.label).to eq("1200")
          expect(make_up.occurrence_ids.sort).to eq(%w[O-2002 O-2003])

          revised = v2.result.group_for("O-4001")
          expect(revised.key.label).to eq("9007199254740992")
          expect(revised.occurrence_ids).to include("O-4002")

          reasons = v2.excluded.map(&:reason).tally
          expect(reasons.keys).to contain_exactly(:graph_group_excluded, :revoked)
        end

        it "treats repeated revocation as a stable no-op" do
          service = pack.service
          service.publish(id: "PACK-DAILY", graph_groups: names)
          service.publish_delta(id: "PACK-DAILY", delta: pack.delta, graph_groups: names, repository: nil)
          fp = reconciler.reconcile(pack.ledger.snapshot, graph_groups: names).fingerprint
          _occurrence, changed = pack.ledger.revoke("O-6010")
          expect(changed).to be(false)
          again = reconciler.reconcile(pack.ledger.snapshot, graph_groups: names)
          expect(again.fingerprint).to eq(fp)
        end
      end

      describe "dual-source graph scenario with two report versions" do
        let(:repo) { RDF::Repository.new }
        let(:ledger) { Ledger.new }
        let(:registry) { GraphRegistry.new }
        let(:g_old) { RDF::URI("http://monitor.example/graph/scenario/raw") }
        let(:g_new) { RDF::URI("http://monitor.example/graph/scenario/corrected") }
        let(:subject) { RDF::URI("http://monitor.example/meter/dual/1") }
        let(:predicate) { RDF::URI("http://monitor.example/vocab/reading") }
        let(:service) { ReportService.new(ledger: ledger, registry: registry, repository: repo) }

        before do
          registry.register("gg-old", graphs: [g_old])
          registry.register("gg-new", graphs: [g_new])
          o1 = ledger.submit(id: "O-1", source: "alpha", graph: g_old, subject: subject,
                             predicate: predicate, term: RDF::Literal::Integer.new("1200"))
          o2 = ledger.submit(id: "O-2", source: "beta", graph: g_old, subject: subject,
                             predicate: predicate, term: RDF::Literal::Integer.new("1200"))
          RepositorySync.upsert!(repo, o1)
          RepositorySync.upsert!(repo, o2)
        end

        it "keeps the old report frozen and makes the new report revocation-aware" do
          v1 = service.publish(id: "RPT", graph_groups: ["gg-old"])
          expect(v1.result.group_for("O-1").occurrence_ids).to eq(%w[O-1 O-2])

          ledger.revoke("O-1", reason: "withdraw")
          o3 = ledger.submit(id: "O-3", source: "beta", graph: g_new, subject: subject,
                             predicate: predicate, term: RDF::Literal::Integer.new("1200"),
                             makeup_of: "O-2")
          RepositorySync.upsert!(repo, o3)

          v2 = service.publish(id: "RPT", graph_groups: ["gg-old", "gg-new"])
          expect(service.version("RPT", 1).fingerprint).to eq(v1.fingerprint)

          group = v2.result.group_for("O-2")
          expect(group.occurrence_ids.sort).to eq(%w[O-2 O-3])
          expect(v2.result.excluded_for("O-1").reason).to eq(:revoked)
          expect(v2.result.by_graph[g_old.to_s][:included].map(&:id)).to eq(%w[O-2])
          expect(v2.result.by_graph[g_old.to_s][:excluded].map(&:id)).to eq(%w[O-1])
          expect(repo.has_statement?(RDF::Statement.new(
            subject, predicate, RDF::Literal::Integer.new("1200"), graph_name: g_old))).to be(true)
        end
      end
    end
  end
end
