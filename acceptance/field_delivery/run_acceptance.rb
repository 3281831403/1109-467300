#!/usr/bin/env ruby
# frozen_string_literal: true
#
# GSB1109-PERSONAL-59328 验收场景驱动（可重复运行）。
#
# 用法：
#   ruby acceptance/field_delivery/run_acceptance.rb
#   或：sh acceptance/field_delivery/run_acceptance.sh
#
# 脚本会先把小样重置为「初始现场表 + 未出件」状态，然后严格按任务叙述
# 分阶段调用本机工作区里的 Rake（ruby -I<repo>/lib exe/rake），
# 收集实际运行项、两份生成内容、各次使用的输入列与整组凭据状态，
# 最后写出 验收记录.md 与 .state/evidence.json。
#
# 任一关键断言失败时进程以非零状态退出。

require "json"
require "fileutils"
require "open3"
require "rbconfig"
require "time"

SAMPLE_DIR = File.expand_path(__dir__)
REPO_ROOT = File.expand_path("../..", __dir__)
LIB_DIR = File.join(REPO_ROOT, "lib")
RAKE_EXE = File.join(REPO_ROOT, "exe", "rake")
RUBY = ENV["ACCEPTANCE_RUBY"] || RbConfig.ruby

$LOAD_PATH.unshift(LIB_DIR) unless $LOAD_PATH.include?(LIB_DIR)
require "rake/version"
require "rake/content_fingerprint"
require "rake/content_store"

DATA_CSV = "data/现场.csv"
CSV_PATH = File.join(SAMPLE_DIR, DATA_CSV)
OUT_DIR = File.join(SAMPLE_DIR, "out")
STATE_DIR = File.join(SAMPLE_DIR, ".state")
LOG_DIR = File.join(STATE_DIR, "logs")
SNAP_DIR = File.join(STATE_DIR, "snapshots")
STORE_PATH = File.join(STATE_DIR, "store.json")
MT_DIR = File.join(SAMPLE_DIR, "mtime_demo")
MT_SOURCE = File.join(MT_DIR, "source.txt")
MT_OUTPUT_REL = "mtime_demo/output.txt"

SUMMARY_REL = "out/清点汇总.csv"
CHECK_REL = "out/原单核对页.md"
REVIEW_REL = "out/复核单.txt"
SUMMARY_PATH = File.join(SAMPLE_DIR, SUMMARY_REL)
CHECK_PATH = File.join(SAMPLE_DIR, CHECK_REL)
REVIEW_PATH = File.join(SAMPLE_DIR, REVIEW_REL)

INVENTORY_COLUMNS = %w[票号 箱数]
REVIEW_COLUMNS = %w[票号 备注]

CSV_T0 = Time.utc(2026, 12, 1, 9, 0, 0)
MT_T0 = Time.utc(2026, 12, 1, 8, 0, 0)

CSV_V1 = <<~CSV
  票号,箱数,备注,库区,清点员
  Q-001,12,外包装完好,A区,阿明
  Q-002,7,易碎件轻放,A区,阿明
  Q-003,4,重复票第一笔,B区,小兰
  Q-003,9,重复票第二笔,B区,小兰
  Q-004,15,整托出库,C区,阿强
  Q-005,3,备注待核,C区,阿强
  Q-006,8,正常清点,B区,小兰
  Q-002,2,同票补录,A区,阿明
  Q-007,6,正常,C区,阿强
  Q-008,11,待更正备注,A区,阿明
CSV

@checks = []
@steps = []
@artifacts = {}

StepResult = Struct.new(:id, :args, :env, :exit, :stdout, :stderr, :log, :combined,
                        keyword_init: true)

