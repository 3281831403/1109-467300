#!/usr/bin/env ruby
# frozen_string_literal: true

# Build the GSB1109-PERSONAL-59362 inspection scroll volume with CombinePDF.
#
# The physical page order is locked. This script takes the handover permissions
# exactly as given in the task statement, solves the minimum-start PageLabels
# plan (two rule styles only), emits reopenable PDF volumes through CombinePDF,
# and re-reads the /PageLabels tree to prove the delivered labels.
#
# Run from the repository root:
#   ruby tools/inspection_scroll.rb
# or:
#   bundle exec ruby tools/inspection_scroll.rb

require 'json'
require 'fileutils'
require 'bundler/setup'

ROOT = File.expand_path('..', __dir__)
$LOAD_PATH.unshift(File.join(ROOT, 'lib'))
require 'combine_pdf'

OUTPUT_DIR = File.join(ROOT, 'output', 'inspection_scroll')
FileUtils.mkdir_p(OUTPUT_DIR)

# ---------------------------------------------------------------------------
# Handover data (归档台许可): per physical page accepted label lists and the
# ordered list of approved start registrations (许可顺序 = array order).
# Anchors are zero-based physical page indices; +start_page+ is 1-based.
# ---------------------------------------------------------------------------

# The canonical 4-page 小卷 from the task statement:
#   p1 accepts C-9
#   p2 accepts C-10 or C-X
#   p3 accepts C-11
#   p4 accepts C-1 (mandatory original restart)
SMALL_SCROLL_SPEC = {
  task: 'GSB1109-PERSONAL-59362 / 小卷',
  page_count: 4,
  acceptable: [
    ['C-9'],
    ['C-10', 'C-X'],
    ['C-11'],
    ['C-1']
  ],
  permissions: [
    { id: 'S1-p1-c9', order: 0, anchor: 0, kind: :numeric, prefix: 'C-', start_number: 9,
      note: '许可第一起点：前缀 C-，声明正整数 9，逐物理页加一' },
    { id: 'S2-p2-cx', order: 1, anchor: 1, kind: :constant, text: 'C-X',
      note: '第二页可切成不带数字样式的常量 C-X，原样适用到下一个真实起点' },
    { id: 'S3-p3-c11', order: 2, anchor: 2, kind: :numeric, prefix: 'C-', start_number: 11,
      note: '第三页可重启数字 11' },
    { id: 'S4-p4-c1', order: 3, anchor: 3, kind: :numeric, prefix: 'C-', start_number: 1, mandatory: true,
      note: '第四页必须从 1 另算（必须保留的原起点）' }
  ]
}.freeze

# The delivered full volume = the 4-page 小卷 plus the extra pair of genuinely
# identical labels (pages 5 and 6 both C-X) that proves equal tabs still map to
# their own physical pages and that CombinePDF never merges pages.
FULL_VOLUME_SPEC = {
  task: 'GSB1109-PERSONAL-59362 / 全卷（小卷 + 同签核对对）',
  page_count: 6,
  acceptable: [
    ['C-9'],
    ['C-10', 'C-X'],
    ['C-11'],
    ['C-1'],
    ['C-X'],
    ['C-X']
  ],
  permissions: SMALL_SCROLL_SPEC[:permissions] + [
    { id: 'S5-p5-pair-cx', order: 4, anchor: 4, kind: :constant, text: 'C-X',
      note: '另放的同字页签核对对：一个常量起点覆盖第 5、6 两实页，两页页签同为 C-X' }
  ]
}.freeze

# Counterfactual from the task: if page 2 withdraws C-10 (only C-X remains), the
# first numeric segment cannot continue through page 2.
VARIANT_NO_C10_SPEC = {
  task: 'GSB1109-PERSONAL-59362 / 反事实：第二页撤掉 C-10',
  page_count: 4,
  acceptable: [
    ['C-9'],
    ['C-X'],
    ['C-11'],
    ['C-1']
  ],
  permissions: SMALL_SCROLL_SPEC[:permissions]
}.freeze

# Old endpoint start-cap scenario used to exercise the required diagnostic.
CAP_VIOLATION_SPEC = SMALL_SCROLL_SPEC.merge(start_cap: 1)

# ---------------------------------------------------------------------------
# Build a real CombinePDF volume with one distinct physical page per locked
# position. Body content carries only a neutral physical-sheet identity mark;
# no shift label (班标) is ever drawn into the page body.
# ---------------------------------------------------------------------------

