# frozen_string_literal: true

require_relative "bit_layout"
require_relative "gsb1109_spec"

# 不依赖 minitest 的自检验证：bundle exec ruby gsb1109/selfcheck.rb
$checks = 0
$failures = []

def assert(cond, message)
  $checks += 1
  unless cond
    $failures << message
    puts "  FAIL: #{message}"
  end
end

def assert_equal(expected, actual, message)
  assert(expected == actual, "#{message}（期望 #{expected.inspect}，实际 #{actual.inspect}）")
end

spec = Gsb1109Spec.build_spec
solver = BitLayout::Solver.new(spec)

# 1. 批准全集下的最优解：2 槽且唯一分配 甲→槽1、丙→槽2、乙→槽2
report = solver.solve
assert(report.feasible?, "批准全集应可放下")
assert_equal(2, report.min_width, "最少槽位应为 2")
best = report.best_candidates.first
assign = best[:assignment]
assert_equal(0, assign[Gsb1109Spec::JIA], "甲必须在槽1(下标0)")
assert_equal(1, assign[Gsb1109Spec::BING], "丙必须在槽2(下标1)")
assert_equal(1, assign[Gsb1109Spec::YI], "追加冲突后乙应随丙在槽2(下标1)")
assert_equal(1, report.best_candidates.size, "全集下最优分配应唯一")
assert(best[:check].valid?, "最优分配核验必须无冲突")

# 2. 宽度 1 不可行，且许可阻断点名丙
w1 = solver.solve_width(1, spec.rows)
assert_equal(0, w1[:valid_candidates].size, "单槽不应有合法候选")
assert(w1[:permission_blockers].any? { |b| b.include?("sig_bing_1") && b.include?("槽2") },
       "单槽阻断应点名丙的许可位置槽2")

# 3. 历史样本子集下乙→槽1 仍通过（说明历史样本不足以交布局）
hist = solver.solve(universe: spec.historical_rows)
hist_assignments = hist.best_candidates.map { |c| c[:assignment] }.map do |a|
  [a[Gsb1109Spec::JIA], a[Gsb1109Spec::BING], a[Gsb1109Spec::YI]]
end
assert(hist_assignments.include?([0, 1, 0]), "历史子集应允许 乙→槽1（与甲共用）")
assert(hist_assignments.include?([0, 1, 1]), "历史子集也允许 乙→槽2（与丙共用）")

# 4. 乙→槽1 在全集被追加的东区合法组合挡住，诊断指向甲乙与 E-NEW-J1-Y0
yi_slot1 = { Gsb1109Spec::JIA => 0, Gsb1109Spec::BING => 1, Gsb1109Spec::YI => 0 }
bad = solver.evaluate(yi_slot1, spec.rows, width: 2)
assert(bad.blocked?, "乙与甲同槽在追加组合后必须判为冲突")
msg = bad.conflicts.map(&:message).join(" | ")
assert(msg.include?("E-NEW-J1-Y0"), "阻断输入应是追加组合 E-NEW-J1-Y0")
assert(msg.include?("sig_jia_1") && msg.include?("sig_yi_1"), "阻断原信号对应为甲列与乙列")
new_conflict = bad.conflicts.find { |c| c.row.id == "E-NEW-J1-Y0" }
assert(!new_conflict.nil?, "应找到 E-NEW 冲突对象")
if new_conflict
  assert_equal([0, 1].sort, [new_conflict.bit_a, new_conflict.bit_b].sort,
               "冲突双方位值应为 0 与 1")
end

# 5. 三项全压一槽：北区甲1丙0 与东区追加组合都会暴露
allin = solver.evaluate_all_in_one(slot_idx: 0, universe: spec.rows)
pair_msgs = allin.conflicts.map(&:message)
assert(pair_msgs.any? { |m| m.include?("N-WITNESS-J1-B0") && m.include?("sig_jia_1") && m.include?("sig_bing_1") },
       "三共槽必须被北区甲1丙0 witness 挡住（甲丙对）")
assert(pair_msgs.any? { |m| m.include?("E-NEW-J1-Y0") && m.include?("sig_jia_1") && m.include?("sig_yi_1") },
       "三共槽还应被追加东区甲乙冲突挡住")
