# frozen_string_literal: true

# GSB1109-PERSONAL-62789 — Money 离线核算
# 小样：一批 5 个外币整数单位，总本位成本 3 分（CNY 整数最小单位）。
# 规则（题面）：
#   1. 两种币各用自己的整数最小单位，全程整数分/整数单位，不做浮点。
#   2. 前 k 个单位累计本位成本 C(k) = round_half_even(T*k/n)；
#      原位置 k 的单位成本 c_k = C(k) - C(k-1)（半偶整数，累计差分配）。
#   3. 领用按已签日期、原序，从最早批次的最早可用原位置取。
#   4. 分次退款从所指用款“剩余可退的实际领用尾部”撤回。
#   5. 补录退款在整批可用的原单候选中分配；同一老单退过一次后不得
#      因后继新领单占用该位置而再退一次（两张相同抄件 => 对两张老单的双射）。
#   6. 长批（>1e12）直接用整数公式核，不逐位展开。
#
# 运行：
#   BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby gsb_task/reconcile_sample.rb

require 'money'
require 'bigdecimal'

Money.rounding_mode = BigDecimal::ROUND_HALF_EVEN
if defined?(I18n)
  I18n.enforce_available_locales = false
  I18n.available_locales = %i[en zh]
  I18n.default_locale = :en
end

# 精确半偶舍入：返回 round_half_even(num / den)
def round_half_even(num, den)
  quotient, remainder = num.divmod(den)
  return quotient if remainder.zero?
  tie_compare = (remainder * 2) <=> den
  return quotient if tie_compare.negative?        # 不足半
  return quotient + 1 if tie_compare.positive?    # 超过半
  quotient.even? ? quotient : quotient + 1        # 恰为半：取偶
end

# 累计本位成本曲线 C(0)..C(n)
def cumulative_costs(total_base_minor, qty)
  (0..qty).map { |k| k.zero? ? 0 : round_half_even(total_base_minor * k, qty) }
end

# 原位置 1..qty 各自的本位成本（累计值之差）
def position_costs(total_base_minor, qty)
  curve = cumulative_costs(total_base_minor, qty)
  (1..qty).map { |k| curve[k] - curve[k - 1] }
end

def money_cny(cents)
  Money.new(cents, 'CNY')
end

def money_tag(cents)
  money_cny(cents).inspect
end

# ---------------------------------------------------------------------------
# 1) 分配曲线核对（含半偶 tie 与万亿长批的直接整数核验）
# ---------------------------------------------------------------------------

QTY = 5
TOTAL_CENTS = 3
cost = position_costs(TOTAL_CENTS, QTY)

puts '=' * 78
puts '一、批次成本分配（n=5 单位，T=3 分，累计半偶 + 累计差）'
puts '=' * 78
curve = cumulative_costs(TOTAL_CENTS, QTY)
puts "C(k) 累计: #{curve.inspect}"
puts "位置 k   : #{(1..QTY).to_a.inspect}"
puts "c_k 本位 : #{cost.inspect}  （分）"
puts '=> 位置 1/3/5 各 1 分；位置 2/4 各 0 分'
puts "Money 合计校验: #{money_tag(cost.sum)} == #{money_tag(TOTAL_CENTS)}（fractional 即整数分）"

# 半偶 tie 单元检查：1/2 恰半 -> 0（偶）；3/2=1.5 恰半 -> 2（偶）
raise 'half-even tie(1/2)' unless round_half_even(1, 2) == 0
raise 'half-even tie(3/2)' unless round_half_even(3, 2) == 2
raise 'allocation vector mismatch' unless cost == [1, 0, 1, 0, 1]

huge_qty = 1_000_000_000_001 # 过一万亿
huge_curve_sample = {
  C1: round_half_even(TOTAL_CENTS * 1, huge_qty),
  Cmid: round_half_even(TOTAL_CENTS * (huge_qty / 2), huge_qty),
  Cend: round_half_even(TOTAL_CENTS * huge_qty, huge_qty)
}
puts "长批 n=#{huge_qty} 直接核: C(1)=#{huge_curve_sample[:C1]}, " \
     "C(#{huge_qty / 2})=#{huge_curve_sample[:Cmid]}, C(n)=#{huge_curve_sample[:Cend]}"
raise 'huge batch C(n) must equal T' unless huge_curve_sample[:Cend] == TOTAL_CENTS

# ---------------------------------------------------------------------------
# 2) 两种候选解释的事件链模拟
# ---------------------------------------------------------------------------