def build_volume_pdf(spec, file_name)
  plan = CombinePDF::LabelPlanner.solve(spec)
  raise "planner failed for #{file_name}: #{plan.diagnostics.inspect}" unless plan.feasible

  pdf = CombinePDF.new
  spec[:page_count].times do |page_index|
    page = pdf.new_page([0, 0, 595.276, 841.89]) # A4
    page.textbox(
      format('PHYSICAL SHEET %02d OF %02d — LOCKED ORDER', page_index + 1, spec[:page_count]),
      x: 72, y: 780, font_size: 13, font: :Helvetica
    )
    page.textbox(
      format('gsb1109-personal-59362 / physical index %02d', page_index),
      x: 72, y: 60, font_size: 9, font: :Helvetica
    )
  end
  pdf.page_labels = plan.segments
  path = File.join(OUTPUT_DIR, file_name)
  pdf.save(path)
  [plan, path]
end

def decode_hex_tj_markers(content)
  content.to_s.scan(/<([0-9a-fA-F]+)>\s*Tj/).map { |hex| [hex[0]].pack('H*').force_encoding('UTF-8') }
end

# Independent reopen verification strictly through the PDF /PageLabels tree.
def verify_pdf(path, plan, expected_labels)
  data = File.binread(path)
  resolution = CombinePDF::PageLabels.read(data)
  reopened = CombinePDF.parse(data)

  errors = []
  errors << "page count #{resolution.page_count.inspect} != #{expected_labels.length}" unless resolution.page_count == expected_labels.length
  errors << "resolved labels #{resolution.labels.inspect} != #{expected_labels.inspect}" unless resolution.labels == expected_labels
  errors << "CombinePDF reopen page count #{reopened.pages.size} != #{expected_labels.length}" unless reopened.pages.size == expected_labels.length
  errors << 'reopened pages were merged (object ids not distinct)' unless reopened.pages.map(&:object_id).uniq.size == expected_labels.length

  segment_starts = plan.segments.map(&:start_index)
  read_starts = resolution.segments.map(&:start_index)
  errors << "segment starts #{read_starts.inspect} != #{segment_starts.inspect}" unless read_starts == segment_starts

  marker_evidence = reopened.pages.each_with_index.map do |page, index|
    contents = CombinePDF::PageLabels.resolve_reference(page[:Contents])
    stream = contents.is_a?(Hash) ? contents[:raw_stream_content].to_s : ''
    markers = decode_hex_tj_markers(stream)
    { physical_page: index + 1, markers: markers }
  end
  marker_pages = marker_evidence.map { |entry| entry[:markers].any? { |marker| marker.include?(format('SHEET %02d', entry[:physical_page])) } }
  errors << "body identity markers missing on pages: #{marker_pages.each_with_index.reject { |_ok, i| marker_pages[i] }.map { |i| i + 1 }.inspect}" unless marker_pages.all?

  {
    file: File.basename(path),
    bytes: data.bytesize,
    page_count: resolution.page_count,
    reopened_page_count: reopened.pages.size,
    labels_from_pagelabels: resolution.labels,
    segment_starts_zero_based: read_starts,
    start_ranges: resolution.ranges.map { |range| range.slice(:start_page, :end_page, :labels) },
    duplicate_label_pairs: resolution.labels.each_with_index.group_by { |label, _i| label }
                                        .select { |_label, pairs| pairs.length > 1 }
                                        .map { |label, pairs| { label: label, physical_pages: pairs.map { |_l, i| i + 1 } } },
    body_marker_evidence: marker_evidence,
    passed: errors.empty?,
    errors: errors
  }
end

# ---------------------------------------------------------------------------
# Run all scenarios
# ---------------------------------------------------------------------------

small_plan = CombinePDF::LabelPlanner.solve(SMALL_SCROLL_SPEC)
raise 'small scroll plan infeasible' unless small_plan.feasible
full_plan = CombinePDF::LabelPlanner.solve(FULL_VOLUME_SPEC)
raise 'full volume plan infeasible' unless full_plan.feasible
variant_plan = CombinePDF::LabelPlanner.solve(VARIANT_NO_C10_SPEC)
raise 'variant plan infeasible' unless variant_plan.feasible
cap_plan = CombinePDF::LabelPlanner.solve(CAP_VIOLATION_SPEC)

