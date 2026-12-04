#!/usr/bin/env ruby
# frozen_string_literal: true

# 设备台账：同一份 URL 编码表单，经 Mechanize 两阶段（准备 prepare / 提交 submit）
# 分别送给旧登记台（registration）与校验台（validation）。
#
# 本脚本用进程内本机替身（Mechanize::Ledger::DoubleNetwork）分别记录两端收到的
# 原始字节、按各自当前宣告字符集读回的字段以及接收代次；不需要开放端口。
# 若要使用真实 WEBrick 替身，可改用 Mechanize::Ledger::DoubleDesk#serve_webrick，
# 客户端代码（Mechanize::Ledger::Client）完全不变。
#
# 运行：bundle exec ruby examples/ledger_device_registry.rb

$LOAD_PATH.unshift(File.expand_path('../lib', __dir__))

require 'mechanize'
require 'mechanize/ledger/in_process'

Ledger = Mechanize::Ledger
REG_BASE = Ledger::DoubleNetwork::REGISTRATION_BASE
VAL_BASE = Ledger::DoubleNetwork::VALIDATION_BASE
FIXTURE_URL = Ledger::DoubleNetwork::FIXTURE_URL

CHECKS = []

def check(condition, label)
  CHECKS << [!!condition, label]
  puts "    #{condition ? 'PASS' : 'FAIL'}  #{label}"
end

def section(title)
  puts
  puts '=' * 78
  puts title
  puts '=' * 78
end

def print_record(label, record)
  decoded_hex = Ledger::WireCodec.percent_decode_bytes(record.raw_body)
                                   .bytes.map { |byte| format('%02X', byte) }.join(' ')
  puts "  [#{label}] desk=#{record.desk} gen=#{record.generation} status=#{record.status}"
  puts "    target          : #{record.method} #{record.target}"
  puts "    wire bytes      : #{record.raw_body}"
  puts "    charset bytes   : #{decoded_hex}  (#{record.declared_charset})"
  puts "    read-back fields: #{JSON.generate(record.fields)}" if record.fields
  puts "    error           : #{record.error}" if record.error
end

def latest_post(recorder, suffix)
  recorder.records.reverse.find { |record| record.method == 'POST' && record.target.end_with?(suffix) }
end

def run_scenario(title, charsets: %w[Windows-31J UTF-8], reg_charsets: nil, val_charsets: nil,
                 limit: 16_384, reg_gen: 1, val_gen: 1)
  network = Ledger::DoubleNetwork.new(
    charsets: charsets,
    registration_charsets: reg_charsets,
    validation_charsets: val_charsets,
    max_body_bytes: limit,
    registration_generation: reg_gen,
    validation_generation: val_gen
  )
  agent = Mechanize.new
  client = Ledger::Client.new(agent)
  page = agent.get(FIXTURE_URL)
  form = page.forms.first
  normal = form.button_with(value: Ledger::FixtureForm::NORMAL_BUTTON_VALUE)
  special = form.button_with(value: Ledger::FixtureForm::UTF8_ONLY_BUTTON_VALUE)
  [network, agent, client, form, normal, special]
end

# ---------------------------------------------------------------------------
section('场景一：点“普通”键 —— 按登记台优先顺序选 Windows-31J，两端核对同一正文')
# ---------------------------------------------------------------------------
network, _agent, client, form, normal, _special = run_scenario('one')

prepared = client.build_prepared(form, normal, registration: REG_BASE, validation: VAL_BASE)
puts "  协商编码        : #{prepared.encoding}（登记台优先序 #{prepared.registration_caps.charsets.join(' > ')}）"
puts "  实发控件顺序    : #{JSON.generate(prepared.pairs)}"
puts "  本次正文        : #{prepared.body}"

check(prepared.encoding == 'Windows-31J', '普通按键选择登记台首选 Windows-31J')
check(prepared.body == '%89%B7%93x=21&%89%B7%93x=22&commit=%95%81%92%CA',
      'Windows-31J 原字节正文（温度=89 B7 93 78，普通=95 81 92 CA）')
check(prepared.pairs == [['温度', '21'], ['温度', '22'], ['commit', '普通']],
      '重复名 温度=21/22 与所点按钮按原顺序作为成功控件')
check(prepared.pairs.none? { |name, _value| name == 'frozen_snowman' }, '禁用雪人控件不进入正文')

ticket = client.prepare(prepared, validation_base: VAL_BASE)
payload = client.submit(prepared, registration_base: REG_BASE)