def check(name, condition, detail = nil)
  @checks << { name: name, passed: !!condition, detail: detail.to_s }
  status = condition ? "PASS" : "FAIL"
  puts "  [#{status}] #{name}#{detail ? " — #{detail}" : ""}"
  unless condition
    raise "验收断言失败：#{name}#{detail ? " (#{detail})" : ""}"
  end
end

def step_log_path(step_id)
  File.join(LOG_DIR, "#{step_id}.log")
end

def run_rake(step_id, *rake_args, env: {})
  FileUtils.mkdir_p(LOG_DIR)
  log_path = step_log_path(step_id)
  command = [RUBY, "-I#{LIB_DIR}", RAKE_EXE, "--trace", "-f", "Rakefile", *rake_args]
  environment = ENV.to_h.merge(env)
  stdout, stderr, status = Open3.capture3(environment, *command, chdir: SAMPLE_DIR)
  File.write(log_path, <<~LOG)
    COMMAND: #{command.join(" ")}
    CWD: #{SAMPLE_DIR}
    EXTRA_ENV: #{env.inspect}
    EXIT: #{status.exitstatus}

    --- STDOUT ---
    #{stdout}
    --- STDERR ---
    #{stderr}
  LOG
  result = StepResult.new(
    id: step_id,
    args: rake_args,
    env: env,
    exit: status.exitstatus,
    stdout: stdout,
    stderr: stderr,
    log: File.join(".state", "logs", "#{step_id}.log"),
    combined: "#{stdout}\n#{stderr}"
  )
  @steps << result
  puts "  $ rake #{rake_args.join(" ")} -> exit #{status.exitstatus}（日志 #{result.log}）"
  result
end

def trace_execute(result)
  result[:combined].lines.map(&:strip).grep(/\*\* Execute (\S+)/).map { |line| line[/\*\* Execute (\S+)/, 1] }.uniq
end

def trace_not_needed(result)
  result[:combined].lines.map(&:strip).grep(/\*\* Invoke .*not_needed/).map do |line|
    line[/\*\* Invoke (.+?) \(/, 1]
  end.compact.uniq
end

def columns_logged(result)
  result[:combined].lines.map(&:strip).grep(/实际使用输入列：(.+)/).map { |line| line[/实际使用输入列：(.+)/, 1] }
end

def snapshot(phase)
  dir = File.join(SNAP_DIR, phase)
  FileUtils.mkdir_p(dir)
  {
    summary: snapshot_file(SUMMARY_PATH, File.join(dir, "清点汇总.csv")),
    checkpage: snapshot_file(CHECK_PATH, File.join(dir, "原单核对页.md")),
    review: snapshot_file(REVIEW_PATH, File.join(dir, "复核单.txt")),
    csv: snapshot_file(CSV_PATH, File.join(dir, "现场.csv"))
  }
end

def snapshot_file(src, dst)
  if File.file?(src)
    FileUtils.cp(src, dst)
    { path: src.sub(SAMPLE_DIR + "/", ""), digest: Rake::ContentFingerprint.digest_file(src), content: File.read(src, encoding: "UTF-8") }
  else
    { path: src.sub(SAMPLE_DIR + "/", ""), digest: nil, content: nil }
  end
end

def store
  # Fresh instance per inspection: rake runs are separate processes that
  # append records to the same registry file.
  Rake::ContentStore.new(STORE_PATH)
end

def inv_fp
  Rake::ContentFingerprint.for_columns(CSV_PATH, INVENTORY_COLUMNS).digest
end

def review_fp
  Rake::ContentFingerprint.for_columns(CSV_PATH, REVIEW_COLUMNS).digest
end

def set_members
  [{ role: "summary", path: SUMMARY_PATH }, { role: "checkpage", path: CHECK_PATH }]
end

def diff_files(a, b)
  return "（缺少 #{a} 或 #{b}）" unless File.file?(a) && File.file?(b)
  out, _err, status = Open3.capture3("diff", "-u", a, b)
  status.exitstatus == 0 ? "（两份内容一致，无差异）" : out
end

def git_head
  out, _, _ = Open3.capture3("git", "rev-parse", "HEAD", chdir: REPO_ROOT)
  out.strip
end

puts "== GSB1109-PERSONAL-59328 现场 CSV 双工单验收 =="
puts "样本目录：#{SAMPLE_DIR}"
puts "Rake 库：#{LIB_DIR}（rake #{Rake::VERSION}，Ruby #{RUBY_VERSION}）"

# ---------------------------------------------------------------------------
# 0. 重置小样到「初始现场表，两边均未出件」
# ---------------------------------------------------------------------------
puts "\n[阶段0] 重置小样与初始现场表"
FileUtils.rm_rf([OUT_DIR, STATE_DIR, File.join(SAMPLE_DIR, "data"), MT_DIR])
FileUtils.mkdir_p([OUT_DIR, LOG_DIR, SNAP_DIR, File.join(SAMPLE_DIR, "data"), MT_DIR])
File.write(CSV_PATH, CSV_V1)
File.utime(CSV_T0, CSV_T0, CSV_PATH)
File.write(MT_SOURCE, "普通修改时间对照源文件\n初始内容\n")
File.utime(MT_T0, MT_T0, MT_SOURCE)

fp_inv_v1 = inv_fp
fp_rev_v1 = review_fp
puts "  初始清点列指纹 #{fp_inv_v1}"
puts "  初始复核列指纹 #{fp_rev_v1}"

# ---------------------------------------------------------------------------
# 1. 初始签收：两个工单各签出结果（清点组两件 + 整组凭据）
# ---------------------------------------------------------------------------
puts "\n[阶段1] 初始签出：复核 + 清点（两件）"
r0r = run_rake("phase1_review_initial", "review")
check("初始复核退出码为 0", r0r.exit == 0, r0r.stderr[-300..].to_s)
r0i = run_rake("phase1_inventory_initial", "inventory")
check("初始清点退出码为 0", r0i.exit == 0, r0i.stderr[-300..].to_s)

check("初始复核单已生成", File.file?(REVIEW_PATH))
check("初始汇总已生成", File.file?(SUMMARY_PATH))
check("初始核对页已生成", File.file?(CHECK_PATH))
check("初始复核读取列记录为 票号、备注", columns_logged(r0r).any? { |c| c.include?("票号") && c.include?("备注") }, columns_logged(r0r).inspect)
check("初始清点读取列记录为 票号、箱数", columns_logged(r0i).any? { |c| c.include?("票号") && c.include?("箱数") }, columns_logged(r0i).inspect)

snap0 = snapshot("phase1_initial")
@artifacts["phase1_initial"] = snap0
receipts0 = store.receipts_for("inventory")
check("初始整组凭据恰好 1 份", receipts0.size == 1, "receipts=#{receipts0.size}")
check("初始凭据对当前输入与两件有效", store.set_valid?("inventory", fp_inv_v1, set_members))
check("初始凭据成员为 summary+checkpage", receipts0.first["members"].map { |m| m["role"] } == %w[summary checkpage])

# ---------------------------------------------------------------------------
# 2. 只更正备注，并把 CSV mtime 恢复为原文件时间
# ---------------------------------------------------------------------------
puts "\n[阶段2] 只更正备注 + 恢复旧 mtime"
csv_text = File.read(CSV_PATH)
updated = csv_text.sub("Q-008,11,待更正备注,", "Q-008,11,备注已更正（复核确认）,")
check("备注单元格确实被修改", updated != csv_text)
File.write(CSV_PATH, updated)
File.utime(CSV_T0, CSV_T0, CSV_PATH)
check("CSV mtime 已恢复为旧时间", File.mtime(CSV_PATH).to_i == CSV_T0.to_i, File.mtime(CSV_PATH).to_s)

fp_inv_phase2 = inv_fp
fp_rev_phase2 = review_fp
check("备注改动不影响清点列指纹", fp_inv_phase2 == fp_inv_v1)
check("备注改动影响复核列指纹", fp_rev_phase2 != fp_rev_v1)

r2r = run_rake("phase2_review_remark", "review")
check("备注更正后复核退出码为 0", r2r.exit == 0, r2r.stderr[-300..].to_s)
check("复核工单实际重做了复核单", trace_execute(r2r).include?(REVIEW_REL), trace_execute(r2r).inspect)
check("新复核单包含更正后备注", File.read(REVIEW_PATH).include?("备注已更正（复核确认）"))
check("新复核单不再包含旧备注", !File.read(REVIEW_PATH).include?("待更正备注"))

r2i = run_rake("phase2_inventory_remark", "inventory")
check("备注更正后清点入口退出码为 0", r2i.exit == 0, r2i.stderr[-300..].to_s)
exec2i = trace_execute(r2i)
notneeded2i = trace_not_needed(r2i)
check("清点三件均未实际执行（保持原交付）", exec2i.empty?, "executed=#{exec2i.inspect}")
check("清点组判定 not_needed", notneeded2i.include?("inventory"), notneeded2i.inspect)
check("汇总判定 not_needed", notneeded2i.include?(SUMMARY_REL), notneeded2i.inspect)
check("核对页判定 not_needed", notneeded2i.include?(CHECK_REL), notneeded2i.inspect)

snap2 = snapshot("phase2_remark")
@artifacts["phase2_remark"] = snap2
check("汇总内容与初始交付逐字节一致", snap2[:summary][:digest] == snap0[:summary][:digest])
check("核对页内容与初始交付逐字节一致", snap2[:checkpage][:digest] == snap0[:checkpage][:digest])
check("复核单内容已变化", snap2[:review][:digest] != snap0[:review][:digest])
check("整组凭据仍为初始 1 份且有效", store.receipts_for("inventory").size == 1 && store.set_valid?("inventory", fp_inv_v1, set_members))

r2r_again = run_rake("phase2_review_remark_again", "review")
check("复核第二次入口不再重建复核单", trace_not_needed(r2r_again).include?(REVIEW_REL), trace_not_needed(r2r_again).inspect)

# ---------------------------------------------------------------------------
# 3. 换掉两笔重复票号 Q-003 的箱数次序（4 <-> 9）
# ---------------------------------------------------------------------------
puts "\n[阶段3] 交换重复票号 Q-003 两笔的箱数次序"
lines = File.readlines(CSV_PATH, chomp: true)
q3_indexes = lines.each_index.select { |i| lines[i].split(",").first == "Q-003" }
check("恰好找到两笔 Q-003 重复票号", q3_indexes.size == 2, q3_indexes.size.to_s)
ia, ib = q3_indexes
row_a = lines[ia].split(",")
row_b = lines[ib].split(",")
box_index = 1
check("交换前两笔箱数为 4 与 9", row_a[box_index] == "4" && row_b[box_index] == "9", "#{row_a[box_index]}/#{row_b[box_index]}")
row_a[box_index], row_b[box_index] = row_b[box_index], row_a[box_index]
lines[ia] = row_a.join(",")
lines[ib] = row_b.join(",")
File.write(CSV_PATH, lines.join("\n") + "\n")

fp_inv_v2 = inv_fp
check("交换后清点列指纹发生变化", fp_inv_v2 != fp_inv_v1, "#{fp_inv_v1} -> #{fp_inv_v2}")
projection_v2 = Rake::ContentFingerprint.for_columns(CSV_PATH, INVENTORY_COLUMNS)
q3_after = projection_v2.rows.select { |row| row[0] == "Q-003" }
check("投影中 Q-003 次序变为 9 在前、4 在后", q3_after == [["Q-003", "9"], ["Q-003", "4"]], q3_after.inspect)
check("复核列指纹不受箱数交换影响（备注未再变）", review_fp == fp_rev_phase2)

# 3a. 首次新输入入口：汇总换好，核对页报错 -> 没有本次整组凭据
puts "\n[阶段3a] 新输入首次清点：注入核对页故障"
r3f = run_rake("phase3_inventory_fail", "inventory", env: { "GSB_CHECKPAGE_FAIL" => "1" })
check("故障运行退出码非 0", r3f.exit != 0, "exit=#{r3f.exit}")
check("日志包含注入故障信息", r3f[:combined].include?("GSB 注入故障：原单核对页生成失败"))
check("Rake 报告 aborted", r3f[:stderr].include?("rake aborted!"))
exec3f = trace_execute(r3f)
check("汇总 action 已实际执行（汇总已换好）", exec3f.include?(SUMMARY_REL), exec3f.inspect)
check("核对页 action 已进入但失败", exec3f.include?(CHECK_REL), exec3f.inspect)
check("失败运行日志记录了清点实际使用列", columns_logged(r3f).any? { |c| c.include?("票号") && c.include?("箱数") })

snap3f = snapshot("phase3_fail")
@artifacts["phase3_fail"] = snap3f
summary_after_fail = File.read(SUMMARY_PATH)
check("汇总已是交换后的新单（3,Q-003,9 与 4,Q-003,4）",
      summary_after_fail.include?("3,Q-003,9") && summary_after_fail.include?("4,Q-003,4"),
      summary_after_fail.lines.grep(/Q-003/).inspect)
check("核对页仍是交换前旧件（含 | 3 | Q-003 | 4 |）",
      File.read(CHECK_PATH).include?("| 3 | Q-003 | 4 |") && File.read(CHECK_PATH).include?("4 → 9"))
check("失败后整组凭据仍只有初始 1 份（无本次成功凭据）", store.receipts_for("inventory").size == 1)
old_cred = store.set_record("inventory")
check("登记中的整组凭据仍指向旧输入指纹", old_cred["input"]["fingerprint"] == fp_inv_v1)
check("当前新输入与两件状态不满足整组凭据", !store.set_valid?("inventory", fp_inv_v2, set_members))
summary_stamp = store.stamp_for(SUMMARY_REL)
summary_stamp_raw_fp = summary_stamp && summary_stamp["inputs"].first["fingerprint"]
check("汇总内容戳已更新为新指纹", summary_stamp_raw_fp == fp_inv_v2, "#{summary_stamp_raw_fp} vs #{fp_inv_v2}")
check("核对页内容戳仍停在旧指纹（失败未登记）", store.stamp_for(CHECK_REL)["inputs"].first["fingerprint"] == fp_inv_v1)

# 3b. 清除故障后下次入口：两件按实际同一份输入做完并签收
puts "\n[阶段3b] 清除故障，下次入口补完整组"
r3r = run_rake("phase3_inventory_recover", "inventory")
check("恢复运行退出码为 0", r3r.exit == 0, r3r.stderr[-500..].to_s)
exec3r = trace_execute(r3r)
notneeded3r = trace_not_needed(r3r)
check("汇总已正确无需重做（not_needed）", notneeded3r.include?(SUMMARY_REL), "#{notneeded3r.inspect} exec=#{exec3r.inspect}")
check("核对页本次实际重做", exec3r.include?(CHECK_REL), exec3r.inspect)
check("清点组本次执行并登记", exec3r.include?("inventory"), exec3r.inspect)
check("日志出现整组签收 trace", r3r[:combined].include?("** Signed delivery set inventory"))

snap3 = snapshot("phase3_recovered")
@artifacts["phase3_recovered"] = snap3
check("恢复后汇总为新单", File.read(SUMMARY_PATH).include?("3,Q-003,9") && File.read(SUMMARY_PATH).include?("4,Q-003,4"))
check("恢复后核对页为新次序（| 3 | Q-003 | 9 | 与 9 → 4）",
      File.read(CHECK_PATH).include?("| 3 | Q-003 | 9 |") && File.read(CHECK_PATH).include?("9 → 4"))
check("整组凭据变为 2 份", store.receipts_for("inventory").size == 2)
latest = store.receipts_for("inventory").last
check("最新凭据绑定本次新输入指纹", latest["input"]["fingerprint"] == fp_inv_v2)
check("最新凭据两件摘要与磁盘一致",
      latest["members"].all? { |m| Rake::ContentFingerprint.digest_file(File.join(SAMPLE_DIR, m["path"])) == m["digest"] })
check("整组凭据对当前同一份输入与两件有效", store.set_valid?("inventory", fp_inv_v2, set_members))

# ---------------------------------------------------------------------------
# 4. 幂等 + 纯文件时间变化 + 普通 mtime 任务并排
# ---------------------------------------------------------------------------
puts "\n[阶段4] 纯 touch CSV 与 mtime 对照任务"
FileUtils.touch(CSV_PATH)
check("CSV 已被 touch 成新 mtime（内容指纹不变）", inv_fp == fp_inv_v2)
r4t = run_rake("phase4_inventory_touch", "inventory")
check("touch 后清点入口退出码为 0", r4t.exit == 0, r4t.stderr[-300..].to_s)
exec4t = trace_execute(r4t)
check("纯 mtime 变化不触发清点任何执行", exec4t.empty?, exec4t.inspect)
check("纯 mtime 变化后整组凭据仍为 2 份", store.receipts_for("inventory").size == 2)
check("两件内容摘要与恢复后一致",
      Rake::ContentFingerprint.digest_file(SUMMARY_PATH) == snap3[:summary][:digest] &&
      Rake::ContentFingerprint.digest_file(CHECK_PATH) == snap3[:checkpage][:digest])

r4m0 = run_rake("phase4_mtime_first", "mtime_demo")
check("mtime 对照首次构建退出码为 0", r4m0.exit == 0, r4m0.stderr[-300..].to_s)
check("普通 mtime 产物已生成", File.file?(File.join(SAMPLE_DIR, MT_OUTPUT_REL)))
FileUtils.touch(MT_SOURCE)
r4m = run_rake("phase4_mtime_touch", "mtime_demo")
check("mtime 对照 touch 后退出码为 0", r4m.exit == 0, r4m.stderr[-300..].to_s)
check("普通修改时间任务在源文件变新后重建产物", trace_execute(r4m).include?(MT_OUTPUT_REL), trace_execute(r4m).inspect)
check("mtime 对照日志含重建说明", r4m[:combined].include?("[mtime 对照] 普通 FileTask 按 mtime 重建"))

rT = run_rake("tasks_list", "-T")
check("rake -T 退出码为 0", rT.exit == 0, rT.stderr[-300..].to_s)
check("任务列表包含 review/inventory/mtime_demo",
      rT[:stdout].include?("review") && rT[:stdout].include?("inventory") && rT[:stdout].include?("mtime_demo"))

version_out, _v_err, _ = Open3.capture3(RUBY, "-I#{LIB_DIR}", RAKE_EXE, "--version", chdir: SAMPLE_DIR)

# ---------------------------------------------------------------------------
# 5. 结构化证据与验收记录
# ---------------------------------------------------------------------------
puts "\n[记录] 汇总证据并生成 验收记录.md"

evidence = {
  task: "GSB1109-PERSONAL-59328",
  generated_at: Time.now.utc.iso8601,
  environment: {
    ruby: RUBY_VERSION,
    ruby_executable: RUBY,
    rake_version: Rake::VERSION,
    repo_root: REPO_ROOT,
    git_head: git_head,
    sample_dir: SAMPLE_DIR
  },
  columns_contract: {
    shared_source: DATA_CSV,
    review: REVIEW_COLUMNS,
    inventory: INVENTORY_COLUMNS
  },
  fingerprints: {
    inventory_v1: fp_inv_v1,
    review_v1: fp_rev_v1,
    review_after_remark_fix: fp_rev_phase2,
    inventory_after_remark_fix: fp_inv_phase2,
    inventory_after_duplicate_swap: fp_inv_v2
  },
  checks: @checks,
  all_passed: @checks.all? { |c| c[:passed] },
  steps: @steps.map { |step| step.to_h.except(:stdout, :stderr, :combined) },
  trace_summary: @steps.to_h { |s|
    [s[:id], { executed: trace_execute(s), not_needed: trace_not_needed(s), columns_logged: columns_logged(s) }]
  },
  artifacts: @artifacts,
  store_snapshot: store.data,
  diffs: {
    summary_phase1_to_final: diff_files(File.join(SNAP_DIR, "phase1_initial", "清点汇总.csv"), SUMMARY_PATH),
    checkpage_phase1_to_final: diff_files(File.join(SNAP_DIR, "phase1_initial", "原单核对页.md"), CHECK_PATH),
    review_phase1_to_phase2: diff_files(File.join(SNAP_DIR, "phase1_initial", "复核单.txt"), REVIEW_PATH)
  },
  rake_version_output: version_out.strip
}
File.write(File.join(STATE_DIR, "evidence.json"), JSON.pretty_generate(evidence))

def rel(path)
  path.sub(SAMPLE_DIR + "/", "").gsub(SAMPLE_DIR, ".")
end

def fence(lang, content)
  "```#{lang}\n#{content}\n```"
end

md = +""
md << "# 验收记录 · GSB1109-PERSONAL-59328（现场 CSV 双 Rake 工单）\n\n"
md << "- 生成时间(UTC)：#{evidence[:generated_at]}\n"
md << "- 运行环境：Ruby #{RUBY_VERSION}（`#{RUBY}`），Rake #{Rake::VERSION}（工作区源码 `lib/rake`），git `#{git_head}`\n"
md << "- 小样目录：`acceptance/field_delivery/`\n"
md << "- 复现方式：`ruby acceptance/field_delivery/run_acceptance.rb`（会自动重置小样并完整重放）\n"
md << "- 结构化证据：`.state/evidence.json`；逐次完整日志：`.state/logs/`；各阶段件快照：`.state/snapshots/`\n"
md << "- 本机凭据小档：`.state/store.json`（内容戳 + 整组出件凭据 + 运行台账）\n\n"
md << "## 结论\n\n"
md << (evidence[:all_passed] ? "全部 #{@checks.size} 项断言通过：内容判定按具名列与行序/重复生效；备注更正只触发复核；重复票号箱数换序触发清点出新单；故障时无整组凭据，下次入口把两件按同一输入补齐并签收；纯 mtime 变化与单件更新均不能算作新账；普通 mtime FileTask 并排正常。\n\n"
                                 : "存在未通过断言，详见下文与 `.state/evidence.json`。\n\n")
md << "## 验收断言清单（#{@checks.count { |c| c[:passed] }}/#{@checks.size} 通过）\n\n"
@checks.each do |check|
  detail = check[:detail].to_s.gsub(/\s+/, " ").strip
  detail = "#{detail[0, 150]}…" if detail.length > 150
  md << "- #{check[:passed] ? "✅" : "❌"} #{check[:name]}"
  md << "（#{detail}）" if !detail.empty?
  md << "\n"
end
md << "\n## 实际运行过哪项（按 Rake `--trace` 如实提取）\n\n"
md << "| 阶段日志 | 调用 | 退出码 | 实际 Execute 的任务/件 | 判定 not_needed | 日志中声明使用的输入列 |\n"
md << "|---|---|---:|---|---|---|\n"
@steps.each do |step|
  executed = trace_execute(step).map { |t| "`#{t}`" }.join("<br>")
  skipped = trace_not_needed(step).map { |t| "`#{t}`" }.join("<br>")
  cols = columns_logged(step).uniq.map { |c| "`#{c}`" }.join("<br>")
  args = step[:args].map { |a| "`#{a}`" }.join(" ")
  env = step[:env].empty? ? "" : "（env #{step[:env].inspect}）"
  md << "| [#{step[:id]}](#{step[:log]}) | #{args}#{env} | #{step[:exit]} | #{executed.empty? ? "—" : executed} | #{skipped.empty? ? "—" : skipped} | #{cols.empty? ? "—" : cols} |\n"
end
md << "\n完整原始输出见 `acceptance/field_delivery/.state/logs/` 下各日志。\n\n"
md << "## 各工单确实使用的输入列\n\n"
md << "- 共用源表：`#{DATA_CSV}`，表头为 `票号,箱数,备注,库区,清点员`\n"
md << "- 复核工单 `review`（件 `#{REVIEW_REL}`）：只投影具名列 **#{REVIEW_COLUMNS.join("、")}**；`箱数/库区/清点员` 的变化与它无关。\n"
md << "- 清点工单 `inventory`（件 `#{SUMMARY_REL}` 与 `#{CHECK_REL}`）：两件同属一个整组，只投影具名列 **#{INVENTORY_COLUMNS.join("、")}**，共用同一个列投影指纹；`备注/库区/清点员` 的变化不触发清点。\n"
md << "- 投影保留原表实际行序与重复票号的每一次出现；指纹为长度分帧的 SHA-256，交换 Q-003 两笔箱数次序即改变指纹（见下）。\n\n"
md << "| 指纹 | 值 |\n|---|---|\n"
md << "| 清点列（初始） | `#{fp_inv_v1}` |\n"
md << "| 复核列（初始） | `#{fp_rev_v1}` |\n"
md << "| 复核列（备注更正后） | `#{fp_rev_phase2}` |\n"
md << "| 清点列（备注更正后，应与初始相同） | `#{fp_inv_phase2}` |\n"
md << "| 清点列（Q-003 箱数换序后） | `#{fp_inv_v2}` |\n\n"
md << "## 整份出件凭据生命周期（`.state/store.json`）\n\n"
md << "- 初始签收凭据 1 份：绑定清点初始指纹 `#{fp_inv_v1[0, 25]}…`，成员 `summary`、`checkpage` 两件摘要。\n"
md << "- 阶段3a 故障运行（汇总新、核对页报错）后：`receipts` 仍为 1 份；`sets.inventory` 仍指向旧指纹；核对页内容戳停在旧指纹；`set_valid?('inventory', 新指纹, 两件)` 为假——**没有这次的整组成功凭据**。\n"
md << "- 阶段3b 下次入口：汇总因内容戳已新而跳过，核对页按同一新输入重做，组任务成功后登记第 2 份凭据，绑定 `#{fp_inv_v2[0, 25]}…` 与两件新摘要，`set_valid?` 为真。\n"
md << "- 阶段4 纯 `touch` CSV：指纹不变、整组凭据仍 2 份、三件全部 not_needed；只改对一件或文件时间新都不会被当作新账。\n\n"
md << "凭据回执（receipts）：\n\n"
store.receipts_for("inventory").each_with_index do |receipt, index|
  md << "**回执 #{index + 1}** — 登记时间 #{receipt["registered_at"]}\n\n"
  md << "- 输入：`#{receipt["input"]["path"]}` 列 `#{receipt["input"]["columns"].join("、")}` 指纹 `#{receipt["input"]["fingerprint"]}`\n"
  receipt["members"].each do |member|
    md << "- 成员 `#{member["role"]}` `#{member["path"]}` #{member["bytes"]} 字节 `#{member["digest"]}`\n"
  end
  md << "- 凭据哈希：`#{receipt["credential"]}`\n\n"
end
md << "## 生成的两份内容（清点组最终态，Q-003 已换序）\n\n"
md << "### 汇总：`#{SUMMARY_REL}`\n\n"
md << fence("csv", File.read(SUMMARY_PATH))
md << "\n### 原单核对页：`#{CHECK_REL}`\n\n"
md << fence("markdown", File.read(CHECK_PATH))
md << "\n### 复核单（备注更正后）：`#{REVIEW_REL}`\n\n"
md << fence("text", File.read(REVIEW_PATH))
md << "\n## 关键内容差异（初始签收 → 最终）\n\n"
md << "### 清点汇总 diff\n\n"
md << fence("diff", evidence[:diffs][:summary_phase1_to_final])
md << "\n### 原单核对页 diff\n\n"
md << fence("diff", evidence[:diffs][:checkpage_phase1_to_final])
md << "\n### 复核单 diff（备注更正）\n\n"
md << fence("diff", evidence[:diffs][:review_phase1_to_phase2])
md << "\n## 普通修改时间任务并排验证\n\n"
md << "同一 Rakefile 中的 `mtime_demo` 是未使用任何内容判定的普通 `FileTask`：\n\n"
md << fence("text", (trace_execute(@steps.find { |s| s[:id] == "phase4_mtime_touch" }) &&
                     File.read(step_log_path("phase4_mtime_touch"))).to_s.lines.grep(/mtime 对照|Execute mtime_demo|Invoke mtime_demo/).join)
md << "\n- 源文件内容不变、仅 `touch` 变新 mtime 后，普通任务仍按修改时间重建 `#{MT_OUTPUT_REL}`；\n"
md << "- 同一时刻清点组对纯 touch 全部 not_needed。两套判定并排存在、互不影响；普通 `Rake::FileTask` 行为未被修改（新能力以 `ContentFileTask` 子类与 `DeliverySetTask` 形式可选接入）。\n\n"
md << "## 库侧自动化测试\n\n"
md << "- `test/test_rake_content_fingerprint.rb`：具名列投影、行序/重复、引号 CSV、缺列报错。\n"
md << "- `test/test_rake_content_file_task.rb`：内容判定触发/跳过、备注无关变化、mtime touch、输出篡改、失败不记戳、无契约回退 mtime。\n"
md << "- `test/test_rake_delivery_set_task.rb`：整组凭据登记/校验、失败无凭据、下次入口补齐、单件篡改修复、DSL 注册。\n\n"
md << "运行：`bundle exec ruby -Itest test/test_rake_content_fingerprint.rb`（另两个文件同理）。\n"

File.write(File.join(SAMPLE_DIR, "验收记录.md"), md)
puts "\n验收记录已写出：#{File.join(SAMPLE_DIR, "验收记录.md")}"
puts "证据文件：#{File.join(STATE_DIR, "evidence.json")}"

unless evidence[:all_passed]
  warn "存在未通过断言"
  exit 1
end
puts "== 验收场景全部通过 =="
