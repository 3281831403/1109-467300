#!/usr/bin/env ruby
# frozen_string_literal: true

# GSB1109-PERSONAL-62785 — 旧两层链路 vs 候选一层配置 的忠实复验与等价性证明。
#
# 运行（在仓库根目录）：
#   BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby gsb1109-62785/replay.rb
#
# 复验纪律（对应题述要求）：
#   * 配置由 Fluentd 自身解析器解析，<filter>/<match> Element 交给真实插件驱动；
#   * 两条来件按 shared_aux（同一 aux 对象）/ independent_aux（同值不同对象）回放；
#     回放图是“交来原对象”经 Marshal 保持引用身份的深拷贝，原对象回放后指纹不变；
#   * 第一条只过第一层后立即探针，再喂第二条，保住真实删键时点与跨记录影响；
#   * 层边界捕获真实事件时间（第一层发出 20），区分重设事件时间与同值诱饵栏；
#   * naive_merge 作反面控制，证明同一 transformer 内 ${time} 早于 renew 展开的陷阱。
#
# 产物：
#   evidence/replay_evidence.json      全量结构化证据
#   evidence/replay_summary.txt        人读 PASS/FAIL 摘要
#   evidence/local_two_streams.jsonl   本机两条流“原字段 + 改写事件 + 最终件”配对记录

require_relative 'replay_lib'

def find_run(runs, chain, topo)
  runs.find { |r| r[:chain] == chain && r[:topology] == topo.to_s && !r[:fatal_error] }
end

def paired_stream_records(one_run, topology)
  one_run[:arrival].map.with_index do |arrival, i|
    l1 = one_run[:layer1][i]
    land = one_run[:landing][i]
    delivered_event = build_delivered(topology)[i]
    {
      stream: TAGS[i][:key],
      tag: TAGS[i][:tag],
      relay_from_tag_last_segment: TAGS[i][:stream],
      topology: topology.to_s,
      input: {
        envelope_event_time: INPUT_EVENT_TIME,
        original_record: delivered_event['record']
      },
      arrival_probe: arrival,
      rewritten_by_layer1: {
        emitted_event_time: l1[:emitted_event_time],
        relay: l1[:relay],
        seconds_field_removed: !l1[:seconds_present],
        out_is_same_aux_reference: l1[:out_is_aux_same_object],
        aux_signature_after_delete: l1[:aux_signature_present],
        out_signature_after_delete: l1[:out_signature_present]
      },
      final_report: land[:report],
      report_time_epoch: land[:report_time_epoch],
      provenance: 'report_time is stamped by the output <inject> from the post-renew event time (20); ' \
                  'the clock_note column only renders the same wording and is not the source.'
    }
  end
end

