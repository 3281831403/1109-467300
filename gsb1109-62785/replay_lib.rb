# frozen_string_literal: true

# GSB1109-PERSONAL-62785 — 复验共用库：用仓库内真实 Fluentd 1.20.1 的配置解析器
# 与真实插件类（RecordTransformerFilter / StdoutOutput）的测试驱动回放链路。
#
# 本环境的执行沙箱禁止一切 socket 创建（AF_INET/AF_UNIX 均 EPERM，已实测），
# 真实 fluentd 进程启动时 ServerEngine 必建 UNIX socket manager，故无法起 OS 进程；
# 测试驱动（Fluent::Test::Driver）正是 Fluentd 官方测试与 AGENTS.md 指定的验证
# 方式，插件代码路径、配置语义与独立进程完全一致，且能在层边界捕获时间/对象身份。

require 'json'
require 'time'
require 'fileutils'
require 'stringio'

require 'fluent/load'
require 'fluent/test/log'
require 'fluent/test/driver/filter'
require 'fluent/test/driver/output'
require 'fluent/plugin/filter_record_transformer'
require 'fluent/plugin/out_stdout'

TASK_DIR = File.expand_path(__dir__)
ROOT_DIR = File.expand_path('..', TASK_DIR)
CONF_DIR = File.join(TASK_DIR, 'config')
EVIDENCE_DIR = File.join(TASK_DIR, 'evidence')
FileUtils.mkdir_p(EVIDENCE_DIR)

TAGS = [
  { key: 'r1', tag: 'hist.relay.stream-a', stream: 'stream-a' },
  { key: 'r2', tag: 'hist.relay.stream-b', stream: 'stream-b' }
].freeze

INPUT_EVENT_TIME = 10
RESET_SECONDS = 20
SIGNATURE = 'SIG-62785-original-signature'
# 来件中原本就录着的、与“重设后事件时间的显示字样”完全相同的一栏。
DECOY_TIME_TEXT = Time.at(RESET_SECONDS).to_s

class GateChecks
  attr_reader :checks

  def initialize
    @checks = []
  end

  def add(id, description, expected, actual, pass = nil)
    ok = pass.nil? ? expected == actual : pass
    @checks << { id: id, description: description, expected: expected, actual: actual, pass: !!ok }
    ok
  end

  def all_pass?
    @checks.all? { |c| c[:pass] }
  end
end

def snapshot(value)
  JSON.parse(JSON.generate(value))
end

def epoch_of_time_text(text)
  Time.parse(text).to_i
rescue StandardError
  nil
end

def parse_config(path)
  Fluent::Config.parse(File.read(path), path, File.dirname(path))
end

def sections(root, name)
  root.elements.select { |e| e.name == name }
end

# 构造“交来的原对象”图（两种拓扑）。事件为字符串键 Hash：
#   { "tag" => .., "time" => 10, "record" => {..,"aux"=>..} }
def build_delivered(topology)
  if topology == :shared_aux
    shared_aux = {
      'signature' => SIGNATURE,
      'tenant' => 'tenant-7',
      'trace_id' => 'trace-shared-single-aux'
    }
    [
      { 'tag' => TAGS[0][:tag], 'time' => INPUT_EVENT_TIME,
        'record' => {
          'seconds' => RESET_SECONDS,
          'clock_note' => DECOY_TIME_TEXT,
          'stream_note' => 'original-field-r1',
          'aux' => shared_aux
        } },
      { 'tag' => TAGS[1][:tag], 'time' => INPUT_EVENT_TIME,
        'record' => {
          'seconds' => RESET_SECONDS,
          'clock_note' => DECOY_TIME_TEXT,
          'stream_note' => 'original-field-r2',
          'aux' => shared_aux
        } }
    ]
  else
    [
      { 'tag' => TAGS[0][:tag], 'time' => INPUT_EVENT_TIME,
        'record' => {
          'seconds' => RESET_SECONDS,
          'clock_note' => DECOY_TIME_TEXT,
          'stream_note' => 'original-field-r1',
          'aux' => { 'signature' => SIGNATURE, 'tenant' => 'tenant-7', 'trace_id' => 'trace-independent-r1' }
        } },
      { 'tag' => TAGS[1][:tag], 'time' => INPUT_EVENT_TIME,
        'record' => {
          'seconds' => RESET_SECONDS,
          'clock_note' => DECOY_TIME_TEXT,
          'stream_note' => 'original-field-r2',
          'aux' => { 'signature' => SIGNATURE, 'tenant' => 'tenant-7', 'trace_id' => 'trace-independent-r2' }
        } }
    ]
  end
