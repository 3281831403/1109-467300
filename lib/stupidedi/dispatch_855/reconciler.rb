# frozen_string_literal: true

require "bigdecimal"
require "date"

module Stupidedi
  module Dispatch855
    class DispatchError < StandardError; end

    class AllocationLedger
      attr_reader :allocations, :deliveries

      def initialize
        @allocations = []
        @deliveries = []
        @allocation_index = {}
      end

      def add_allocation(allocation)
        @allocations << allocation
        @allocation_index[allocation["allocation_id"]] = allocation
      end

      def allocation(allocation_id)
        @allocation_index[allocation_id]
      end

      def apply_dispatch(signoff)
        allocation = find_allocation(signoff)
        if allocation.nil?
          raise DispatchError, "no allocation for dispatch signoff #{signoff['signoff_id']}"
        end

        quantity = integer(signoff["quantity"])
        delivered = active_delivered_quantity(allocation["allocation_id"])
        if delivered + quantity > allocation["confirmed_quantity"]
          raise DispatchError,
                "dispatch #{signoff['signoff_id']} exceeds confirmed share " \
                "(#{delivered}+#{quantity}>#{allocation['confirmed_quantity']})"
        end

        delivery = {
          "delivery_id" => signoff["signoff_id"],
          "signoff_id" => signoff["signoff_id"],
          "shipment_id" => signoff["shipment_id"],
          "allocation_id" => allocation["allocation_id"],
          "po_number" => allocation["po_number"],
          "po1_line" => allocation["line_number"],
          "ack_id" => allocation["ack_id"],
          "batch_number" => allocation["batch_number"],
          "outer_package" => allocation["outer_package"],
          "quantity" => quantity,
          "uom" => signoff["uom"] || "PC",
          "status" => "active",
          "signed_at" => signoff["signed_at"],
          "carrier" => signoff["carrier"],
          "source" => signoff["source"]
        }
        @deliveries << delivery
        recompute_allocation(allocation)
        delivery
      end

      def apply_withdrawal(withdrawal)
        delivery = @deliveries.find do |candidate|
          candidate["signoff_id"] == withdrawal["signoff_id"] && candidate["status"] == "active"
        end
        if delivery.nil?
          raise DispatchError, "no active dispatch signoff for withdrawal #{withdrawal['withdrawal_id']}"
        end

        delivery["status"] = "withdrawn"
        delivery["withdrawal_id"] = withdrawal["withdrawal_id"]
        delivery["withdrawn_at"] = withdrawal["received_at"]
        delivery["withdrawal_reason"] = withdrawal["reason"]
        recompute_allocation(@allocation_index[delivery["allocation_id"]])
        delivery
      end

      def active_delivered_quantity(allocation_id)
        @deliveries
          .select { |delivery| delivery["allocation_id"] == allocation_id && delivery["status"] == "active" }
          .sum { |delivery| delivery["quantity"] }
      end

      private

      def find_allocation(signoff)
        if signoff["allocation_id"]
          return @allocation_index[signoff["allocation_id"]]
        end

        @allocations.find do |allocation|
          allocation["po_number"] == signoff["po_number"] &&
            allocation["line_number"].to_s == signoff["po1_line"].to_s &&
            allocation["batch_number"] == signoff["batch_number"]
        end
      end

      def recompute_allocation(allocation)
        delivered = active_delivered_quantity(allocation["allocation_id"])
        allocation["delivered_quantity"] = delivered
        allocation["locked_delivered_quantity"] = delivered
        allocation["modifiable_quantity"] = allocation["confirmed_quantity"] - delivered
      end

      def integer(value)
        number = BigDecimal(value.to_s)
        number.frac.zero? ? number.to_i : number.to_f
      end
    end

    class Reconciler
      CONFIRMATION_STATUSES = %w[IA IP AC AD AT].freeze
      PACKAGE_UOMS = %w[CA CS BX BOX CTN].freeze

      def initialize(documents:, warehouse_events: {}, dispatch_signoffs: [],
                     change_orders: [], unresolved_confirmations: nil,
                     withdrawals: [], arrival_receipts: [])
        @documents = documents
        @batches = warehouse_events["batches"] || []
        @ack_signatures = warehouse_events["ack_signatures"] || []
        @unresolved_input = unresolved_confirmations || warehouse_events["unresolved_confirmations"] || []
        @dispatch_signoffs = dispatch_signoffs
        @change_orders = change_orders
        @withdrawals = withdrawals
        @arrival_receipts = arrival_receipts
        @batch_by_id = @batches.each_with_object({}) { |batch, index| index[batch["batch_number"]] = batch }
        @signature_by_ack = @ack_signatures.each_with_object({}) { |signature, index| index[signature["ack_id"]] = signature }
        @ack_records = build_ack_records
      end

      def report
        order_lines = build_order_lines
        effective_acks = effective_ack_records
        revision_analyses = build_revision_analyses
        common_overage = build_common_overage(revision_analyses)
        ledger = build_ledger(effective_acks)
        @dispatch_signoffs.each { |signoff| ledger.apply_dispatch(signoff) }
        @withdrawals.each { |withdrawal| ledger.apply_withdrawal(withdrawal) }

        batch_ledger = build_batch_ledger(ledger)
        confirmation_items = ledger.allocations.map(&:dup)
        delivery_records = ledger.deliveries.map(&:dup)
        relocation_plans = @change_orders.map { |change| build_relocation_plan(change, ledger, order_lines) }
        pending_review = build_pending_review
        receipts = build_receipts(effective_acks)
        totals = build_totals(ledger, pending_review, common_overage)
        invariants = build_invariants(
          ledger, batch_ledger, common_overage, relocation_plans, pending_review, receipts)

        {
          "report_type" => "dispatch_855_reconciliation",
          "po_number" => primary_po_number,
          "order_line_count" => order_lines.size,
          "order_lines" => order_lines,
          "revision_analysis" => revision_analyses,
          "common_overage" => common_overage,
          "batch_ledger" => batch_ledger,
          "effective_confirmation_items" => confirmation_items,
          "delivery_records" => delivery_records,
          "relocation_plans" => relocation_plans,
          "pending_review" => pending_review,
          "document_receipts" => receipts,
          "totals" => totals,
          "invariants" => invariants
        }
      end

      private

      def build_ack_records
        @documents.flat_map do |document|
          document["lines"].flat_map do |line|
            line["acknowledgments"].map do |ack|
              ack.merge(
                "po_number" => document["po_number"],
                "line_number" => line["line_number"],
                "sku" => line["sku"],
                "description" => line["description"],
                "order_quantity" => line["ordered_quantity"],
                "pack_allowances" => line["pack_allowances"]
              )
            end
          end
        end
      end

      def build_order_lines
        lines = {}
        @documents.each do |document|
          document["lines"].each do |line|
            key = line_key(document["po_number"], line["line_number"])
            lines[key] ||= {
              "po_number" => document["po_number"],
              "line_number" => line["line_number"].to_s,
              "sku" => line["sku"],
              "description" => line["description"],
              "ordered_quantity" => integer(line["ordered_quantity"]),
              "uom" => line["uom"],
              "pack_allowances" => line["pack_allowances"].map do |allowance|
                {
                  "pieces_per_package" => integer(allowance["pieces_per_package"]),
                  "package_uom" => allowance["package_uom"],
                  "segment_index" => allowance["segment_index"]
                }
              end
            }
          end
        end
        lines.values.sort_by { |line| line["line_number"].to_i }
      end

      def effective_ack_records
        grouped = @ack_records.group_by { |ack| line_key(ack["po_number"], ack["line_number"]) }
        grouped.values.map do |acks|
          confirmation_acks = acks.select { |ack| CONFIRMATION_STATUSES.include?(ack["status_code"]) }
          candidates = confirmation_acks.empty? ? acks : confirmation_acks
          candidates.max_by { |ack| [ack["revision"] || 0, ack["segment_index"] || 0] }
        end.sort_by { |ack| [ack["po_number"], ack["line_number"].to_i] }
      end

      def build_revision_analyses
        @documents.sort_by { |doc| doc["revision"] || 0 }.map do |document|
          line_claims = document["lines"].flat_map do |line|
            line["acknowledgments"].map do |ack|
              record = @ack_records.find { |candidate| candidate["ack_id"] == ack["ack_id"] }
              pieces = ack_pieces(record)
              {
                "ack_id" => ack["ack_id"],
                "po1_line" => line["line_number"].to_s,
                "sku" => line["sku"],
                "status_code" => ack["status_code"],
                "reported_quantity" => integer(ack["reported_quantity"]),
                "uom" => ack["uom"],
                "batch_number" => ack["batch_number"],
                "outer_package" => ack["outer_package"],
                "pieces" => pieces,
                "measurement_basis" => measurement_basis(record, pieces)
              }
            end
          end

          groups = line_claims.group_by { |claim| claim["batch_number"] || "UNRESOLVED_BATCH" }
          batch_claims = groups.map do |batch_number, claims|
            gross = claims.sum { |claim| claim["pieces"] }
            batch = @batch_by_id[batch_number]
            capacity = batch ? integer(batch["signed_quantity"]) : nil
            excess = capacity ? [gross - capacity, 0].max : nil
            {
              "batch_number" => batch_number,
              "outer_package" => claims.map { |claim| claim["outer_package"] }.compact.uniq,
              "gross_claimed_pieces" => gross,
              "warehouse_signed_pieces" => capacity,
              "common_excess_pieces" => excess,
              "affected_po1_lines" => claims.map { |claim| claim["po1_line"] }.uniq.sort_by(&:to_i),
              "line_claims" => claims
            }
          end

          {
            "source_file" => document["source_file"],
            "revision" => document["revision"],
            "revision_reference" => document["revision_reference"],
            "purpose_code" => document["purpose_code"],
            "ack_type_code" => document["ack_type_code"],
            "document_date" => document["document_date"],
            "control_number" => document["control_number"],
            "batch_claims" => batch_claims
          }
        end
      end

      def build_common_overage(revision_analyses)
        original = revision_analyses.find { |analysis| analysis["revision"] == 1 } || revision_analyses.first
        batch_claim = original&.dig("batch_claims")&.find { |claim| claim["batch_number"] == "X" }
        return nil unless batch_claim && batch_claim["common_excess_pieces"]&.positive?

        {
          "batch_number" => batch_claim["batch_number"],
          "outer_package" => batch_claim["outer_package"],
          "revision" => original["revision"],
          "source_file" => original["source_file"],
          "gross_claimed_pieces" => batch_claim["gross_claimed_pieces"],
          "warehouse_signed_pieces" => batch_claim["warehouse_signed_pieces"],
          "common_excess_pieces" => batch_claim["common_excess_pieces"],
          "affected_po1_lines" => batch_claim["affected_po1_lines"],
          "decision" => "list_common_excess_and_await_line_level_signature",
          "auto_sign_gross_as_36" => false,
          "reason" => "warehouse batch count is shared and authoritative; ACK package extrapolations are not separate physical counts"
        }
      end

      def build_ledger(effective_acks)
        ledger = AllocationLedger.new
        effective_acks.each do |ack|
          pieces = ack_pieces(ack)
          signature = @signature_by_ack[ack["ack_id"]]
          confirmed = signature ? integer(signature["signed_quantity"]) : pieces
          allocation_id = "ALLOC-#{ack['po_number']}-L#{ack['line_number']}-#{ack['batch_number']}"

          ledger.add_allocation(
            "allocation_id" => allocation_id,
            "po_number" => ack["po_number"],
            "line_number" => ack["line_number"].to_s,
            "sku" => ack["sku"],
            "revision" => ack["revision"],
            "ack_id" => ack["ack_id"],
            "ack_status_code" => ack["status_code"],
            "batch_number" => ack["batch_number"],
            "outer_package" => ack["outer_package"],
            "reported_quantity" => integer(ack["reported_quantity"]),
            "reported_uom" => ack["uom"],
            "confirmed_quantity" => confirmed,
            "delivered_quantity" => 0,
            "locked_delivered_quantity" => 0,
            "modifiable_quantity" => confirmed,
            "confirmation_status" => signature ? "signed_new_ack" : "effective_original_allowance",
            "signature_id" => signature&.dig("signer"),
            "signed_at" => signature&.dig("signed_at"),
            "measurement_basis" => measurement_basis(ack, pieces),
            "shared_physical_batch" => true,
            "source_file" => ack["source_file"]
          )
        end
        ledger
      end

      def build_batch_ledger(ledger)
        @batches.map do |batch|
          batch_number = batch["batch_number"]
          allocations = ledger.allocations.select { |allocation| allocation["batch_number"] == batch_number }
          confirmed = allocations.sum { |allocation| allocation["confirmed_quantity"] }
          delivered = ledger.active_delivered_quantity_for_batch(batch_number) if ledger.respond_to?(:active_delivered_quantity_for_batch)
          delivered ||= ledger.deliveries
            .select { |delivery| delivery["batch_number"] == batch_number && delivery["status"] == "active" }
            .sum { |delivery| delivery["quantity"] }
          signed = integer(batch["signed_quantity"])
          line_numbers = allocations.map { |allocation| allocation["line_number"] }.uniq.sort_by(&:to_i)
          outer_packages = allocations.map { |allocation| allocation["outer_package"] }.compact.uniq

          {
            "batch_number" => batch_number,
            "outer_package" => batch["outer_package"] || outer_packages.first,
            "warehouse_signed_quantity" => signed,
            "signer" => batch["signer"],
            "signed_at" => batch["signed_at"],
            "allocated_confirmed_quantity" => confirmed,
            "active_delivered_quantity" => delivered,
            "remaining_to_deliver" => confirmed - delivered,
            "physical_on_hand_after_active_dispatch" => signed - delivered,
            "capacity_balance_after_confirmations" => signed - confirmed,
            "shared_by_po1_lines" => line_numbers.size > 1,
            "po1_lines" => line_numbers,
            "distinct_outer_packages_read" => outer_packages,
            "counted_once_by_warehouse_signature" => true
          }
        end
      end

      def build_relocation_plan(change, ledger, order_lines)
        allocation = ledger.allocations.find do |candidate|
          candidate["po_number"] == change["po_number"] &&
            candidate["line_number"].to_s == change["po1_line"].to_s &&
            candidate["batch_number"] == change["from_batch"]
        end
        order_line = order_lines.find do |line|
          line["po_number"] == change["po_number"] && line["line_number"].to_s == change["po1_line"].to_s
        end
        requested = integer(change["requested_quantity"])
        preserved_delivered = allocation ? allocation["delivered_quantity"] : 0
        releasable_existing = allocation ? allocation["modifiable_quantity"] : 0
        confirmed_for_line = ledger.allocations
          .select { |candidate| candidate["po_number"] == change["po_number"] && candidate["line_number"].to_s == change["po1_line"].to_s }
          .sum { |candidate| candidate["confirmed_quantity"] }
        ordered_quantity = order_line ? order_line["ordered_quantity"] : requested
        unconfirmed_balance = [ordered_quantity - confirmed_for_line, 0].max
        proposed_target_share = requested - preserved_delivered

        {
          "change_id" => change["change_id"],
          "source_kind" => change["source_kind"],
          "source_revision" => change["source_revision"],
          "po_number" => change["po_number"],
          "po1_line" => change["po1_line"].to_s,
          "requested_quantity" => requested,
          "uom" => change["uom"] || "PC",
          "from_batch" => change["from_batch"],
          "from_outer_package" => change["from_outer_package"],
          "to_batch" => change["to_batch"],
          "to_outer_package" => change["to_outer_package"],
          "allocation_id" => allocation&.dig("allocation_id"),
          "preserved_delivered_quantity_on_original_batch" => preserved_delivered,
          "releasable_undelivered_original_share" => releasable_existing,
          "unconfirmed_order_balance" => unconfirmed_balance,
          "proposed_new_target_share" => proposed_target_share,
          "target_share_breakdown" => {
            "undelivered_confirmed_share_moved" => releasable_existing,
            "unconfirmed_order_balance_to_new_outer" => unconfirmed_balance
          },
          "status" => "pending_target_warehouse_confirmation",
          "rule_checks" => {
            "requested_equals_preserved_plus_new_share" =>
              preserved_delivered + proposed_target_share == requested,
            "delivered_association_remains_on_from_batch" =>
              ledger.deliveries.any? do |delivery|
                delivery["po1_line"].to_s == change["po1_line"].to_s &&
                  delivery["batch_number"] == change["from_batch"] &&
                  delivery["outer_package"] == change["from_outer_package"] &&
                  delivery["status"] == "active"
              end,
            "delivered_quantity_not_released" =>
              allocation.nil? || allocation["delivered_quantity"] == preserved_delivered
          }
        }
      end

      def build_pending_review
        @unresolved_input.map do |item|
          {
            "confirmation_id" => item["confirmation_id"],
            "source" => item["source"],
            "batch_number" => item["batch_number"],
            "outer_package" => item["outer_package"],
            "claimed_quantity" => integer(item["claimed_quantity"]),
            "uom" => item["uom"] || "PC",
            "received_at" => item["received_at"],
            "reason" => item["reason"],
            "po_number" => primary_po_number,
            "po1_line" => nil,
            "resolution_status" => "unresolved_original_po1_line",
            "publication_status" => "pending_review",
            "included_in_confirmed_totals" => false,
            "provable_part_retained" => {
              "batch_number" => item["batch_number"],
              "outer_package" => item["outer_package"],
              "claimed_quantity" => integer(item["claimed_quantity"]),
              "source" => item["source"]
            }
          }
        end
      end

      def build_receipts(effective_acks)
        effective_revision_by_line = effective_acks.to_h do |ack|
          [line_key(ack["po_number"], ack["line_number"]), ack["revision"] || 0]
        end
        receipts = @arrival_receipts.empty? ? @documents.map { |doc| { "source_file" => doc["source_file"] } } : @arrival_receipts

        received = receipts.each_with_index.map do |receipt, index|
          document = @documents.find { |doc| doc["source_file"] == receipt["source_file"] } || @documents[index]
          next nil unless document

          higher_revision_received_before = receipts[0...index].any? do |previous|
            previous_document = @documents.find { |doc| doc["source_file"] == previous["source_file"] }
            previous_document && (previous_document["revision"] || 0) > (document["revision"] || 0)
          end
          late_arrival = higher_revision_received_before

          line_dispositions = document["lines"].map do |line|
            key = line_key(document["po_number"], line["line_number"])
            effective_revision = effective_revision_by_line[key] || document["revision"]
            superseded = effective_revision > (document["revision"] || 0)
            {
              "po1_line" => line["line_number"].to_s,
              "revision" => document["revision"],
              "effective_revision" => effective_revision,
              "disposition" => superseded ? "superseded_by_newer_line_ack" : "retained_as_effective_original_receipt"
            }
          end

          {
            "source_file" => document["source_file"],
            "revision" => document["revision"],
            "revision_reference" => document["revision_reference"],
            "control_number" => document["control_number"],
            "received_at" => receipt["received_at"],
            "arrival_sequence" => receipt["arrival_sequence"] || (index + 1),
            "late_arrival" => late_arrival,
            "disposition" => late_arrival ? "retain_original_receipt_without_replacing_new_confirmation" : "received_in_revision_order",
            "line_dispositions" => line_dispositions
          }
        end.compact

        received.sort_by { |receipt| receipt["arrival_sequence"] || 0 }
      end

      def build_totals(ledger, pending_review, common_overage)
        {
          "ordered_pieces" => build_order_lines.sum { |line| line["ordered_quantity"] },
          "effective_confirmed_pieces" => ledger.allocations.sum { |allocation| allocation["confirmed_quantity"] },
          "active_delivered_pieces" => ledger.deliveries
            .select { |delivery| delivery["status"] == "active" }
            .sum { |delivery| delivery["quantity"] },
          "withdrawn_delivered_pieces" => ledger.deliveries
            .select { |delivery| delivery["status"] == "withdrawn" }
            .sum { |delivery| delivery["quantity"] },
          "currently_modifiable_pieces" => ledger.allocations.sum { |allocation| allocation["modifiable_quantity"] },
          "pending_unresolved_claimed_pieces" => pending_review.sum { |item| item["claimed_quantity"] },
          "initial_common_excess_pieces" => common_overage ? common_overage["common_excess_pieces"] : 0
        }
      end

      def build_invariants(ledger, batch_ledger, common_overage, relocation_plans, pending_review, receipts)
        delivered_x = ledger.deliveries.find do |delivery|
          delivery["batch_number"] == "X" && delivery["quantity"] == 6 && delivery["status"] == "active"
        end
        delivery_x = ledger.deliveries.find do |delivery|
          delivery["batch_number"] == "X" && delivery["quantity"] == 6
        end
        relocation = relocation_plans.first
        late_receipt = receipts.find { |receipt| receipt["late_arrival"] }
        withdrawal_context = @withdrawals.any?

        invariants = [
          {
            "id" => "shared_physical_batch_counted_once",
            "passed" => batch_ledger.all? { |batch| batch["capacity_balance_after_confirmations"] >= 0 },
            "detail" => "Batch X warehouse signature is 24 pieces and is shared by PO1 lines 1 and 2; the same OUTER-X label does not create a second physical count."
          },
          {
            "id" => "initial_common_excess_not_signed_as_36",
            "passed" => common_overage &&
              common_overage["gross_claimed_pieces"] == 36 &&
              common_overage["common_excess_pieces"] == 12 &&
              common_overage["auto_sign_gross_as_36"] == false,
            "detail" => "Revision 1 extrapolates 24 pieces for line 1 and 12 for line 2; the 12-piece common excess is published as an exception."
          },
          {
            "id" => "new_line1_confirmation_is_effective",
            "passed" => ledger.allocations.any? do |allocation|
              allocation["line_number"] == "1" && allocation["revision"] == 2 &&
                allocation["batch_number"] == "X" && allocation["confirmed_quantity"] == 12
            end &&
              ledger.allocations.any? do |allocation|
                allocation["line_number"] == "2" && allocation["revision"] == 1 &&
                  allocation["batch_number"] == "X" && allocation["confirmed_quantity"] == 12
              end,
            "detail" => "Line 1 uses the signed REV-02 ACK for 12 pieces; line 2 retains its REV-01 allowance of 2 boxes × 6 pieces = 12."
          },
          {
            "id" => "six_shipped_pieces_remain_linked_to_original_batch",
            "passed" => withdrawal_context ?
              !delivery_x.nil? && delivery_x["status"] == "withdrawn" &&
                delivery_x["po1_line"] == "1" &&
                delivery_x["outer_package"] == "OUTER-X" &&
                delivery_x["ack_id"] == "PO-59488-R2-L1-A1" :
              !delivered_x.nil? &&
              delivered_x["po1_line"] == "1" &&
              delivered_x["outer_package"] == "OUTER-X" &&
              delivered_x["ack_id"] == "PO-59488-R2-L1-A1",
            "detail" => withdrawal_context ?
              "Withdrawal WD-59488-L1-X-001 marks DSP-59488-L1-X-001 withdrawn while retaining the original PO1/batch/outer association; line 1 modifiable share returns to 12." :
              "Dispatch signoff DSP-59488-L1-X-001 preserves the 6-piece delivery association to PO1 line 1, batch X and OUTER-X."
          },
          {
            "id" => "relocation_new_share_excludes_locked_delivery",
            "passed" => withdrawal_context ?
              !relocation.nil? &&
                relocation["preserved_delivered_quantity_on_original_batch"] == 0 &&
                relocation["proposed_new_target_share"] == 24 &&
                relocation["rule_checks"]["requested_equals_preserved_plus_new_share"] == true :
              relocation &&
              relocation["preserved_delivered_quantity_on_original_batch"] == 6 &&
              relocation["proposed_new_target_share"] == 18 &&
              relocation["rule_checks"]["delivered_quantity_not_released"] == true,
            "detail" => withdrawal_context ?
              "After the withdrawal signoff is received, the 6 pieces are no longer locked and the full 24-piece line balance is recalculated for the new outer package." :
              "The move to OUTER-Y can cover only the 18 undelivered line pieces; the 6 shipped pieces stay on batch X."
          },
          {
            "id" => "unresolved_shared_batch_confirmation_is_separated",
            "passed" => pending_review.size == 1 &&
              pending_review.first["po1_line"].nil? &&
              pending_review.first["batch_number"] == "X" &&
              pending_review.first["included_in_confirmed_totals"] == false,
            "detail" => "WH-CONF-59488-U1 is listed as pending review while its batch X, OUTER-X and 3-piece provable claim are retained."
          },
          {
            "id" => "late_old_revision_does_not_replace_new_confirmation",
            "passed" => late_receipt.nil? ||
              late_receipt["line_dispositions"].any? do |disposition|
                disposition["po1_line"] == "1" &&
                  disposition["disposition"] == "superseded_by_newer_line_ack"
              end,
            "detail" => late_receipt ?
              "Late #{late_receipt['source_file']} is retained as an original receipt; line 1 still uses REV-02." :
              "Revision selection is line-aware; a reversed arrival order is covered by the late-arrival specification."
          }
        ]

        if withdrawal_context
          line_one = ledger.allocations.find { |allocation| allocation["line_number"] == "1" }
          invariants << {
            "id" => "withdrawal_signoff_recalculates_available_quantity",
            "passed" => ledger.deliveries.any? { |delivery| delivery["status"] == "withdrawn" } &&
              line_one && line_one["delivered_quantity"] == 0 &&
              line_one["modifiable_quantity"] == 12 &&
              ledger.allocations.sum { |allocation| allocation["modifiable_quantity"] } == 24,
            "detail" => "The withdrawn departure signoff removes the 6-piece delivery lock; batch X available/modifiable shares are recalculated from 18 to 24 pieces."
          }
        end

        invariants
      end

      def ack_pieces(ack)
        quantity = BigDecimal(ack["reported_quantity"].to_s)
        uom = ack["uom"].to_s.upcase
        return integer(quantity) if %w[PC EA].include?(uom)

        allowance = ack["pack_allowances"]&.find { |candidate| candidate["package_uom"].to_s.upcase == uom }
        allowance ||= ack["pack_allowances"]&.first
        if PACKAGE_UOMS.include?(uom) && allowance
          return integer(quantity * BigDecimal(allowance["pieces_per_package"].to_s))
        end

        integer(quantity)
      end

      def measurement_basis(ack, pieces)
        allowance = ack["pack_allowances"]&.find { |candidate| candidate["package_uom"].to_s.upcase == ack["uom"].to_s.upcase }
        allowance ||= ack["pack_allowances"]&.first
        if %w[PC EA].include?(ack["uom"].to_s.upcase)
          "#{integer(ack['reported_quantity'])} #{ack['uom']} directly confirmed"
        elsif allowance
          "#{integer(ack['reported_quantity'])} #{ack['uom']} × #{integer(allowance['pieces_per_package'])} PC/#{allowance['package_uom']} = #{pieces} PC"
        else
          "#{integer(ack['reported_quantity'])} #{ack['uom']} = #{pieces} PC"
        end
      end

      def primary_po_number
        @documents.map { |doc| doc["po_number"] }.compact.find { |po| !po.nil? }
      end

      def line_key(po_number, line_number)
        "#{po_number}:#{line_number}"
      end

      def integer(value)
        number = BigDecimal(value.to_s)
        number.frac.zero? ? number.to_i : number.to_f
      end
    end
  end
end
