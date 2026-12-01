# frozen_string_literal: true

# GSB1109-PERSONAL-59339
# 862 Shipping Schedule 缺时段旧凭证补回 —— Stupidedi 实段核对 + 约束求解/净额核对
#
# 运行（工作区根目录）:
#   GEM_HOME="$PWD/.gems/ruby/4.0.0" GEM_PATH="$PWD/.gems/ruby/4.0.0" \
#     /Users/guo/.local/share/mise/installs/ruby/4.0.5/bin/ruby \
#     gsb1109-59339/reconcile_862.rb

require "date"
require "fileutils"
require "json"

lib_path = File.expand_path("../lib", __dir__)
$LOAD_PATH.unshift(lib_path) unless $LOAD_PATH.include?(lib_path)

require "stupidedi"

OUT_DIR = __dir__
WEEKDAY_CN = %w[周日 周一 周二 周三 周四 周五 周六].freeze

def line(title)
  puts
  puts "=" * 78
  puts title
  puts "=" * 78
end

def check(name, actual, expected)
  ok = actual == expected
  puts format("  [%-4s] %-46s actual=%-14s expected=%s",
              ok ? "PASS" : "FAIL", name, actual.inspect, expected.inspect)
  raise "断言失败: #{name}" unless ok
  ok
end

# ---------------------------------------------------------------------------
# 0. 情景数据（全部来自交接题面；更正日 = 周一 2026-11-30）
# ---------------------------------------------------------------------------
MONDAY = "20261130"
TUESDAY = "20261201" # 不在交接单更正日范围内的另一日，照常

raise "20261130 应为周一" unless Date.parse(MONDAY).wday == 1
raise "20261201 应为周二" unless Date.parse(TUESDAY).wday == 2

SLOTS = %w[0900 1200].freeze
SLOT_LABEL = { "0900" => "09:00（9点班）", "1200" => "12:00（12点班）" }.freeze

# 缺发车时段的旧发车凭证：整车只归一次，不拆班；allowed 为题面给出的允许实际时段
VOUCHERS = [
  { id: "Q", qty: 5, day: MONDAY, allowed: %w[0900], note: "只能是9点" },
  { id: "P", qty: 6, day: MONDAY, allowed: %w[0900 1200], note: "可能是9点或12点" },
].freeze

# 两份已签 862 中的旧版签表（旧班表）：FST01=该日份额，JIT01=各时段已指派份额
OLD_SIGNED = {
  MONDAY => { fst: 20, jit: { "0900" => 8, "1200" => 8 } },
  TUESDAY => { fst: 12, jit: { "0900" => 4, "1200" => 8 } },
}.freeze

# 最新净表（基线：新版 12 点 = 8）。deducted = 最新计划已扣清单（原发车凭证号）
NEW_NET_BASE = {
  MONDAY => { fst: 15, jit: { "0900" => 3, "1200" => 8 },
              deducted: [{ voucher: "Q", qty: 5, slot: "0900" }] },
  TUESDAY => { fst: 12, jit: { "0900" => 4, "1200" => 8 }, deducted: [] },
}.freeze

# 压测变体：仅把新版周一 12 点承诺改成 4
NEW_NET_STRESS = {
  MONDAY => { fst: 15, jit: { "0900" => 3, "1200" => 4 },
              deducted: [{ voucher: "Q", qty: 5, slot: "0900" }] },
  TUESDAY => { fst: 12, jit: { "0900" => 4, "1200" => 8 }, deducted: [] },
}.freeze

# ---------------------------------------------------------------------------
# 1. Stupidedi 实际段号 / 元素号核对（直接读库内 004010 SS862 定义）
# ---------------------------------------------------------------------------
line("1. Stupidedi 004010 SS862 实际段结构（schema 注册位置号 + 元素描述符）")

ss862 = Stupidedi::TransactionSets::FortyTen::Standards::SS862
puts "TransactionSetDef: functional_group=#{ss862.functional_group.inspect} " \
     "id=#{ss862.id.inspect} name=#{ss862.name.inspect}"

