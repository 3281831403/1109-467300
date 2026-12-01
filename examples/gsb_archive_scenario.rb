#!/usr/bin/env ruby
# 入仓口字表换版 —— 题面叙事的可运行验收脚本。
# 用法：ruby examples/gsb_archive_scenario.rb
# 仅依赖本地小 XLS（运行时用 spreadsheet 生成）与可控字表映射。

lib_dir = File.expand_path('../lib', __dir__)
$LOAD_PATH.unshift(lib_dir) unless $LOAD_PATH.include?(lib_dir)

require 'fileutils'
require 'spreadsheet'
require 'roo-xls'

TOKEN_PIAO = [0xE001].pack('U*')
TOKEN_BIAO = [0xE002].pack('U*')
TOKEN_WS_PAGE2 = [0xE012].pack('U*')

SOURCE_ID = 'YJ-GSB1109-41879'
FIXTURE_DIR = File.expand_path('../tmp/gsb-archive', __dir__)
FIXTURE_PATH = File.join(FIXTURE_DIR, 'z_pages.xls')

$failures = 0

def check(description, actual, expected)
  if actual == expected
    puts "  ✓ #{description} => #{actual.inspect}"
  else
    $failures += 1
    puts "  ✗ #{description}：期望 #{expected.inspect}，实际 #{actual.inspect}"
  end
end

FileUtils.mkdir_p(FIXTURE_DIR)
book = Spreadsheet::Workbook.new
page_ticket = book.create_worksheet(name: "Z#{TOKEN_PIAO}")
page_table = book.create_worksheet(name: "Z#{TOKEN_BIAO}")
page_ticket[1, 1] = 42
page_table[1, 1] = 42
page_ticket[2, 2] = [0xE011].pack('U*')
page_table[2, 2] = TOKEN_WS_PAGE2
book.write(FIXTURE_PATH)
puts "已生成本地小表：#{FIXTURE_PATH}（物理第 1 页=Z票 raw，物理第 2 页=Z表 raw；B2 均为数字 42；C3 为不同工位）"

intake = Roo::Xls::Intake.new
intake.register_source(SOURCE_ID, FIXTURE_PATH)

old_table = Roo::Xls::CharTable.new(
  'v1-old-drop',
  { 'Z' => 'Z', TOKEN_WS_PAGE2 => '乙工位' },
  drop_unmapped: true,
  label: '旧字表（舍掉不能显示的字符）'
)
correct_table = Roo::Xls::CharTable.new(
  'v2-correct',
  {
    'Z' => 'Z',
    TOKEN_PIAO => '票',
    TOKEN_BIAO => '表',
    [0xE011].pack('U*') => '票岗工位',
    TOKEN_WS_PAGE2 => '表岗工位'
  },
  drop_unmapped: true,
  label: '补正字表（正确字符解释）'
)
revision_table = Roo::Xls::CharTable.new(
  'v3-revision',
  { 'Z' => 'Z', TOKEN_PIAO => '表', TOKEN_BIAO => '表', TOKEN_WS_PAGE2 => '表岗工位' },
  drop_unmapped: true,
  label: '第三次字表（第一页当前显示名也变成 Z表）'
)

intake.register_char_table(old_table)
intake.register_char_table(correct_table)
intake.register_char_table(revision_table)
intake.switch_table('v1-old-drop')

puts "\n[1] 旧字表下按显示名 Z 请求：两张实际页同名，返回各自实际页号"
candidates = intake.candidates('Z')
check('候选数量', candidates.size, 2)
check('候选实际页号', candidates.map(&:page_no), [1, 2])
check('两页旧显示名', candidates.map(&:display_name), %w[Z Z])
begin
  intake.claim('Z')
  puts '  ✗ 按歧义名直接领取应当失败'
  $failures += 1
rescue Roo::Xls::AmbiguousPageName => e
  check('歧义错误携带页号', e.candidates.map(&:page_no), [1, 2])
  puts "  ✓ 歧义提示：#{e.message}"
end

puts "\n[2] 归档员按“实际第二页”领取旧引用，先读 B2（两页 B2 数字相同）"
old_ref = intake.claim_physical(source_id: SOURCE_ID, page_no: 2)
check('旧引用固定三元组', old_ref.binding,
      { source_id: SOURCE_ID, physical_page: 2, char_table_version: 'v1-old-drop' })
check('旧引用旧显示名', old_ref.display_name, 'Z')
check('旧引用 B2 数值', old_ref.cell('B2'), 42)

puts "\n[3] 补正字表到达并换版；新领显示名 Z表"
intake.switch_table('v2-correct')
check('Z表 唯一候选页号', intake.candidates('Z表').map(&:page_no), [2])
new_ref = intake.claim('Z表')
check('新引用固定三元组', new_ref.binding,
      { source_id: SOURCE_ID, physical_page: 2, char_table_version: 'v2-correct' })
check('新引用当前显示名', new_ref.display_name, 'Z表')

puts "\n[4] 交叉查看两个引用的 C3：都绑定真实第二页，各自给出本字表版本文字与原坐标"
check('旧引用物理页', old_ref.physical_page, 2)
check('新引用物理页', new_ref.physical_page, 2)
check('C3 原始字段两引用一致', old_ref.raw_cell('C3'), new_ref.raw_cell('C3'))
check('旧引用 C3（v1 解释）', old_ref.cell('C3'), '乙工位')
check('新引用 C3（v2 解释）', new_ref.cell('C3'), '表岗工位')
check('旧引用 B2 换版后仍是数值', old_ref.cell('B2'), 42)
check('新引用 B2 数值', new_ref.cell('B2'), 42)

puts "\n[5] 第三次换字表后，第一页当前显示名也恰为 Z表；旧两次引用仍可读，最新按名歧义"
intake.switch_table('v3-revision')
check('v3 下 Z表 候选页号', intake.candidates('Z表').map(&:page_no), [1, 2])
begin
  intake.claim('Z表')
  puts '  ✗ 最新按名领取应当歧义失败'
  $failures += 1
rescue Roo::Xls::AmbiguousPageName => e
  check('最新歧义候选页号', e.candidates.map(&:page_no), [1, 2])
end
check('旧引用仍可读 C3（钉住 v1）', old_ref.cell('C3'), '乙工位')
check('新引用仍可读 C3（钉住 v2）', new_ref.cell('C3'), '表岗工位')
check('旧引用显示名快照', old_ref.display_name, 'Z')
check('新引用显示名快照', new_ref.display_name, 'Z表')

puts "\n[6] 普通 Roo::Excel 调用不受影响"
roo = Roo::Excel.new(FIXTURE_PATH)
check('Roo 原始工作表名', roo.sheets, ["Z#{TOKEN_PIAO}", "Z#{TOKEN_BIAO}"])
check('Roo 直读第二页 B2', roo.cell(2, 2, roo.sheets[1]), 42.0)
check('Roo 直读第二页 C3 原文', roo.cell(3, 3, roo.sheets[1]), TOKEN_WS_PAGE2)
roo.close

puts
if $failures.zero?
  puts '验收通过：字表可换版，已领页按 (源原件号, 物理页, 字表版) 固定；' \
       '迟到字表只影响新领页；数值与逻辑坐标不变；按名歧义返回实际页号。'
  exit 0
else
  puts "验收失败：#{$failures} 项断言未通过"
  exit 1
end