# 期初两张不同老单：甲领走原位置 1，乙领走原位置 3（各 1 单位）
OLD_ORDERS = {
  '甲' => { position: 1, sealed_cents: cost[0] },
  '乙' => { position: 3, sealed_cents: cost[2] }
}.freeze

def earliest_free_position(holders, qty_total)
  (1..qty_total).find { |pos| !holders.key?(pos) }
end

# mapping 为两张相同退款抄件 R1,R2 指向老单的排列（双射）：
#   ['甲','乙'] -> 解释一：新领顺序 (1,3)
#   ['乙','甲'] -> 解释二：新领顺序 (3,1)
def simulate(mapping, cost, qty)
  holders = {}
  lines = []
  seq = 0
  add = lambda do |row|
    seq += 1
    lines << row.merge(seq: seq)
  end

  # 期初封存老行（从旧账留存）
  OLD_ORDERS.each do |oid, info|
    holders[info[:position]] = "期初老单#{oid}"
    add.call(
      doc: "期初老单#{oid}", layer: '封存旧账', event: '期初已领走',
      segment: [info[:position]], units: 1, unit_cents: info[:sealed_cents],
      amount_cents: info[:sealed_cents], note: "原位置 #{info[:position]}，封存成本 #{info[:sealed_cents]} 分"
    )
  end

  # 先按已签日期/原序领 2、4：期初可用位置 {2,4,5}，一张领单按最早可用原位置取 2 个
  # -> 带缺口段 [2,4]（缺口 3 正由老单乙持有），两位置单位成本均为 0
  early_positions = []
  2.times do
    pos = earliest_free_position(holders, qty)
    early_positions << pos
    holders[pos] = '早期领单 E'
  end
  early_costs = early_positions.map { |p| cost[p - 1] }
  early_amount = early_costs.sum
  add.call(
    doc: '早期领单 E（带缺口段 2,4；缺口 3 属老单乙）', layer: '离线新账', event: '先领 2、4',
    segment: early_positions, units: early_positions.size, unit_cents: early_costs.first,
    amount_cents: early_amount,
    note: "按最早可用原位置依次取 #{early_positions.inspect}；逐位置单位成本 #{early_costs.inspect} 分，本行合计 #{early_amount} 分"
  )

  new_positions = []
  refund_chains = []

  mapping.each_with_index do |oid, idx|
    copy = "退款抄件 R#{idx + 1}（数字相同，各退 1）"
    nreq = "新领单 N#{idx + 1}（R#{idx + 1} 之后，数量 1）"
    old = OLD_ORDERS[oid]
    refunded_pos = old[:position] # 老单仅 1 单位：剩余可退尾部即其唯一原位置

    # 退款从所指用款尾部撤回 -> 释放该原位置，冲销封存成本
    holders.delete(refunded_pos)
    add.call(
      doc: copy, layer: '补录·影响封存账', event: '补录退款',
      segment: [refunded_pos], units: -1, unit_cents: cost[refunded_pos - 1],
      amount_cents: -cost[refunded_pos - 1],
      note: "指向老单#{oid}；从其实际领用尾部撤回原位置 #{refunded_pos}，冲回封存 #{cost[refunded_pos - 1]} 分"
    )

    # 紧随的新领单：从最早批次最早可用原位置取（释放位 < 位置 5）
    new_pos = earliest_free_position(holders, qty)
    raise 'no free position for new requisition' unless new_pos
    holders[new_pos] = nreq
    new_positions << new_pos
    add.call(
      doc: nreq, layer: '离线新账', event: '退款后新领',
      segment: [new_pos], units: 1, unit_cents: cost[new_pos - 1],
      amount_cents: cost[new_pos - 1],
      note: "最早可用原位置 #{new_pos}（R#{idx + 1} 释放 #{refunded_pos}；位置 5 更靠后），成本 #{cost[new_pos - 1]} 分"
    )

    refund_chains << { copy: "R#{idx + 1}", old_order: oid, refunded_pos: refunded_pos,
                       new_req: "N#{idx + 1}", new_pos: new_pos,
                       gap_cents: cost[new_pos - 1] - cost[refunded_pos - 1] }
  end

  ending_inventory = (1..qty).reject { |pos| holders.key?(pos) }
  inventory_cents = ending_inventory.sum { |p| cost[p - 1] }
  flow_net_cents = lines.sum { |l| l[:amount_cents] }
  held_cents = holders.sum { |pos, _| cost[pos - 1] }

  { lines: lines, new_positions: new_positions, chains: refund_chains,
    ending_inventory: ending_inventory, inventory_cents: inventory_cents,
    flow_net_cents: flow_net_cents, held_cents: held_cents }
