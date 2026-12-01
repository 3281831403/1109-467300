# frozen_string_literal: true

module Creek
  module MoveTable
    # Renders a CorrectionOrder as the human-readable 更正单 that records
    # which cell and which name every affected cell actually consulted.
    module Report
      module_function

      def render_markdown(order)
        report = order.to_h
        lines = []
        lines << '# 移库表同批更正单（Creek 核稿）'
        lines << ''
        lines << "- 题目：#{report['question']}"
        lines << "- 拟稿批次：#{report['spec_title']}（`#{report['draft']}`）"
        lines << "- 原 XLSX（只读核稿，未改写）：`#{report['xlsx']}`"
        lines << "- 核稿工作表：`#{report['sheet']}`"
        lines << "- 生成时间（UTC）：#{report['generated_at']}"
        lines << ''

        if report['status'] == 'accepted'
          render_accepted(lines, report)
        else
          render_blocked(lines, report)
        end

        render_combinations(lines, report)
        lines << ''
        lines << '---'
        lines << '由 `creek-move-table-review` 基于原表数据验证列表生成；所有受核格均取同一份拟稿赋值。'
        lines.join("\n") + "\n"
      end

      def render_accepted(lines, report)
        summary = report['summary']
        lines << '## 结论'
        lines << ''
        lines << "✅ 找到代价最低的同批可收更正：评估 #{summary['combinations_evaluated']} 份候选组合，" \
                 "其中 #{summary['acceptable_combinations']} 份同批可收；最低总成本 **#{summary['total_cost']}**，" \
                 "共改动 #{summary['changed_cells']} 格；同一份拟稿下复核 #{summary['checked_cell_count']} 个带列表验证的格。"
        lines << ''

        lines << '## 一、最优更正（最低代价）'
        lines << ''
        lines << '| 受核格 | 原值 | 拟签值 | 候选成本 | 改动 |'
        lines << '|---|---|---|---:|---|'
        report['chosen'].each do |choice|
          lines << "| `#{choice['cell']}` | #{format_value(choice['original'])} | **#{format_value(choice['proposed'])}** | #{choice['candidate_cost']} | #{choice['changed'] ? '是' : '否'} |"
        end
        lines << ''
        report['mandatory'].each do |mandatory|
          mark = mandatory['satisfied'] ? '✅ 已满足' : '❌ 未满足'
          lines << "- 强制变更 `#{mandatory['cell']}` 必须为 `#{format_value(mandatory['required'])}`：#{mark}（拟稿实际值 `#{format_value(mandatory['actual'])}`）#{mandatory['note'] ? "；#{mandatory['note']}" : ''}"
        end
        lines << ''

        lines << '## 二、逐格核稿轨迹（全部取同一份拟稿）'
        lines << ''
        report['checks'].each { |check| render_check(lines, check) }
      end

      def render_blocked(lines, report)
        blocked = report['blocked'] || {}
        lines << '## 结论'
        lines << ''
        lines << '❌ 所有满足强制变更的候选组合都无法通过原表联动名单，**没有同批可收更正**。'
        lines << ''
        lines << '## 一、卡住的格与两份名单'
        lines << ''
        lines << "- 卡住的格：#{Array(blocked['stuck_cells']).map { |cell| "`#{cell}`" }.join('、')}"
        if blocked['reason'] == 'mandatory_unreachable'
          lines << '- 强制变更在供应方候选中没有可取值，需先补充候选。'
        end
        lines << ''
        (blocked['lists'] || []).each_with_index do |entry, index|
          render_list_entry(lines, entry, index + 1)
        end
        lines << ''

        lines << '## 二、诊断组合（满足强制变更中成本最低的一份）'
        lines << ''
        diagnostic = blocked['diagnostic_combo'] || {}
        assignment = diagnostic['assignment'] || {}
        lines << "- 赋值：#{assignment.map { |cell, value| "`#{cell}`=#{format_value(value)}" }.join('，')}"
        lines << "- 成本：#{diagnostic['cost']}；名单合法：#{diagnostic['feasible'] ? '是' : '否'}"
        lines << ''

        lines << '## 三、逐格核稿轨迹'
        lines << ''
        (report['checks'] || []).each { |check| render_check(lines, check) }
      end

      def render_check(lines, check)
        mark = check['verdict'] == 'pass' ? '✅ 通过' : '❌ 不通过'
        lines << "### `#{check['cell']}` — #{mark}"
        lines << ''
        lines << "- 原验证规则：sqref=`#{check['rule_sqref']}`，`#{check['rule_formula1']}`；" \
                 "按原起点 `#{check['anchor']}` 平移后本格实际公式：`#{check['effective_formula']}`"
        lines << "- 同份拟稿取值：`#{format_value(check['assigned_value'])}`"
        check['consulted_cells'].each do |consulted|
          lines << "- 实际查过的格：`#{consulted['cell']}` = `#{format_value(consulted['value'])}`（来源 `#{consulted['via']}`）"
        end
        check['consulted_names'].each do |name_step|
          scope = name_step['scope_sheet'] ? "#{name_step['scope']}，实际关联工作表 `#{name_step['scope_sheet']}`" : name_step['scope']
          lines << "- 实际解析的名字：`#{name_step['name']}`（#{scope}）→ 定义 `#{name_step['refers_to']}`"
        end
        check['consulted_ranges'].each do |range_step|
          lines << "- 实际读取名单位置：`#{range_step['sheet']}!#{range_step['range']}`（#{range_step['locations'].map { |loc| "`#{loc}`" }.join('、')}）"
        end
        if check['error']
          if check['error']['kind'] == 'name_cycle'
            lines << "- ⚠️ 名字解析回指循环：#{check['error']['chain'].map { |name| "`#{name}`" }.join(' → ')}"
          else
            lines << "- ⚠️ 名单解析失败：#{check['error']['message']}"
          end
        end
        lines << "- 本格有效名单：#{check['list_values'].empty? ? '（空/无法解析）' : check['list_values'].map { |value| "`#{format_value(value)}`" }.join('、')}"
        unless check['verdict'] == 'pass'
          lines << "- 不通过原因：#{check['failure_reason']}"
        end
        lines << ''
      end

      def render_list_entry(lines, entry, index)
        title = entry['cell']
        lines << "### 名单#{to_cn(index)}：`#{title}`"
        lines << ''
        lines << "- 本格拟取值：`#{format_value(entry['assigned_value'])}`；实际公式：`#{entry['effective_formula']}`"
        (entry['consulted_cells'] || []).each do |consulted|
          lines << "- 查格：`#{consulted['cell']}` = `#{format_value(consulted['value'])}`（`#{consulted['via']}`）"
        end
        (entry['consulted_names'] || []).each do |name_step|
          scope = name_step['scope_sheet'] ? "#{name_step['scope']}，原工作表 `#{name_step['scope_sheet']}`" : name_step['scope']
          lines << "- 查名：`#{name_step['name']}`（#{scope}）→ `#{name_step['refers_to']}`"
        end
        (entry['consulted_ranges'] || []).each do |range_step|
          lines << "- 名单位置：`#{range_step['sheet']}!#{range_step['range']}`，取值 #{range_step['values'].map { |value| "`#{format_value(value)}`" }.join('、')}"
        end
        if entry['error'] && entry['error']['kind'] == 'name_cycle'
          lines << "- ⚠️ 回指循环链：#{entry['error']['chain'].map { |name| "`#{name}`" }.join(' → ')}"
        end
        lines << "- 本份名单取值：#{(entry['list_values'] || []).map { |value| "`#{format_value(value)}`" }.join('、') || '（无法解析）'}"
        lines << ''
      end

      def render_combinations(lines, report)
        lines << '## 三、候选组合与成本对照'
        lines << ''
        lines << '| 组合赋值 | 成本 | 强制变更 | 名单联合合法 | 同批可收 | 失败点 |'
        lines << '|---|---:|:---:|:---:|:---:|---|'
        (report['combinations'] || []).each do |combo|
          assignment = (combo['assignment'] || {}).map { |cell, value| "#{cell.split('!').last}=#{format_value(value)}" }.join('，')
          failures = (combo['failures'] || []).map do |failure|
            detail = failure['cell'].to_s.split('!').last
            if failure['cycle_chain']
              "#{detail}:名字循环[#{failure['cycle_chain'].join('→')}]"
            else
              "#{detail}:#{failure['reason']}"
            end
          end.join('；')
          lines << "| #{assignment} | #{combo['cost']} | #{yes_no(combo['mandatory_satisfied'])} | #{yes_no(combo['feasible'])} | " \
                   "#{combo['acceptable'] ? '✅' : '—'} | #{failures.empty? ? '—' : escape_table(failures)} |"
        end
        lines << ''
      end

      def format_value(value)
        return '∅' if value.nil?
        value.to_s
      end

      def yes_no(value)
        value ? '是' : '否'
      end

      def to_cn(number)
        %w[一 二 三 四 五 六 七 八 九 十][number - 1] || number.to_s
      end

      def escape_table(text)
        text.to_s.gsub('|', '\\|').gsub("\n", ' ')
      end
    end
  end
end
