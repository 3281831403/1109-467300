#!/usr/bin/env ruby
# frozen_string_literal: true

# GSB1109-PERSONAL-62785 — 本机两条流的配对记录导出（原字段 ↔ 改写事件 ↔ 最终件）。
#
# 本环境沙箱禁止一切 socket 创建（AF_INET/AF_UNIX 均 EPERM，真实 fluentd 进程
# 启动所需的 ServerEngine UNIX socket manager 也无法建立），因此“本机两条流”
# 在这里以 Fluentd 官方测试驱动在同一 Ruby 进程内跑真实配置与真实插件实现：
# 两条 tag 流 hist.relay.stream-a / hist.relay.stream-b 各来一条记录，
# 分别按 shared_aux（两条真共用 aux 对象）与 independent_aux（同值不同 Hash）
# 两种拓扑回放交付的 config/one_layer.conf。
#
# 产物：
#   evidence/live_streams.json   两条流 × 两种拓扑的配对记录与核对结果
#   evidence/local_two_streams.jsonl 由 replay.rb 生成的逐行配对记录（同一数据）
#
# 运行（仓库根目录）：
#   BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby gsb1109-62785/run_local_streams.rb

require_relative 'replay_lib'

def export_topology(topology, checks)
  conf = File.join(CONF_DIR, 'one_layer.conf')
  delivered = build_delivered(topology)
  delivered_before = JSON.generate(delivered)
  replay = Marshal.load(Marshal.dump(delivered))
  run = run_chain('one_layer', conf, topology, replay)
  delivered_after = JSON.generate(delivered)
  delivered_pristine = {
    fingerprint_unchanged: delivered_before == delivered_after,
    r1_signature_present: delivered[0]['record']['aux'].key?('signature'),
    r2_signature_present: delivered[1]['record']['aux'].key?('signature'),
    r1_aux_shared_with_r2: delivered[0]['record']['aux'].equal?(delivered[1]['record']['aux'])
  }

  pairs = run[:arrival].map.with_index do |arrival, i|
    l1 = run[:layer1][i]
    land = run[:landing][i]
    original = delivered[i]['record']
    cp = run[:checkpoints].first
    {
      stream: TAGS[i][:key],
      tag: TAGS[i][:tag],
      topology: topology.to_s,
      original_fields: original,
      arrival_signature_present: arrival[:signature_provided_at_arrival],
      aux_shared_between_streams: arrival[:aux_shared_with_other_record],
      checkpoint_after_r1_before_r2_entry: {
        r1_aux_signature_present: cp[:r1_aux_signature_present],
        r2_aux_signature_present: cp[:r2_aux_signature_present_before_layer1]
      },
      rewritten_event: {
        input_envelope_event_time: INPUT_EVENT_TIME,
        renewed_event_time: l1[:emitted_event_time],
        relay: l1[:relay],
        seconds_removed: !l1[:seconds_present],
        out_same_aux_reference: l1[:out_is_aux_same_object],
        aux_signature_present_after_layer1: l1[:aux_signature_present],
        out_signature_present_after_layer1: l1[:out_signature_present]
      },
      final_report: land[:report],
      report_time_epoch: land[:report_time_epoch]
    }
  end

  # 针对“本机两条流”的显式核对。
  pairs.each_with_index do |p, i|
    checks.add("stream_#{p[:stream]}_relay_#{topology}", 'relay from tag last segment',
               TAGS[i][:stream], p[:rewritten_event][:relay])
    checks.add("stream_#{p[:stream]}_time_reset_20_#{topology}",
               'report time source is the renewed event time 20', 20, p[:report_time_epoch])
    checks.add("stream_#{p[:stream]}_seconds_deleted_#{topology}",
               'original seconds deleted', true, p[:rewritten_event][:seconds_removed])
    checks.add("stream_#{p[:stream]}_alias_#{topology}",
               'out is the same aux reference', true, p[:rewritten_event][:out_same_aux_reference])
    checks.add("stream_#{p[:stream]}_signature_gone_in_report_#{topology}",
               'signature deleted in landed report', nil, p[:final_report].dig('out', 'signature'))
    checks.add("stream_#{p[:stream]}_signature_provided_at_arrival_#{topology}",
               'the incoming original object provided the signature (must not be reported missing pre-ingest)',
               true, p[:arrival_signature_present])
  end

  cp = run[:checkpoints].first
  if topology == :shared_aux
    checks.add('two_streams_shared_r2_lost_signature_before_entry',
               'shared aux: stream-b lost signature via stream-a deletion before entering layer1',
               false, cp[:r2_aux_signature_present_before_layer1])
  else
    checks.add('two_streams_independent_r2_keeps_signature_before_entry',
               'independent Hash: stream-b still has original signature before entering layer1',
               true, cp[:r2_aux_signature_present_before_layer1])
  end

  checks.add("pristine_originals_unchanged_#{topology}",
             'handed-in original objects are not mutated after replay and still carry signatures',
             true,
             delivered_pristine[:fingerprint_unchanged] &&
               delivered_pristine[:r1_signature_present] && delivered_pristine[:r2_signature_present])

  { topology: topology.to_s, setup_invariant: run[:setup_topology_invariant], pairs: pairs,
    delivered_pristine: delivered_pristine }
end

def main
  checks = GateChecks.new
  exports = []
  [:shared_aux, :independent_aux].each { |topo| exports << export_topology(topo, checks) }

  evidence = {
    task: 'GSB1109-PERSONAL-62785',
    generated_at: Time.now.iso8601,
    method: 'Fluent::Test drivers driving the real config/plugins from this repository (socket creation blocked by environment sandbox)',
    config_under_test: 'gsb1109-62785/config/one_layer.conf',
    streams: TAGS.map { |t| { key: t[:key], tag: t[:tag] } },
    exports: exports,
    checks: checks.checks,
    verdict: checks.all_pass? ? 'TWO_STREAM_RECORDS_VERIFIED' : 'FAILED'
  }
  json_path = File.join(EVIDENCE_DIR, 'live_streams.json')
  File.write(json_path, JSON.pretty_generate(evidence))

  puts "GSB1109-PERSONAL-62785 two-stream paired records"
  puts "evidence: #{json_path}"
  exports.each do |ex|
    puts "\n[topology=#{ex[:topology]}] shared_aux_invariant=#{ex[:setup_invariant][:replay_aux_shared_between_r1_r2]}"
    ex[:pairs].each do |p|
      puts "  #{p[:stream]} #{p[:tag]}: original.seconds=#{p[:original_fields]['seconds']} " \
           "original.aux.signature=#{p[:original_fields]['aux']['signature'].inspect} " \
           "-> event_time=#{p[:rewritten_event][:renewed_event_time]} relay=#{p[:rewritten_event][:relay]} " \
           "report_time_epoch=#{p[:report_time_epoch]} out.signature=#{p[:final_report].dig('out', 'signature').inspect}"
    end
  end
  puts
  checks.checks.each { |c| puts "#{c[:pass] ? 'PASS' : 'FAIL'}  #{c[:id]}" }
  puts "\nTWO-STREAM VERDICT: #{evidence[:verdict]} (#{checks.checks.count { |c| c[:pass] }}/#{checks.checks.size})"
  exit(checks.all_pass? ? 0 : 1)
end

main
