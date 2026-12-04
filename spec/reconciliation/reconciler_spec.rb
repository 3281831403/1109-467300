# frozen_string_literal: true

require_relative "../spec_helper"
require "rdf/reconciliation"

module RDF
  module Reconciliation
    describe Reconciler do
      let(:xsd_integer) { RDF::XSD.integer.to_s }
      let(:xsd_decimal) { RDF::XSD.decimal.to_s }
      let(:xsd_double) { RDF::XSD.double.to_s }
      let(:p) { RDF::URI("http://monitor.example/vocab/reading") }

      def build_ledger(rows)
        ledger = Ledger.new
        rows.each_with_index do |row, index|
          ledger.submit(
            id: row[:id], source: row[:source] || "site", graph: row[:graph],
            subject: row[:subject] || RDF::URI("http://monitor.example/m/#{row[:id]}"),
            predicate: p,
            term: RDF::Literal.new(row[:lexical], datatype: RDF::URI(row[:datatype])),
            segment: row[:segment] || "seg-1", shift: "shift",
            submitted_at: "2026-12-05T08:00:00+08:00", seq: index + 1
          )
        end
        ledger
      end

      def registry_with(groups)
        registry = GraphRegistry.new
        groups.each { |name, config| registry.register(name, **config) }
        registry
      end

      describe "exact grouping" do
        it "merges the boundary integer with the exact-binary double and separates the decimal" do
          g_old = "http://monitor.example/g/prec"
          ledger = build_ledger([
            { id: "I", graph: g_old, lexical: "9007199254740992", datatype: xsd_integer },
            { id: "D", graph: g_old, lexical: "9007199254740993", datatype: xsd_decimal },
            { id: "F", graph: g_old, lexical: "9007199254740993", datatype: xsd_double }
          ])
          registry = registry_with("gg" => { graphs: [g_old] })
          result = described_class.new(registry: registry).reconcile(ledger, graph_groups: ["gg"])

          expect(result.group_count).to eq(2)
          int_double = result.groups.find { |g| g.key.label == "9007199254740992" }
          decimal_only = result.groups.find { |g| g.key.label == "9007199254740993" }
          expect(int_double.occurrence_ids.sort).to eq(%w[F I])
          expect(decimal_only.occurrence_ids).to eq(%w[D])
          expect(int_double.datatypes.sort).to eq(%w[double integer])
        end

        it "keeps the original terms on every group member" do
          g = "http://monitor.example/g/t"
          ledger = build_ledger([
            { id: "I", graph: g, lexical: "1200", datatype: xsd_integer },
            { id: "F", graph: g, lexical: "1200.0", datatype: xsd_double }
          ])
          registry = registry_with("gg" => { graphs: [g] })
          result = described_class.new(registry: registry).reconcile(ledger, graph_groups: ["gg"])
          group = result.groups.first
          expect(group.members.map { |o| o.term.value }).to contain_exactly("1200", "1200.0")
          expect(group.members.map { |o| o.term.datatype.to_s }).to contain_exactly(xsd_integer, xsd_double)
        end
      end

      describe "included and excluded graph-group endpoints" do
        it "routes revoked, excluded-graph and out-of-policy occurrences to excluded" do
          g_in = "http://monitor.example/g/in"
          g_out = "http://monitor.example/g/quarantine"
          ledger = build_ledger([
            { id: "A", graph: g_in, lexical: "1", datatype: xsd_integer },
            { id: "B", graph: g_in, lexical: "2", datatype: xsd_integer },
            { id: "C", graph: g_out, lexical: "3", datatype: xsd_double }
          ])
          ledger.revoke("B")
          registry = registry_with(
            "gg-in" => { graphs: [g_in], classification: GraphGroup::INCLUDED },
            "gg-out" => { graphs: [g_out], classification: GraphGroup::EXCLUDED }
          )
          policy = SelectionPolicy.fixed_point
          result = described_class.new(registry: registry, policy: policy)
                                  .reconcile(ledger, graph_groups: %w[gg-in gg-out], policy: policy)

          included_ids = result.included_groups.flat_map(&:occurrence_ids)
          expect(included_ids).to eq(%w[A])
          reasons = result.excluded.to_h { |e| [e.id, e.reason] }
          expect(reasons["B"]).to eq(:revoked)
          expect(reasons["C"]).to eq(:graph_group_excluded)
        end

        it "moves a revised same-number occurrence out of a fixed-point report" do
          g = "http://monitor.example/g/prod"
          ledger = build_ledger([
            { id: "O-1", graph: g, lexical: "9007199254740993", datatype: xsd_decimal },
            { id: "O-2", graph: g, lexical: "9007199254740992", datatype: xsd_integer }
          ])
          ledger.revise("O-1", term: RDF::Literal::Double.new("9007199254740993"))
          registry = registry_with("gg" => { graphs: [g] })

          fixed = described_class.new(registry: registry).reconcile(
            ledger, graph_groups: ["gg"], policy: SelectionPolicy.fixed_point
          )
          expect(fixed.excluded_for("O-1").reason).to eq(:datatype_out_of_scope)
          expect(fixed.group_for("O-2").occurrence_ids).to eq(%w[O-2])

          common = described_class.new(registry: registry).reconcile(ledger, graph_groups: ["gg"])
          merged = common.group_for("O-1")
          expect(merged.key.label).to eq("9007199254740992")
          expect(merged.occurrence_ids.sort).to eq(%w[O-1 O-2])
        end
      end

      describe "segmented and per-graph summaries" do
        it "provides segment counts that roll up to the result" do
          g1 = "http://monitor.example/g/1"
          g2 = "http://monitor.example/g/2"
          ledger = build_ledger([
            { id: "A", graph: g1, lexical: "7", datatype: xsd_integer, segment: "s1" },
            { id: "B", graph: g2, lexical: "7", datatype: xsd_integer, segment: "s2" },
            { id: "C", graph: g1, lexical: "8", datatype: xsd_integer, segment: "s1" }
          ])
          registry = registry_with("gg" => { graphs: [g1, g2] })
          result = described_class.new(registry: registry).reconcile(ledger, graph_groups: ["gg"])

          summary = result.segment_summary
          expect(summary["s1"][:included_count]).to eq(2)
          expect(summary["s2"][:included_count]).to eq(1)
          expect(summary.sum { |_k, bucket| bucket[:included_count] }).to eq(result.included_count)

          by_graph = result.by_graph
          expect(by_graph[g1][:included].map(&:id).sort).to eq(%w[A C])
          expect(by_graph[g2][:included].map(&:id)).to eq(%w[B])
        end
      end

      describe "repository cross-check" do
        it "explains one physical statement backing two occurrence numbers" do
          g = RDF::URI("http://monitor.example/g/dual")
          repo = RDF::Repository.new
          ledger = Ledger.new
          s = RDF::URI("http://monitor.example/m/dual")
          o1 = ledger.submit(id: "O-1", source: "a", graph: g, subject: s, predicate: p,
                              term: RDF::Literal::Integer.new("1200"))
          o2 = ledger.submit(id: "O-2", source: "b", graph: g, subject: s, predicate: p,
                              term: RDF::Literal::Integer.new("1200"))
          RepositorySync.upsert!(repo, o1)
          RepositorySync.upsert!(repo, o2)

          registry = GraphRegistry.new
          registry.register("gg", graphs: [g])
          result = described_class.new(registry: registry).reconcile(
            ledger, graph_groups: ["gg"], repository: repo
          )
          check = result.cross_check
          expect(repo.count).to eq(1)
          expect(check.physical_statement_count).to eq(1)
          expect(check.shared_statements.first[:occurrence_ids].sort).to eq(%w[O-1 O-2])
          expect(check.consistent?).to be(true)

          ledger.revoke("O-1")
          result_after = described_class.new(registry: registry).reconcile(
            ledger, graph_groups: ["gg"], repository: repo
          )
          expect(result_after.excluded_for("O-1").reason).to eq(:revoked)
          expect(result_after.cross_check.revoked_still_present.map { |r| r[:occurrence_id] }).to eq(%w[O-1])
        end
      end

      describe "incremental delta reconciliation" do
        it "matches a full rebuild after revocation, revision and insertion" do
          g = "http://monitor.example/g/delta"
          registry = registry_with("gg" => { graphs: [g] })
          reconciler = described_class.new(registry: registry)
          ledger = build_ledger([
            { id: "A", graph: g, lexical: "1", datatype: xsd_integer },
            { id: "B", graph: g, lexical: "2", datatype: xsd_integer },
            { id: "C", graph: g, lexical: "3", datatype: xsd_integer }
          ])
          previous = reconciler.reconcile(ledger, graph_groups: ["gg"])

          ledger.revoke("A")
          ledger.revise("B", term: RDF::Literal::Double.new("2.0"))
          ledger.submit(id: "D", source: "site", graph: RDF::URI(g),
                        subject: RDF::URI("http://monitor.example/m/D"), predicate: p,
                        term: RDF::Literal::Integer.new("2"), seq: 4)

          snapshot = ledger.snapshot
          incremental = reconciler.reconcile_delta(
            previous: previous, changed_ids: %w[A B D], snapshot: snapshot, graph_groups: ["gg"]
          )
          full = reconciler.reconcile(snapshot, graph_groups: ["gg"])
          expect(incremental.fingerprint).to eq(full.fingerprint)
          expect(incremental.build_stats[:mode]).to eq(:incremental)
          expect(incremental.build_stats[:occurrences_considered]).to eq(3)
          expect(incremental.build_stats[:repository_statements_scanned]).to eq(0)
        end
      end
    end
  end
end