end

def aux_state(aux)
  {
    object_id: aux.object_id,
    signature_present: aux.key?('signature'),
    signature_value: aux['signature'],
    keys: aux.keys.sort
  }
end

# 运行一条配置链路在给定回放图上的完整复验，返回结构化观测 Hash。
def run_chain(chain_key, conf_path, topology, replay)
  root = parse_config(conf_path)
  filter_elements = sections(root, 'filter')
  match_elements = sections(root, 'match')
  raise "expected exactly one <match> in #{conf_path}" unless match_elements.size == 1
  match_element = match_elements.first

  filter_drivers = filter_elements.map do |el|
    type = el['@type']
    raise "only record_transformer filters are supported by this harness, got #{type}" unless type == 'record_transformer'
    Fluent::Test::Driver::Filter.new(Fluent::Plugin::RecordTransformerFilter).configure(el)
  end
  raise 'expected at least one <filter>' if filter_drivers.empty?

  out_class = case match_element['@type']
              when 'stdout' then Fluent::Plugin::StdoutOutput
              else raise "unsupported match @type for harness: #{match_element['@type']}"
              end
  out_driver = Fluent::Test::Driver::Output.new(out_class).configure(match_element)

  aux1 = replay[0]['record']['aux']
  aux2 = replay[1]['record']['aux']

  arrival = [0, 1].map do |i|
    aux = replay[i]['record']['aux']
    other = replay[1 - i]['record']['aux']
    {
      record: "r#{i + 1}",
      tag: replay[i]['tag'],
      input_event_time: replay[i]['time'],
      aux: aux_state(aux),
      aux_shared_with_other_record: aux.equal?(other),
      signature_provided_at_arrival: aux.key?('signature') && aux['signature'] == SIGNATURE
    }
  end

  checkpoints = []

  # ---- 第一层（所有链路的第一个 filter 都是题述第一层）----
  d1 = filter_drivers.first
  d1.run do
    d1.feed(replay[0]['tag'], replay[0]['time'], replay[0]['record'])
    # 第一条已完整走过第一层（含 remove_keys 的嵌套删键），第二条尚未进入第一层。
    checkpoints << {
      point: 'after_r1_layer1__before_r2_enters_layer1',
      r1_aux: aux_state(aux1),
      r2_aux_before_entry: aux_state(aux2),
      shared_aux_signature_present: aux1.equal?(aux2) ? aux1.key?('signature') : nil,
      r1_aux_signature_present: aux1.key?('signature'),
      r2_aux_signature_present_before_layer1: aux2.key?('signature')
    }
    d1.feed(replay[1]['tag'], replay[1]['time'], replay[1]['record'])
  end
  l1_captured = d1.filtered

  layer1 = [0, 1].map do |i|
    emitted_time, emitted_record = l1_captured[i]
    out_obj = emitted_record['out']
    aux_obj = emitted_record['aux']
    {
      record: "r#{i + 1}",
      tag: TAGS[i][:tag],
      emitted_event_time: emitted_time.to_i,
      relay: emitted_record['relay'],
      seconds_present: emitted_record.key?('seconds'),
      decoy_field_still_present: emitted_record.key?('clock_note'),
      decoy_value: emitted_record['clock_note'],
      out_present: emitted_record.key?('out'),
      aux_present: emitted_record.key?('aux'),
      out_is_aux_same_object: !out_obj.nil? && !aux_obj.nil? && out_obj.equal?(aux_obj),
      aux_object_id: aux_obj&.object_id,
      out_object_id: out_obj&.object_id,
      aux_signature_present: aux_obj.is_a?(Hash) && aux_obj.key?('signature'),
      out_signature_present: out_obj.is_a?(Hash) && out_obj.key?('signature'),
      aux_keys: aux_obj.is_a?(Hash) ? aux_obj.keys.sort : nil,
      out_keys: out_obj.is_a?(Hash) ? out_obj.keys.sort : nil,
      record_snapshot: snapshot(emitted_record)
    }
  end

  final_entries = l1_captured.map.with_index { |(t, r), i| [TAGS[i][:tag], t, r] }
  layer2_obs = nil

  # ---- 旧链路第二层：独立的 report record_transformer ----
  if filter_drivers.size >= 2
    d2 = filter_drivers[1]
    d2.run do
      final_entries.each { |tag, t, r| d2.feed(tag, t, r) }
    end
    layer2_captured = d2.filtered
    layer2_obs = [0, 1].map do |i|
      _fed_tag, fed_time, _fed_record = final_entries[i]
      emitted_time, emitted_record = layer2_captured[i]
      report_text = emitted_record['report_time']
      {
        record: "r#{i + 1}",
        consumed_event_time_from_layer1: fed_time.to_i,
        emitted_event_time: emitted_time.to_i,
        report_time_text: report_text,
        report_time_epoch: epoch_of_time_text(report_text.to_s),
        relay: emitted_record['relay'],
        report_time_equals_decoy_text: report_text == DECOY_TIME_TEXT,
        record_snapshot: snapshot(emitted_record)
      }
    end
    final_entries = layer2_captured.map.with_index { |(t, r), i| [TAGS[i][:tag], t, r] }
  elsif chain_key == 'naive_merge'
    # 反面控制：report_time 在第一层同一个 transformer 内生成（renew 前展开）。
    layer2_obs = [0, 1].map do |i|
      emitted_time, emitted_record = l1_captured[i]
      report_text = emitted_record['report_time']
      {
        record: "r#{i + 1}",
        consumed_event_time_from_layer1: emitted_time.to_i,
        emitted_event_time: emitted_time.to_i,
        report_time_text: report_text,
        report_time_epoch: epoch_of_time_text(report_text.to_s),
        relay: emitted_record['relay'],
        report_time_equals_decoy_text: report_text == DECOY_TIME_TEXT,
        note: 'report_time expanded in the SAME transformer map, before renew_time_key',
        record_snapshot: snapshot(emitted_record)
      }
    end
  end

  # ---- 最终出件：真实 match 输出插件（stdout + 可选 inject/json）----
  # use_logger=false 时 StdoutOutput 直接写全局 $stdout；临时接管以免污染摘要，
  # 出件记录以驱动 format 钩子捕获的 formatted 行为准。
  captured_stdout = StringIO.new
  original_stdout = $stdout
  $stdout = captured_stdout
  begin
    out_driver.run do
      final_entries.each { |tag, t, r| out_driver.feed(tag, t, r) }
    end
  ensure
    $stdout = original_stdout
  end
  formatted_lines = out_driver.formatted

  landing = [0, 1].map do |i|
    line = formatted_lines[i].to_s.strip
    parsed =
      begin
        JSON.parse(line)
      rescue StandardError => e
        { '_parse_error' => e.message, '_line' => line }
      end
    report_text = parsed['report_time']
    {
      record: "r#{i + 1}",
      tag: TAGS[i][:tag],
      formatted_line: line,
      report: parsed,
      report_time_text: report_text,
      report_time_epoch: epoch_of_time_text(report_text.to_s)
    }
  end

  {
    chain: chain_key,
    config: "gsb1109-62785/config/#{File.basename(conf_path)}",
    topology: topology.to_s,
    setup_topology_invariant: {
      replay_aux_shared_between_r1_r2: aux1.equal?(aux2),
      expected_shared: topology == :shared_aux
    },
    arrival: arrival,
    checkpoints: checkpoints,
    layer1: layer1,
    layer2: layer2_obs,
    landing: landing
  }
end