walk_schema = lambda do |node, depth|
  pad = "  " * depth
  case node
  when Stupidedi::Schema::TableDef
    puts "#{pad}TableDef id=#{node.id.inspect} position=#{node.position.inspect}"
    node.children.each { |child| walk_schema.call(child, depth + 1) }
  when Stupidedi::Schema::LoopDef
    puts "#{pad}LoopDef id=#{node.id.inspect} repeat=#{node.repeat_count.inspect}"
    node.children.each { |child| walk_schema.call(child, depth + 1) }
  when Stupidedi::Schema::SegmentUse
    definition = node.definition
    elements = definition.element_uses.each_with_index.map do |use, index|
      descriptor = format("%s%02d", definition.id, index + 1)
      "#{descriptor}=#{use.definition.id}(#{use.definition.name})"
    end
    req = node.requirement.respond_to?(:id) ? node.requirement.id : node.requirement
    puts "#{pad}SegmentUse position=#{node.position}  #{definition.id} " \
         "#{definition.name.inspect} req=#{req.inspect} repeat=#{node.repeat_count.inspect}"
    puts "#{pad}  elements: #{elements.join(' | ')}"
  else
    puts "#{pad}#{node.class.name}: #{node.inspect[0, 120]}"
  end
end

ss862.table_defs.each { |table| walk_schema.call(table, 0) }

fst_def = Stupidedi::Versions::FortyTen::SegmentDefs::FST
jit_def = Stupidedi::Versions::FortyTen::SegmentDefs::JIT
puts
puts "关键核对："
puts "  FST(#{fst_def.name}) 元素槽位: " +
     fst_def.element_uses.each_with_index.map { |u, i|
       format("FST%02d=%s/%s", i + 1, u.definition.id, u.definition.name) }.join(" ; ")
puts "  JIT(#{jit_def.name}) 元素槽位: " +
     jit_def.element_uses.each_with_index.map { |u, i|
       format("JIT%02d=%s/%s", i + 1, u.definition.id, u.definition.name) }.join(" ; ")
puts "  -> FST01=E380 Quantity（该日份额/日量），FST04=E373 Date(YYYYMMDD)"
puts "  -> JIT01=E380 Quantity（该时段份额），JIT02=E337 Time(HHMM, 24h)"
puts "  -> SS862 定义中 FST 段注册位置=80（LIN 循环内），JIT 段注册位置=110（FST 循环内）"

# ---------------------------------------------------------------------------
# 2. 用 Stupidedi 可解析的标准 X12/004010 语法生成三份 862 凭证文本
# ---------------------------------------------------------------------------
line("2. 生成两份日量的 862 报文（旧签表 / 新版净表基线 / 新版12点=4 压测）")

def build_862(control, doc_name, days)
  segments = []
  segments << "ST*862*#{control}"
  segments << "BSS*05*#{doc_name}*20261127*SH*20261127*20261130"
  days.each do |day|
    segments << "LIN*1*BP*GSB-ITEM-A"
    segments << "UIT*EA"
    segments << format("FST*%d*C*D*%s", day[:fst], day[:date])
    day[:slots].each { |time, qty| segments << format("JIT*%d*%s", qty, time) }
  end
  line_item_count = days.size
  hash_total = days.sum { |day| day[:fst] }
  segments << format("CTT*%d*%d", line_item_count, hash_total)
  se_count = segments.length + 1 # ST..CTT 共 L 段，SE01 含 SE 自身 = L+1
  segments << format("SE*%d*%s", se_count, control)

  isa = "ISA*00*          *00*          *01*GSBSUP0000001  " \
        "*ZZ*GSBBUY0000001  *261127*0900*U*00400*#{control.to_s.rjust(9, '0')}*0*P*:"
  gs  = "GS*SS*GSBSUP*GSBBUY*20261127*0900*#{control}*X*004010"
  ge  = "GE*1*#{control}"
  iea = "IEA*1*#{control.to_s.rjust(9, '0')}"
  [isa, gs, *segments, ge, iea].join("~") + "~"
end

old_edi = build_862("000000001", "OLD-SIGNED", [
  { date: MONDAY, fst: OLD_SIGNED[MONDAY][:fst],
    slots: OLD_SIGNED[MONDAY][:jit].sort },
  { date: TUESDAY, fst: OLD_SIGNED[TUESDAY][:fst],
    slots: OLD_SIGNED[TUESDAY][:jit].sort },
])
new_base_edi = build_862("000000002", "NEW-NET-BASE", [
  { date: MONDAY, fst: NEW_NET_BASE[MONDAY][:fst],
    slots: NEW_NET_BASE[MONDAY][:jit].sort },
  { date: TUESDAY, fst: NEW_NET_BASE[TUESDAY][:fst],
    slots: NEW_NET_BASE[TUESDAY][:jit].sort },
])
new_stress_edi = build_862("000000003", "NEW-NET-12TO4", [
  { date: MONDAY, fst: NEW_NET_STRESS[MONDAY][:fst],
    slots: NEW_NET_STRESS[MONDAY][:jit].sort },
  { date: TUESDAY, fst: NEW_NET_STRESS[TUESDAY][:fst],
    slots: NEW_NET_STRESS[TUESDAY][:jit].sort },
])