assert(allin.conflicts.any? { |c| c.row.region == "西" } == false,
       "西区乙丙恒等不应产生冲突")

# 6. 最终布局下每条登记的真实 Rover one_hot 与槽位还原完全一致
spec.registrations.each do |reg|
  scope_rows, rover_bits, expected = BitLayout::RoverBridge.verify_registration(spec, reg, spec.rows)
  slot_idx = assign[reg.column]
  layout_bits = scope_rows.map { |r| best[:check].slot_bits[slot_idx][r.id] }
  assert_equal(expected, rover_bits, "Rover 原编码一致：#{reg.model_id} #{reg.rover_name}")
  assert_equal(expected, layout_bits, "槽位还原一致：#{reg.model_id} #{reg.rover_name}")
end

# 7. 撞名演示：Rover 静默覆盖，身份台账可区分
demo = BitLayout::RoverBridge.collision_demo
assert_equal(["f_a_b_z", "f_a_q"], demo[:rover_keys], "Rover 撞名后只剩合并键")
assert_equal([1, 0], demo[:overwritten_column], "同名列被后栏覆盖为 f_a 的值")
assert_equal(["f_a_b", "z"], [demo[:identities][0].field, demo[:identities][0].category],
             "身份1 仍为 (f_a_b,z)")
assert_equal(["f_a", "b_z"], [demo[:identities][1].field, demo[:identities][1].category],
             "身份2 仍为 (f_a,b_z)")
assert(demo[:identities][0] != demo[:identities][1], "两个身份必须不同")

# 8. 审查口：基准/缺报/新类都落全零但成因判定互异
gate = BitLayout::ReviewGate.new(spec)
review = Gsb1109Spec.review_rows.map { |r| gate.review_case(r) }
cause_for = lambda do |case_id, model_id, rover_name|
  fc = review.find { |c| c[:case_id] == case_id }[:findings]
  f = fc.find { |x| x[:model] == model_id && x[:rover_name] == rover_name }
  [f[:zero_cause], f[:registered_bit]]
end
assert_equal([:baseline_dropped, 0], cause_for.call("RV-BASELINE-J", "quality-model-v1", "sig_jia_1"),
             "基准类应判 baseline_dropped 且全零")
assert_equal([:missing, 0], cause_for.call("RV-MISSING-B", "quality-model-v1", "sig_bing_1"),
             "空值应判 missing 且全零")
assert_equal([:unseen_new, 0], cause_for.call("RV-UNSEEN-Y", "quality-model-v2", "sig_yi_1"),
             "词表外 9 应判 unseen_new 且冻结位为0")
hit = cause_for.call("RV-HIT-Y-B", "quality-model-v2", "sig_yi_1")
assert_equal([:encoded_kept, 1], hit, "正常命中应判 encoded_kept 且位为1")
zero_causes = review.flat_map { |c| c[:findings] }.select { |f| f[:all_zero_signature] }.map { |f| f[:zero_cause] }.uniq
assert(%i[baseline_dropped missing unseen_new].all? { |c| zero_causes.include?(c) },
       "三种全零成因都必须出现且可区分")

# Rover 对新类现场重编码会多出列
drift = BitLayout::RoverBridge.unseen_category_demo
assert(drift[:rover_keys].include?("sig_yi_9"), "Rover 现场编码新类会生成额外列 sig_yi_9")
assert(drift[:rover_keys].include?("sig_yi_1"), "保留的命中列仍在")

# 9. 签封清单往返 + 回放
require "fileutils"
FileUtils.mkdir_p(Gsb1109Spec::ARTIFACT_DIR)
manifest = BitLayout::LayoutManifest.build(spec, report, best)
mpath = File.join(Gsb1109Spec::ARTIFACT_DIR, "_selfcheck_manifest.json")
manifest.write(mpath)
disk = BitLayout::LayoutManifest.read(mpath)
assert(disk.verify_seal! == true, "封签应校验通过")
disk.payload["seal"] = "deadbeef"
tampered = BitLayout::LayoutManifest.new(disk.payload)
raised = false
begin
  tampered.verify_seal!
