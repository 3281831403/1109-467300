# frozen_string_literal: true

require_relative "../spec_helper"
require "rdf/reconciliation"

module RDF
  module Reconciliation
    describe Ledger do
      let(:graph) { RDF::URI("http://monitor.example/graph/test") }
      let(:subject) { RDF::URI("http://monitor.example/meter/1") }
      let(:predicate) { RDF::URI("http://monitor.example/vocab/reading") }
      let(:term) { RDF::Literal::Integer.new("1200") }

      def submit(ledger, id, **overrides)
        ledger.submit(
          id: id, source: "site-a", graph: graph, subject: subject, predicate: predicate,
          term: term, shift: "shift-1", segment: "seg-1", submitted_at: "2026-12-05T08:00:00+08:00",
          **overrides
        )
      end

      describe "submission" do
        it "stores the occurrence with its original term, graph and number" do
          occurrence = submit(described_class.new, "O-1")
          expect(occurrence.id).to eq("O-1")
          expect(occurrence.term).to eq(term)
          expect(occurrence.graph).to eq(graph)
          expect(occurrence.status).to eq(:active)
        end

        it "treats a repeated identical submission as idempotent" do
          ledger = described_class.new
          first = submit(ledger, "O-1")
          second = submit(ledger, "O-1")
          expect(second).to be(first)
          expect(ledger.events.count { |e| e.type == :submitted }).to eq(1)
        end

        it "rejects the same number with different content" do
          ledger = described_class.new
          submit(ledger, "O-1")
          expect { submit(ledger, "O-1", term: RDF::Literal::Integer.new("1201")) }
            .to raise_error(DuplicateOccurrenceError)
        end
      end

      describe "revocation" do
        it "marks the occurrence revoked and preserves its term" do
          ledger = described_class.new
          submit(ledger, "O-1")
          revoked, changed = ledger.revoke("O-1", reason: "withdrawn")
          expect(changed).to be(true)
          expect(revoked).to be_revoked
          expect(revoked.revoke_reason).to eq("withdrawn")
          expect(revoked.term.value).to eq("1200")
        end

        it "is idempotent under repeated revocation" do
          ledger = described_class.new
          submit(ledger, "O-1")
          ledger.revoke("O-1")
          _second, changed = ledger.revoke("O-1")
          expect(changed).to be(false)
          expect(ledger.events.count { |e| e.type == :revoked && e.occurrence_id == "O-1" }).to eq(1)
        end

        it "raises for an unknown occurrence" do
          expect { described_class.new.revoke("NOPE") }.to raise_error(UnknownOccurrenceError)
        end
      end

      describe "type revision" do
        it "keeps the same original number, bumps revision and retains the old term" do
          ledger = described_class.new
          original = submit(ledger, "O-1")
          revised_term = RDF::Literal::Double.new("1200")
          updated = ledger.revise("O-1", term: revised_term, reason: "type fix")
          expect(updated.id).to eq(original.id)
          expect(updated.revision).to eq(1)
          expect(updated.term).to eq(revised_term)
          expect(updated.term_history).to eq([original.term])
          expect(ledger.occurrence("O-1").term.datatype.to_s).to eq(RDF::XSD.double.to_s)
        end
      end

      describe "order-independent import and as-of snapshots" do
        let(:records) do
          [
            { "event" => "submitted", "seq" => 1, "occurrence_id" => "O-1", "source" => "a",
              "graph" => graph.to_s, "subject" => subject.to_s, "predicate" => predicate.to_s,
              "term" => { "lexical" => "1", "datatype" => RDF::XSD.integer.to_s } },
            { "event" => "submitted", "seq" => 2, "occurrence_id" => "O-2", "source" => "b",
              "graph" => graph.to_s, "subject" => subject.to_s, "predicate" => predicate.to_s,
              "term" => { "lexical" => "2", "datatype" => RDF::XSD.integer.to_s } },
            { "event" => "revoked", "seq" => 3, "occurrence_id" => "O-1", "reason" => "withdraw" },
            { "event" => "revised", "seq" => 4, "occurrence_id" => "O-2",
              "term" => { "lexical" => "2.0", "datatype" => RDF::XSD.decimal.to_s } }
          ]
        end

        it "produces identical state from file order and reversed order" do
          in_order = described_class.new
          in_order.import_records(records)
          reversed = described_class.new
          reversed.import_records(records.reverse)

          expect(reversed.occurrences.keys.sort).to eq(in_order.occurrences.keys.sort)
          expect(reversed.occurrence("O-1")).to be_revoked
          expect(reversed.occurrence("O-2").revision).to eq(1)
          expect(reversed.occurrence("O-2").term.datatype.to_s).to eq(RDF::XSD.decimal.to_s)
          expect(reversed.occurrence("O-1").to_h).to eq(in_order.occurrence("O-1").to_h)
          expect(reversed.occurrence("O-2").to_h).to eq(in_order.occurrence("O-2").to_h)
        end

        it "pins state at a sequence for published old versions" do
          ledger = described_class.new
          ledger.import_records(records)
          early = ledger.snapshot(2)
          expect(early.occurrence("O-1")).to be_active
          expect(early.occurrence("O-2").revision).to eq(0)
          current = ledger.snapshot
          expect(current.occurrence("O-1")).to be_revoked
          expect(current.occurrence("O-2").revision).to eq(1)
        end

        it "skips duplicate event ids on re-import" do
          ledger = described_class.new
          ledger.import_records(records)
          expect { ledger.import_records(records) }.not_to raise_error
          expect(ledger.events.size).to eq(4)
        end
      end
    end
  end
end