files = {
  "old_signed_862.edi" => old_edi,
  "new_net_base_862.edi" => new_base_edi,
  "new_net_stress_862.edi" => new_stress_edi,
}
files.each { |name, content| File.write(File.join(OUT_DIR, name), content) }
puts "已写出: #{files.keys.map { |n| "gsb1109-59339/#{n}" }.join(', ')}"

# ---------------------------------------------------------------------------
# 3. Stupidedi 解析回读：实际出现段序（段号）+ FST/JIT 日量与时段量
# ---------------------------------------------------------------------------
line("3. Stupidedi Reader/Parser 回读三份报文（实际段序与两份日量）")

def collect_segments(node, out)
  if node.respond_to?(:segment?) && node.segment?
    out << node
  elsif node.respond_to?(:children)
    node.children.each { |child| collect_segments(child, out) }
  end
  out
end

def parse_segments(path)
  content = File.read(path)
  config = Stupidedi::Config.contrib(Stupidedi::Config.hipaa(Stupidedi::Config.default))
  parser = Stupidedi::Parser.build(config)
  reader = Stupidedi::Reader.build(content)
  parser, = parser.read(reader)
  root = parser.zipper.fetch.root.node
  collect_segments(root, [])
end

def element_raw(segment, index)
  value = segment.element(index)
  x12 = value.respond_to?(:to_x12) ? value.to_x12 : value.inspect
  typed = value.respond_to?(:value) ? value.value.inspect : "n/a"
  [x12, typed]
end

parse_results = {}
files.each_key do |name|
  path = File.join(OUT_DIR, name)
  segments = parse_segments(path)
  parse_results[name] = segments
  invalid = segments.select { |s| s.is_a?(Stupidedi::Values::InvalidSegmentVal) }
  puts
  puts "--- #{name}：共 #{segments.length} 个 SegmentVal 节点（其中 InvalidSegmentVal #{invalid.length} 个），按实际出现顺序编号 ---"
  invalid.each { |s| puts "  !! InvalidSegmentVal id=#{s.id.inspect} reason=#{s.reason.inspect}" }
  fst_rows = []
  jit_rows = []
  segments.each_with_index do |seg, seq|
    tag = seg.id.respond_to?(:to_sym) ? seg.id.to_s : seg.id.inspect
    next unless %w[FST JIT ST BSS LIN UIT CTT SE].include?(tag)
    if seg.is_a?(Stupidedi::Values::InvalidSegmentVal) || !seg.respond_to?(:children)
      puts format("  段号%2d  %-4s [INVALID: %s]", seq + 1, tag, seg.respond_to?(:reason) ? seg.reason : "?")
      next
    end
    raw = seg.children.each_with_index.map do |el, i|
      x12 = el.respond_to?(:to_x12) ? el.to_x12 : el.inspect
      "#{i + 1}=#{x12}"
    end
    puts format("  段号%2d  %-4s %s", seq + 1, tag, raw.join("*"))
    if tag == "FST"
      qty, = element_raw(seg, 1)
      date, = element_raw(seg, 4)
      fst_rows << { seq: seq + 1, qty: qty, date: date }
    elsif tag == "JIT"
      qty, = element_raw(seg, 1)
      time, = element_raw(seg, 2)
      jit_rows << { seq: seq + 1, qty: qty, time: time }
    end
  end
  puts "  >> FST 日量行: #{fst_rows.map { |r| "#{r[:date]}:FST01=#{r[:qty]}（段号#{r[:seq]}）" }.join('  ')}"
  puts "  >> JIT 时段行: #{jit_rows.map { |r| "#{r[:time]}=>JIT01=#{r[:qty]}（段号#{r[:seq]}）" }.join('  ')}"
end

# 两份日量核对（题面：旧周一总量20；新版周一总量15）
total_invalid = parse_results.values.flatten
  .count { |s| s.is_a?(Stupidedi::Values::InvalidSegmentVal) }
check("三份报文均按 004010 SS862 完整识别（无 InvalidSegmentVal）", total_invalid, 0)

