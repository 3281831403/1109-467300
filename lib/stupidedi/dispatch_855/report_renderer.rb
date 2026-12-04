# frozen_string_literal: true

module Stupidedi
  module Dispatch855
    module ReportRenderer
      module_function

      STATUS_LABELS = {
        "signed_new_ack" => "已签新 ACK",
        "effective_original_allowance" => "原许可继续有效",
        "active" => "已发车",
        "withdrawn" => "已撤回",
        "pending_review" => "待核",
        "received_in_revision_order" => "按修订顺序接收",
        "retain_original_receipt_without_replacing_new_confirmation" => "保留旧回执，不覆盖新确认",
        "superseded_by_newer_line_ack" => "被更新行 ACK 取代",
        "retained_as_effective_original_receipt" => "保留为有效原回执"
      }.freeze

      def markdown(report)
        lines = []
        lines << "# 855 分拨确认与交货批次还原"
        lines << ""
        lines << "- 采购订单：`#{report['po_number']}`"
        lines << "- 原始 PO1 行数：#{report['order_line_count']}"
        lines << "- 有效确认量：#{total(report, 'effective_confirmed_pieces')} 件"
        lines << "- 已实际发车：#{total(report, 'active_delivered_pieces')} 件"
        lines << "- 仍可改份额：#{total(report, 'currently_modifiable_pieces')} 件"
        lines << "- 初始共同超量：#{total(report, 'initial_common_excess_pieces')} 件"
        lines << "- 未确定原行待核：#{total(report, 'pending_unresolved_claimed_pieces')} 件"
        lines << ""

        render_confirmation_items(lines, report)
        render_delivery_records(lines, report)
        render_batch_ledger(lines, report)
        render_common_overage(lines, report)
        render_revision_analysis(lines, report)
        render_relocation_plans(lines, report)
        render_pending_review(lines, report)
        render_receipts(lines, report)
        render_invariants(lines, report)
        lines.join("\n") + "\n"
      end

      def render_confirmation_items(lines, report)
        lines << "## 有效确认项"
        lines << ""
        lines << "| 确认项 / ACK | 修订 | 原 PO1 行 | 货品 | 原批号 | 外包装 | 计量与许可 | 确认量(件) | 已交货(件) | 仍可改(件) | 状态 |"
        lines << "|---|---:|---:|---|---|---|---|---:|---:|---:|---|"
        report["effective_confirmation_items"].each do |item|
          lines << [
            code(item["ack_id"]),
            item["revision"],
            item["line_number"],
            text(item["sku"]),
            code(item["batch_number"]),
            code(item["outer_package"]),
            text(item["measurement_basis"]),
            item["confirmed_quantity"],
            item["delivered_quantity"],
            item["modifiable_quantity"],
            status_label(item["confirmation_status"])
          ].join(" | ").then { |row| "| #{row} |" }
        end
        lines << ""
      end

      def render_delivery_records(lines, report)
        lines << "## 已交货关联"
        lines << ""
        if report["delivery_records"].empty?
          lines << "无有效发车签单。"
        else
          lines << "| 发车签单 | 发运单 | PO1 行 | 确认项 | 原批号 | 外包装 | 数量(件) | 状态 | 时间 |"
          lines << "|---|---|---:|---|---|---|---:|---|---|"
          report["delivery_records"].each do |delivery|
            lines << "| #{code(delivery['signoff_id'])} | #{code(delivery['shipment_id'])} | #{delivery['po1_line']} | #{code(delivery['ack_id'])} | #{code(delivery['batch_number'])} | #{code(delivery['outer_package'])} | #{delivery['quantity']} | #{status_label(delivery['status'])} | #{text(delivery['signed_at'])} |"
          end
        end
        lines << ""
      end

      def render_batch_ledger(lines, report)
        lines << "## 实物批次共用台账"
        lines << ""
        lines << "| 批号 | 外包装 | 库房签收总件数 | 多行确认合计 | 已发车 | 待交货 | 发车后实物结存 | 确认后容量余额 | 共用 PO1 行 |"
        lines << "|---|---|---:|---:|---:|---:|---:|---:|---|"
        report["batch_ledger"].each do |batch|
          lines << [
            code(batch["batch_number"]),
            code(batch["outer_package"]),
            batch["warehouse_signed_quantity"],
            batch["allocated_confirmed_quantity"],
            batch["active_delivered_quantity"],
            batch["remaining_to_deliver"],
            batch["physical_on_hand_after_active_dispatch"],
            batch["capacity_balance_after_confirmations"],
            batch["po1_lines"].map { |line| "L#{line}" }.join(", ")
          ].join(" | ").then { |row| "| #{row} |" }
        end
        lines << ""
        lines << "同一外包装号 `OUTER-X` 被两行 ACK 读到，但批次 `X` 的 24 实件只按库房签收计数一次。"
        lines << ""
      end

      def render_common_overage(lines, report)
        overage = report["common_overage"]
        lines << "## 初始共同超量"
        lines << ""
        if overage.nil?
          lines << "未发现共同超量。"
        else
          lines << "- 来源修订：`#{overage['source_file']}` / REV-#{overage['revision']}"
          lines << "- 批次：`#{overage['batch_number']}`；外包装：`#{overage['outer_package'].join(', ')}`"
          lines << "- ACK 外推毛量：#{overage['gross_claimed_pieces']} 件；库房实签：#{overage['warehouse_signed_pieces']} 件；共同超量：#{overage['common_excess_pieces']} 件"
          lines << "- 涉及原行：#{overage['affected_po1_lines'].map { |line| "L#{line}" }.join(', ')}"
          lines << "- 处理：#{overage['decision']}；不得自动签成 #{overage['gross_claimed_pieces']} 件。"
        end
        lines << ""
      end

      def render_revision_analysis(lines, report)
        lines << "## 两份 855 修订的 PO1/ACK 还原"
        lines << ""
        report["revision_analysis"].each do |analysis|
          lines << "### #{analysis['revision_reference']} — `#{analysis['source_file']}`"
          lines << ""
          lines << "- BAK：purpose=`#{analysis['purpose_code']}`，ack=`#{analysis['ack_type_code']}`，日期=`#{analysis['document_date']}`，ST=`#{analysis['control_number']}`"
          analysis["batch_claims"].each do |claim|
            lines << "- 批次 `#{claim['batch_number']}`：ACK 毛量 #{claim['gross_claimed_pieces']} 件；库房签收 #{claim['warehouse_signed_pieces'].nil? ? '未提供' : claim['warehouse_signed_pieces']} 件；超量 #{claim['common_excess_pieces'].nil? ? '未核算' : claim['common_excess_pieces']} 件；行 #{claim['affected_po1_lines'].map { |line| "L#{line}" }.join(', ')}"
            claim["line_claims"].each do |claim_line|
              lines << "  - `#{claim_line['ack_id']}` PO1 L#{claim_line['po1_line']} #{claim_line['sku']}：#{claim_line['measurement_basis']}"
            end
          end
          lines << ""
        end
      end

      def render_relocation_plans(lines, report)
        lines << "## 换外包装修订份额"
        lines << ""
        if report["relocation_plans"].empty?
          lines << "无换包请求。"
        else
          report["relocation_plans"].each do |plan|
            lines << "- `#{plan['change_id']}`：L#{plan['po1_line']} 从 `#{plan['from_batch']}`/`#{plan['from_outer_package']}` 换到 `#{plan['to_batch']}`/`#{plan['to_outer_package']}`"
            lines << "- 请求全量 #{plan['requested_quantity']} 件；保留在原批次的已发车锁定份额 #{plan['preserved_delivered_quantity_on_original_batch']} 件；新目标份额 #{plan['proposed_new_target_share']} 件。"
            lines << "- 新份额构成：未交确认份额移动 #{plan['target_share_breakdown']['undelivered_confirmed_share_moved']} 件 + 订单未确认余额 #{plan['target_share_breakdown']['unconfirmed_order_balance_to_new_outer']} 件。"
            lines << "- 状态：#{plan['status']}；原发车关联仍在原仓：#{plan['rule_checks']['delivered_association_remains_on_from_batch'] ? '是' : '否'}。"
          end
        end
        lines << ""
      end

      def render_pending_review(lines, report)
        lines << "## 待核确认"
        lines << ""
        if report["pending_review"].empty?
          lines << "无待核项。"
        else
          lines << "| 确认号 | 批次 | 外包装 | 申报量(件) | 缺失信息 | 保留的可证实部分 |"
          lines << "|---|---|---|---:|---|---|"
          report["pending_review"].each do |item|
            provable = "#{item['provable_part_retained']['batch_number']}/#{item['provable_part_retained']['outer_package']}/#{item['provable_part_retained']['claimed_quantity']} PC"
            lines << "| #{code(item['confirmation_id'])} | #{code(item['batch_number'])} | #{code(item['outer_package'])} | #{item['claimed_quantity']} | #{text(item['reason'])} | #{code(provable)} |"
          end
        end
        lines << ""
      end

      def render_receipts(lines, report)
        lines << "## 修订回执与迟到处理"
        lines << ""
        lines << "| 文件 | 修订 | 到达时间 | 迟到 | 处置 | 分行结果 |"
        lines << "|---|---:|---|---|---|---|"
        report["document_receipts"].each do |receipt|
          dispositions = receipt["line_dispositions"].map do |disposition|
            "L#{disposition['po1_line']}: #{status_label(disposition['disposition'])}"
          end.join("; ")
          lines << "| #{code(receipt['source_file'])} | R#{receipt['revision']} | #{text(receipt['received_at'])} | #{receipt['late_arrival'] ? '是' : '否'} | #{status_label(receipt['disposition'])} | #{text(dispositions)} |"
        end
        lines << ""
      end

      def render_invariants(lines, report)
        lines << "## 发布前不变量"
        lines << ""
        report["invariants"].each do |invariant|
          marker = invariant["passed"] ? "PASS" : "FAIL"
          lines << "- **#{marker}** `#{invariant['id']}`：#{invariant['detail']}"
        end
        lines << ""
      end

      def total(report, key)
        report.dig("totals", key) || 0
      end

      def status_label(value)
        STATUS_LABELS[value] || text(value)
      end

      def text(value)
        return "—" if value.nil? || value.to_s.empty?
        value.to_s.gsub("|", "\\|")
      end

      def code(value)
        return "—" if value.nil? || value.to_s.empty?
        "`#{value}`"
      end
    end
  end
end
