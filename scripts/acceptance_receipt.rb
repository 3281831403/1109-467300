#!/usr/bin/env ruby
#
# Acceptance script for the sharded CSVW "接收回单" feature
# (GSB1109-PERSONAL-62784).
#
# Runs the prompt's concrete scenario against the committed fixtures:
#   1. two child records share composite key 7/东; one quoted remark spans
#      physical lines 2-3 of children-001.csv
#   2. parent shard parents-001 delivers one 7/东, parents-002 delivers a second
#      same-key parent at its original position, then the parent table is sealed
#   3. mid-flight receipts are 待核 (pending) even with a single hit
#   4. after sealing, each child has its own 多条父件 receipt with 原表/逻辑行/始末物理行
#   5. a header-only sealed parent yields two 缺父 (missing parent) receipts
#   6. re-delivering the same shard receipts adds no duplicate set
#   7. an already-final unrelated edge (sites -> regions) is not held back
#
# Usage: ruby scripts/acceptance_receipt.rb
#
$LOAD_PATH.unshift File.expand_path("../lib", __dir__)

require "json"
require "rbconfig"
require "csvlint"

FIXTURE_DIR = File.expand_path("../test/fixtures/receipts", __dir__)
METADATA = File.join(FIXTURE_DIR, "csvw-metadata.json")

failures = []
checks = 0

def check(condition, label)
  $checks += 1
  if condition
    puts "  PASS  #{label}"
  else
    puts "  FAIL  #{label}"
    $failures << label
  end
end

$checks = 0
$failures = []

def fixture(name)
  File.join(FIXTURE_DIR, name)
end

def print_receipt(receipt)
  puts "    回单 #{receipt.table_name} 逻辑行=#{receipt.logical_row} " \
       "物理行=#{receipt.start_line}..#{receipt.end_line} " \
       "键=#{receipt.key_label} 状态=#{receipt.status_label}(#{receipt.status}) " \
       "父件数=#{receipt.match_count}"
  receipt.parents.each do |parent|
    loc = parent.location
    puts "        └─ 父件 #{loc.table_name} 逻辑行=#{loc.logical_row} " \
         "物理行=#{loc.start_line}..#{loc.end_line} 分片=#{loc.shard_id}"
  end
end

puts "== 场景 A：分片到达顺序与收齐签条（组合键 7/东） =="
ledger = Csvlint::Csvw::ReceiptLedger.new(METADATA, base_dir: FIXTURE_DIR)

ledger.add_shard(id: "parents-001", table: "parents.csv", path: fixture("parents-001.csv"))
puts "  父分片 parents-001 已接收：1 条 7/东 父件（父表未封）"

child_ack = ledger.add_shard(id: "children-001", table: "children.csv", path: fixture("children-001.csv"))
check(child_ack.data_row_count == 2, "带跨行引号备注的子分片解析出恰好两条子记录（实际 #{child_ack.data_row_count}）")
check(ledger.rows_for("children.csv").first.values[3] == "跨行吗？\n第二行备注", "跨行引号备注内容完整保留")

puts "  -- 父表收齐前的待核回单 --"
ledger.pending_receipts.each { |r| print_receipt(r) }
pending = ledger.pending_receipts
check(pending.size == 2, "两条子记录各有一份待核回单（实际 #{pending.size}）")
check(pending.all? { |r| r.status == :pending && r.status_label == "待核" }, "收齐前状态一律为待核")
check(pending.all? { |r| r.match_count == 1 }, "仅有一条父件命中时也不写成已确定唯一")
c1 = pending.find { |r| r.logical_row == 2 }
c2 = pending.find { |r| r.logical_row == 3 }
check(c1&.start_line == 2 && c1&.end_line == 3, "第一条子记录（跨行备注）始末物理行=2..3")
check(c2&.start_line == 4 && c2&.end_line == 4, "第二条子记录始末物理行=4..4")
check(c1&.table_name == "children.csv", "回单带原表名 children.csv")

ledger.add_shard(
  id: "parents-002", table: "parents.csv", path: fixture("parents-002.csv"),
  has_header: false, physical_offset: 2, logical_offset: 2
)
puts "  父分片 parents-002 已接收：第二条相同键 7/东 父件（仍未封）"
check(ledger.parents_for("7/东").size == 2, "两个 7/东 父件都已入库且可分别查到")
check(ledger.pending_receipts.all? { |r| r.match_count == 2 && r.status == :pending },
      "第二条父件到达后、封表前仍保持待核")

ledger.add_seal(id: "parents-seal-1", table: "parents.csv", shard_ids: %w[parents-001 parents-002])
puts "  收齐签条 parents-seal-1 已登记：父表 parents.csv 正式收齐"
puts "  -- 封表后的最终回单 --"
main = ledger.final_receipts.select { |r| r.table_name == "children.csv" }
main.each { |r| print_receipt(r) }

check(main.size == 2, "两条子记录各有自己的最终回单（实际 #{main.size}）")
check(main.all? { |r| r.status == :multiple_parents && r.status_label == "多条父件" },
      "两份最终回单均为多条父件")
check(main.all? { |r| r.error_type == :multiple_matched_rows }, "回单错误类型沿用 multiple_matched_rows")
check(main.all? { |r| r.parents.size == 2 }, "每份多父回单都列出两个父件")
check(main.map(&:logical_row).sort == [2, 3], "回单逻辑行分别为 2 与 3")

parents = ledger.parents_for("parents.csv", "7/东")
p1 = parents.find { |p| p.location.shard_id == "parents-001" }
p2 = parents.find { |p| p.location.shard_id == "parents-002" }
check(p1 && p1.location.logical_row == 2 && [p1.location.start_line, p1.location.end_line] == [2, 2],
      "父件一可查：parents.csv 逻辑行 2、物理行 2..2（分片 parents-001）")
