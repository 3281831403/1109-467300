#!/usr/bin/env ruby
# frozen_string_literal: true

# 到货簿 × 签收簿 配对演示（Kiba::Ledger）。
#
# 运行：
#   bundle exec ruby examples/ledger_books_demo.rb
# 或：
#   ruby -Ilib examples/ledger_books_demo.rb
#
# 脚本按题目原例构造数据并断言关键结果，任何一步不符都会以非零状态退出。

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__)) unless defined?(Kiba)

require "kiba"

Ledger = Kiba::Ledger

def section(title)
  puts
  puts "=" * 72
  puts title
  puts "=" * 72
end

def show_results(results)
  results.each do |result|
    if result.matched?
      puts format(
        "  到货 %-4s 工单 %-3s  <--  签收 %-4s 登记 %-3s%s",
        result.arrival.id,
        result.work_order,
        result.signature.id,
        result.signature.work_order,
        result.original_pair? ? "  [原工单配对]" : ""
      )
    else
      puts format("  到货 %-4s 工单 %-3s  <--  缺签回执", result.arrival.id, result.work_order)
    end
  end
end

def assert_equal(expected, actual, label)
  if expected == actual
    puts "  ✓ #{label}: #{actual.inspect}"
  else
    puts "  ✗ #{label}"
    puts "    expected: #{expected.inspect}"
    puts "    actual:   #{actual.inspect}"
    exit 1
  end
end

def assert_includes(collection, item, label)
  if collection.include?(item)
    puts "  ✓ #{label}: #{item.inspect} 包含于 #{collection.inspect}"
  else
    puts "  ✗ #{label}: #{item.inspect} 不在 #{collection.inspect} 中"
    exit 1
  end
end

# ---------------------------------------------------------------------------
# 场景一：题面主例。
# 到货：12（已对好），同车 A1@14、A2@15。
# 签收：S1@14 明示 14 或 15 均可；S2@15 更正后只准回到 14。
# ---------------------------------------------------------------------------
section "场景一：12 先交；14/15 范围收齐后必须 A1/S2、A2/S1"

arrivals = [
  Ledger::Arrival.new(12, id: "A0", vehicle: "同车-01"),
  Ledger::Arrival.new(14, id: "A1", vehicle: "同车-01"),
  Ledger::Arrival.new(15, id: "A2", vehicle: "同车-01")
]
signatures = [
  Ledger::Signature.new(12, id: "S0", vehicle: "同车-01"),
  Ledger::Signature.new(
    14, id: "S1", vehicle: "同车-01",
    correction: Ledger::Correction.new(mode: :extend, target: 15)
  ),
  Ledger::Signature.new(
    15, id: "S2", vehicle: "同车-01",
    correction: Ledger::Correction.new(mode: :redirect, target: 14)
  )
]

report = Ledger.match(arrivals, signatures)
show_results(report.results)

assert_equal(%w[A0 A1 A2], report.results.map { |r| r.arrival.id }, "交付次序按到货原次序")
assert_equal([["A0", "S0"], ["A1", "S2"], ["A2", "S1"]],
             report.results.map { |r| [r.arrival.id, r.signature&.id] },
             "最优配对（先最多配对，再保原工单配对，再按到货顺序）")

# ---------------------------------------------------------------------------
# 流式时序与影响查询：12 收齐即交；读到 S1 后 14 不能先发 S1；
# 查到早端 14 时能指出未收齐的相邻单 15 仍在影响它。
# ---------------------------------------------------------------------------
section "流式关组：12 先行交付，14 等待相邻 15 收齐，并可指出阻塞单"

matcher = Ledger::Matcher.new
matcher.add_arrival(Ledger::Arrival.new(12, id: "A0", vehicle: "同车-01"))
matcher.add_signature(Ledger::Signature.new(12, id: "S0", vehicle: "同车-01"))
matcher.add_arrival(Ledger::Arrival.new(14, id: "A1", vehicle: "同车-01"))
matcher.add_arrival(Ledger::Arrival.new(15, id: "A2", vehicle: "同车-01"))
matcher.add_signature(Ledger::Signature.new(
  14, id: "S1", vehicle: "同车-01",
  correction: Ledger::Correction.new(mode: :extend, target: 15)
))

early = matcher.pump
assert_equal([["A0", "S0"]], early.map { |r| [r.arrival.id, r.signature&.id] },
             "12 范围收齐后立即先交")

status = matcher.status_for(14, vehicle: "同车-01")
puts "  查询工单 14：#{matcher.explain(14, vehicle: '同车-01')}"
assert_equal(:pending, status.state, "14 的结果仍在等待")
assert_includes(status.blocker_work_orders, 15, "指出相邻未收齐工单 15")

matcher.add_signature(Ledger::Signature.new(
  15, id: "S2", vehicle: "同车-01",
  correction: Ledger::Correction.new(mode: :redirect, target: 14)
))
assert_equal([], matcher.pump.map { |r| r.arrival.id },
             "两本簿都读到 15 时仍不把 S1 先发给 A1")

