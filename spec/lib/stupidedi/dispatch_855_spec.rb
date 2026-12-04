# frozen_string_literal: true

require "json"
require_relative "../../../lib/stupidedi/dispatch_855"

RSpec.describe Stupidedi::Dispatch855 do
  ScenarioRoot = File.expand_path("../../../examples/dispatch_855", __dir__)

  let(:reader) { described_class::Edi855Reader.new }
  let(:documents) do
    reader.read_many(Dir.glob(File.join(ScenarioRoot, "edi", "*.edi")).sort)
  end
  let(:warehouse_events) do
    JSON.parse(File.read(File.join(ScenarioRoot, "events", "warehouse-events.json")))
  end
  let(:dispatch_signoffs) do
    JSON.parse(File.read(File.join(ScenarioRoot, "events", "dispatch-events.json")))
      .fetch("dispatch_signoffs")
  end
  let(:change_orders) do
    JSON.parse(File.read(File.join(ScenarioRoot, "events", "change-orders.json")))
      .fetch("change_orders")
  end
  let(:arrival_receipts) do
    JSON.parse(File.read(File.join(ScenarioRoot, "events", "arrivals.json")))
      .fetch("documents")
      .map { |receipt| receipt.merge("source_file" => File.basename(receipt["file"])) }
  end
  let(:withdrawals) do
    JSON.parse(File.read(File.join(ScenarioRoot, "events", "withdrawal-events.json")))
      .fetch("withdrawals")
  end

  def reconciler(**overrides)
    described_class::Reconciler.new(
      documents: documents,
      warehouse_events: warehouse_events,
      dispatch_signoffs: dispatch_signoffs,
      change_orders: change_orders,
      arrival_receipts: arrival_receipts,
      **overrides
    )
  end

  let(:report) { reconciler.report }

  describe "Stupidedi 855 PO1/ACK extraction" do
    it "reads two revision documents through the PO1 and ACK path" do
      expect(documents.size).to eq(2)
      expect(documents.map { |document| document["revision"] }).to eq([1, 2])

      first = documents.first
      expect(first["po_number"]).to eq("PO-59488")
      expect(first["purpose_code"]).to eq("00")
      expect(first["lines"].map { |line| line["line_number"] }).to eq(%w[1 2])

      first_line = first["lines"].first
      second_line = first["lines"].last
      expect(first_line["sku"]).to eq("RED-BUCKLE")
      expect(first_line["ordered_quantity"]).to eq(BigDecimal("24"))
      expect(first_line["pack_allowances"].first).to include(
        "pieces_per_package" => BigDecimal("12"),
        "package_uom" => "CA"
      )
      expect(first_line["acknowledgments"].first).to include(
        "ack_id" => "PO-59488-R1-L1-A1",
        "status_code" => "IP",
        "reported_quantity" => BigDecimal("2"),
        "uom" => "CA",
        "batch_number" => "X",
        "outer_package" => "OUTER-X"
      )

      expect(second_line["pack_allowances"].first).to include(
        "pieces_per_package" => BigDecimal("6"),
        "package_uom" => "CA"
      )
      expect(second_line["acknowledgments"].first).to include(
        "ack_id" => "PO-59488-R1-L2-A1",
        "reported_quantity" => BigDecimal("2"),
        "batch_number" => "X",
        "outer_package" => "OUTER-X"
      )

      second = documents.last
      expect(second["purpose_code"]).to eq("04")
      expect(second["lines"].size).to eq(1)
      expect(second["lines"].first["acknowledgments"].first).to include(
        "ack_id" => "PO-59488-R2-L1-A1",
        "status_code" => "IA",
        "reported_quantity" => BigDecimal("12"),
        "uom" => "PC",
        "batch_number" => "X"
      )
    end
  end

  describe "shared batch reconciliation" do
    it "lists the initial 36-piece common overage without signing it" do
      overage = report["common_overage"]
      expect(overage).to include(
        "batch_number" => "X",
        "gross_claimed_pieces" => 36,
        "warehouse_signed_pieces" => 24,
        "common_excess_pieces" => 12,
        "auto_sign_gross_as_36" => false
      )
      expect(overage["affected_po1_lines"]).to eq(%w[1 2])

      revision_one = report["revision_analysis"].first
      expect(revision_one["batch_claims"].first["line_claims"].map { |claim| claim["pieces"] })
        .to eq([24, 12])
    end

    it "publishes the revised line 1 share and retained line 2 allowance as 12 plus 12" do
      items = report["effective_confirmation_items"]
      expect(items.map { |item| item["line_number"] }).to eq(%w[1 2])

      line_one = items.first
      expect(line_one).to include(
        "sku" => "RED-BUCKLE",
        "revision" => 2,
        "ack_id" => "PO-59488-R2-L1-A1",
        "batch_number" => "X",
        "outer_package" => "OUTER-X",
        "confirmed_quantity" => 12,
        "delivered_quantity" => 6,
        "modifiable_quantity" => 6,
        "confirmation_status" => "signed_new_ack"
      )

      line_two = items.last
      expect(line_two).to include(
        "sku" => "BLUE-BUCKLE",
        "revision" => 1,
        "ack_id" => "PO-59488-R1-L2-A1",
        "batch_number" => "X",
        "outer_package" => "OUTER-X",
        "confirmed_quantity" => 12,
        "delivered_quantity" => 0,
        "modifiable_quantity" => 12,
        "confirmation_status" => "effective_original_allowance"
      )

      expect(report["totals"]).to include(
        "ordered_pieces" => 48,
        "effective_confirmed_pieces" => 24,
        "active_delivered_pieces" => 6,
        "currently_modifiable_pieces" => 18,
        "pending_unresolved_claimed_pieces" => 3
      )
    end

    it "counts physical batch X once across both PO1 lines" do
      batch = report["batch_ledger"].first
      expect(batch).to include(
        "warehouse_signed_quantity" => 24,
        "allocated_confirmed_quantity" => 24,
        "active_delivered_quantity" => 6,
        "remaining_to_deliver" => 18,
        "physical_on_hand_after_active_dispatch" => 18,
        "capacity_balance_after_confirmations" => 0,
        "shared_by_po1_lines" => true,
        "po1_lines" => %w[1 2],
        "distinct_outer_packages_read" => ["OUTER-X"],
        "counted_once_by_warehouse_signature" => true
      )
    end

    it "keeps the six dispatched pieces linked to the original batch and shipment" do
      delivery = report["delivery_records"].first
      expect(delivery).to include(
        "signoff_id" => "DSP-59488-L1-X-001",
        "shipment_id" => "SHP-59488-RED-001",
        "allocation_id" => "ALLOC-PO-59488-L1-X",
        "po1_line" => "1",
        "ack_id" => "PO-59488-R2-L1-A1",
        "batch_number" => "X",
        "outer_package" => "OUTER-X",
        "quantity" => 6,
        "status" => "active"
      )
    end

    it "does not release the six delivered pieces when line 1 moves to OUTER-Y" do
      plan = report["relocation_plans"].first
      expect(plan).to include(
        "from_batch" => "X",
        "from_outer_package" => "OUTER-X",
        "to_batch" => "Y",
        "to_outer_package" => "OUTER-Y",
        "requested_quantity" => 24,
        "preserved_delivered_quantity_on_original_batch" => 6,
        "releasable_undelivered_original_share" => 6,
        "unconfirmed_order_balance" => 12,
        "proposed_new_target_share" => 18
      )
      expect(plan["target_share_breakdown"]).to include(
        "undelivered_confirmed_share_moved" => 6,
        "unconfirmed_order_balance_to_new_outer" => 12
      )
      expect(plan["rule_checks"]).to include(
        "requested_equals_preserved_plus_new_share" => true,
        "delivered_association_remains_on_from_batch" => true,
        "delivered_quantity_not_released" => true
      )
    end

    it "separates the unresolved original-line confirmation while retaining its batch evidence" do
      pending = report["pending_review"].first
      expect(pending).to include(
        "confirmation_id" => "WH-CONF-59488-U1",
        "batch_number" => "X",
        "outer_package" => "OUTER-X",
        "claimed_quantity" => 3,
        "po1_line" => nil,
        "resolution_status" => "unresolved_original_po1_line",
        "publication_status" => "pending_review",
        "included_in_confirmed_totals" => false
      )
      expect(pending["provable_part_retained"]).to include(
        "batch_number" => "X",
        "outer_package" => "OUTER-X",
        "claimed_quantity" => 3
      )
    end

    it "passes every published invariant" do
      expect(report["invariants"].map { |invariant| invariant["passed"] }).to all(eq(true))
    end

    it "renders the reconstructed table in Markdown" do
      markdown = described_class::ReportRenderer.markdown(report)
      expect(markdown).to include("PO-59488-R2-L1-A1", "2 CA × 6 PC/CA = 12 PC", "共同超量", "待核确认")
      expect(markdown).to include("| `PO-59488-R2-L1-A1` | 2 | 1 | RED-BUCKLE | `X` | `OUTER-X` |")
      expect(markdown).not_to include("**FAIL**")
    end
  end

  describe "revision arrival and withdrawal events" do
    it "keeps a late REV-01 receipt without replacing the effective REV-02 line 1 confirmation" do
      late_receipts = arrival_receipts.sort_by { |receipt| receipt["arrival_sequence"] }.reverse
      late_report = reconciler(documents: documents.reverse, arrival_receipts: late_receipts).report

      late_receipt = late_report["document_receipts"].find { |receipt| receipt["revision"] == 1 }
      new_receipt = late_report["document_receipts"].find { |receipt| receipt["revision"] == 2 }
      expect(late_receipt["late_arrival"]).to eq(true)
      expect(late_receipt["disposition"]).to eq("retain_original_receipt_without_replacing_new_confirmation")
      expect(late_receipt["line_dispositions"]).to include(
        {
          "po1_line" => "1",
          "revision" => 1,
          "effective_revision" => 2,
          "disposition" => "superseded_by_newer_line_ack"
        },
        {
          "po1_line" => "2",
          "revision" => 1,
          "effective_revision" => 1,
          "disposition" => "retained_as_effective_original_receipt"
        }
      )
      expect(new_receipt["late_arrival"]).to eq(false)

      items = late_report["effective_confirmation_items"]
      expect(items.first).to include("revision" => 2, "confirmed_quantity" => 12, "delivered_quantity" => 6)
      expect(items.last).to include("revision" => 1, "confirmed_quantity" => 12, "modifiable_quantity" => 12)
      expect(late_report["totals"]["effective_confirmed_pieces"]).to eq(24)
      expect(late_report["invariants"].map { |invariant| invariant["passed"] }).to all(eq(true))
    end

    it "recalculates availability after the departure signoff is withdrawn" do
      withdrawal_report = reconciler(withdrawals: withdrawals).report

      delivery = withdrawal_report["delivery_records"].first
      expect(delivery["status"]).to eq("withdrawn")
      expect(delivery["withdrawal_id"]).to eq("WD-59488-L1-X-001")
      expect(withdrawal_report["totals"]).to include(
        "active_delivered_pieces" => 0,
        "withdrawn_delivered_pieces" => 6,
        "currently_modifiable_pieces" => 24
      )

      line_one = withdrawal_report["effective_confirmation_items"].first
      expect(line_one).to include("delivered_quantity" => 0, "modifiable_quantity" => 12)
      batch = withdrawal_report["batch_ledger"].first
      expect(batch).to include(
        "active_delivered_quantity" => 0,
        "physical_on_hand_after_active_dispatch" => 24,
        "remaining_to_deliver" => 24
      )
    end

    it "rejects a dispatch quantity larger than the confirmed share" do
      over_dispatch = dispatch_signoffs.map { |signoff| signoff.merge("quantity" => 13) }
      expect { reconciler(dispatch_signoffs: over_dispatch).report }
        .to raise_error(Stupidedi::Dispatch855::DispatchError, /exceeds confirmed share/)
    end
  end
end
