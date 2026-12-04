#!/usr/bin/env ruby
# frozen_string_literal: true

# 返修率看板双窗共同取数计划 —— 端到端核验脚本。
#
# 用 SQLite（ActiveRecord）落三份入口：
#   1. repair_detail_events   边界时刻到货的原明细（含同批重复扫描）
#   2. repair_count_buckets   分开存的两对新计数桶（[9,11)=3/20, [11,13)=1/10，带修订标记）
#   3. rollups                Ruby Rollup 真实表：两对计数写成 repair_repair_count /
#                             repair_inspect_count 两个 120m 序列；旧百分比桶写成单值序列
# 然后用独立 SQL 去重聚合、Rollup.series 回读、纯 Ruby 规划器三方对账，
# 并复演基线 / 修订翻转 / 晚段只剩百分比三个场景。
#
# 运行（与 .gsb-runtime.json 一致的 bundle 环境）：
#   BUNDLE_GEMFILE=$PWD/.gsb/Gemfile BUNDLE_PATH=$PWD/.gems \
#     bundle exec ruby tools/verify_repair_dashboard.rb
# 或无 bundler：
#   GEM_HOME=$PWD/.gems/ruby/4.0.0 GEM_PATH=$PWD/.gems/ruby/4.0.0 \
#     ruby tools/verify_repair_dashboard.rb

require "active_record"
require "active_support/time"
require "sqlite3"
require "json"
require "fileutils"
require_relative "../lib/repair_dashboard_plan"
require_relative "../lib/rollup"
require_relative "../lib/rollup/utils"

include RepairDashboard

ROOT = File.expand_path("..", __dir__)
TMP_DIR = File.join(ROOT, "tmp")
FileUtils.mkdir_p(TMP_DIR)

DB_PATH = File.join(TMP_DIR, "repair_dashboard_verify.sqlite3")
FileUtils.rm_f(DB_PATH)

ActiveRecord.default_timezone = :utc
ActiveRecord::Base.logger = nil
ActiveRecord::Migration.verbose = false
Time.zone = "UTC"
Rollup.time_zone = "UTC"
ActiveRecord::Base.establish_connection(adapter: "sqlite3", database: DB_PATH)

ActiveRecord::Schema.define do
  create_table :repair_detail_events, force: true do |t|
    t.string :batch_id, null: false
    t.datetime :arrived_at, null: false
    t.integer :inspected, null: false, default: 0
    t.integer :repaired, null: false, default: 0
    t.string :revision, null: false
    t.string :segment, null: false
  end

  create_table :repair_count_buckets, force: true do |t|
    t.string :bucket_id, null: false
    t.string :segment, null: false
    t.datetime :bucket_start, null: false
    t.datetime :bucket_end, null: false
    t.integer :repair_count, null: false
    t.integer :inspect_count, null: false
    t.string :revision, null: false
  end

  create_table :legacy_rate_buckets, force: true do |t|
    t.string :bucket_id, null: false
    t.string :name, null: false
    t.string :interval, null: false
    t.datetime :bucket_time, null: false
    t.float :rate_percent, null: false
    t.string :revision, null: false
  end

  create_table :rollups, force: true do |t|
    t.string :name, null: false
    t.string :interval, null: false
    t.datetime :time, null: false
    t.float :value
  end
  add_index :rollups, [:name, :interval, :time], unique: true
end

class RepairDetailRow < ActiveRecord::Base
  self.table_name = "repair_detail_events"
end

class CountBucketRow < ActiveRecord::Base
  self.table_name = "repair_count_buckets"
end

class LegacyRateBucketRow < ActiveRecord::Base
  self.table_name = "legacy_rate_buckets"
end

class Checker
  def initialize
    @failures = []
    @checks = 0
  end

  def check(label, condition)
    @checks += 1
    if condition
      puts "  PASS  #{label}"
    else
      @failures << label
      puts "  FAIL  #{label}"
    end
  end

  def summary
    puts "\n核验断言：#{@checks} 条，失败 #{@failures.length} 条"
    @failures.each { |label| puts "  - #{label}" }
    @failures.empty?
  end
end

