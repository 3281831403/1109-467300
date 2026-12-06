#!/usr/bin/env ruby
# frozen_string_literal: true

# GSB1109-PERSONAL-62791 — Rollup 退租后出件复核与选组主程序。
#
# 用法：
#   bundle exec ruby audit/run_audit.rb
#
# 产出（audit/out/）：
#   cells.csv               按原用电管区 + 本地日界复算的各格（含 Rollup 交叉核对）
#   old_report_reconcile.json  收件方旧日报与本次复算的勾稽
#   xyz_feasibility.json    XYZ 三阶段枚举 + 单/联合选组 + 逐保护项双账见证
#   release.json            本次选定发布组（机器可读）
#   退租后出件.md           可直接发给收件方、能与旧表同核的发布字样

require "json"
require "fileutils"
require_relative "lib/privacy_audit"
require_relative "lib/cell_rollup"

include PrivacyAudit

ROOT = File.expand_path("..", __dir__)
DATA = File.join(ROOT, "audit", "data")
OUT = File.join(ROOT, "audit", "out")
FileUtils.mkdir_p(OUT)

def stringify(value)
  case value
  when Hash then value.each_with_object({}) { |(key, val), memo| memo[key.to_s] = stringify(val) }
  when Array then value.map { |item| stringify(item) }
  when ReleaseAction then stringify(value.to_h)
  else value
  end
end

def serialize_audit(audit)
  {
    name: audit[:name],
    account_count: audit[:account_count],
    accounts: stringify(audit[:accounts]),
    safe: audit[:safe],
    truth_consistent: audit[:truth_consistent],
    items: audit[:items].map do |item|
      {
        name: item[:name],
        description: item[:description],
        kind: item[:kind],
        feasible_values: item[:feasible_values],
        ambiguous: item[:ambiguous],
        witness: stringify(item[:witness])
      }
    end
  }
end

def serialize_selection(selection)
  {
    evaluated_count: selection[:evaluated_count],
    safe_count: selection[:safe_count],
    chosen_action_ids: selection[:chosen][:actions].map(&:id),
    chosen_labels: selection[:chosen][:actions].map(&:label),
    chosen_weight: selection[:chosen][:weight],
    chosen_safe: selection[:chosen][:safe],
    chosen_audit: serialize_audit(selection[:chosen][:audit]),
    chosen_diagnostics: stringify(selection[:chosen][:diagnostics]),
    candidates: stringify(selection[:candidates])
  }
end

policy = JSON.parse(File.read(File.join(DATA, "release_policy.json")))

# ---------------------------------------------------------------------------
# 1) 按原用电管区、本地日界、真落格抄表行复算，并用 Rollup 交叉核对
# ---------------------------------------------------------------------------
accounting = CellAccounting.new(
  root: ROOT,
  readings_csv: File.join(DATA, "meter_readings.csv"),
  scope_csv: File.join(DATA, "cell_scope.csv"),
  old_report_csv: File.join(DATA, "old_reports", "old_daily_report.csv"),
  time_zone_name: policy["local_time_zone"]
)
accounting.load_rows!
cells = accounting.compute_cells!
old_mismatches = accounting.reconcile_old_reports!
rollup_mismatches = accounting.crosscheck_with_rollup!
accounting.write_cells_csv(File.join(OUT, "cells.csv"))

File.write(
  File.join(OUT, "old_report_reconcile.json"),
  JSON.pretty_generate({
    old_report: "audit/data/old_reports/old_daily_report.csv",
    time_zone: policy["local_time_zone"],
    matched: old_mismatches.empty?,
    mismatches: stringify(old_mismatches)
  })
)

# ---------------------------------------------------------------------------
# 2) XYZ 组合证据枚举、拦截判定与加权选组
# ---------------------------------------------------------------------------
xyz = XYZCase.run