check(p2 && p2.location.logical_row == 3 && [p2.location.start_line, p2.location.end_line] == [3, 3],
      "父件二可查：parents.csv 逻辑行 3、物理行 3..3（分片 parents-002 按原位置偏移）")

report = JSON.parse(JSON.generate(ledger.report))
check(report["parents"]["7/东"].size == 2, "JSON 报告 parents[7/东] 同时包含两个父件")
check(ledger.errors.count { |e| e.type == :multiple_matched_rows } == 2, "产生两条 multiple_matched_rows 错误（每行一条）")

puts
puts "== 场景 B：父表只有列头且已封（两条子记录均为实缺） =="
header_ledger = Csvlint::Csvw::ReceiptLedger.new(METADATA, base_dir: FIXTURE_DIR)
header_ledger.add_shard(id: "parents-header-only", table: "parents.csv", path: fixture("parents-header-only.csv"))
header_ledger.add_shard(id: "children-001", table: "children.csv", path: fixture("children-001.csv"))
seal = header_ledger.add_seal(id: "parents-header-seal", table: "parents.csv")
check(seal.header_only == true && header_ledger.rows_for("parents.csv").empty?, "只有列头的父表按 header-only 正式收齐")
header_receipts = header_ledger.receipts
header_receipts.each { |r| print_receipt(r) }
check(header_receipts.size == 2, "两条子记录各有一份回单")
check(header_receipts.all? { |r| r.status == :missing_parent && r.status_label == "缺父" },
      "两条都是实缺（缺父）")
check(header_receipts.all? { |r| r.error_type == :unmatched_foreign_key_reference && r.parents.empty? },
      "错误类型沿用 unmatched_foreign_key_reference 且无父件")
check(header_receipts.map(&:logical_row).sort == [2, 3], "实缺回单仍带各自逻辑行")
check(header_receipts.find { |r| r.logical_row == 2 }.physical_range == [2, 3],
      "跨行子记录的实缺回单物理跨度仍为 2..3")

puts
puts "== 场景 C：同一分片回执重到 =="
dup_acks = [
  ledger.add_shard(id: "parents-001", table: "parents.csv", path: fixture("parents-001.csv")),
  ledger.add_shard(id: "children-001", table: "children.csv", path: fixture("children-001.csv")),
  ledger.add_shard(id: "parents-002", table: "parents.csv", path: fixture("parents-002.csv"),
                   has_header: false, physical_offset: 2, logical_offset: 2)
]
ledger.add_seal(id: "parents-seal-1", table: "parents.csv")
check(dup_acks.all?(&:duplicate?), "三份重到的分片回执都被识别为重复投递")
check(ledger.rows_for("children.csv").size == 2, "子记录仍是两条，没有多报一套")
check(ledger.rows_for("parents.csv").size == 2, "父件仍是两条")
check(ledger.receipts.size == 2, "最终回单仍是两份")
check(ledger.parent_map["7/东"].size == 2, "父件索引仍是两个")
fingerprint_ack = ledger.add_shard(table: "children.csv", path: fixture("children-001.csv"))
check(fingerprint_ack.duplicate?, "无显式 id 的同内容同位置分片按指纹去重")

puts
puts "== 场景 D：与慢父表无关的已定结果不等待 =="
independent = Csvlint::Csvw::ReceiptLedger.new(METADATA, base_dir: FIXTURE_DIR)
independent.add_shard(id: "regions-001", table: "regions.csv", path: fixture("regions.csv"))
independent.add_shard(id: "sites-001", table: "sites.csv", path: fixture("sites.csv"))
independent.add_seal(id: "regions-seal-1", table: "regions.csv")
site = independent.receipts.first
check(site.status == :one_to_one && site.status_label == "一对一", "sites->regions 边在父表封后即出一对一结果")
site_id = site.id

independent.add_shard(id: "parents-001", table: "parents.csv", path: fixture("parents-001.csv"))
independent.add_shard(id: "children-001", table: "children.csv", path: fixture("children-001.csv"))
check(independent.pending_receipts.size == 2, "慢的 7/东 父表保持待核")
site_after = independent.receipts.find { |r| r.id == site_id }
check(site_after&.status == :one_to_one, "无关的 sites 回单没有因为 parents 慢而被挂起")

puts
puts "== 场景 E：CLI 与清单入口 =="
cli_bin = File.join(__dir__, "..", "bin", "csvlint")
cli_report = JSON.parse(`#{RbConfig.ruby} #{cli_bin} receipt #{fixture("manifest-final.json")} 2>/dev/null`)
check(cli_report["summary"]["multiple_parents"] == 2 && cli_report["summary"]["one_to_one"] == 1,
      "`csvlint receipt manifest-final.json` 输出完整 JSON 报告")
manifest_report = JSON.parse(JSON.generate(
  Csvlint::Csvw::ReceiptLedger.from_manifest(fixture("manifest-header-only.json")).report
))
check(manifest_report["summary"]["missing_parent"] == 2,
      "from_manifest 读取 manifest-header-only.json 得到两条实缺（实际 missing_parent=#{manifest_report["summary"]["missing_parent"].inspect}）")

puts
puts "----------------------------------------"
if $failures.empty?
  puts "ACCEPTANCE PASS: #{$checks} checks, 0 failures"
  exit 0
else
  puts "ACCEPTANCE FAIL: #{$failures.size} failure(s) of #{$checks} checks"
  $failures.each { |label| puts "  - #{label}" }
  exit 1
end