val_record = latest_post(network.validation.recorder, '/ledger/prepare')
reg_record = latest_post(network.registration.recorder, '/ledger/submit')
print_record('校验台 prepare', val_record)
print_record('登记台 submit ', reg_record)

check(val_record.raw_body == prepared.body && reg_record.raw_body == prepared.body,
      '两端收到完全相同的正文字节')
check(val_record.fields == prepared.pairs && reg_record.fields == prepared.pairs,
      '两端按当前宣告字符集逐个原样读回全部实发控件')
check(val_record.generation == 1 && reg_record.generation == 1, '两端接收代次均为 1')
check(payload['item']['id'] == 'ITEM-0001' && network.registration.items.size == 1,
      '登记台落账一件')
network.shutdown

# ---------------------------------------------------------------------------
section('场景二：改点另一个键（按钮值含仅 UTF-8 可往返的雪人）—— 两端共同看到 UTF-8 原字节')
# ---------------------------------------------------------------------------
network, _agent, client, form, _normal, special = run_scenario('two')

prepared = client.build_prepared(form, special, registration: REG_BASE, validation: VAL_BASE)
puts "  协商编码        : #{prepared.encoding}（Windows-31J 无法编码按钮值 ☃ U+2603，回退 UTF-8）"
puts "  实发控件顺序    : #{JSON.generate(prepared.pairs)}"
puts "  本次正文        : #{prepared.body}"

check(prepared.encoding == 'UTF-8', 'UTF-8 专用按键强制选择 UTF-8')
check(prepared.body == '%E6%B8%A9%E5%BA%A6=21&%E6%B8%A9%E5%BA%A6=22&commit=%E2%98%83',
      'UTF-8 原字节正文（温度=E6 B8 A9 E5 BA A6，☃=E2 98 83）')

client.prepare(prepared, validation_base: VAL_BASE)
payload = client.submit(prepared, registration_base: REG_BASE)

val_record = latest_post(network.validation.recorder, '/ledger/prepare')
reg_record = latest_post(network.registration.recorder, '/ledger/register-utf8')
print_record('校验台 prepare', val_record)
print_record('登记台 submit(按钮自有 formaction)', reg_record)

check(val_record.raw_body == prepared.body && reg_record.raw_body == prepared.body,
      '两端收到同一份 UTF-8 原字节')
check(reg_record.fields.last == ['commit', '☃'], '登记台按 UTF-8 原样读回按钮值 ☃')
check(reg_record.target.end_with?('/ledger/register-utf8'), '所点按钮自己的 formaction 动作被计入')
check(payload['item']['fields'].last == ['commit', '☃'], '落账字段同样逐字保留')
network.shutdown

# ---------------------------------------------------------------------------
section('场景三：校验后、提交前协议换代且只许 Windows-31J —— 旧票作废、重备成功、同票重送不新增')
# ---------------------------------------------------------------------------
network, _agent, client, form, normal, _special = run_scenario('three')

prepared = client.build_prepared(form, normal, registration: REG_BASE, validation: VAL_BASE)
client.prepare(prepared, validation_base: VAL_BASE)
old_ticket_id = prepared.ticket.id
old_body = prepared.body.dup
puts "  旧准备票        : #{old_ticket_id}（generation=1, encoding=#{prepared.encoding}）"

puts '  -- 协议换代：两端当前宣告变为 generation=2，字符集仅 Windows-31J --'
network.registration.change_generation!(generation: 2, charsets: ['Windows-31J'])
network.validation.change_generation!(generation: 2, charsets: ['Windows-31J'])

rejected = nil
begin
  client.submit(prepared, registration_base: REG_BASE)
  check(false, '旧准备票提交应被拒绝')
rescue Ledger::TicketRejected => error
  rejected = error
  check(error.status == 409 && error.stale_generation?, "旧票被登记台作废（HTTP #{error.status} #{error.payload['error']}）")
end

reject_record = network.registration.recorder.records.reverse.find do |record|
  record.ticket_id == old_ticket_id && record.method == 'POST'
end
print_record('登记台对旧票的接收记录', reject_record)
check(reject_record.raw_body == old_body && reject_record.raw_body.bytesize == old_body.bytesize,
      '提交端收到完整正文，没有半份正文')
check(reject_record.status == 409 && network.registration.items.empty?,
      '旧票提交未在接收台落账')

prepared.invalidate_ticket!
check(prepared.ticket.nil?, '客户端已作废本地旧准备票，不拿旧回执继续')