def main
  checks = GateChecks.new
  evidence = {
    task: 'GSB1109-PERSONAL-62785',
    generated_at: Time.now.iso8601,
    environment: {
      ruby: RUBY_VERSION,
      fluentd: Fluent::VERSION,
      tz_offset: Time.now.strftime('%z'),
      tz_env: ENV['TZ'],
      time_at_reset_seconds_to_s: DECOY_TIME_TEXT,
      input_event_time: INPUT_EVENT_TIME,
      reset_seconds: RESET_SECONDS,
      signature: SIGNATURE,
      socket_note: 'sandbox denies AF_INET/AF_UNIX socket creation; verification uses Fluent::Test drivers ' \
                   'against the real plugins/config parser instead of a long-running OS process.'
    },
    fixture: {
      tags: TAGS.map { |t| { record: t[:key], tag: t[:tag], relay_last_segment: t[:stream] } },
      input_event_time: INPUT_EVENT_TIME,
      original_seconds_field: 'seconds',
      reset_seconds: RESET_SECONDS,
      decoy_field: 'clock_note',
      decoy_value_text: DECOY_TIME_TEXT,
      note: 'clock_note is an original input column rendering the same time wording as Time.at(20); it is not the provenance of the report time.'
    },
    chain_runs: [],
    gate_checks: []
  }

  matrix = []
  [:shared_aux, :independent_aux].each do |topo|
    matrix << ['old_two_layer', File.join(CONF_DIR, 'old_two_layer.conf'), topo]
    matrix << ['one_layer', File.join(CONF_DIR, 'one_layer.conf'), topo]
  end
  matrix << ['naive_merge', File.join(CONF_DIR, 'naive_merge.conf'), :shared_aux]

  matrix.each do |chain_key, conf_path, topology|
    delivered = build_delivered(topology)
    delivered_before = JSON.generate(delivered)
    replay = Marshal.load(Marshal.dump(delivered))

    run_evidence =
      begin
        run_chain(chain_key, conf_path, topology, replay)
      rescue StandardError => e
        { chain: chain_key, config: conf_path, topology: topology.to_s,
          fatal_error: "#{e.class}: #{e.message}", backtrace: e.backtrace.first(12) }
      end

    delivered_after = JSON.generate(delivered)
    pristine = {
      fingerprint_unchanged: delivered_before == delivered_after,
      r1_signature_present: delivered[0]['record']['aux'].key?('signature'),
      r2_signature_present: delivered[1]['record']['aux'].key?('signature'),
      r1_aux_shared_with_r2: delivered[0]['record']['aux'].equal?(delivered[1]['record']['aux'])
    }
    run_evidence[:delivered_original_after_replay] = pristine if run_evidence.is_a?(Hash)
    evidence[:chain_runs] << run_evidence

    checks.add("pristine_#{chain_key}_#{topology}",
               'delivered original graph unchanged with signature still present',
               true,
               pristine[:fingerprint_unchanged] && pristine[:r1_signature_present] && pristine[:r2_signature_present])
  end

  runs = evidence[:chain_runs]

  runs.each do |r|
    checks.add("run_ok_#{r[:chain]}_#{r[:topology]}", 'chain replay completed without error',
               nil, r[:fatal_error].nil?, r[:fatal_error].nil?)
  end

  paired_records = []

  [:shared_aux, :independent_aux].each do |topo|
    old = find_run(runs, 'old_two_layer', topo)
    one = find_run(runs, 'one_layer', topo)
    next unless old && one

    paired_records.concat(paired_stream_records(one, topo))

    # 门 1：时间来源 —— 报表时间必须来自重设后的事件时间 20。
    old[:layer2].each do |l2|
      checks.add("old_time_source_#{topo}_#{l2[:record]}",
                 'old layer2 consumes layer1 emitted event time=20 and report_time epoch=20',
                 [20, 20], [l2[:consumed_event_time_from_layer1], l2[:report_time_epoch]])
    end
    one[:landing].each do |l|
      checks.add("one_time_source_#{topo}_#{l[:record]}",
                 'one-layer output inject stamps report_time from post-renew event time epoch=20',
                 20, l[:report_time_epoch])
    end
    old[:layer2].each do |l2|
      checks.add("decoy_same_text_#{topo}_#{l2[:record]}",
                 'original decoy column renders the same time wording as the reset report time (provenance still event time)',
                 true, l2[:report_time_equals_decoy_text])
    end

    # 门 2：relay 来自 tag 最后一段。
    [old, one].each do |run|
      stage_records = run[:chain] == 'old_two_layer' ? run[:layer2] : run[:landing]
      stage_records.each_with_index do |obs, i|
        actual_relay = obs[:relay] || obs[:report]&.dig('relay')
        checks.add("relay_#{run[:chain]}_#{topo}_r#{i + 1}",
                   'relay equals last tag segment', TAGS[i][:stream], actual_relay)
      end
    end

    # 门 3：原秒数已删。
    [old, one].each do |run|
      run[:layer1].each do |l1|
        checks.add("seconds_removed_#{run[:chain]}_#{topo}_#{l1[:record]}",
                   'original seconds field removed after time renew', false, l1[:seconds_present])
      end
    end

    # 门 4：auto_typecast 完整占位把同一个 aux 引用放进 out。
    [old, one].each do |run|
      run[:layer1].each do |l1|
        checks.add("out_alias_aux_#{run[:chain]}_#{topo}_#{l1[:record]}",
                   'out is the same object reference as aux (full placeholder, auto typecast)',
                   true, l1[:out_is_aux_same_object])
      end
    end

    # 门 5：删键时点与两条记录间影响。
    old_cp = old[:checkpoints].first
    one_cp = one[:checkpoints].first
    if topo == :shared_aux
      checks.add('timing_shared_arrival_sig_r1', 'r1 provided signature at arrival',
                 true, old[:arrival][0][:signature_provided_at_arrival])
      checks.add('timing_shared_arrival_sig_r2', 'r2 provided signature at arrival (same shared aux)',
                 true, old[:arrival][1][:signature_provided_at_arrival])
      checks.add('timing_shared_after_r1_r2_already_lost',
                 'shared topology: after r1 layer1 delete, r2 aux has NO signature before r2 enters layer1',
                 false, old_cp[:r2_aux_signature_present_before_layer1])
      checks.add('timing_shared_one_layer_parity',
                 'one-layer reproduces the same cross-record deletion timing',
                 old_cp[:r2_aux_signature_present_before_layer1],
                 one_cp[:r2_aux_signature_present_before_layer1])
    else
      checks.add('timing_independent_r1_delete_only_own',
                 'independent topology: r1 signature deleted from its own aux after r1 layer1',
                 false, old_cp[:r1_aux_signature_present])
      checks.add('timing_independent_r2_keeps_signature_before_entry',
                 'independent topology: r2 still has original signature before entering layer1',
                 true, old_cp[:r2_aux_signature_present_before_layer1])
      checks.add('timing_independent_one_layer_parity',
                 'one-layer reproduces the independent-hash timing contrast',
                 old_cp[:r2_aux_signature_present_before_layer1],
                 one_cp[:r2_aux_signature_present_before_layer1])
    end

    # 第一层关键观测逐项一致（同一层配置、同一代码路径）。
    %w[emitted_event_time relay seconds_present out_is_aux_same_object
       aux_signature_present out_signature_present aux_keys out_keys].each do |key|
      old_vals = old[:layer1].map { |l| l[key] }
      one_vals = one[:layer1].map { |l| l[key] }
      checks.add("layer1_parity_#{key}_#{topo}", "layer1 observation parity #{key}", old_vals, one_vals)
    end

    # 门 6：最终报表 deep-equal。
    old_reports = old[:landing].map { |l| l[:report] }
    one_reports = one[:landing].map { |l| l[:report] }
    checks.add("final_report_deep_equal_#{topo}",
               'final report records identical between old two-layer and candidate one-layer',
               old_reports, one_reports, old_reports == one_reports)

    [old, one].each do |run|
      run[:landing].each do |l|
        rep = l[:report]
        checks.add("landing_signature_deleted_#{run[:chain]}_#{topo}_#{l[:record]}",
                   'signature absent from both aux and out in landed report',
                   [nil, nil], [rep.dig('aux', 'signature'), rep.dig('out', 'signature')])
      end
    end
  end

  # 门 7：反面控制必须暴露朴素合并的时间错误（停在 10）。
  naive = find_run(runs, 'naive_merge', :shared_aux)
  if naive
    naive_epochs = naive[:layer2].map { |l| l[:report_time_epoch] }
    checks.add('naive_merge_exhibits_pre_renew_time',
               'naive same-transformer ${time} yields pre-renew event time 10 (negative control behaves as diagnosed)',
               [10, 10], naive_epochs)
    naive_landing_epochs = naive[:landing].map { |l| l[:report_time_epoch] }
    checks.add('naive_merge_landing_wrong_source',
               'naive landed report_time epoch is 10, not the reset 20',
               [10, 10], naive_landing_epochs)
  end

  evidence[:gate_checks] = checks.checks
  evidence[:verdict] = {
    one_layer_equivalent: checks.all_pass?,
    total_checks: checks.checks.size,
    passed_checks: checks.checks.count { |c| c[:pass] },
    failed_checks: checks.checks.reject { |c| c[:pass] }.map { |c| c[:id] }
  }

  File.write(File.join(EVIDENCE_DIR, 'replay_evidence.json'), JSON.pretty_generate(evidence))
  File.write(File.join(EVIDENCE_DIR, 'local_two_streams.jsonl'),
             paired_records.map { |r| JSON.generate(r) }.join("\n") + "\n")

  summary = +""
  summary << "GSB1109-PERSONAL-62785 replay summary\n"
  summary << "ruby=#{RUBY_VERSION} fluentd=#{Fluent::VERSION} tz=#{Time.now.strftime('%z')} " \
             "Time.at(20).to_s=#{DECOY_TIME_TEXT.inspect}\n"
  summary << "evidence: #{File.join(EVIDENCE_DIR, 'replay_evidence.json')}\n"
  summary << "paired two-stream records: #{File.join(EVIDENCE_DIR, 'local_two_streams.jsonl')}\n\n"
  checks.checks.each do |c|
    summary << "#{c[:pass] ? 'PASS' : 'FAIL'}  #{c[:id]}  #{c[:description]}\n"
    unless c[:pass]
      summary << "        expected: #{c[:expected].inspect}\n"
      summary << "        actual:   #{c[:actual].inspect}\n"
    end
  end
  summary << "\nVERDICT: #{evidence[:verdict][:one_layer_equivalent] ? 'ONE_LAYER_PROVEN_EQUIVALENT' : 'NOT_EQUIVALENT'}" \
             " (#{evidence[:verdict][:passed_checks]}/#{evidence[:verdict][:total_checks]} checks passed)\n"
  File.write(File.join(EVIDENCE_DIR, 'replay_summary.txt'), summary)
  puts summary

  exit(checks.all_pass? ? 0 : 1)
end

main