rescue StandardError
  raised = true
end
assert(raised, "篡改封签后必须报错")

daily = Gsb1109Spec.daily_batch_rows
replay = BitLayout::Replay.read_batch(BitLayout::LayoutManifest.read(mpath), daily)
assert(replay[:conflicts].empty?, "日常批回放应无冲突：#{replay[:conflicts].map(&:message).join(';')}")
entry = replay[:bit_list].find { |e| e[:row].id == "D-0002" } # 东 甲1乙0
assert_equal(1, entry[:bits][0], "D-0002 槽1=甲=1")
assert_equal(0, entry[:bits][1], "D-0002 槽2=乙=0（乙随丙槽，东区投影乙）")
west = replay[:bit_list].find { |e| e[:row].id == "D-0003" } # 西 乙1丙1
assert_equal(1, west[:bits][1], "D-0003 槽2=乙=丙=1")
north = replay[:bit_list].find { |e| e[:row].id == "D-0001" } # 北 甲1丙0
assert_equal(1, north[:bits][0], "D-0001 槽1=甲=1")
assert_equal(0, north[:bits][1], "D-0001 槽2=丙=0（北区投影丙）")
assert_equal(2, replay[:views].size, "应生成两版模型视图")
m1 = replay[:views].find { |v| v[:model_id] == "quality-model-v1" }
assert_equal(["sig_jia_1", "sig_bing_1", "sig_yi_1"], m1[:header], "M1 原始列序照旧")
m2 = replay[:views].find { |v| v[:model_id] == "quality-model-v2" }
assert_equal(["sig_yi_1", "sig_jia_1", "sig_bing_1"], m2[:header], "M2 原始列序照旧")
File.delete(mpath)

# 10. 通用诊断能力：构造三列在同一合法行上两两不能同槽、且 2 槽+许可无解的规格
mini_rows = [
  BitLayout::LegalRow.new(id: "R1", region: "X",
                          values: { "f_a" => "1", "f_b" => "1", "f_c" => "0" }, tags: []),
  BitLayout::LegalRow.new(id: "R2", region: "X",
                          values: { "f_a" => "0", "f_b" => "0", "f_c" => "1" }, tags: [])
]
ca = BitLayout::ColumnId.new("f_a", "1")
cb = BitLayout::ColumnId.new("f_b", "1")
cc = BitLayout::ColumnId.new("f_c", "1")
mini_regs = [
  BitLayout::Registration.new(model_id: "m", model_label: "m", position: 1, column: ca,
                              baseline: "0", trained_categories: %w[0 1], scope_regions: %w[X]),
  BitLayout::Registration.new(model_id: "m", model_label: "m", position: 2, column: cb,
                              baseline: "0", trained_categories: %w[0 1], scope_regions: %w[X]),
  BitLayout::Registration.new(model_id: "m", model_label: "m", position: 3, column: cc,
                              baseline: "0", trained_categories: %w[0 1], scope_regions: %w[X])
]
mini_spec = BitLayout::Spec.new(task_id: "mini", title: "mini", max_slots: 2,
                                field_order: %w[f_a f_b f_c],
                                columns: [ca, cb, cc], registrations: mini_regs, rows: mini_rows,
                                permissions: { ca => [1], cb => [2], cc => [1, 2] },
                                models: [{ id: "m", label: "m", range: %w[X] }])
mini_report = BitLayout::Solver.new(mini_spec).solve
assert(!mini_report.feasible?, "两两冲突的三列在2槽+许可下应不可行")
mini_bad = BitLayout::Solver.new(mini_spec).evaluate({ ca => 0, cb => 1, cc => 0 }, mini_rows, width: 2)
assert(mini_bad.conflicts.any? { |c| c.row.id == "R1" }, "迷你用例应在 R1 给出阻断输入")

puts
if $failures.empty?
  puts "SELFCHECK OK — #{$checks} assertions passed."
  exit 0
else
  puts "SELFCHECK FAILED — #{$failures.size} failure(s) among #{$checks} assertions:"
  $failures.each { |f| puts "  - #{f}" }
  exit 1
end