fresh = client.build_prepared(form, normal, registration: REG_BASE, validation: VAL_BASE)
puts "  重备协商        : gen=#{fresh.registration_caps.generation} charset=#{fresh.encoding}"
check(fresh.registration_caps.generation == 2 && fresh.encoding == 'Windows-31J',
      '按有效新版本重新协商成功（普通键正文仍可 Windows-31J 往返）')
check(fresh.body == old_body, '重备正文与已校验正文逐字节相同')

client.prepare(fresh, validation_base: VAL_BASE)
first = client.submit(fresh, registration_base: REG_BASE)
second = client.submit(fresh, registration_base: REG_BASE)
puts "  首次提交        : #{first['item']['id']} duplicate=#{first['duplicate']}"
puts "  同票重送        : #{second['item']['id']} duplicate=#{second['duplicate']}"

check(first['item']['id'] == 'ITEM-0001' && first['duplicate'] == false, '有效版本重备后首次提交落账一件')
check(second['duplicate'] == true && second['item']['id'] == 'ITEM-0001',
      '重送同一准备票被接收台幂等识别')
check(network.registration.items.size == 1, '接收台台账仍只有一件（重送未新增）')

timeline = network.registration.recorder.records.select { |record| record.method == 'POST' }
puts '  登记台 POST 时间线:'
timeline.each { |record| puts "    seq=#{record.seq} gen=#{record.generation} status=#{record.status} target=#{record.target} ticket=#{record.ticket_id}" }
network.shutdown

# ---------------------------------------------------------------------------
section('场景四A：无法兼顾 —— UTF-8 专用键遇上只许 Windows-31J 的批准编码')
# ---------------------------------------------------------------------------
network, _agent, client, form, _normal, special = run_scenario(
  'four-a', reg_charsets: ['Windows-31J'], val_charsets: ['Windows-31J']
)

conflict = nil
begin
  client.build_prepared(form, special, registration: REG_BASE, validation: VAL_BASE)
  check(false, '应抛出编码协商冲突')
rescue Ledger::NegotiationConflict => error
  conflict = error
end

if conflict
  decision = conflict.decision
  puts "  结论            : #{decision.diagnosis_text}"
  decision.diagnosis.each do |blocker|
    puts "    blocker: #{JSON.generate(blocker)}"
  end
  control_blocker = decision.blocking_controls.find { |blocker| blocker[:control_value] == '☃' }
  check(!decision.success? && control_blocker, '点名阻止项：按钮 commit=☃（U+2603）无法用 Windows-31J 原样往返')
  check(control_blocker[:charset] == 'Windows-31J' && control_blocker[:codepoint] == '2603',
        '明确指出批准编码 Windows-31J 与肇事字符 U+2603')
  prepare_posts = network.validation.recorder.records.count { |record| record.target.end_with?('/ledger/prepare') }
  check(prepare_posts.zero? && network.registration.items.empty?,
        '协商失败后不向任何一端发送半成品正文')
end
network.shutdown

# ---------------------------------------------------------------------------
section('场景四B：无法兼顾 —— 正文上限小于编码后正文长度')
# ---------------------------------------------------------------------------
network, _agent, client, form, normal, _special = run_scenario('four-b', limit: 8)

limit_conflict = nil
begin
  client.build_prepared(form, normal, registration: REG_BASE, validation: VAL_BASE)
  check(false, '应抛出正文限制冲突')
rescue Ledger::NegotiationConflict => error
  limit_conflict = error
end

if limit_conflict
  limit_blockers = limit_conflict.decision.diagnosis.select { |blocker| blocker[:kind] == :limit }
  puts "  结论            : #{limit_conflict.decision.diagnosis_text}"
  check(limit_blockers.any? { |blocker| blocker[:desk] == 'registration' && blocker[:limit] == 8 && blocker[:actual] == 47 },
        '点名正文限制：登记台上限 8 字节，Windows-31J 正文实长 47 字节')
  check(limit_blockers.any? { |blocker| blocker[:desk] == 'validation' && blocker[:limit] == 8 },
        '校验台同一上限同样阻止两端读到同一份')
end
network.shutdown

# ---------------------------------------------------------------------------
section('汇总')
# ---------------------------------------------------------------------------
passed = CHECKS.count { |ok, _label| ok }
failed = CHECKS.count { |ok, _label| !ok }
CHECKS.each { |ok, label| puts "  #{ok ? 'PASS' : 'FAIL'}  #{label}" }
puts
puts "共 #{CHECKS.size} 项核对：通过 #{passed}，失败 #{failed}。"
exit(failed.zero? ? 0 : 1)