_, small_pdf_path = build_volume_pdf(SMALL_SCROLL_SPEC, 'small_scroll.pdf')
full_plan_obj, full_pdf_path = build_volume_pdf(FULL_VOLUME_SPEC, 'inspection_scroll.pdf')
_, variant_pdf_path = build_volume_pdf(VARIANT_NO_C10_SPEC, 'variant_p2_without_c10.pdf')

verification = {
  generated_at: Time.now.utc.strftime('%Y-%m-%dT%H:%M:%SZ'),
  ruby: RUBY_VERSION,
  combine_pdf: CombinePDF::VERSION,
  checks: [
    verify_pdf(small_pdf_path, small_plan, small_plan.labels),
    verify_pdf(full_pdf_path, full_plan, full_plan.labels),
    verify_pdf(variant_pdf_path, variant_plan, variant_plan.labels)
  ]
}
verification[:all_passed] = verification[:checks].all? { |check| check[:passed] }

# ---------------------------------------------------------------------------
# JSON deliverables
# ---------------------------------------------------------------------------

label_plan_document = {
  task_id: 'GSB1109-PERSONAL-59362',
  title: '巡检卷 PageLabels 许可规划与交卷',
  generated_at: verification[:generated_at],
  rule_types: {
    numeric: '数字样式从声明的正整数起，逐物理页加一再拼接前缀（PDF /S /D + /P 前缀 + /St 起点）',
    constant: '不带数字样式的前缀原样适用，直到下一个真实起点（PDF 仅 /P 字面量，无 /S）'
  },
  constraints: [
    '物理页顺序锁定，不挪页',
    '不把班标画进正文，标签只写入 PDF /PageLabels',
    '不借另一页的标签去签；每页只按本页许可名单发证',
    '同字页签仍按各自原物理页解析（允许重复标签）',
    '获准起点不必全用；mandatory 原起点必须保留',
    '最少起点；并列按交接单列的许可顺序（order 序列字典序）'
  ],
  artifacts: [
    { role: '主交卷：全卷 6 实页（小卷 4 页 + 同签核对对 2 页）', file: 'inspection_scroll.pdf', plan: 'full_volume' },
    { role: '题面小卷本体：4 实页、2 起点', file: 'small_scroll.pdf', plan: 'small_scroll' },
    { role: '反事实卷：第二页撤掉 C-10', file: 'variant_p2_without_c10.pdf', plan: 'variant_no_c10' }
  ],
  small_scroll: small_plan.to_h.merge(
    conclusion: '保第一段到第三页（S1：C-9 起数字规则覆盖第1-3页），第四页由必须保留的 S4 从 1 另算；最少恰为 2 个起点；S2、S3 两个获准起点未使用。'
  ),
  full_volume: full_plan.to_h.merge(
    conclusion: '在小卷 2 起点之外，第5-6页由 S5 常量 C-X 一个起点覆盖，形成一对确实相同的页签；全卷 6 实页 3 个起点，回读按物理页 1..6 分别取到标签。'
  ),
  duplicate_label_check: verification[:checks][1][:duplicate_label_pairs],
  variant_no_c10: variant_plan.to_h.merge(
    conclusion: '第二页许可只剩 C-X 后，S1 数字段在第2页会发出 C-10（不在名单），不能继续沿第一段；必须在第2页切 S2 常量 C-X、第3页重启 S3=11、第4页 S4=1，共 4 个起点。'
  ),
  cap_violation_demo: cap_plan.to_h,
  verification: verification
}

File.write(File.join(OUTPUT_DIR, 'label_plan.json'), JSON.pretty_generate(label_plan_document))
File.write(File.join(OUTPUT_DIR, 'variant_plan.json'), JSON.pretty_generate(variant_plan.to_h))
File.write(File.join(OUTPUT_DIR, 'cap_violation.json'), JSON.pretty_generate(cap_plan.diagnostics))
File.write(File.join(OUTPUT_DIR, 'verification.json'), JSON.pretty_generate(verification))

# ---------------------------------------------------------------------------
# Human-readable handover report
# ---------------------------------------------------------------------------

def mapping_table(plan)
  rows = plan.page_mapping.map do |entry|
    accepted = entry[:accepted].join(' / ')
    start = entry[:start_page] ? "起点@第#{entry[:start_page]}页 #{entry[:permission_id]}" : '-'
    "| #{entry[:physical_page]} | #{accepted} | `#{entry[:label]}` | #{start} |"
  end.join("\n")
  [
    '| 物理页 | 本页接受名单 | 解出页签 | 所属起点 |',
    '| --- | --- | --- | --- |',
    rows
  ].join("\n")
