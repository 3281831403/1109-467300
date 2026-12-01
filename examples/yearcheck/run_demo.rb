#!/usr/bin/env ruby
# frozen_string_literal: true

# Runs the two-request GSB1109 scenario end to end through the offline
# year-check entry point and writes per-version reports into reports/.
#
#   bundle exec ruby examples/yearcheck/run_demo.rb
#
# Version 1 (only the shared 19u5 erratum):
#   each group passes on its own (Jia -> 1985 via E1 on the Jia reprint;
#   Yi  -> 1975 via E1 on the Yi reprint), but the two groups cannot be
#   stamped together because one real erratum may be applied only once.
#
# Version 2 (the Yi-only 197u erratum arrives):
#   E2 is forced onto the Yi reprint; E1 must then go to the Jia reprint;
#   both groups produce their issue years (Jia 1985, Yi 1975) and the
#   independent volume stamps 1992 as usual.

$LOAD_PATH.unshift(File.expand_path("../../lib", __dir__))

require "marc"
require "fileutils"
require "tmpdir"

PACKAGE_DIR = __dir__
OUT_DIR = File.join(PACKAGE_DIR, "reports")
FileUtils.mkdir_p(OUT_DIR)

package = MARC::YearCheck::Package.from_directory(PACKAGE_DIR)
MARC::YearCheck::DublinCoreTable.write_json(package, File.join(OUT_DIR, "dublin-core.json"))

def assert(condition, message)
  raise "DEMO ASSERTION FAILED: #{message}" unless condition
  puts "  ✓ #{message}"
end

def stamp_year(report, group_id)
  stamp = report.data["stamps"].find { |entry| entry["group_id"] == group_id }
  stamp&.dig("year")
end

puts "== 生成原票 MARC（如已存在可跳过） =="
unless File.file?(File.join(PACKAGE_DIR, "data", "records.mrc"))
  system(Gem.ruby, File.join(PACKAGE_DIR, "build_fixtures.rb")) or raise "fixture build failed"
end

puts "\n== 勘误版本 v1：只有一张可贴两册重印本之一的 19u5 勘误 =="
v1 = MARC::YearCheck::Checker.new(package).run("1")
v1_paths = v1.write(OUT_DIR)
assert(v1.verdict == "cannot_stamp_all", "v1 结论为不能同时盖章")
assert(v1.data["global_solutions_count"] == 0, "v1 没有全局可行分配")
assert(stamp_year(v1, "bing-solo") == 1992, "独立卷丙照常盖章 1992")
conflict = v1.data["conflicts"]
assert(conflict["minimal_affected_volume_group"].sort == %w[GSB1109-A-REP GSB1109-B-REP].sort,
       "最小受影响册组 = 甲重印 + 乙重印")
a_slot = conflict["conflicting_slots"].find { |slot| slot["group_id"] == "jia" }
b_slot = conflict["conflicting_slots"].find { |slot| slot["group_id"] == "yi" }
assert(a_slot["raw_characters"] == "199u" && a_slot["established_original_years"] == [1985],
       "甲重印原字段真实字符 199u 与已证 1985 冲突")
assert(b_slot["raw_characters"] == "198u" && b_slot["established_original_years"] == [1975],
       "乙重印原字段真实字符 198u 与已证 1975 冲突")
alone_jia = v1.data["group_alone"].find { |entry| entry["group_id"] == "jia" }
alone_yi = v1.data["group_alone"].find { |entry| entry["group_id"] == "yi" }
assert(alone_jia["resolutions"].first["original_year"] == 1985 &&
       alone_jia["resolutions"].first["assignments"].first["target"]["ticket"] == "GSB1109-A-REP",
       "甲组单独靠 E1 贴甲重印可出 1985")
assert(alone_yi["resolutions"].first["original_year"] == 1975 &&
       alone_yi["resolutions"].first["assignments"].first["target"]["ticket"] == "GSB1109-B-REP",
       "乙组单独靠 E1 贴乙重印可出 1975（E1 的两份真实对应）")
e1 = v1.data["errata"].first
assert(e1["genuine_correspondence_count"] == 2, "E1 有两处真实原字段对应（举两份）")
puts "  报告：#{v1_paths[:markdown]}"

puts "\n== 勘误版本 v2：追加只准贴乙重印的 197u 勘误 =="
v2 = MARC::YearCheck::Checker.new(package).run("2")
v2_paths = v2.write(OUT_DIR, apply: true, package: package)
assert(v2.verdict == "can_stamp_all", "v2 结论为两组均可盖章")
assert(v2.data["global_solutions_count"] == 1, "v2 只有唯一全局分配")
assert(stamp_year(v2, "jia") == 1985, "甲批签发年 = 1985")
assert(stamp_year(v2, "yi") == 1975, "乙批签发年 = 1975")
assert(stamp_year(v2, "bing-solo") == 1992, "独立卷丙 = 1992")

assignments = v2.data["assignments"]
e1_use = assignments.find { |assignment| assignment.dig("erratum", "sheet_id") == "KS-59324-E1" }
e2_use = assignments.find { |assignment| assignment.dig("erratum", "sheet_id") == "KS-59324-E2" }
assert(e1_use["target"]["ticket"] == "GSB1109-A-REP" && e1_use["target"]["slot"] == "date2",
       "第一张 19u5 勘误实际贴甲重印 008 日期2")
assert(e2_use["target"]["ticket"] == "GSB1109-B-REP" && e2_use["target"]["slot"] == "date2",
       "第二张 197u 勘误实际贴乙重印 008 日期2")

readback = {}
MARC::Reader.new(v2_paths[:stamped_marc]).each do |record|
  ticket = record["001"]&.value
  readback[ticket] = record["008"].value[11, 4] if ticket =~ /-REP$/
end
assert(readback["GSB1109-A-REP"] == "1985", "盖章 MARC 中甲重印原版年解析为 1985")
assert(readback["GSB1109-B-REP"] == "1975", "盖章 MARC 中乙重印原版年解析为 1975")

original_readback = {}
MARC::Reader.new(File.join(PACKAGE_DIR, "data", "records.mrc")).each do |record|
  ticket = record["001"]&.value
  original_readback[ticket] = record["008"].value[11, 4] if ticket =~ /-REP$/
end
assert(original_readback["GSB1109-A-REP"] == "199u" && original_readback["GSB1109-B-REP"] == "198u",
       "源原票保持真实读取字符 199u / 198u，未被改写")

puts "  报告：#{v2_paths[:markdown]}"
puts "  盖章 MARC：#{v2_paths[:stamped_marc]}"
puts "\n全部场景断言通过：v1 各自可过、合盖不能；v2 中 E1 实贴甲、E2 贴乙，两组均可出数。"
