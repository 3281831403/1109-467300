#!/usr/bin/env ruby
# frozen_string_literal: true

# Standalone proof for the GSB1109-PERSONAL-62791 XYZ release audit.
# Run: bundle exec ruby audit/verify_xyz.rb
# Exits non-zero if any claim in the task statement fails to reproduce.

require_relative "lib/privacy_audit"

include PrivacyAudit

failures = []

def check(description, actual, expected)
  if actual == expected
    puts "  PASS  #{description}"
  else
    puts "  FAIL  #{description}\n        expected: #{expected.inspect}\n        actual:   #{actual.inspect}"
    $failures << description
  end
end

$failures = failures

puts "== 阶段一：旧账 X+Z=2 ＋ 本次档带 Y+Z 真和2 发成 2至3 =="
result = XYZCase.run
two = result[:stage_two_sources]
check("两份证据下可行账数量", two[:account_count], 5)
check("X−Y 可取集合", two[:items].find { |i| i[:name] == "diff_X_minus_Y" }[:feasible_values], [-1, 0])
check("包含题面账 (2,2,0)", two[:accounts].include?("X" => 2, "Y" => 2, "Z" => 0), true)
check("包含题面账 (0,0,2)", two[:accounts].include?("X" => 0, "Y" => 0, "Z" => 2), true)

puts "== 阶段二：再并入旧正读数笔数列（Y、Z 恰一笔为正）=="
collapsed = result[:stage_collapsed]
check("合并后只剩两种原账", collapsed[:accounts].sort_by { |a| [a["X"], a["Y"], a["Z"]] },
      [{"X" => 0, "Y" => 0, "Z" => 2}, {"X" => 2, "Y" => 2, "Z" => 0}])
diff_item = collapsed[:items].find { |i| i[:name] == "diff_X_minus_Y" }
check("差值 X−Y 被锁成唯一值 0", diff_item[:feasible_values], [0])
check("差值保护不满足双账歧义", diff_item[:ambiguous], false)
yz_sum = collapsed[:items].find { |i| i[:name] == "sum_Y_plus_Z" }
check("格和 Y+Z 被锁成 2", yz_sum[:feasible_values], [2])
x_item = collapsed[:items].find { |i| i[:name] == "reading_X" }
check("单笔 X 仍有 0/2 两值（看着都能变）", x_item[:feasible_values], [0, 2])
check("原草稿组合整体不合格", collapsed[:safe], false)

puts "== 选组：按准许格式与权重在合并证据上选安全发布组 =="
chosen = result[:selection][:chosen]
check("搜索到安全候选", result[:selection][:safe_count] >= 1, true)
check("权重最高的安全组为 Y+Z：1至3", chosen[:actions].map(&:id), ["yz-interval-1-3"])
safe_audit = chosen[:audit]
check("选定组对全部保护项歧义", safe_audit[:safe], true)
safe_diff = safe_audit[:items].find { |i| i[:name] == "diff_X_minus_Y" }
check("选定组下 X−Y 取值集合", safe_diff[:feasible_values], [0, 1])
check("选定组下 Y+Z 格和取值集合", chosen[:diagnostics].find { |d| d[:name] == "diag_sum_Y_plus_Z" }[:feasible_values], [1, 2])

puts
puts "选定发布组的逐保护项双账见证（发出材料完全相同）："
safe_audit[:items].each do |item|
  w = item[:witness]
  next unless w
  puts "  - #{item[:description]}: 取值 #{item[:feasible_values].inspect}"
  puts "      账A #{w[:account_a].inspect} -> #{w[:value_a]}"
  puts "      账B #{w[:account_b].inspect} -> #{w[:value_b]}"
end

puts
if failures.empty?
  puts "ALL XYZ CHECKS PASSED"
  exit 0
else
  puts "#{failures.size} CHECK(S) FAILED"
  exit 1
end