checker = Checker.new
puts "=" * 78
puts "返修率看板双窗共同取数核验  (时区 UTC；窗口均为半开 [start, end))"
puts "日班 #{Scenario::DAY_WINDOW.notation}  全班 #{Scenario::FULL_WINDOW.notation}"
puts "=" * 78

# ---------------------------------------------------------------------------
# 1) 落库：边界时刻到货的原明细
# ---------------------------------------------------------------------------
catalog = Scenario.baseline_catalog
RepairDetailRow.insert_all(catalog.detail.events.map do |event|
  {
    batch_id: event.batch_id,
    arrived_at: event.arrived_at,
    inspected: event.inspected,
    repaired: event.repaired,
    revision: event.revision,
    segment: event.segment
  }
end)

puts "\n[1] 边界时刻到货的原明细 -> 半开桶入口"
boundary_points = [
  ["08:59:59 起点前", Scenario::T085959],
  ["09:00:00 日班起点", Scenario::T09],
  ["11:00:00 桶界/晚段起点", Scenario::T11],
  ["13:00:00 全班终点", Scenario::T13]
]
boundary_points.each do |label, moment|
  rows = RepairDetailRow.where(arrived_at: moment).order(:batch_id)
  batches = rows.map(&:batch_id).uniq
  repaired = rows.where(repaired: 1).distinct.count(:batch_id)
  entry =
    if Scenario::DAY_WINDOW.include?(moment) then "进入日班桶 [09,11)"
    elsif Scenario::LATE_WINDOW.include?(moment) then "进入晚段桶 [11,13)"
    elsif Scenario::FULL_WINDOW.include?(moment) then "全班内（其它段）"
    else "落在所有许可区间之外，排除"
    end
  puts "  #{label}：#{batches.length} 批到货（返修 #{repaired}）-> #{entry}"
  puts "        批次: #{batches.join(", ")}"
end

checker.check("09:00:00 整点批 B-D1-R-0900 计入日班",
              RepairDetailRow.where(batch_id: "B-D1-R-0900").where(arrived_at: Scenario::T09).exists?)
checker.check("11:00:00 整点返修批 B-D2-R-1100 归晚段而非日班",
              RepairDetailRow.where(batch_id: "B-D2-R-1100").where(arrived_at: Scenario::T11).exists? &&
                Scenario::LATE_WINDOW.include?(Scenario::T11) &&
                !Scenario::DAY_WINDOW.include?(Scenario::T11))
checker.check("13:00:00 整点批被全班半开终点排除",
              RepairDetailRow.where(arrived_at: Scenario::T13).count == 2 &&
                !Scenario::FULL_WINDOW.include?(Scenario::T13))

# ---------------------------------------------------------------------------
# 2) 两对计数分开存：新计数桶表 + 真实 Ruby Rollup 表入口
# ---------------------------------------------------------------------------
puts "\n[2] 两对计数分开存：新按桶入口（计数桶表 + Ruby Rollup 序列）"
catalog.buckets.each do |bucket|
  CountBucketRow.create!(
    bucket_id: bucket.id, segment: bucket.window.label,
    bucket_start: bucket.start_at, bucket_end: bucket.end_at,
    repair_count: bucket.pair.repair, inspect_count: bucket.pair.inspected,
    revision: bucket.revision
  )
end

# 用 Rollup 的 upsert 入口（与 Aggregator#save_records 同一 unique_by 路径）写两对计数
pair_records = []
catalog.buckets.each do |bucket|
  pair_records << { name: "repair_repair_count", interval: bucket.interval,
                    time: bucket.start_at, value: bucket.pair.repair }
  pair_records << { name: "repair_inspect_count", interval: bucket.interval,
                    time: bucket.start_at, value: bucket.pair.inspected }
end
Rollup.upsert_all(pair_records, unique_by: [:name, :interval, :time])
# 再写一次同样的桶入口，验证唯一键 + upsert 幂等（整桶入口不产生重复行）
Rollup.upsert_all(pair_records, unique_by: [:name, :interval, :time])
Rollup.create!(name: "repair_rate_percent_legacy", interval: "120m",
               time: Scenario::T11, value: 10.0)

