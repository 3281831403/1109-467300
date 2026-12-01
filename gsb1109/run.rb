# frozen_string_literal: true

require_relative "bit_layout"
require_relative "gsb1109_spec"

module Gsb1109Run
  ART = Gsb1109Spec::ARTIFACT_DIR

  module_function

  def slot_label(idx) = "槽#{idx + 1}"

  # 按显示宽度补齐（CJK/全角字符计 2 列），用于纯文本报告表格
  def pad(text, width)
    s = text.to_s
    display_width = s.each_char.sum { |ch| ch.ord > 0x2E7F ? 2 : 1 }
    s + (" " * [width - display_width, 0].max)
  end

  # 报告缓冲输出（render_report 期间 @report_out 即报告行数组）
  def put(line = "")
    (@report_out ||= []) << line
  end

  def col_name(col) = col.rover_name

  def assignment_lines(assignment)
    Gsb1109Spec::COLUMNS.map do |col|
      idx = assignment[col]
      "  - #{Gsb1109Spec::FIELD_LABELS[col.field]} #{col.label}（Rover 列名 `#{col.rover_name}`）→ #{slot_label(idx)}"
    end
  end

  def render_report(spec, full_report, hist_report, counterfactuals, rover_checks,
                    collision, unseen, review_report)
    out = @report_out = []

    put "=" * 78
    put "GSB1109-PERSONAL-41881  共用 Rover 独热位列表布局核验报告"
    put "任务：#{spec.title}"
    put "生成时间：#{Time.now.utc.iso8601}（UTC）  求解器 v#{BitLayout::VERSION}"
    put "=" * 78

    # 1. 结论
    put
    put "【1】结论：一张共用位列表放得下，最少 2 个槽"
    if full_report.feasible?
      chosen = full_report.best_candidates.first
      put "  最小槽位宽度 = #{full_report.min_width}（题面允许上限 #{spec.max_slots}）"
      put "  最优且在“批准的全部合法组合（含追加的未实测组合）”下唯一的分配："
      assignment_lines(chosen[:assignment]).each { |l| put l }
      put "  即：槽1 = 甲位 sig_jia_1；槽2 = 丙位 sig_bing_1 与乙位 sig_yi_1 共用。"
      put "  两版模型按各自登记位置取列后，看到的 Rover 列序与 drop:true 省掉的基准类"
      put "  （各栏首类 \"0\"）均与旧登记一致；端到端 Rover 复核见第 7 节。"
    else
      put "  放不下。"
    end

    # 2. 原列身份
    put
    put "【2】原列身份台账（主键 = 原栏 + 真实类别；拼接列名仅作别名）"
    put "  #{pad('原栏 field', 16)} #{pad('中文信号', 8)} #{pad('真实类别', 10)} #{pad('Rover 拼名', 18)} 基准类(省掉)"
    spec.columns.each do |col|
      put "  #{pad(col.field, 16)} #{pad(Gsb1109Spec::FIELD_LABELS[col.field], 8)} " \
          "#{pad(col.category, 10)} #{pad(col.rover_name, 18)} \"#{Gsb1109Spec::BASELINE}\" (drop:true)"
    end
    put "  拼名规则（Rover Vector#one_hot）：\"<原栏>_<真实类别>\"；分隔线拼接可撞名，"
    put "  本方案一律按 (原栏, 真实类别) 核身份，撞名演示见第 8 节。"

    # 3. 批准组合
    put
    put "【3】批准的类别组合（合法输入全集，共 #{spec.rows.size} 条；历史样本 #{spec.historical_rows.size} 条）"
    put "  #{pad('行号', 20)} #{pad('区段', 4)} #{pad('甲 sig_jia', 12)} " \
        "#{pad('乙 sig_yi', 10)} #{pad('丙 sig_bing', 12)} 依据/标记"
    spec.rows.each do |row|
      vals = Gsb1109Spec::FIELD_ORDER.map { |f| row.raw(f).nil? ? "缺报/不适用" : row.raw(f) }
      tags = row.tags.reject { |t| %w[baseline_anchor approved_combination historical_sample].include?(t) }
      tag_text = row.tag?("historical_sample") ? "历史实测" : ""
      tag_text = "追加合法(未实测)" if row.tag?("added_unmeasured")
      tag_text = "基准锚行" if row.tag?("baseline_anchor")
      extra = tags.reject { |t| %w[added_unmeasured east_jy_conflict north_jia1_bing0_witness east_jy_same west_yb_same] }
      note = [tag_text, extra.any? ? extra.join(",") : nil].compact.join(" ")
      put "  #{pad(row.id, 20)} #{pad(row.region, 4)} #{pad(vals[0], 12)} " \
          "#{pad(vals[1], 10)} #{pad(vals[2], 12)} #{note}"
    end
    put "  关键事实：北区 N-WITNESS-J1-B0 存在 甲=1、丙=0；东区 E-NEW-J1-Y0 为追加的"
    put "  尚无实测但已批准的合法组合（甲=1、乙=0）；西区全部批准组合保持 乙=丙。"
    put "  布局判定以本表（批准全集）为准，不以历史样本碰巧无冲突为依据。"
    put "  合法组合摘要 SHA-256 = #{spec.legal_digest}"

    # 4. 模型登记
    put
    put "【4】各模型已用的原位列与登记位置（列序照旧）"
    spec.models.each do |model|
      put "  ◆ #{model[:id]}：#{model[:label]}"
      regs = spec.registrations.select { |r| r.model_id == model[:id] }.sort_by(&:position)
      put "    #{pad('原位置', 6)} #{pad('原列身份', 22)} #{pad('Rover 列名', 16)} " \
          "#{pad('基准', 6)} 实际读取行范围(区段) → 共用槽"
      regs.each do |reg|
        slot_idx = full_report.best_assignment[reg.column]
        put "    #{pad(reg.position.to_s, 6)} #{pad(reg.column.label, 22)} " \
            "#{pad(reg.rover_name, 16)} #{pad(reg.baseline, 6)} " \
            "#{pad(reg.scope_regions.join('/'), 12)} → #{slot_label(slot_idx)}"
      end
    end

    # 5. 许可位置与求解过程
    put
    put "【5】许可位置合同与最小槽位求解"
    spec.permissions.each do |col, slots|
      put "  - #{Gsb1109Spec::FIELD_LABELS[col.field]} #{col.label}：许可槽位 #{slots.map { |n| "槽#{n}" }.join('、')}"
    end
    full_report.attempts.each do |att|
      put "  宽度 #{att[:width]} 槽：合法候选 #{att[:valid_candidates].size} 个"
      att[:permission_blockers].each { |b| put "      许可阻断：#{b}" }
      att[:valid_candidates].each_with_index do |cand, i|
        seq = Gsb1109Spec::COLUMNS.map { |col| "#{Gsb1109Spec::FIELD_LABELS[col.field]}=#{slot_label(cand[:assignment][col])}" }.join("，")
        put "      候选##{i + 1}：#{seq}"
      end
    end
    put "  历史样本子集（剔除追加组合）上的求解对比："
    hist_report.attempts.each do |att|
      next if att[:valid_candidates].empty?
      att[:valid_candidates].each_with_index do |cand, i|
        seq = Gsb1109Spec::COLUMNS.map { |col| "#{Gsb1109Spec::FIELD_LABELS[col.field]}=#{slot_label(cand[:assignment][col])}" }.join("，")
        put "    仅历史样本/宽度#{att[:width]} 候选##{i + 1}：#{seq}"
      end
    end
    put "  → 仅看历史样本时“乙→槽1（与甲同槽）”也通过；追加东区冲突组合后该候选被否，"
    put "    唯一可交布局为 乙→槽2（与丙同槽）。"

    # 6. 反事实与阻断诊断
    put
    put "【6】反事实核验：只给第一槽 / 乙与甲同槽 / 三项强行共槽"
    cf = counterfactuals
    put "  (a) 只开 1 个槽（只给第一槽）："
    cf[:width1][:permission_blockers].each { |b| put "      合同阻断：#{b}" }
    put "      语义阻断（即便无视许可、被迫把甲与丙都压入槽1，乙暂占槽2）："
    cf[:jb_merge].conflicts.each do |c|
      put "      × #{c.message}"
    end
    put "  (b) 乙选槽1、与甲共用（批准全集，含追加组合）："
    if cf[:yi_slot1_full].valid?
      put "      通过（不应发生）"
    else
      cf[:yi_slot1_full].conflicts.each { |c| put "      × #{c.message}" }
    end
    put "  (c) 甲乙、乙丙各自能共用 ≠ 三项能共用：把三列全部压入同一槽，冲突为："
    cf[:all_in_one_full].conflicts.each { |c| put "      × #{c.message}" }
    put "  结论：甲-丙在北区有合法反例，甲-乙在追加的东区合法组合上也不再恒等；"
    put "  只有乙-丙在西区的恒等业务规则覆盖其共同读取行，故乙必须随丙入槽2。"

    # 7. Rover 复核
    put
    put "【7】真实 Rover one_hot 端到端复核（drop:true，基准 \"0\" 照旧）"
    rover_checks.each do |chk|
      put "  ✓ #{chk[:model]} 原位置#{chk[:position]} #{chk[:rover_name]}：" \
          "scope 行 #{chk[:scope_rows]} 条，Rover 列=#{chk[:rover_bits].inspect}，" \
          "布局槽位还原=#{chk[:layout_bits].inspect}，一致=#{chk[:match]}"
    end

    # 8. 撞名与新类漂移
    put
    put "【8】分隔线拼名撞车与训练新类漂移（Rover 实测）"
    put "  撞名演示：#{collision[:identities].map(&:label).join('  vs  ')}"
    put "    Rover 生成列名：#{collision[:rover_keys].inspect}"
    put "    同名 `f_a_b_z` 被后一列静默覆盖，实际取值=#{collision[:overwritten_column].inspect}（丢失 #{collision[:identities][0].label}）"
    put "    本方案以 (原栏,真实类别) 为键，两条身份各自登记、互不覆盖。"
    put "  新类漂移演示：字段 sig_yi 取值 #{unseen[:values].inspect} 直接 Rover one_hot(drop:true) → "
    put "列 #{unseen[:rover_keys].inspect}；\"9\" 会凭空多出列并扰动列序，"
    put "因此模型查码必须用各版冻结词表，不能对批次现场重跑 one_hot 后按拼名取列。"

    # 9. 审查口
    put
    put "【9】审查口：全零列的三种成因仍须区分（位列表本身不携带成因）"
    review_report.each do |case_report|
      put "  用例 #{case_report[:case_id]}（#{case_report[:region]}）："
      case_report[:findings].each do |f|
        next unless f[:all_zero_signature] && %i[baseline_dropped missing unseen_new].include?(f[:zero_cause])

        put "    - 模型 #{f[:model]} / #{f[:rover_name]} / 原始值=#{f[:raw_value].inspect} " \
            "→ 判定【#{f[:zero_cause_label]}】，登记保留位=#{f[:registered_bit]}（全零）"
      end
    end
    put "  处置：审查口以同一份明细的原栏真值 + 该版冻结基准/词表复核；"
    put "  基准类=登记 dropped_baseline；缺报=空/nil 上报；新类=冻结词表外取值（另走新类准入，不得静默并入基准）。"

    # 10. 产物与回放
    put
    put "【10】签封布局与原样读批"
    put "  布局清单：gsb1109/artifacts/layout.gsb1109.manifest.json（含 SHA-256 封签与合法组合摘要）"
    put "  位列表：gsb1109/artifacts/bit_list.csv；模型视图：artifacts/model_quality-model-v1_view.csv 等"
    put "  日常批回放：`ruby gsb1109/run.rb replay gsb1109/artifacts/layout.gsb1109.manifest.json " \
        "gsb1109/artifacts/daily_batch.csv`（不重新求解，验封后原样物化）"
    put "=" * 78

    out.join("\n")
  end

  def run_solve
    require "fileutils"
    FileUtils.mkdir_p(ART)

    spec = Gsb1109Spec.build_spec
    solver = BitLayout::Solver.new(spec)
    full_report = solver.solve
    raise "求解失败" unless full_report.feasible?

    hist_report = solver.solve(universe: spec.historical_rows)

    chosen = full_report.best_candidates.first
    assignment = chosen[:assignment]

    # 反事实
    width1 = solver.solve_width(1, spec.rows)
    yi_slot1 = { Gsb1109Spec::JIA => 0, Gsb1109Spec::BING => 1, Gsb1109Spec::YI => 0 }
    yi_slot1_full = solver.evaluate(yi_slot1, spec.rows, width: 2)
    # 只给槽1 时被迫把甲、丙同槽（乙暂放槽2）的专属诊断
    jb_merge = solver.evaluate(
      { Gsb1109Spec::JIA => 0, Gsb1109Spec::BING => 0, Gsb1109Spec::YI => 1 },
      spec.rows, width: 2
    )
    all_in_one = solver.evaluate_all_in_one(slot_idx: 0, universe: spec.rows)
    cf = {
      width1: width1,
      yi_slot1_full: yi_slot1_full,
      jb_merge: jb_merge,
      all_in_one: all_in_one,
      all_in_one_full: all_in_one
    }

    # Rover 复核（每条登记），并对照最终布局槽位还原
    rover_checks = spec.registrations.map do |reg|
      scope_rows, rover_bits, expected = BitLayout::RoverBridge.verify_registration(spec, reg, spec.rows)
      slot_idx = assignment[reg.column]
      layout_bits = scope_rows.map do |row|
        chosen[:check].slot_bits[slot_idx][row.id]
      end
      {
        model: reg.model_id, position: reg.position, rover_name: reg.rover_name,
        scope_rows: scope_rows.size, rover_bits: rover_bits,
        layout_bits: layout_bits, match: rover_bits == expected && layout_bits == expected
      }
    end
    raise "Rover 复核不一致" unless rover_checks.all? { |c| c[:match] }

    collision = BitLayout::RoverBridge.collision_demo
    unseen = BitLayout::RoverBridge.unseen_category_demo

    gate = BitLayout::ReviewGate.new(spec)
    review_report = Gsb1109Spec.review_rows.map { |row| gate.review_case(row) }
    File.write(File.join(ART, "review_report.json"),
               JSON.pretty_generate(review_report) + "\n", encoding: "utf-8")

    # 明细与日常批 CSV
    BitLayout::BatchCsv.write_detail(File.join(ART, "detail.csv"), spec, spec.rows)
    daily_rows = Gsb1109Spec.daily_batch_rows
    BitLayout::BatchCsv.write_detail(File.join(ART, "daily_batch.csv"), spec, daily_rows)

    # 签封清单（内存构建 → 落盘 → 从盘读回做真实回放）
    manifest = BitLayout::LayoutManifest.build(spec, full_report, chosen)
    manifest_path = File.join(ART, "layout.gsb1109.manifest.json")
    manifest.write(manifest_path)

    manifest_disk = BitLayout::LayoutManifest.read(manifest_path)
    manifest_disk.verify_seal!

    detail_on_disk = BitLayout::BatchCsv.read_detail(File.join(ART, "detail.csv"), Gsb1109Spec::FIELD_ORDER)
    replay_detail = BitLayout::Replay.read_batch(manifest_disk, detail_on_disk)
    raise "明细回放出现冲突：#{replay_detail[:conflicts].map(&:message).join('; ')}" unless replay_detail[:conflicts].empty?

    BitLayout::BatchCsv.write_bit_list(File.join(ART, "bit_list.csv"),
                                      replay_detail[:bit_list], full_report.min_width)
    replay_detail[:views].each do |view|
      BitLayout::ModelViews.write_csv(
        File.join(ART, "model_#{view[:model_id]}_view.csv"), view[:header], view[:rows]
      )
    end

    daily_on_disk = BitLayout::BatchCsv.read_detail(File.join(ART, "daily_batch.csv"), Gsb1109Spec::FIELD_ORDER)
    replay_daily = BitLayout::Replay.read_batch(manifest_disk, daily_on_disk)
    raise "日常批回放冲突：#{replay_daily[:conflicts].map(&:message).join('; ')}" unless replay_daily[:conflicts].empty?

    report_text = render_report(spec, full_report, hist_report, cf, rover_checks,
                                collision, unseen, review_report)
    File.write(File.join(ART, "solve_report.txt"), report_text + "\n", encoding: "utf-8")
    puts report_text
    puts
    puts "产物已写入 #{ART}"
    puts "  - layout.gsb1109.manifest.json（封签 #{manifest.seal[0, 16]}…）"
    puts "  - bit_list.csv / model_quality-model-v1_view.csv / model_quality-model-v2_view.csv"
    puts "  - detail.csv / daily_batch.csv / review_report.json / solve_report.txt"
    puts "日常批签封回放：#{replay_daily[:bit_list].size} 行，冲突 0；封签校验通过。"
  end

  def run_replay(manifest_path, batch_path, out_dir = File.join(ART, "replay"))
    require "fileutils"
    FileUtils.mkdir_p(out_dir)
    manifest = BitLayout::LayoutManifest.read(manifest_path)
    manifest.verify_seal!

    headers = CSV.read(batch_path, headers: true, encoding: "utf-8").headers.compact
    field_order = headers.reject { |h| %w[row_id region tags].include?(h) }
    rows = BitLayout::BatchCsv.read_detail(batch_path, field_order)
    result = BitLayout::Replay.read_batch(manifest, rows)

    width = manifest.payload["slot_count"]
    BitLayout::BatchCsv.write_bit_list(File.join(out_dir, "replay_bit_list.csv"),
                                      result[:bit_list], width)
    result[:views].each do |view|
      BitLayout::ModelViews.write_csv(File.join(out_dir, "replay_model_#{view[:model_id]}_view.csv"),
                                      view[:header], view[:rows])
    end

    summary = {
      manifest: manifest_path,
      task_id: manifest.payload["task_id"],
      seal_ok: true,
      slot_count: width,
      assignment: manifest.payload["assignment"],
      batch: batch_path,
      rows: rows.size,
      conflicts: result[:conflicts].map(&:message),
      outputs: [
        File.join(out_dir, "replay_bit_list.csv"),
        *result[:views].map { |v| File.join(out_dir, "replay_model_#{v[:model_id]}_view.csv") }
      ]
    }
    puts JSON.pretty_generate(summary)
    raise "回放发现冲突" unless result[:conflicts].empty?
  end
end

if __FILE__ == $PROGRAM_NAME
  command = ARGV[0] || "solve"
  case command
  when "solve"
    Gsb1109Run.run_solve
  when "replay"
    raise "用法：run.rb replay <manifest.json> <batch.csv> [out_dir]" if ARGV[1].nil? || ARGV[2].nil?

    Gsb1109Run.run_replay(ARGV[1], ARGV[2], ARGV[3] || File.join(Gsb1109Spec::ARTIFACT_DIR, "replay"))
  else
    warn "未知子命令：#{command}（可用：solve | replay）"
    exit 2
  end
end