xyz_payload = {
  task: "GSB1109-PERSONAL-62791",
  policy: policy,
  stage_two_sources: serialize_audit(xyz[:stage_two_sources]),
  stage_old_combined: serialize_audit(xyz[:stage_old_combined]),
  stage_collapsed: serialize_audit(xyz[:stage_collapsed]),
  single_line_selection: serialize_selection(xyz[:selection]),
  full_group_selection: serialize_selection(xyz[:full_selection])
}
File.write(File.join(OUT, "xyz_feasibility.json"), JSON.pretty_generate(stringify(xyz_payload)))

chosen_full = xyz[:full_selection][:chosen]
chosen_single = xyz[:selection][:chosen]

release_payload = {
  generated_for: "Rollup 退租后出件（复核选定发布组）",
  local_time_zone: policy["local_time_zone"],
  counting_rules: policy["counting_rules"],
  cell_table: cells.map do |cell|
    {
      area: cell[:area], area_name: cell[:area_name], local_day: cell[:local_day].iso8601,
      state: cell[:state], row_count: cell[:row_count], total: cell[:total],
      positive_count: cell[:positive_count],
      standard_band: cell[:state] == "empty" ? nil : CellAccounting.standard_band(cell[:total]),
      old_table: cell[:old_table], old_total: cell[:old_total],
      old_positive_count: cell[:old_positive_count],
      rollup_crosscheck_ok: accounting.rollup_match["#{cell[:area]}##{cell[:local_day].iso8601}"]
    }
  end,
  gsb07_xyz_group: {
    truth_account: {"X" => 2, "Y" => 2, "Z" => 0},
    recipient_old_evidence: XYZCase.old_facts.map(&:to_h),
    blocked_draft_package: {
      label: "Y+Z 真和2 -> 固定档带 2至3（与旧正读数笔数列合并）",
      feasible_accounts: xyz[:stage_collapsed][:accounts],
      locked: {
        "Y+Z": xyz[:stage_collapsed][:items].find { |i| i[:name] == "sum_Y_plus_Z" }[:feasible_values],
        "X-Y": xyz[:stage_collapsed][:items].find { |i| i[:name] == "diff_X_minus_Y" }[:feasible_values]
      },
      verdict: "拦截：格和与有符号差均被锁成唯一整数；单笔虽有两账，组合不满足保护"
    },
    canonical_repair_line: {
      action_ids: chosen_single[:actions].map(&:id),
      issued_wording: chosen_single[:actions].map(&:label),
      feasible_accounts: chosen_single[:audit][:accounts],
      per_protected_item: serialize_audit(chosen_single[:audit])[:items]
    },
    selected_full_group: {
      action_ids: chosen_full[:actions].map(&:id),
      issued_lines: chosen_full[:actions].map(&:label),
      weight: chosen_full[:weight],
      feasible_accounts: chosen_full[:audit][:accounts],
      per_protected_item: serialize_audit(chosen_full[:audit])[:items],
      diagnostics: stringify(chosen_full[:diagnostics])
    }
  },
  checks: {
    rollup_crosscheck_all_match: rollup_mismatches.empty?,
    old_report_reconcile_all_match: old_mismatches.empty?,
    blocked_draft_is_unsafe: xyz[:stage_collapsed][:safe] == false,
    chosen_single_group_safe: chosen_single[:safe],
    chosen_full_group_safe: chosen_full[:safe]
  }
}
File.write(File.join(OUT, "release.json"), JSON.pretty_generate(stringify(release_payload)))

# ---------------------------------------------------------------------------
# 3) 生成可直接发出的中文字样
# ---------------------------------------------------------------------------
def cell_state_word(cell)
  case cell[:state]
  when "empty" then "空（无抄表行，留空不补零）"
  when "true_zero" then "真零（有行、读数皆 0）"
  else "有读数"
  end
end

def fmt_account(account)
  "(#{account["X"]},#{account["Y"]},#{account["Z"]})"
end

md = +""
md << "# 退租后出件 · Rollup 复核发布稿（GSB1109-PERSONAL-62791）\n\n"
md << "核算口径：按**原用电管区**（`area`，不改名、不并区）× **本地日界**（`#{policy["local_time_zone"]}`，" \
       "UTC 时间先转本地再归日）× **真落进各格的抄表行**计数。空与真零分别留列；" \
       "正读数笔数只统计实读数 `> 0` 的行，读数为 0 不计。\n\n"