rollup_pair_count = Rollup.where(interval: "120m",
                                 name: %w[repair_repair_count repair_inspect_count]).count
checker.check("Rollup 两对计数 × 2 桶 = 4 行，重复 upsert 后仍为 4 行", rollup_pair_count == 4)

rep_series = Rollup.series("repair_repair_count", interval: "120m")
ins_series = Rollup.series("repair_inspect_count", interval: "120m")
rep_map = rep_series.to_h { |time, value| [time.utc.strftime("%H:%M"), value] }
ins_map = ins_series.to_h { |time, value| [time.utc.strftime("%H:%M"), value] }
puts "  Rollup.series(repair_repair_count, 120m)  = #{rep_map.sort.to_h}"
puts "  Rollup.series(repair_inspect_count, 120m) = #{ins_map.sort.to_h}"
checker.check("Rollup 回读日班桶 09:00 -> 返修 3 / 实检 20",
              rep_map["09:00"] == 3 && ins_map["09:00"] == 20)
checker.check("Rollup 回读晚段桶 11:00 -> 返修 1 / 实检 10",
              rep_map["11:00"] == 1 && ins_map["11:00"] == 10)
legacy_value = Rollup.where(name: "repair_rate_percent_legacy").pluck(:value).first
checker.check("旧百分比桶在 Rollup 中只存单值 10.0（无分子分母列）", legacy_value == 10.0)

# ---------------------------------------------------------------------------
# 3) 三方对账：独立 SQL 去重聚合 / 从库回读重建的规划器 / 分开存桶对
# ---------------------------------------------------------------------------
puts "\n[3] 取数口径对账：SQL DISTINCT batch_id  vs  规划器半开切片  vs  存桶整对"

def sql_counts(window, revision)
  row = RepairDetailRow
        .where("arrived_at >= ? AND arrived_at < ?", window.start_at, window.end_at)
        .where(revision: revision)
        .select("COUNT(DISTINCT CASE WHEN inspected = 1 THEN batch_id END) AS inspected_batches, " \
                "COUNT(DISTINCT CASE WHEN repaired = 1 THEN batch_id END) AS repaired_batches")
        .first
  CountPair.new(row.repaired_batches, row.inspected_batches)
end

db_events = RepairDetailRow.all.map do |row|
  Event.new(batch_id: row.batch_id, arrived_at: row.arrived_at.utc, inspected: row.inspected,
            repaired: row.repaired, revision: row.revision, segment: row.segment)
end
db_buckets = CountBucketRow.all.map do |row|
  Bucket.new(id: row.bucket_id, start_at: row.bucket_start.utc, end_at: row.bucket_end.utc,
             revision: row.revision, source_id: Scenario::DETAIL_SOURCE.id,
             pair: CountPair.new(row.repair_count, row.inspect_count))
end
db_detail = DetailArchive.new(Scenario::DETAIL_SOURCE, db_events)
db_catalog = Catalog.new(
  day_window: Scenario::DAY_WINDOW, full_window: Scenario::FULL_WINDOW,
  segments: [Scenario::DAY_WINDOW, Scenario::LATE_WINDOW], buckets: db_buckets,
  detail: db_detail, summary_source: Scenario::SUMMARY_SOURCE,
  summary_reads: 2, summary_pair: Scenario::DAY_PAIR
)

[
  ["日班 [9,11)", Scenario::DAY_WINDOW, Scenario::DAY_PAIR],
  ["晚段 [11,13)", Scenario::LATE_WINDOW, Scenario::LATE_PAIR],
  ["全班 [9,13)", Scenario::FULL_WINDOW, Scenario::FULL_PAIR]
].each do |label, window, expected|
  sql_pair = sql_counts(window, REVISION_APPROVED_R1)
  planner_pair = db_detail.counts_for(window, revision: REVISION_APPROVED_R1)
  puts "  #{label}: SQL=#{sql_pair}  规划器=#{planner_pair}  存桶/期望=#{expected}"
  checker.check("#{label} 三方一致且为 #{expected}", sql_pair == expected && planner_pair == expected)
end