# 后续页把关联信封越过 16/17，范围才真正收齐。
matcher.add_arrival(Ledger::Arrival.new(16, id: "A3", vehicle: "同车-01"))
matcher.add_signature(Ledger::Signature.new(17, id: "S3", vehicle: "同车-01"))
closing = matcher.pump
assert_equal([["A1", "S2"], ["A2", "S1"]],
             closing.map { |r| [r.arrival.id, r.signature&.id] },
             "范围收齐后交付 A1/S2、A2/S1")
matcher.finish

# ---------------------------------------------------------------------------
# 场景二：另一本签收簿后来直接用尽，确实没有 S2。
# S1 按原工单配对给 A1；A2 给缺签回执。
# ---------------------------------------------------------------------------
section "场景二：签收簿用尽且无 S2 -> A1/S1，A2 缺签回执"

report_no_s2 = Ledger.match(
  [
    Ledger::Arrival.new(12, id: "A0", vehicle: "同车-01"),
    Ledger::Arrival.new(14, id: "A1", vehicle: "同车-01"),
    Ledger::Arrival.new(15, id: "A2", vehicle: "同车-01")
  ],
  [
    Ledger::Signature.new(12, id: "S0", vehicle: "同车-01"),
    Ledger::Signature.new(
      14, id: "S1", vehicle: "同车-01",
      correction: Ledger::Correction.new(mode: :extend, target: 15)
    )
  ]
)
show_results(report_no_s2.results)
assert_equal([["A0", "S0"], ["A1", "S1"], ["A2", nil]],
             report_no_s2.results.map { |r| [r.arrival.id, r.signature&.id] },
             "无 S2 时保留更多原工单配对：S1->A1，A2 缺签")

# ---------------------------------------------------------------------------
# 相邻准领范围接成多张连续工单（14-15-16 链），早端查询指向最远未收齐相邻单。
# ---------------------------------------------------------------------------
section "相邻准领链：14-15-16 连成多工单范围，早端查询可指出 16 仍在影响"

chain_matcher = Ledger::Matcher.new
[14, 15, 16].each { |w| chain_matcher.add_arrival(Ledger::Arrival.new(w, id: "A#{w}", vehicle: "链车")) }
chain_matcher.add_signature(Ledger::Signature.new(
  14, id: "S14", vehicle: "链车",
  correction: Ledger::Correction.new(mode: :extend, target: 15)
))
chain_matcher.add_signature(Ledger::Signature.new(
  15, id: "S15", vehicle: "链车",
  correction: Ledger::Correction.new(mode: :redirect, target: 16)
))
chain_matcher.pump

chain = chain_matcher.chains.find { |group| group.orders == [14, 15, 16] }
assert_equal([14, 15, 16], chain&.orders, "相邻准领范围接成连续工单链")
chain_status = chain_matcher.status_for(14, vehicle: "链车")
puts "  查询早端 14：#{chain_matcher.explain(14, vehicle: '链车')}"
assert_includes(chain_status.blocker_work_orders, 16, "指出最远未收齐相邻单 16")

chain_results = chain_matcher.finish
show_results(chain_results)
assert_equal([["A14", "S14"], ["A15", nil], ["A16", "S15"]],
             chain_results.map { |r| [r.arrival.id, r.signature&.id] },
             "链内全局最优：最多配对且优先原工单")

# ---------------------------------------------------------------------------
# 真实 Kiba 作业：MatchingSource 把两路配好，再交给下游变换器/目的地。
# ---------------------------------------------------------------------------
section "Kiba 作业：source 配好两路 -> transform -> destination"

arrival_rows = [
  { "到货编号" => "A0", "工单号" => 12, "车次" => "K1" },
  { "到货编号" => "A1", "工单号" => 14, "车次" => "K1" },
  { "到货编号" => "A2", "工单号" => 15, "车次" => "K1" }
]
signature_rows = [
  { "签收编号" => "S0", "工单号" => 12, "车次" => "K1" },
  { "签收编号" => "S1", "工单号" => 14, "车次" => "K1", "更正方式" => "兼领", "更正目标" => 15 },
  { "签收编号" => "S2", "工单号" => 15, "车次" => "K1", "更正方式" => "只准", "更正目标" => 14 }
]

paired_rows = []
sink = []
array_destination = Class.new do
  def initialize(sink)
    @sink = sink
  end

  def write(row)
    @sink << row
  end
end

Kiba.run do
  source Ledger::MatchingSource,
         arrival_book: arrival_rows,
         signature_book: signature_rows
  transform do |row|
    paired_rows << "transform 收到: #{row.arrival.id}/#{row.work_order} " \
                     "=> #{row.signature&.id || '缺签'}"
    row
  end
  destination array_destination, sink
end

puts "  下游变换器收到的配对行："
paired_rows.each { |line| puts "    #{line}" }

transformed = sink.map do |row|
  {
    arrival: row.arrival.id,
    work_order: row.work_order,
    signature: row.signature&.id,
    status: row.status
  }
end
puts "  目的地收到的行："
transformed.each { |row| puts "    #{row.inspect}" }
assert_equal(
  [
    { arrival: "A0", work_order: 12, signature: "S0", status: :matched },
    { arrival: "A1", work_order: 14, signature: "S2", status: :matched },
    { arrival: "A2", work_order: 15, signature: "S1", status: :matched }
  ],
  transformed,
  "Kiba 管线交付给变换器/目的地的结果"
)

puts
puts "全部演示断言通过。"