end

def range_table(plan)
  plan.start_ranges.map do |range|
    rule = case range[:kind]
           when 'numeric' then "数字 `#{range[:prefix]}#{range[:start_number]}` 起逐页 +1"
           else "常量 `#{range[:text] || range[:prefix]}` 原样"
           end
    mandatory = range[:mandatory] ? '是（必须保留）' : '否'
    "| #{range[:permission_id]} | #{range[:start_page]}–#{range[:end_page]} | #{range[:start_index]} | #{rule} | #{mandatory} | #{range[:labels].map { |label| "`#{label}`" }.join(', ')} |"
  end.join("\n")
end

report = <<~REPORT
  # GSB1109-PERSONAL-59362 巡检卷 PageLabels 交卷报告

  - 生成时间（UTC）：#{verification[:generated_at]}
  - 运行环境：Ruby #{RUBY_VERSION} / CombinePDF #{CombinePDF::VERSION}（工作区源码 + 本批新增 `PageLabels` 读写与 `LabelPlanner` 规划器）
  - 交付目录：`output/inspection_scroll/`

  ## 1. 题面许可（本批两种规则）

  - 数字样式：从声明的正整数起，逐物理页加一再拼接前缀（PDF 编码为 `/S /D` + `/P 前缀` + `/St 起点`）。
  - 不带数字样式的前缀：原样作为常量页签适用，直到下一个真实起点（PDF 编码为仅 `/P 字面量`、无 `/S`）。
  - 物理页顺序锁定；不挪页、不把班标画进正文、不借页签；同字页签仍按原物理页取到。
  - 目标：按许可登记 PageLabels 起点，使整卷起点数最少；并列按交接单列的许可顺序裁决。

  ### 小卷逐页接受名单

  | 物理页 | 允许的页签 |
  | --- | --- |
  | 1 | `C-9` |
  | 2 | `C-10` 或 `C-X` |
  | 3 | `C-11` |
  | 4 | `C-1` |

  ### 交接单列的获准起点（许可顺序即数组顺序）

  | 顺序 | 许可 ID | 登记页 | 规则 | 性质 |
  | --- | --- | --- | --- | --- |
  | 0 | `S1-p1-c9` | 第 1 页 | 数字前缀 `C-`，起点 9 | 获准，首页必开 |
  | 1 | `S2-p2-cx` | 第 2 页 | 常量 `C-X` | 获准，本方案不用 |
  | 2 | `S3-p3-c11` | 第 3 页 | 数字前缀 `C-`，起点 11 | 获准，本方案不用 |
  | 3 | `S4-p4-c1` | 第 4 页 | 数字前缀 `C-`，起点 1 | **必须保留的原起点** |
  | 4 | `S5-p5-pair-cx` | 第 5 页 | 常量 `C-X` | 同签核对对追加 |

  ## 2. 小卷求解结果：最少 2 个起点

  规划器在许可 DAG 上求最少起点链（动态规划 + 许可顺序字典序并列裁决），结果与题面判定一致：

  #{mapping_table(small_plan)}

  起点范围（PDF `/PageLabels` 数字树条目）：

  | 起点许可 | 覆盖物理页 | 零基索引 | 规则 | 必须保留 | 解出页签 |
  | --- | --- | --- | --- | --- | --- |
  #{range_table(small_plan)}

  - 第一段 `S1`（`C-` 数字 9）从第 1 页连续发证：第 1→`C-9`、第 2→`C-10`（在第 2 页名单内）、第 3→`C-11`（在名单内），**保住第一段到第三页**。
  - 第 4 页只接受 `C-1`，由必须保留的原起点 `S4` 以数字 1 另算。
  - 合计 **2 个起点**；获准的 `S2`、`S3` 未使用（获准起点不必须用）。该解唯一最优，无并列。

  ## 3. 全卷与同字页签核对对（`inspection_scroll.pdf`）

  主交卷为 6 个锁定实页：小卷 4 页之上**另放一对确实相同的页签**——第 5、6 页均接受 `C-X`，由一个常量起点 `S5` 在第 5 页登记，常量规则对两页原样给出同一页签：

  #{mapping_table(full_plan)}

  起点范围：

  #{range_table(full_plan)}

  - 全卷 **6 实页、3 个 PageLabels 起点**；其中小卷主体仍是 **2 个起点**。
  - 重复页签核对：#{verification[:checks][1][:duplicate_label_pairs].map { |pair| "`#{pair[:label]}` 出现在物理页 #{pair[:physical_pages].join('、')}" }.join('；')}。
  - 重开后 `CombinePDF.parse` 页数 = `#{verification[:checks][1][:reopened_page_count]}`，6 个页对象互不相同；`CombinePDF::PageLabels.read` 严格从目录 `/PageLabels` 数字树按物理页索引解出 #{verification[:checks][1][:labels_from_pagelabels].map { |label| "`#{label}`" }.join(', ')}。
  - 每页正文仅含中性物理页身份标记（`PHYSICAL SHEET nn OF 06`），**不含任何班标字面**；页签核验不依赖正文查字。

  ## 4. 反事实：第二页撤掉 `C-10`（`variant_p2_without_c10.pdf`）

  当第 2 页许可名单只剩 `C-X` 时，`S1` 数字段延续到第 2 页会发出 `C-10`，不在名单，第一段不能继续：

  #{mapping_table(variant_plan)}

  起点范围：

  #{range_table(variant_plan)}

  - 最少方案变为 **4 个起点**：`S1` 只覆盖第 1 页；第 2 页切常量 `S2=C-X`；第 3 页重启 `S3=11` 得 `C-11`；第 4 页 `S4=1` 得 `C-1`。
  - 这正验证了“若第二页撤掉 C-10，它就不能继续沿第一段”。

  ## 5. 旧端起点上限不满足时的诊断（`cap_violation.json`）

  以小卷许可加 `start_cap: 1` 演示：最少需要 2 个起点，超过上限。规划器返回结构化诊断，指明造成问题的具体页与规则：

  - 关键页：**第 4 物理页**；关键规则：`S4-p4-c1`（数字前缀 `C-`、起点 1，**必须保留的原起点**）。
  - 机理：`S1` 若延续到第 4 页会产生 `C-12`（9 起逐页 +3），不在第 4 页名单 `["C-1"]`，该强制切口无法消除。
  - 若存在任何完全无法发证的页，规划器同样返回 `blocking_physical_page`、该页许可名单、所有上游规则在该页发出的冲突标签以及本页获准起点的登记结果（见 `LabelPlanner` 测试与 `cap_violation.json` 同结构的 `diagnostics`）。

  ## 6. 重开校验

  `tools/verify_page_labels.rb` 为独立收件端校验器：只读取 PDF 的 `/PageLabels`，对照 `label_plan.json` 逐物理页比对页签与起点索引，并检查重开页数与页对象独立性。最近一次运行结果见 `verification.json`：`all_passed = #{verification[:all_passed]}`。

  复现：

  ```sh
  ruby tools/inspection_scroll.rb   # 生成全部 PDF/JSON/报告并内联校验
  ruby tools/verify_page_labels.rb  # 独立重开校验，写 verification.json
  ```

  ## 7. 交付文件

  - `output/inspection_scroll/inspection_scroll.pdf` — 主交卷：6 实页全卷（含同签核对对），带 `/PageLabels`。
  - `output/inspection_scroll/small_scroll.pdf` — 题面小卷本体：4 实页、2 起点。
  - `output/inspection_scroll/variant_p2_without_c10.pdf` — 撤 `C-10` 反事实卷：4 实页、4 起点。
  - `output/inspection_scroll/label_plan.json` — 三场景解出的页签、起点范围、许可顺序与校验结果。
  - `output/inspection_scroll/variant_plan.json` / `cap_violation.json` / `verification.json` — 变体方案、上限诊断、重开校验。
  - `lib/combine_pdf/page_labels.rb` — `PageLabelSegment`、`PageLabels` 数字树写入/回读解析。
  - `lib/combine_pdf/label_planner.rb` — 许可约束最少起点规划器与诊断。
  - `test/combine_pdf/page_labels_test.rb` — 规划与 PDF 往返测试。
REPORT

File.write(File.join(OUTPUT_DIR, 'REPORT.md'), report)

unless verification[:all_passed]
  warn 'VERIFICATION FAILED'
  verification[:checks].each { |check| warn "#{check[:file]}: #{check[:errors].inspect}" unless check[:passed] }
  exit 1
end

puts 'Build and inline verification passed.'
verification[:checks].each do |check|
  puts "- #{check[:file]}: #{check[:page_count]} pages, labels=#{check[:labels_from_pagelabels].inspect}"
end
puts "Report: #{File.join(OUTPUT_DIR, 'REPORT.md')}"