# 错误口径对照（证明边界与去重口径是必要的）
day_inclusive = Window.new("日班闭右端", Scenario::T09, Scenario::T11 + 1)
full_inclusive = Window.new("全班闭右端", Scenario::T09, Scenario::T13 + 1)
puts "  对照-日班右端闭包(<=11:00) 去重: #{db_detail.counts_for(day_inclusive)}（错误，吞入 11:00 整点晚段批）"
puts "  对照-全班右端闭包(<=13:00) 去重: #{db_detail.counts_for(full_inclusive)}（错误，吞入 13:00 整点批）"
puts "  对照-日班不去重行计数:         #{db_detail.raw_row_counts_for(Scenario::DAY_WINDOW)}（错误，同批重复扫描）"
checker.check("错误口径确实给出不同结果 4/23、5/32、4/22",
              db_detail.counts_for(day_inclusive).to_s == "4/23" &&
                db_detail.counts_for(full_inclusive).to_s == "5/32" &&
                db_detail.raw_row_counts_for(Scenario::DAY_WINDOW).to_s == "4/22")

# ---------------------------------------------------------------------------
# 4) 共同取数计划与费用
# ---------------------------------------------------------------------------
puts "\n[4] 共同取数计划与费用（读单位）"
separate = PlanComparison.separate(catalog)
shared = PlanComparison.shared(catalog)

puts "  分开采购（两报表各自选最便宜可行路线，来源不共享）：合计 #{separate.total_cost}"
separate.ledger.entries.each { |entry| puts "    - #{entry.action.to_s.ljust(5)} #{entry.source_id} +#{entry.units}  #{entry.detail}" }
puts "  共用源计划（明细档打开一次，日班/全班复用）：合计 #{shared.total_cost}"
shared.ledger.entries.each { |entry| puts "    - #{entry.action.to_s.ljust(5)} #{entry.source_id} +#{entry.units}  #{entry.detail}" }
puts "  结果：日班 #{shared.day_pair}（#{shared.day_pair.rate_percent}%）  全班 #{shared.full_pair}（#{shared.full_pair.rate_percent}%）"
puts "  独立汇总路线交叉核验日班：#{separate.day_pair}（2 读）== 明细切片 #{shared.day_pair}"

checker.check("分开采购合计 5（日班汇总 2 + 全班明细打开 3）", separate.total_cost == 5)
checker.check("共用源合计 3（明细首次打开统一费，复用免费）", shared.total_cost == 3)
checker.check("共用计划日班 3/20、全班 4/30",
              shared.day_pair.to_s == "3/20" && shared.full_pair.to_s == "4/30")
checker.check("独立汇总与明细切片日班同值 3/20", separate.day_pair == shared.day_pair)

# ---------------------------------------------------------------------------
# 5) 基线覆盖分析 + 联合修订闸门
# ---------------------------------------------------------------------------
puts "\n[5] 基线：整桶采用 + 明细核对 + 修订闸门"
analyzer = CoverageAnalyzer.new(catalog)
day_analysis = analyzer.analyze(Scenario::DAY_WINDOW)
full_analysis = analyzer.analyze(Scenario::FULL_WINDOW)
puts "  日班分析: #{JSON.generate(day_analysis.to_h)}"
puts "  全班分析: #{JSON.generate(full_analysis.to_h)}"
gate = RevisionGate.evaluate([day_analysis, full_analysis],
                             approved_revision: REVISION_APPROVED_R1)
puts "  修订闸门: #{gate.decision} #{gate.reason}"
checker.check("基线两窗全段 verified 且闸门 signed",
              day_analysis.verifiable && full_analysis.verifiable && gate.publishable)

# ---------------------------------------------------------------------------
# 6) 修订翻转：[9,11) 标记改成另一修订
# ---------------------------------------------------------------------------
puts "\n[6] 变故一：明细档 [9,11) 标记改为 #{REVISION_ALT_R2}"
conflict = Scenario.revision_conflict_catalog
conflict_analyzer = CoverageAnalyzer.new(conflict)
c_day = conflict_analyzer.analyze(Scenario::DAY_WINDOW)
c_full = conflict_analyzer.analyze(Scenario::FULL_WINDOW)
conflict_gate = RevisionGate.evaluate([c_day, c_full])
puts "  日班各自拼出: #{c_day.pair}（修订 #{c_day.revision_ids.join(", ")}）"
puts "  全班各自拼出: #{c_full.pair}（修订 #{c_full.revision_ids.join(", ")}）"
puts "  联合发布闸门: #{conflict_gate.decision} —— #{conflict_gate.reason}"
checker.check("修订翻转后两窗数字仍可拼出 3/20 与 4/30",
              c_day.pair.to_s == "3/20" && c_full.pair.to_s == "4/30")