end

def print_world(title, mapping, cost, qty)
  result = simulate(mapping, cost, qty)
  puts "\n#{'=' * 78}"
  puts title
  puts '=' * 78
  header = format('%-3s %-26s %-16s %-14s %-10s %-6s %-8s %-8s',
                  '行', '单据', '账层', '环节', '原位置段', '数量', '单位分', '本行分')
  puts header
  puts '-' * 78
  result[:lines].each do |l|
    seg = l[:segment].inspect
    puts format('%-3d %-26s %-16s %-14s %-10s %-6d %-8d %-8d',
                l[:seq], l[:doc], l[:layer], l[:event], seg,
                l[:units], l[:unit_cents], l[:amount_cents])
    puts "      └ #{l[:note]}" if l[:note]
  end
  puts '-' * 78
  puts "两张新领单取得的原位置顺序: N1 -> #{result[:new_positions][0]}，N2 -> #{result[:new_positions][1]} " \
       "=> ( #{result[:new_positions].join(', ')} )"
  puts "期末未领用库存原位置: #{result[:ending_inventory].inspect}，库存本位 #{result[:inventory_cents]} 分"
  puts "全部行金额净合计(流量) = #{result[:flow_net_cents]} 分；期末持有成本 = #{result[:held_cents]} 分"
  puts "守恒核对: 流量净 #{result[:flow_net_cents]} + 期末库存 #{result[:inventory_cents]} " \
       "= #{result[:flow_net_cents] + result[:inventory_cents]} 分（批次总值 #{TOTAL_CENTS}）"
  raise 'conservation failed' unless result[:flow_net_cents] + result[:inventory_cents] == TOTAL_CENTS
  raise 'held cost mismatch' unless result[:held_cents] == result[:flow_net_cents]

  puts '封账成本补差判定（每张封存老单）:'
  result[:chains].each do |ch|
    verdict = ch[:gap_cents].zero? ? '金额差额 0 => 仅原批次来源换了（同批同位置同价）' \
                                     : "补差 #{ch[:gap_cents]} 分（冲回价与重领价不一致）"
    puts "  #{ch[:copy]} -> 老单#{ch[:old_order]}@位置#{ch[:refunded_pos]} 与 " \
         "#{ch[:new_req]}@位置#{ch[:new_pos]}: #{verdict}"
  end
  result
end

w1 = print_world('解释一：R1 退老单甲(位置1) -> N1 取 1；R2 退老单乙(位置3) -> N2 取 3 ' \
                   '（新领顺序 1、3）',
                  %w[甲 乙], cost, QTY)

w2 = print_world('解释二：R1 退老单乙(位置3) -> N1 取 3；R2 退老单甲(位置1) -> N2 取 1 ' \
                   '（新领顺序 3、1）',
                  %w[乙 甲], cost, QTY)

# ---------------------------------------------------------------------------
# 3) 歧义边界与判别签收
# ---------------------------------------------------------------------------

puts "\n#{'=' * 78}"
puts '三、为何只有两份解释，以及哪张签收能排除其一'
puts '=' * 78
puts '候选分配 = 两张相同抄件对两张各剩 1 单位可退的期初老单的双射，共 2! = 2 种；'
puts '每种下“退款释放位即下一签收新领单的最早可用位”，故新领顺序只能是 (1,3) 或 (3,1)。'
puts '两份解释的全部本位金额逐行相同（位置 1、3 单位成本均为 1 分），'
puts '分月本币签数/月度合计在两世界中不变 -> 金额证据不能签死原来源。'
puts
puts '判别单据：第一张新领单 N1（紧随 R1 的那张）上的签收（其载明的实际原位置/来源老单）。'
puts '  · N1 签收载明原位置 1（或 R1 抄件签认退老单甲@1）-> 采纳解释一 (1,3)，排除解释二。'
puts '  · N1 签收载明原位置 3（或 R1 抄件签认退老单乙@3）-> 采纳解释二 (3,1)，排除解释一。'
puts '  · 互补佐证：N2 签收在解释一中为位置 3、在解释二中为位置 1。'
puts
puts 'Money 对象抽样: ' \
     "老单甲封存=#{money_tag(1)}，R1 冲回=#{money_tag(-1)}，N1 重记=#{money_tag(1)}，" \
     "批次总值=#{money_tag(3)}（均为 CNY 整数最小单位 分）。"