old_fst_mon = parse_results["old_signed_862.edi"]
  .select { |s| s.id.to_s == "FST" }
  .map { |s| [element_raw(s, 4).first, element_raw(s, 1).first] }
new_fst_mon = parse_results["new_net_base_862.edi"]
  .select { |s| s.id.to_s == "FST" }
  .map { |s| [element_raw(s, 4).first, element_raw(s, 1).first] }

check("旧签表周一 FST01 日量=20（Stupidedi 实读）",
      old_fst_mon.find { |date, _| date == MONDAY }&.last, "20")
check("新版净表周一 FST01 日量=15（Stupidedi 实读）",
      new_fst_mon.find { |date, _| date == MONDAY }&.last, "15")

old_jit_mon = parse_results["old_signed_862.edi"]
  .select { |s| s.id.to_s == "JIT" }
  .map { |s| [element_raw(s, 2).first, element_raw(s, 1).first] }
new_jit_mon = parse_results["new_net_base_862.edi"]
  .select { |s| s.id.to_s == "JIT" }
  .map { |s| [element_raw(s, 2).first, element_raw(s, 1).first] }
check("旧签表周一 JIT 0900=8 / 1200=8", old_jit_mon.first(2).sort,
      [%w[0900 8], %w[1200 8]])
check("新版净表周一 JIT 0900=3 / 1200=8", new_jit_mon.first(2).sort,
      [%w[0900 3], %w[1200 8]])

# 更正日范围外的另一日：旧/新两份报文里周二数字必须完全一致、照常
old_tue = [old_fst_mon.find { |date, _| date == TUESDAY }&.last,
           old_jit_mon.drop(2).sort]
new_tue_all = parse_results["new_net_base_862.edi"]
  .select { |s| s.id.to_s == "JIT" }
  .map { |s| [element_raw(s, 2).first, element_raw(s, 1).first] }
new_tue_fst = new_fst_mon.find { |date, _| date == TUESDAY }&.last
check("范围外周二 FST 旧=新=12（照常）", [old_tue[0], new_tue_fst], %w[12 12])
check("范围外周二 JIT 旧=新=[0900=4,1200=8]（照常）",
      old_jit_mon.drop(2).sort, new_tue_all.drop(2).sort)

# ---------------------------------------------------------------------------
# 4. 候选时段枚举：每个缺时段凭证在允许时段中二选一，整车一次
# ---------------------------------------------------------------------------
line("4. 全部时段候选解释枚举（同时受旧签表两班未超约束）")

assignments = []
enumerate = lambda do |index, current|
  if index == VOUCHERS.length
    assignments << current.dup
    return
  end
  voucher = VOUCHERS[index]
  voucher[:allowed].each do |slot|
    enumerate.call(index + 1, current.merge(voucher[:id] => slot))
  end
end
enumerate.call(0, {})

feasible = []
assignments.each_with_index do |assignment, idx|
  loads = Hash.new(0)
  assignment.each do |vid, slot|
    voucher = VOUCHERS.find { |v| v[:id] == vid }
    loads[slot] += voucher[:qty]
  end
  old_jit = OLD_SIGNED[MONDAY][:jit]
  verdict = SLOTS.map do |slot|
    actual = loads[slot]
    cap = old_jit[slot]
    if actual <= cap
      "#{SLOT_LABEL[slot]} 实发#{actual}≤签表#{cap}（余#{cap - actual}）"
    else
      "#{SLOT_LABEL[slot]} 实发#{actual}>签表#{cap}（超#{actual - cap}）"
    end
  end
  ok = SLOTS.all? { |slot| loads[slot] <= old_jit[slot] }
  feasible << assignment if ok
  puts format("  候选解释 C%d: %s", idx + 1,
             assignment.map { |vid, slot| "#{vid}=#{slot}" }.join(", "))
  puts "      班表核验: #{verdict.join('；')}"
  puts "      结论: #{ok ? '全套对得上（满足旧签表两班均未超）' : '被旧签表证伪，淘汰'}"
end

check("满足全部旧签表约束的时段分配唯一", feasible, [{ "Q" => "0900", "P" => "1200" }])

evidence = feasible.first # 同一原凭证在旧版/新版都按这个时段核
puts
puts "  >> 证据锁定（旧签表证实在哪发过，跨版本不变）: " \
     "Q@#{evidence['Q']}（#{VOUCHERS.find{|v|v[:id]=='Q'}[:qty]}），" \
     "P@#{evidence['P']}（#{VOUCHERS.find{|v|v[:id]=='P'}[:qty]}）"

