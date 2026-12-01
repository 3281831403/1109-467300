module MARC
  module YearCheck
    # Renders the structured Report data as openable Chinese Markdown and
    # as the standalone stamp table.
    module Renderer
      module_function

      def years_compact(years)
        values = Array(years).map(&:to_i).sort.uniq
        return "（无可行年份）" if values.empty?

        ranges = []
        start = previous = values.first
        values[1..].each do |year|
          if year == previous + 1
            previous = year
          else
            ranges << [start, previous]
            start = previous = year
          end
        end
        ranges << [start, previous]
        ranges.map { |first, last| first == last ? first.to_s : "#{first}–#{last}" }.join("、")
      end

      def cell(value)
        text = value.nil? ? "" : value.to_s
        text.gsub("|", "\\|").gsub(/\r?\n/, " ").strip
      end

      def mask_or_dash(value)
        value.nil? || value.empty? ? "—" : "`#{cell(value)}`"
      end

      def markdown(data)
        version = data["receipt_version"]
        lines = []
        lines << "# 离线核年报告 · 勘误版本 v#{version}"
        lines << ""
        lines << "> 联合馆 Ruby MARC 离线核年入口生成；日期字符均用 `MARC::Reader` 从原编目票真实读取，源票不被改写。"
        lines << ""
        lines << "- 引擎：`MARC::YearCheck` #{data["engine_version"]}"
        lines << "- 生成时间：#{data["generated_at"]}"
        lines << "- 核查包：#{cell(data.dig("package", "title")) || "—"}（#{cell(data.dig("package", "dir")) || "内存包"}）"
        lines << "- 原票 001：#{Array(data.dig("package", "record_tickets")).map { |ticket| "`#{cell(ticket)}`" }.join("、")}"
        lines << "- 本版收到勘误：#{data["errata"].size} 张；全局可行分配方案：#{data["global_solutions_count"]} 个"
        lines << ""

        render_verdict(lines, data)
        render_stamps(lines, data)
        render_groups(lines, data)
        render_errata(lines, data)
        render_multiple_correspondences(lines, data)
        render_group_alone(lines, data)
        render_conflicts(lines, data)
        render_standalone(lines, data)
        render_ignored(lines, data)
        render_dc_note(lines, data)

        lines << ""
        lines << "---"
        lines << "结构化数据见同目录 `year-check-report-v#{version}.json`；盖章表见 `stamps-v#{version}.md` / `stamps-v#{version}.json`。"
        lines.join("\n") + "\n"
      end

      def stamps_markdown(data)
        version = data["receipt_version"]
        lines = []
        lines << "# 签发年盖章表 · 勘误版本 v#{version}"
        lines << ""
        lines << "结论：#{data["verdict"] == "can_stamp_all" ? "本版可给所有相关组同时签发行年" : "本版不能给所有组同时盖章（仅独立卷照常）"}"
        lines << ""
        lines << "| 批次 | 组 | 原票号 001 | 签发原发行年 | 解析日期字符 | 实际使用勘误 | 勘误掩码 | 原字段读取字符 |"
        lines << "| --- | --- | --- | --- | --- | --- | --- | --- |"
        data["stamps"].each do |stamp|
          assignment = stamp["assignment"]
          erratum = assignment && assignment["erratum"]
          lines << [
            cell(stamp["batch"]),
            cell(stamp["group_id"]),
            "`#{cell(stamp["original_ticket"])}`",
            "**#{cell(stamp["year"])}**",
            "`#{cell(stamp["resolved_date"])}`",
            erratum ? "#{cell(erratum["sheet_id"])}（原票号 #{cell(erratum["source_ticket"])}）" : "独立卷，无勘误",
            erratum ? "`#{cell(erratum["mask"])}`" : "—",
            stamp["original_field_characters_before"] ? "`#{cell(stamp["original_field_characters_before"])}`" : "—"
          ].join(" | ").then { |row| "| #{row} |" }
        end
        lines << ""
        lines.join("\n") + "\n"
      end

      def render_verdict(lines, data)
        lines << "## 一、核年结论"
        lines << ""
        if data["verdict"] == "can_stamp_all"
          lines << "**✅ 按勘误版本 v#{data["receipt_version"]}：所有相关册可一起可行，两批（及独立卷）均能签发行年。**"
        else
          lines << "**⛔ 按勘误版本 v#{data["receipt_version"]}：两组不能同时盖章；最小受影响册组与冲突原票见第七节，独立卷照常核年。**"
        end
        lines << ""
        lines << "规则基线：008 的 `u` 只替换所在数字位；008/06 为 `r` 时 `008[7-10]` 是本次重印年、`008[11-14]` 是原版年；264 只认第二指示符 `1` 的出版项；版权另查；同一已证初版只有一个原发行年；译本不早于原版；每张真实勘误只应用一处。"
        lines << ""
      end

      def render_stamps(lines, data)
        lines << "## 二、盖章签发年"
        lines << ""
        if data["stamps"].empty?
          lines << "本版没有可全局盖章的批次（独立卷也未提供）。"
        else
          lines << "| 批次 | 组 | 初版原票 001 | 签发年 | 解析字符 | 所用勘误 → 原字段 |"
          lines << "| --- | --- | --- | --- | --- | --- |"
          data["stamps"].each do |stamp|
            assignment = stamp["assignment"]
            if assignment
              target = assignment["target"]
              usage = "#{cell(assignment["erratum"]["sheet_id"])} → #{cell(assignment["target_label"])}"
            else
              usage = "独立卷自身日期"
            end
            lines << "| #{cell(stamp["batch"])} | #{cell(stamp["group_id"])} | `#{cell(stamp["original_ticket"])}` | **#{cell(stamp["year"])}** | `#{cell(stamp["resolved_date"])}` | #{cell(usage)} |"
          end
        end
        lines << ""
      end

      def render_groups(lines, data)
        lines << "## 三、所有相关册一起可行的日期"
        lines << ""
        data["groups"].each do |group|
          lines << "### 组 #{group["label"]}（`#{group["group_id"]}`；初版原票 `#{group["original_ticket"]}`）"
          lines << ""
          status = group["stampable"] ? "可盖章：唯一原发行年 **#{group["original_year"]}**" : "本版全局分配下未通过联合可行性"
          lines << "- 状态：#{status}"
          feasible = group["feasible_dates"] || {}
          if feasible.key?("original")
            lines << "- 原版年联合可行集：#{years_compact(feasible["original"])}"
          end
          established = Array(group["established_original_years"])
          unless established.empty?
            lines << "- 剔除待勘误重印字段后的已证原发行年：#{years_compact(established)}"
          end
          lines << ""
          lines << "| 日期依据（原字段 / 真实读取） | 读取字符 | 原始候选年 | 勘误覆盖后有效年 |"
          lines << "| --- | --- | --- | --- |"
          Array(group["constraint_trace"]).each do |trace|
            effective = trace["effective_years"] || trace["years"]
            lines << "| #{cell(trace["source"])} | #{mask_or_dash(trace["characters"])} | #{years_compact(trace["years"])} | #{years_compact(effective)} |"
          end
          lines << ""

          overrides = Array(group["overrides"])
          unless overrides.empty?
            lines << "勘误覆盖："
            overrides.each do |override|
              lines << "- 勘误 `#{override["erratum"]["sheet_id"]}` 将 `#{cell(override["from_characters"])}` 所在字段替换为掩码 `#{cell(override["to_mask"])}`"
            end
            lines << ""
          end

          relations = Array(group["relations"])
          unless relations.empty?
            lines << "关系核验（按确切馆号与字段出现）："
            relations.each do |relation|
              mark = relation["direction_known"] ? "方向已知，参与年款约束" : "方向未知，不当年款"
              verify = relation["verified"] ? "链接值核对一致" : "链接值未对上"
              lines << "- `#{cell(relation["kind"])}`：`#{cell(relation["from_ticket"])}` → `#{cell(relation["target_ticket"])}`；#{cell(relation["direction"])}；#{verify}；#{mark}"
            end
            lines << ""
          end
        end
      end

      def render_errata(lines, data)
        lines << "## 四、每张勘误确实由哪个原字段使用"
        lines << ""
        assignments_by_uid = {}
        Array(data["assignments"]).each do |assignment|
          uid = assignment.dig("erratum", "uid")
          assignments_by_uid[uid] = assignment
        end

        data["errata"].each do |erratum|
          lines << "### 勘误 `#{erratum["sheet_id"]}`（身份 `#{erratum["uid"]}`）"
          lines << ""
          lines << "- 勘误单原票号：`#{cell(erratum["source_ticket"])}`"
          lines << "- 词形：#{cell(erratum["wording"])}"
          lines << "- 改好的日期掩码：`#{cell(erratum["mask"])}`；按位展开候选：#{years_compact(erratum["mask_candidates"])}（`u` 只替换该数字位）"
          lines << "- 允许对应的原字段（有限几处）：#{erratum["correspondences"].size} 处，其中真实读到字段 #{erratum["genuine_correspondence_count"]} 处"
          lines << ""
          lines << "| 对应 | 原字段定位 | 原票/字段 | 真实读取日期字符 | 原字段候选年 | 勘误后候选年 |"
          lines << "| --- | --- | --- | --- | --- | --- |"
          erratum["correspondences"].each_with_index do |correspondence, index|
            presence = correspondence["field_present"] ? "已读到" : "缺失"
            lines << "| 对应#{index + 1} | #{cell(correspondence["label"])} | #{presence} | #{mask_or_dash(correspondence["characters"])} | #{years_compact(correspondence["candidate_years"])} | #{years_compact(correspondence["corrected_years"])} |"
          end
          lines << ""

          used = assignments_by_uid[erratum["uid"]]
          if used
            target_key = FieldRef.new(used["target"]).key
            before = erratum["correspondences"].find do |correspondence|
              FieldRef.new(correspondence["ref"]).key == target_key
            end
            lines << "- **实际使用：#{cell(used["target_label"])}**"
            lines << "- 应用轨迹：原字段真实字符 `#{cell(before && before["characters"])}` → 勘误掩码 `#{cell(erratum["mask"])}` → 结合同组已证证据解析为盖章年（见第二节）。"
          else
            lines << "- **实际使用：本版全局方案中该勘误未被分配到任何原字段**（每份真实勘误至多应用一处；若本版无全局方案，其备选对应见第六节）。"
          end
          lines << ""
        end
      end

      def render_multiple_correspondences(lines, data)
        multi = data["errata"].select { |erratum| erratum["genuine_correspondence_count"] >= 2 }
        return if multi.empty?

        lines << "## 五、同一目标存在多种真实对应（举两份）"
        lines << ""
        multi.each do |erratum|
          lines << "勘误 `#{erratum["sheet_id"]}`（掩码 `#{erratum["mask"]}`）在原票中存在 #{erratum["genuine_correspondence_count"]} 处真实对应，列出前两份："
          lines << ""
          erratum["correspondences"].first(2).each_with_index do |correspondence, index|
            lines << "**对应#{index + 1}**：`#{cell(correspondence["label"])}`；真实读取字符 `#{cell(correspondence["characters"])}`（候选 #{years_compact(correspondence["candidate_years"])}）；勘误后 `#{cell(erratum["mask"])}`（候选 #{years_compact(erratum["mask_candidates"])}）。"
          end
          lines << ""
        end
      end

      def render_group_alone(lines, data)
        entries = Array(data["group_alone"])
        return if entries.empty?

        lines << "## 六、各组单靠本版勘误能否通过"
        lines << ""
        entries.each do |entry|
          lines << "### 组 `#{entry["group_id"]}`"
          lines << ""
          if entry["resolutions"].empty?
            lines << "本版勘误在该组允许字段内没有可行分配。"
          else
            entry["resolutions"].each_with_index do |resolution, index|
              assignment_text = resolution["assignments"].map do |assignment|
                "#{assignment["erratum"]["sheet_id"]} → #{assignment["target_label"]}"
              end.join("；")
              lines << "- 方案#{index + 1}：原发行年 **#{resolution["original_year"]}**；联合可行日期 #{years_compact(resolution["feasible_dates"]["original"])}；分配：#{cell(assignment_text)}。"
            end
          end
          lines << ""
        end
      end

      def render_conflicts(lines, data)
        conflict = data["conflicts"]
        return if conflict.nil?

        lines << "## 七、不能同时盖章：最小册组与冲突原票"
        lines << ""
        lines << "- 诊断：#{cell(conflict["message"])}"
        lines << "- 受影响的最小册组（按冲突原票 001 去重）：#{Array(conflict["minimal_affected_volume_group"]).map { |ticket| "`#{cell(ticket)}`" }.join("、")}"
        lines << "- 需要各自独立勘误的冲突字段：#{conflict["needed_distinct_errata"]} 处；本版可用勘误：#{Array(conflict["available_errata"]).map { |uid| "`#{cell(uid)}`" }.join("、")}"
        matching = conflict["matching"] || {}
        lines << "- 勘误匹配覆盖：#{Array(matching["covered_slot_keys"]).size}/#{conflict["conflicting_slots"].size} 个冲突字段；#{conflict["can_cover_all_conflicts"] ? "可全覆盖" : "不能全覆盖 → 两组无法一起盖章"}"
        lines << ""
        lines << "| 组 | 冲突原票 | 冲突原字段 | 真实读取字符 | 该掩码候选年 | 已证原版年 | 可贴勘误（兼容性） |"
        lines << "| --- | --- | --- | --- | --- | --- | --- |"
        conflict["conflicting_slots"].each do |slot|
          corrections = Array(slot["candidate_corrections"]).map do |correction|
            compat = correction["compatible_with_established_year"] ? "兼容" : "不兼容"
            "#{cell(correction["sheet_id"])} `#{cell(correction["mask"])}`（#{compat}，解析 #{years_compact(correction["would_resolve_to"])}）"
          end.join("；")
          lines << "| #{cell(slot["group_label"])} | `#{cell(slot["conflicting_ticket"])}` | #{cell(slot["field_label"])} | `#{cell(slot["raw_characters"])}` | #{years_compact(slot["raw_candidate_years"])} | #{years_compact(slot["established_original_years"])} | #{cell(corrections)} |"
        end
        lines << ""
        lines << "匹配明细："
        (matching["matched"] || []).each do |match|
          lines << "- `#{match["slot_key"]}` ← 勘误 `#{match["erratum_uid"]}`"
        end
        lines << ""
      end

      def render_standalone(lines, data)
        standalones = Array(data["standalone"])
        lines << "## 八、独立卷（照常核年）"
        lines << ""
        if standalones.empty?
          lines << "无独立卷。"
        else
          lines << "| 票号 | 角色 | 可行日期 | 盖章年 |"
          lines << "| --- | --- | --- | --- |"
          standalones.each do |model|
            year = model["stampable"] ? model["original_year"] : "—"
            lines << "| `#{cell(model["original_ticket"])}` | #{cell(model["label"] || model["group_id"])} | #{years_compact((model["feasible_dates"] || {})["standalone:#{model["original_ticket"]}"] || model["feasible_dates"].values.first)} | **#{cell(year)}** |"
          end
        end
        lines << ""
      end

      def render_ignored(lines, data)
        ignored = data["ignored_evidence"] || {}
        unknown = Array(ignored["unknown_direction_relations"])
        copyrights = Array(ignored["copyright_264"])
        others = Array(ignored["non_publication_264"])
        return if unknown.empty? && copyrights.empty? && others.empty?

        lines << "## 九、未作为年款的证据（版权另查 / 方向未知关系）"
        lines << ""
        unless unknown.empty?
          lines << "### 方向未知的书目关系（不当年款）"
          lines << ""
          lines << "| 关系 | 从原票 | 指向 | 链接核对 | 说明 |"
          lines << "| --- | --- | --- | --- | --- |"
          unknown.each do |relation|
            lines << "| #{cell(relation["kind"])} | `#{cell(relation["from_ticket"])}` | `#{cell(relation["target_ticket"])}` | #{relation["verified_link"] ? "一致" : "未核对"}（实际 `#{cell(relation["actual_link_value"])}`） | #{cell(relation["note"])} |"
          end
          lines << ""
        end
        unless copyrights.empty?
          lines << "### 版权项 264（第二指示符 4，另查，不参与盖章）"
          lines << ""
          lines << "| 原票 | 字段 | $a | $b | $c 版权日期字符 |"
          lines << "| --- | --- | --- | --- | --- |"
          copyrights.each do |item|
            lines << "| `#{cell(item["ticket"])}` | 264 ind2=#{cell(item["ind2"])} | #{cell(item["a"])} | #{cell(item["b"])} | `#{cell(item["c"])}` |"
          end
          lines << ""
        end
        unless others.empty?
          lines << "### 其他非出版 264（第二指示符非 1，不认定为出版项）"
          lines << ""
          lines << "| 原票 | 指示符 | 用途 | $c |"
          lines << "| --- | --- | --- | --- |"
          others.each do |item|
            lines << "| `#{cell(item["ticket"])}` | ind1=#{cell(item["ind1"])} ind2=#{cell(item["ind2"])} | #{cell(item["purpose"])} | `#{cell(item["c"])}` |"
          end
          lines << ""
        end
      end

      def render_dc_note(lines, data)
        lines << "## 十、例行 Dublin Core 表"
        lines << ""
        lines << "Dublin Core 映射仍由既有 `MARC::DublinCore.map` / `record.to_dublin_core` 承担（`test/tc_dublincore.rb` 照旧）；`yearcheck check` 会把全部原票的例行 DC 表写到输出目录 `dublin-core.json`，也可用 `bin/yearcheck dc --marc <records.mrc>` 单独导出。"
        lines << ""
      end
    end
  end
end