md << "## 一、各管区本地日格复算表（Ruby 口径与 Rollup 交叉核对一致）\n\n"
md << "| 用电管区 | 本地日 | 格态 | 抄表行 | 实读合计 | 标准整数档带 | 正读数笔数 | Rollup 核对 |\n"
md << "|---|---|---|---:|---:|---|---:|:---:|\n"
cells.each do |cell|
  key = "#{cell[:area]}##{cell[:local_day].iso8601}"
  match = cell[:state] == "empty" ? "—" : (accounting.rollup_match[key] ? "一致" : "不一致")
  total = cell[:state] == "empty" ? "—" : cell[:total]
  band = cell[:state] == "empty" ? "—" : (cell[:state] == "true_zero" ? "0（真零）" : CellAccounting.standard_band(cell[:total]))
  positive = cell[:positive_count].nil? ? "—" : cell[:positive_count]
  md << "| #{cell[:area]} #{cell[:area_name]} | #{cell[:local_day].iso8601} | #{cell_state_word(cell)} | " \
         "#{cell[:row_count]} | #{total} | #{band} | #{positive} | #{match} |\n"
end
md << "\n"
md << "跨日界示例：`R0104`（`2026-09-01T16:30Z`）= 本地 `2026-09-02 00:30`，归入 GD-01/09-02；" \
       "`R0106`（`2026-09-01T16:00Z`）= 本地 `2026-09-02 00:00`，归入 GD-01/09-02；" \
       "`R0108`（`2026-09-02T16:00Z`）= 本地 `2026-09-03 00:00`，归入 GD-01/09-03。" \
       "GD-03/2026-09-01 无抄表行，记**空**；GD-02/2026-09-01 两行读数皆 0，记**真零 0**、正读数笔数 0。\n\n"

md << "## 二、与收件方手里旧表的勾稽\n\n"
md << "旧能耗日报（`audit/data/old_reports/old_daily_report.csv`）覆盖 2026-08-30/31 的精确合计与正读数笔数，" \
       "本次按同一口径重算结果：**#{old_mismatches.empty? ? "全部一致，可同核" : "存在差异（见 old_report_reconcile.json）"}**。\n\n"
md << "GD-07/2026-09-01 三笔 `X,Y,Z`（各为 0..2 有界整数）的旧账与本次证据合并如下：\n\n"
md << "| 证据来源 | 内容 | 约束 |\n|---|---|---|\n"
XYZCase.old_facts.each do |fact|
  md << "| 收件方旧表 | #{fact.source} | #{fact.label} |\n"
end
md << "| 本次草稿（已拦截） | Rollup 整数档带 | #{XYZCase.naive_band_fact.label}（真和 2） |\n"
md << "| 本次选定发布组 | 复核选组 | #{chosen_full[:actions].map(&:label).join("；")} |\n\n"