# ---------------------------------------------------------------------------
# 5. 对当前净表做净额核对（已扣清单不二次扣减；P 仍扣证据所在 12 点）
# ---------------------------------------------------------------------------
def reconcile(day, net_table, evidence, vouchers)
  day_data = net_table[day]
  deducted_ids = day_data[:deducted].map { |d| d[:voucher] }

  charges = Hash.new(0)
  charged = []
  vouchers.each do |voucher|
    next unless voucher[:day] == day # 凭证只属于交接单写明的更正日，不跨日扣减
    vid = voucher[:id]
    next if deducted_ids.include?(vid) # 最新计划已扣过，不能再减第二遍
    slot = evidence[vid] || voucher[:allowed].first # 时段以旧签表证据锁定为准
    charges[slot] += voucher[:qty]
    charged << { voucher: vid, qty: voucher[:qty], slot: slot }
  end

  remaining = day_data[:jit].map { |slot, commit| [slot, commit - charges[slot]] }.to_h
  pending = day_data[:fst] - day_data[:jit].values.sum

  overages = remaining.select { |_slot, amount| amount.negative? }
                       .map { |slot, amount| { slot: slot, over: -amount } }

  { remaining: remaining, pending: pending, charges: charges,
    charged: charged, deducted: day_data[:deducted], overages: overages }
end

line("5. 新版净表核对结果（基线：周一 12 点承诺=8，已扣清单只有 Q）")
base = reconcile(MONDAY, NEW_NET_BASE, evidence, VOUCHERS)
puts "  已扣清单（不二次扣减）: #{base[:deducted].map { |d| "#{d[:voucher]}=#{d[:qty]}@#{d[:slot]}" }.join(', ')}"
puts "  本次补回并按旧证时段扣减: #{base[:charged].map { |c| "#{c[:voucher]}=#{c[:qty]}@#{c[:slot]}" }.join(', ')}"
SLOTS.each do |slot|
  commit = NEW_NET_BASE[MONDAY][:jit][slot]
  charge = base[:charges][slot]
  puts format("  %s: 新版 JIT 承诺 %d - 补回凭证扣减 %d = 还该收 %d",
              SLOT_LABEL[slot], commit, charge, base[:remaining][slot])
end
puts "  待排（FST #{NEW_NET_BASE[MONDAY][:fst]} - ΣJIT " \
     "#{NEW_NET_BASE[MONDAY][:jit].values.sum}）= #{base[:pending]}"

check("基线 9点班还该收=3", base[:remaining]["0900"], 3)
check("基线 12点班还该收=2（P=6 扣在证据锁定的12点）", base[:remaining]["1200"], 2)
check("基线 待排=4", base[:pending], 4)
check("基线 无超班", base[:overages], [])

# 桥接恒等式：旧日总量 20 = 新表剩余(3+2+待排4) + 已发车凭证(Q5+P6)
bridge = base[:remaining].values.sum + base[:pending] +
         base[:deducted].sum { |d| d[:qty] } +
         base[:charged].sum { |c| c[:qty] }
check("桥接恒等式 剩余+已发凭证 = 旧周一原总量20", bridge, OLD_SIGNED[MONDAY][:fst])
# 新表自身恒等式：FST15 = ΣJIT(3+8) + 待排4
check("新净表恒等式 FST15 = ΣJIT11 + 待排4",
      NEW_NET_BASE[MONDAY][:fst],
      NEW_NET_BASE[MONDAY][:jit].values.sum + base[:pending])
# Q 的扣减轨迹：旧9点签8 - Q5 = 新9点3
check("Q 扣减轨迹 旧0900签8 - Q5 = 新0900值3",
      OLD_SIGNED[MONDAY][:jit]["0900"] - 5, NEW_NET_BASE[MONDAY][:jit]["0900"])

line("6. 压测变体：新版周一 12 点改成 4（另一班有位置也禁止调 P）")
stress = reconcile(MONDAY, NEW_NET_STRESS, evidence, VOUCHERS)
SLOTS.each do |slot|
  commit = NEW_NET_STRESS[MONDAY][:jit][slot]
  charge = stress[:charges][slot]
  puts format("  %s: 新版 JIT 承诺 %d - 补回凭证扣减 %d = %d",
              SLOT_LABEL[slot], commit, charge, stress[:remaining][slot])
