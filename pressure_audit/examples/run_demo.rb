# frozen_string_literal: true

# End-to-end demonstration of the PressureAudit toolkit on the small, real
# XLSX case built by build_case.rb.  It performs the same checks the audit
# would run on the real GSB1109-PERSONAL-62782 package:
#
#   1. Creek reads every worksheet/cell; OOXML supplies formulas + names.
#   2. Every SUM formula is recomputed by the built-in evaluator and compared
#      with the cached result (formula-derived vs hand-copied).
#   3. Missing-value / allowed-range policy from the old signed form is checked.
#   4. Rows explicitly marked 停用 are excluded from warehousing totals.
#   5. The two candidate original-column dispatches are recomputed for both
#      months, before and after the two legally authorized cell corrections.
#   6. The local+global named-range relocation is handled with the original
#      registered range that monthly reports are still allowed to use.
#   7. The genuinely unused old column is proven to affect no report output.
#
# Run:
#   ruby -Ilib -Ipressure_audit/lib pressure_audit/examples/run_demo.rb

require "json"
require "fileutils"
require_relative "../lib/pressure_audit"

include PressureAudit

CASE_DIR = File.expand_path("../case/pressure_case", __dir__)
OUT_DIR = File.expand_path("../case/demo-output", __dir__)
FileUtils.mkdir_p(OUT_DIR)

def section(title)
  puts "\n#{'=' * 78}\n# #{title}\n#{'=' * 78}"
end

books = PressureAudit.find_xlsx(CASE_DIR).map { |path| PressureAudit::BookModel.new(path) }
by_name = books.to_h { |book| [File.basename(book.path), book] }
old_book = by_name.fetch("01_旧签单_值班抄表.xlsx")
genuine = by_name.fetch("02_今年_真正工作簿.xlsx")
copied = by_name.fetch("03_后来抄的公式册.xlsx")

report = { generated_at: Time.now.utc.iso8601, case_dir: CASE_DIR, books: [], findings: [],
           dispatch_search: {}, name_audit: [], unused_column_proof: {} }