md << "## 三、XYZ 组合复核：原草稿为什么必须挡\n\n"
md << "1. 仅旧账 `X+Z=2` 加本次档带 `Y+Z∈[2,3]`：可行账为 " \
       "#{xyz[:stage_two_sources][:accounts].map { |a| "(#{a["X"]},#{a["Y"]},#{a["Z"]})" }.join("、")}；" \
       "`X−Y` 取 **#{xyz[:stage_two_sources][:items].find { |i| i[:name] == "diff_X_minus_Y" }[:feasible_values].inspect}**（0 或 −1），此步尚留两值。\n"
md << "2. 再并入旧表正读数笔数列「Y、Z 中恰有一笔为正」后，可行账只剩 **(2,2,0)** 与 **(0,0,2)**；" \
       "`Y+Z` 被锁成 **2**，`X−Y` 在两账中都等于 **0**。单笔 X/Y/Z 虽各有两个候选值（看着都能变），" \
       "但受保护的两笔差与格和已唯一暴露——**这份组合判定不合格，原 `2至3` 细档带不得照发**。\n\n"

md << "## 四、选定发出字样（与旧表同键可核）\n\n"
md << "按 `release_policy.json` 实际准许的整数格式（固定档带 `lo至hi`、真实整数区间、精确正读数笔数）与权重，" \
       "在「旧账＋本次全部可见列」的合并证据上做联合选组；硬约束为每个保护项至少保留两个不同取值的整数账。\n\n"
md << "单条 `{Y,Z}` 档带的最高权重安全选择为 **`Y+Z：1至3`**（原固定档带 `2至3` 权重 100 但不安全，被拦截；" \
       "`1至3` 权重 72，为安全候选中最高）。整组联合选定如下：\n\n"
chosen_full[:actions].each_with_index do |action, index|
  md << "#{index + 1}. #{action.label}　〔格式 #{action.format}，权重 #{action.weight.to_i}〕\n"
end
md << "\n"
md << "该组在合并证据下的可行整数账（发出材料对收件方完全相同）：\n\n"
md << "| 账 | X | Y | Z | X−Y | Y+Z | X+Y+Z |\n|---|---:|---:|---:|---:|---:|---:|\n"
chosen_full[:audit][:accounts].each do |account|
  md << "| 候选账 | #{account["X"]} | #{account["Y"]} | #{account["Z"]} | " \
         "#{account["X"] - account["Y"]} | #{account["Y"] + account["Z"]} | #{account["X"] + account["Y"] + account["Z"]} |\n"
end
md << "\n逐保护项双账见证（以下两份账都满足上面整组发出字样与全部旧账，在发出材料上无法区分，但保护项取值不同）：\n\n"
chosen_full[:audit][:items].each do |item|
  witness = item[:witness]
  next unless witness
  md << "- **#{item[:description]}**：合并后可取 #{item[:feasible_values].inspect}；" \
         "账A #{fmt_account(witness[:account_a])}（#{item[:name]}=#{witness[:value_a]}） vs " \
         "账B #{fmt_account(witness[:account_b])}（#{item[:name]}=#{witness[:value_b]}）。\n"
end
md << "\n"
md << "发出字样使用与旧表一致的键（`GD-07` 退租结算第七用电管区、本地日 `2026-09-01`、笔组 `{X,Z}`/`{Y,Z}`），" \
       "收件方可用手中旧账 `X+Z=2` 与正读数笔数 `pos(Y,Z)=1` 逐行复核：所选档带均为包含真实合计的真实整数区间，" \
       "精确笔数与实读行一一对应；空格留空、真零发 0 的规则在全表统一。\n"

File.write(File.join(OUT, "退租后出件.md"), md)

# ---------------------------------------------------------------------------
# 4) 控制台结论与退出码
# ---------------------------------------------------------------------------
puts "== Rollup 退租后出件复核完成 =="
puts "cells: #{cells.size}（empty=#{cells.count { |c| c[:state] == 'empty' }}, true_zero=#{cells.count { |c| c[:state] == 'true_zero' }}）"
puts "Rollup cross-check mismatches: #{rollup_mismatches.size}"
puts "old report reconcile mismatches: #{old_mismatches.size}"
puts "XYZ collapsed draft safe? #{xyz[:stage_collapsed][:safe]} (expected false)"
puts "single-line chosen: #{chosen_single[:actions].map(&:id).join(',')} safe=#{chosen_single[:safe]}"
puts "full group chosen: #{chosen_full[:actions].map(&:id).join(' + ')} safe=#{chosen_full[:safe]} weight=#{chosen_full[:weight].to_i}"
puts "artifacts: audit/out/{cells.csv,release.json,xyz_feasibility.json,退租后出件.md,old_report_reconcile.json}"

ok = rollup_mismatches.empty? && old_mismatches.empty? &&
     xyz[:stage_collapsed][:safe] == false &&
     chosen_single[:safe] && chosen_full[:safe]
exit(ok ? 0 : 1)