end
stress_pending_derived = NEW_NET_STRESS[MONDAY][:fst] - NEW_NET_STRESS[MONDAY][:jit].values.sum
puts "  表内待排按 FST-ΣJIT 直算 = #{stress_pending_derived}（12点承诺下调4后，4个份额转入待排列）"
puts "  超班明细: #{stress[:overages].map { |o| "#{SLOT_LABEL[o[:slot]]} 超出 #{o[:over]}" }.join('；') || '无'}"

check("压测 9点班仍=3（不动）", stress[:remaining]["0900"], 3)
check("压测 12点班 = 4-6 = -2", stress[:remaining]["1200"], -2)
check("压测 12点班明确超出 2", stress[:overages], [{ slot: "1200", over: 2 }])

# 禁止改派护栏：若把 P 挪到 9 点凑数，既违反旧证（P@9 历史上 11>8），
# 在新净表 9 点=3 下也会变成 3-6=-3，反而制造 9 点超 3。
naive_reroute_9 = NEW_NET_STRESS[MONDAY][:jit]["0900"] -
                  VOUCHERS.find { |v| v[:id] == "P" }[:qty]
p_at_9_old_load = OLD_SIGNED[MONDAY][:jit]["0900"] * 0 +
                  VOUCHERS.find { |v| v[:id] == "Q" }[:qty] +
                  VOUCHERS.find { |v| v[:id] == "P" }[:qty]
puts
puts "  禁止改派验证：若把 P 改派到9点 -> 旧签表9点实发 #{p_at_9_old_load} > 8（超3，旧证已否）；" \
     "压测新表9点口径 #{naive_reroute_9}（即9点反超3）。"
puts "  => 正确处理：P 保留在旧签表证实的 12 点，如实列示 12 点超出 2，" \
     "要求更正 12 点承诺/交接，绝不换到有位置的 9 点班凑平。"
check("改派 P@9 在旧表即被证伪（9点负荷11>8）", p_at_9_old_load > OLD_SIGNED[MONDAY][:jit]["0900"], true)

line("7. 更正范围外的另一日（周二 20261201）：不参与任何扣减，照常")
tue_base = reconcile(TUESDAY, NEW_NET_BASE, evidence, VOUCHERS)
puts "  周二 reconcile: remaining=#{tue_base[:remaining].inspect} pending=#{tue_base[:pending]} charged=#{tue_base[:charged].inspect}"
check("周二无补回扣减、JIT 维持 0900=4/1200=8",
      tue_base[:remaining], { "0900" => 4, "1200" => 8 })
check("周二待排=12-(4+8)=0", tue_base[:pending], 0)

line("全部核对通过")
summary = {
  monday: {
    old_signed: OLD_SIGNED[MONDAY],
    evidence_assignment: evidence,
    candidate_explanations: assignments.map do |a|
      loads = Hash.new(0)
      a.each { |vid, slot| loads[slot] += VOUCHERS.find { |v| v[:id] == vid }[:qty] }
      { assignment: a, loads: loads,
        feasible: SLOTS.all? { |s| loads[s] <= OLD_SIGNED[MONDAY][:jit][s] } }
    end,
    new_base: { remaining: base[:remaining], pending: base[:pending], overages: base[:overages] },
    new_stress_12_to_4: { remaining: stress[:remaining], pending_derived: stress_pending_derived,
                          overages: stress[:overages] },
  },
  tuesday_untouched: { old: OLD_SIGNED[TUESDAY], new: NEW_NET_BASE[TUESDAY][:jit] },
  stupidedi: {
    gem_root: File.expand_path("..", __dir__),
    ss862_definition: "lib/stupidedi/transaction_sets/004010/standards/SS862.rb",
    fst_segment_def: "lib/stupidedi/versions/004010/segment_defs/FST.rb",
    jit_segment_def: "lib/stupidedi/versions/004010/segment_defs/JIT.rb",
    fst_schema_position: 80,
    jit_schema_position: 110,
    fst01: "E380 Quantity", fst04: "E373 Date",
    jit01: "E380 Quantity", jit02: "E337 Time",
    parsed_daily_totals: { old_monday_fst01: "20", new_monday_fst01: "15" },
  },
}
File.write(File.join(OUT_DIR, "result_summary.json"), JSON.pretty_generate(summary))
puts "已写出 gsb1109-59339/result_summary.json"