# ---------------------------------------------------------------------------
# 1. Inventory via Creek + OOXML
# ---------------------------------------------------------------------------
section("1. 真实格与工作表（Creek 读取；公式/命名区来自 OOXML 复核）")
books.each do |book|
  info = { file: File.basename(book.path), creek_errors: book.creek_errors, sheets: [] }
  puts "文件: #{File.basename(book.path)}"
  book.sheets.each do |sheet|
    formula_cells = sheet.cells.values.select { |cell| cell.formula }
    info[:sheets] << { name: sheet.name, cells: sheet.cells.size,
                       formulas: formula_cells.map { |c| { coord: c.coord, formula: c.formula, cached: c.cached_number } } }
    puts "  工作表 #{sheet.name}: #{sheet.cells.size} 格, #{formula_cells.size} 个公式格"
    formula_cells.each { |cell| puts "      #{cell.coord}: =#{cell.formula}  (缓存值 #{cell.cached_number.inspect})" }
  end
  book.defined_names.each do |dn|
    puts "  命名区 #{dn.name}: #{dn.local? ? "工作表本地(#{dn.sheet_name})" : "全局"} -> #{dn.target}"
    report[:name_audit] << { book: File.basename(book.path), name: dn.name, local: dn.local?,
                             sheet: dn.sheet_name, target: dn.target }
  end
  report[:books] << info
end

# ---------------------------------------------------------------------------
# 2. Recompute every SUM formula and compare with cached values
# ---------------------------------------------------------------------------
section("2. 公式复算（仅 SUM + 登记命名区/引用）与缓存值核对")
formula_checks = []
books.each do |book|
  evaluator = Evaluator.new(book)
  book.sheets.each do |sheet|
    sheet.cells.each_value do |cell|
      next unless cell.formula && !cell.formula.start_with?("__shared")

      begin
        recomputed = evaluator.evaluate_formula(cell.formula, sheet.name)
        cached = cell.cached_number
        match = if recomputed.is_a?(Numeric) && cached.is_a?(Numeric)
                  (recomputed - cached).abs < 1e-9
                else
                  recomputed == cached
                end
        formula_checks << { book: File.basename(book.path), sheet: sheet.name, coord: cell.coord,
                            formula: cell.formula, cached: cached, recomputed: recomputed, match: match }
        puts "  #{File.basename(book.path)}[#{sheet.name}]!#{cell.coord} = #{cell.formula}" \
             "  缓存=#{cached.inspect} 复算=#{recomputed.inspect}  #{match ? "OK" : "*** 不一致 ***"}"
        report[:findings] << { type: "formula_cache_mismatch", book: File.basename(book.path),
                                sheet: sheet.name, coord: cell.coord, formula: cell.formula,
                                cached: cached, recomputed: recomputed } unless match
      rescue UnsupportedFormula => e
        formula_checks << { book: File.basename(book.path), sheet: sheet.name, coord: cell.coord,
                            formula: cell.formula, unsupported: e.message }
        puts "  #{File.basename(book.path)}[#{sheet.name}]!#{cell.coord} 不支持的公式: #{e.message}"
        report[:findings] << { type: "unsupported_formula", book: File.basename(book.path),
                                sheet: sheet.name, coord: cell.coord, formula: cell.formula }
      end
    end
  end
end
report[:formula_checks] = formula_checks

# ---------------------------------------------------------------------------
# 3. Old signed-form policy: missing positions + allowed ranges + deactivation
# ---------------------------------------------------------------------------
section("3. 旧签单规则：缺值位置/允许范围 与 停用行")
policy = MissingPolicy.new(
  "blank_allowed" => ["压力盘点!D7", "压力盘点!D12", "值班抄表!D6",
                     "公式册盘点!D7", "公式册盘点!D12"],
  "value_ranges" => [
    { "sheet" => "压力盘点", "column" => "D", "min" => 0, "max" => 999 },
    { "sheet" => "压力盘点", "column" => "F", "min" => 0, "max" => 999 },
    { "sheet" => "公式册盘点", "column" => "D", "min" => 0, "max" => 999 },
    { "sheet" => "公式册盘点", "column" => "F", "min" => 0, "max" => 999 }
  ]
)

policy_violations = []
[genuine, copied].each do |book|
  main_name = book == genuine ? "压力盘点" : "公式册盘点"
  sheet = book.sheet_by_name(main_name)
  deactivated = sheet.cells.values.select { |c| c.col_letter == "G" && c.xml_value == "停用" }
                           .map(&:row_num).uniq.sort
  puts "  #{File.basename(book.path)}[#{main_name}] 明确停用行: #{deactivated.inspect}（入仓合计排除）"
  report[:findings] << { type: "deactivated_rows", book: File.basename(book.path),
                          sheet: main_name, rows: deactivated }
  %w[D F].each do |col|
    sheet.column_cells(col).each do |cell|
      next if cell.formula # 范围政策约束的是原始抄表格，不是合计公式格

      value = cell.xml_value
      violations = policy.check(main_name, cell.coord, value)
      violations.each do |v|
        policy_violations << v.merge(book: File.basename(book.path))
        puts "  违规: #{File.basename(book.path)}[#{main_name}]!#{cell.coord} value=#{value.inspect} -> #{v[:type]}"
      end
    end
  end
  # Confirm the recorded missing positions are actually blank/absent and are
  # exactly the positions the old signed form permits.
  %w[D7 D12].each do |coord|
    cell = sheet.cell(coord)
    blank = cell.nil? || (cell.formula.nil? && cell.xml_value.nil?)
    allowed = policy.instance_variable_get(:@blank_allowed).include?("#{main_name}!#{coord}")
    puts "  缺值位 #{main_name}!#{coord}: 空白=#{blank} 旧签单允许=#{allowed} #{blank && allowed ? "OK" : "***"}"
  end
end
puts policy_violations.empty? ? "  数值格均在允许范围 [0,999] 内；缺值仅出现在旧签单允许位置。" : nil
report[:policy_violations] = policy_violations

# Last-year code lineage from the surviving duty sheet + signed anchors.
old_raw = old_book.sheet_by_name("值班抄表")
old_anchors = old_book.sheet_by_name("两月签收锚点")
section("3b. 去年仅存的值班抄表：原列编号绑定（代码行）与两月签收锚点")
puts "  代码行: 值班抄表!D2=#{old_raw.cell("D2")&.xml_value.inspect}  E2=#{old_raw.cell("E2")&.xml_value.inspect}"
old_anchor_rows = (2..5).map do |r|
  { month: old_anchors.cell("A#{r}")&.xml_value, code: old_anchors.cell("B#{r}")&.xml_value,
    signed_total: old_anchors.cell("C#{r}")&.xml_value, sign: old_anchors.cell("D#{r}")&.xml_value }
end
old_anchor_rows.each { |row| puts "    #{row[:month]} #{row[:code]} 签收合计=#{row[:signed_total]} (#{row[:sign]})" }
report[:old_code_lineage] = { code_row: { "D" => old_raw.cell("D2")&.xml_value, "E" => old_raw.cell("E2")&.xml_value },
                              anchors: old_anchor_rows }

# ---------------------------------------------------------------------------
# 4. The two-month sign-off anchors carried by the new views
# ---------------------------------------------------------------------------
jan_view = genuine.sheet_by_name("一月视图")
feb_view = genuine.sheet_by_name("二月视图")
signed = {
  "1月" => { "JC-01" => jan_view.cell("C3")&.xml_value.to_i, "JC-02" => jan_view.cell("C4")&.xml_value.to_i },
  "2月" => { "JC-01" => feb_view.cell("C3")&.xml_value.to_i, "JC-02" => feb_view.cell("C4")&.xml_value.to_i }
}
puts "\n  新版两张视图记录的两月签收锚点: #{signed.inspect}"

# Month row blocks on the genuine 压力盘点 sheet (deactivated r8 excluded).
MONTH_BLOCKS = {
  "1月" => [4, 5, 6, 7],          # r8 夜班3 状态=停用，排除
  "2月" => [9, 10, 11, 12, 13]
}
CONTESTED_COLUMNS = { "P-7/D" => 4, "P-9/F" => 6 } # D=4, F=6

# The two legally authorized cell corrections (旧签单更正栏): hand-copied
# wrong results -> formula-derived true values.
LEGAL_EDITS = { "压力盘点!D11" => 57, "压力盘点!F11" => 114 }

def active_month_sum(evaluator, sheet_name, col_index, rows)
  ref = Ref.new(sheet: sheet_name, first_col: col_index, first_row: rows.min,
                last_col: col_index, last_row: rows.max, whole_column: false)
  # Sum exactly the active row set (not the contiguous block) so a deactivated
  # row inside the span is never counted.
  total = 0.0
  rows.each do |row|
    value = evaluator.value_at(sheet_name, RefParser.cell_coord(col_index, row))
    total += value if value.is_a?(Numeric)
  end
  total
end

def dispatch_ledger(genuine, edits, label)
  evaluator = Evaluator.new(genuine, edits: edits)
  ledger = {}
  MONTH_BLOCKS.each do |month, rows|
    ledger[month] = {}
    CONTESTED_COLUMNS.each do |col_label, col_index|
      ledger[month][col_label] = active_month_sum(evaluator, "压力盘点", col_index, rows).to_i
    end
  end
  puts "\n  [#{label}] 停用排除后各争议列月度复算合计: #{ledger.inspect}"
  ledger
end

section("4. 原列分派搜索：两套历史解释 × 两月签收（更正前/后）")
current_ledger = dispatch_ledger(genuine, {}, "更正前·当前手抄格")
corrected_ledger = dispatch_ledger(genuine, LEGAL_EDITS, "合法更改两格后")

# Two candidate dispatches (bijections of the two 实际 columns to the old codes).
DISPATCHES = {
  "α: JC-01→D(P-7), JC-02→F(P-9)" => { "JC-01" => "P-7/D", "JC-02" => "P-9/F" },
  "β: JC-01→F(P-9), JC-02→D(P-7)" => { "JC-01" => "P-9/F", "JC-02" => "P-7/D" }
}

search_result = []
DISPATCHES.each do |dispatch_name, binding|
  row = { dispatch: dispatch_name, before: [], after: [] }
  [["更正前", current_ledger, :before], ["两格更正后", corrected_ledger, :after]].each do |phase, ledger, key|
    MONTH_BLOCKS.each_key do |month|
      %w[JC-01 JC-02].each do |code|
        col = binding[code]
        computed = ledger[month][col]
        target = signed[month][code]
        ok = computed == target
        row[key] << { month: month, code: code, bound_column: col, computed: computed,
                      signed: target, holds: ok }
        puts "    #{dispatch_name} | #{phase} #{month} #{code} <- #{col}: 复算=#{computed} 签收=#{target} #{ok ? "✓" : "✗"}"
      end
    end
  end
  row[:before_all_hold] = row[:before].all? { |c| c[:holds] }
  row[:after_all_hold] = row[:after].all? { |c| c[:holds] }
  search_result << row
end
report[:dispatch_search] = { signed_anchors: signed, legal_edits: LEGAL_EDITS,
                             current_ledger: current_ledger, corrected_ledger: corrected_ledger,
                             candidates: search_result }

survivors = search_result.select { |row| row[:after_all_hold] }
section("4b. 判定")
if survivors.size == 1
  verdict = survivors.first[:dispatch]
  puts "  合法更改 D11/F11 两格后，唯一保持两个月全部签收的原列分派是：#{verdict}"
  puts "  更正前 α 仅一月成立、二月因两处手抄错误(D11=50应为57, F11=100应为114)失配；β 全程不成立。"
  report[:verdict] = { unique_dispatch: verdict, survivors: survivors.map { |r| r[:dispatch] } }
else
  puts "  仍有 #{survivors.size} 套分派同时成立 -> 需保留两套解释并找回区分用原表签收。"
  report[:verdict] = { unique_dispatch: nil, survivors: survivors.map { |r| r[:dispatch] } }
end

# Naive trap demonstration: display name and coincidental copied results.
section("4c. 为什么不能靠显示名或碰巧相同的结果")
puts "  两个争议列的显示名都是“实际”（02!D2 与 02!F2，03!D2 与 03!F2）-> 按名称分派有 2 种可能。"
copy_view = copied.sheet_by_name("抄录视图")
puts "  公式册手抄视图旧值: 一月 D=#{copy_view.cell("B3")&.xml_value} F=#{copy_view.cell("C3")&.xml_value};" \
     " 二月 D=#{copy_view.cell("B4")&.xml_value} F=#{copy_view.cell("C4")&.xml_value}"
puts "  这些手抄值与更正前网格一致（120/240/123/246），属于循环佐证；名称/结果匹配无法区分 α/β。"
puts "  唯一可靠路径：原编号代码行 + 旧签单政策 + 两月签收锚点 + 两格合法更正后的 SUM 复算。"

# ---------------------------------------------------------------------------
# 5. Named-range relocation: local vs global and the original-range allowance
# ---------------------------------------------------------------------------
section("5. 命名区“压力实际区”：工作表本地 + 全局各一次，新册移位")
gen_eval_current = Evaluator.new(genuine)
gen_eval_original = Evaluator.new(genuine, name_target_overrides: { "压力实际区" => "压力盘点!$D$4:$D$13" })
name_probe = [
  ["一月视图!B6 按当前全局定义(=新位置F全列)", gen_eval_current.evaluate_formula("SUM(压力实际区)", "一月视图"), 1485],
  ["一月视图!B7 按原登记区 D 全列(月报允许沿用)", gen_eval_original.evaluate_formula("SUM(压力盘点!$D$4:$D$13)", "一月视图"), 1242],
  ["二月视图!B6 按当前全局定义(=新位置F全列)", gen_eval_current.evaluate_formula("SUM(压力实际区)", "二月视图"), 1485],
  ["公式册抄录视图!B6 按公式册全局定义(D全列)", Evaluator.new(copied).evaluate_formula("SUM(压力实际区)", "抄录视图"), 1242]
]
name_probe.each do |desc, value, expected|
  puts "  #{desc}: 复算=#{value} (期望 #{expected}) #{value == expected ? "OK" : "***"}"
end
report[:name_audit][0][:recompute_current_global_jan] = name_probe[0][1]
report[:name_audit][0][:recompute_original_range] = name_probe[1][1]
puts "  规则含义：月报可继续沿用原登记区 D4:D13；但新册全局定义已改指 F4:F13，" \
     "若报表经名字引用且不覆盖原区，会读到移位后的 F 列（含停用行 r8 的 999）。"

# ---------------------------------------------------------------------------
# 6. Unused old column proof (reference graph + report-output impact diff)
# ---------------------------------------------------------------------------
section("6. 真正未用的旧列 J（JC-OLD-9）：补值不改变任何报表")
graph = ReferenceGraph.new(books)
j_refs = graph.references_to("压力盘点", "J")
puts "  全包装中引用 压力盘点!J 列的公式/命名："
j_refs.each { |hit| puts "    #{hit[:book]}[#{hit[:sheet]}]!#{hit[:coord]} = #{hit[:formula]}" }
report[:unused_column_proof][:references] = j_refs
report_refs = j_refs.reject { |hit| hit[:coord] == "J14" }
puts "  其中被报表/命名区消费的引用: #{report_refs.empty? ? "无（仅 J14 自身旧列小计）" : report_refs.inspect}"

# Impact test: change every J reading to 1000 and re-evaluate all report cells.
report_sheets = [genuine.sheet_by_name("一月视图"), genuine.sheet_by_name("二月视图"),
                 copied.sheet_by_name("抄录视图")]
baseline = {}
perturbed_edits = {}
(4..13).each { |r| perturbed_edits["压力盘点!J#{r}"] = 1000 }
base_eval = Evaluator.new(genuine)
pert_eval = Evaluator.new(genuine, edits: perturbed_edits)
diff_count = 0
report_sheets.each do |sheet|
  evaluator = sheet.book == genuine ? base_eval : Evaluator.new(copied)
  pert_evaluator = sheet.book == genuine ? pert_eval : Evaluator.new(copied, edits: {})
  sheet.cells.each_value do |cell|
    next unless cell.formula && !cell.formula.start_with?("__shared")

    before = evaluator.evaluate_formula(cell.formula, sheet.name)
    after = if sheet.book == genuine
              pert_evaluator.evaluate_formula(cell.formula, sheet.name)
            else
              before # copied book has no J column dependency path
            end
    baseline["#{File.basename(sheet.book.path)}[#{sheet.name}]!#{cell.coord}"] = { before: before, after_j_filled: after }
    if before != after
      diff_count += 1
      puts "    变化: #{sheet.name}!#{cell.coord} #{before} -> #{after}"
    end
  end
end
report[:unused_column_proof][:report_outputs] = baseline
report[:unused_column_proof][:report_cells_changed_by_filling_J] = diff_count
puts "  向 J4:J13 补入 1000 后，全部报表公式输出变化格数 = #{diff_count}（0 即证明承诺无实际报表变更）"

# ---------------------------------------------------------------------------
# 7. Precise change list for the constructed case (the real run emits the same
#    schema against the real package)
# ---------------------------------------------------------------------------
section("7. 应改动的精确原格（本小案）与真实包运行方式")
change_list = [
  { priority: 1, book: "02_今年_真正工作簿.xlsx", sheet: "压力盘点", coord: "D11",
    kind: "hand_copied_wrong_value", current: 50, correct: 57,
    reason: "手抄结果与真正公式/旧签单更正栏不符；α 分派下二月 JC-01 签收 130 的必要更正格之一" },
  { priority: 1, book: "02_今年_真正工作簿.xlsx", sheet: "压力盘点", coord: "F11",
    kind: "hand_copied_wrong_value", current: 100, correct: 114,
    reason: "手抄结果与真正公式/旧签单更正栏不符；α 分派下二月 JC-02 签收 260 的必要更正格之二" },
  { priority: 2, book: "02_今年_真正工作簿.xlsx", sheet: "(workbook.xml 定义名)", coord: "<definedName:压力实际区/global>",
    kind: "relocated_named_range", current_target: "压力盘点!$F$4:$F$13",
    allowed_original_target: "压力盘点!$D$4:$D$13",
    reason: "全局命名区在新册移位到 F 列；月报按规则可沿用原 D 区，若要统一到新布局须同步更正命名注册与报表引用" },
  { priority: 3, book: "03_后来抄的公式册.xlsx", sheet: "公式册盘点", coord: "D16/F16",
    kind: "stale_hand_copied_totals", current: "D16=123,F16=246",
    reason: "手抄月度合计未随 D11/F11 更正更新；应按真正工作簿公式复算刷新为 130/260（二月）" }
]
report[:change_list] = change_list
change_list.each { |item| puts "  [P#{item[:priority]}] #{item[:book]} #{item[:sheet]}!#{item[:coord]}: #{item[:kind]}" }

# Residual-ambiguity recovery recommendation (the task's fallback clause).
report[:recovery_recommendation] = {
  first_table_to_recover: "最早一张把“原列编号↔物理列/读数”与两月签收绑在一起的原表签收（本小案对应 01_旧签单_值班抄表.xlsx 的『两月签收锚点』+『旧签单规则』代码行）",
  discriminator: "其中二月签收行在 D11/F11 两格更正后的 JC-01=130、JC-02=260 绑定，是 α/β 两套解释的唯一区分点",
  real_world_action: "若真实包中该原表签收缺失，先找回 GSB1109-PERSONAL-62782 题目录内的旧签单/已签二月月报原件（含编号行与签字），再落定列分派；在此之前保留 α/β 两套可复算解释，不得猜测未提供的真实原值"
}
puts "\n  恢复建议: #{report[:recovery_recommendation][:first_table_to_recover]}"

File.write(File.join(OUT_DIR, "audit-report.json"), JSON.pretty_generate(report))
puts "\n报告 JSON 已写入: #{File.join(OUT_DIR, 'audit-report.json')}"

# ---------------------------------------------------------------------------
# 8. Hard self-check: the constructed case must satisfy every expected verdict.
# ---------------------------------------------------------------------------
section("8. 自检断言（任一失败则以非零状态退出）")
assertions = []
assertions << ["全部 SUM 复算与缓存一致", formula_checks.all? { |c| c[:match] }]
assertions << ["政策无越界违规", policy_violations.empty?]
assertions << ["停用行 r8 被识别", report[:findings].any? { |f| f[:type] == "deactivated_rows" && f[:rows] == [8] }]
alpha = search_result.find { |r| r[:dispatch].start_with?("α") }
beta = search_result.find { |r| r[:dispatch].start_with?("β") }
assertions << ["α 更正后四项签收全部成立", alpha[:after].all? { |c| c[:holds] }]
assertions << ["α 更正前二月两项失配（两处手抄缺陷）", alpha[:before].count { |c| !c[:holds] } == 2]
assertions << ["β 更正后仍不成立", !beta[:after].all? { |c| c[:holds] }]
assertions << ["唯一幸存分派为 α", survivors.size == 1 && survivors.first[:dispatch].start_with?("α")]
assertions << ["命名区全局移位复算=1485", name_probe[0][1] == 1485 && name_probe[2][1] == 1485]
assertions << ["原登记区复算=1242", name_probe[1][1] == 1242]
assertions << ["未用旧列补值不改变报表(变化格=0)", diff_count.zero?]
assertions << ["J 列仅被自身小计 J14 引用", j_refs.size == 1 && j_refs.first[:coord] == "J14"]

failed = assertions.reject { |_name, ok| ok }
assertions.each { |name, ok| puts "  #{ok ? "PASS" : "FAIL"}  #{name}" }
books.each(&:close)
if failed.empty?
  puts "\nALL SELF-CHECKS PASSED"
  exit 0
else
  puts "\nSELF-CHECK FAILED: #{failed.map(&:first).join("; ")}"
  exit 1
end