checker.check("修订不一致时联合签发被阻断", !conflict_gate.publishable && conflict_gate.decision == :blocked)

# ---------------------------------------------------------------------------
# 7) 晚段只剩百分比旧桶
# ---------------------------------------------------------------------------
puts "\n[7] 变故二：晚段 [11,13) 只剩百分比旧桶（10%）"
percent_catalog = Scenario.percent_only_late_catalog
percent_analyzer = CoverageAnalyzer.new(percent_catalog)
p_day = percent_analyzer.analyze(Scenario::DAY_WINDOW)
p_full = percent_analyzer.analyze(Scenario::FULL_WINDOW)
puts "  日班: verifiable=#{p_day.verifiable} pair=#{p_day.pair} 缺段=#{p_day.missing_segments.map(&:notation).join(", ")}"
puts "  全班: verifiable=#{p_full.verifiable} 已核前缀 pair=#{p_full.pair} 半开缺段=#{p_full.missing_segments.map(&:notation).join(", ")}"
p_full.traces.each { |trace| puts "    trace #{trace.segment.notation} status=#{trace.status} #{trace.note}" }
checker.check("百分比退化下日班仍完整可核 3/20", p_day.verifiable && p_day.pair.to_s == "3/20")
checker.check("全班显式缺实检数，半开缺段恰为 [11:00:00, 13:00:00)",
              !p_full.verifiable && p_full.missing_segments.length == 1 &&
                p_full.missing_segments.first.notation == "[11:00:00, 13:00:00)" &&
                p_full.pair.to_s == "3/20")
late_trace = p_full.traces.find { |t| t.segment == Scenario::LATE_WINDOW }
checker.check("晚段旧桶被识别为 percent_only 且注明缺实检数",
              late_trace.status == :percent_only && late_trace.adopted_pair.nil? &&
                late_trace.note.include?("缺实检数"))

# ---------------------------------------------------------------------------
# 机器可读结论落盘
# ---------------------------------------------------------------------------
report = {
  generated_at: Time.now.utc.iso8601,
  windows: {
    day: { notation: Scenario::DAY_WINDOW.notation, source: "repair_detail_archive",
           pair: Scenario::DAY_PAIR.to_s, rate_percent: Scenario::DAY_PAIR.rate_percent,
           bucket_entry: "bucket-day-[09,11)" },
    full: { notation: Scenario::FULL_WINDOW.notation, source: "repair_detail_archive",
            pair: Scenario::FULL_PAIR.to_s, rate_percent: Scenario::FULL_PAIR.rate_percent,
            segments: [Scenario::DAY_PAIR.to_s, Scenario::LATE_PAIR.to_s] }
  },
  cost: { separate_without_sharing: 5, shared_common_source: 3,
          rule: "只读源首次打开付统一费用；跨报表复用已取来源免费" },
  revision_flip: { day_revision: REVISION_ALT_R2, late_revision: REVISION_APPROVED_R1,
                   joint_release: "blocked" },
  percent_only_late: { legacy_rate_percent: 10.0, missing_half_open_segment: "[11:00:00, 13:00:00)",
                       day_verified: "3/20", full_verified_prefix: "3/20",
                       full_auditable_pair: nil }
}
File.write(File.join(TMP_DIR, "repair_dashboard_plan_report.json"), JSON.pretty_generate(report))

puts "\n机器可读结论: tmp/repair_dashboard_plan_report.json"
ok = checker.summary
puts "\n#{ok ? "ALL VERIFICATION CHECKS PASSED" : "VERIFICATION FAILED"}"
exit(ok ? 0 : 1)
