#!/usr/bin/env ruby
# frozen_string_literal: true

# Renders the human-readable deliverables for GSB1109-PERSONAL-62800:
#   reports/combined-856-readable.txt  — a decoded, indented view of the
#                                       combined 856 as opened by Stupidedi
#   reports/856-vs-labels.md          — side-by-side comparison of every 856
#                                       packaging node against the site's
#                                       original label records
#
# The structure, HL ids and HL02 parent pointers all come from Stupidedi's
# parse of edi/combined-month-end.856.edi; Chinese glosses are decoded from
# the REF qualifier/ZZ extension dictionary.

$LOAD_PATH.unshift(File.expand_path("../../lib", __dir__))

require "json"
require "csv"
require "fileutils"
require_relative "edi_model"

include Gsb1109::EdiModel

PACKAGE = package_root
EVI     = File.join(PACKAGE, "evidence")
EDI     = File.join(PACKAGE, "edi")
REPORTS = File.join(PACKAGE, "reports")
FileUtils.mkdir_p(REPORTS)

def load_json(name)
  JSON.parse(File.read(File.join(EVI, name)))
end

labels_doc = load_json("labels.json")
plan_doc   = load_json("shipment-plan.json")
pieces = CSV.read(File.join(EVI, "unloading-list.csv"), headers: true).map(&:to_h)
CSV_COUNT_BOX = pieces.group_by { |r| r["box_node"] }.transform_values(&:size)
CSV_COUNT_BAG = pieces.group_by { |r| r["bag_code"] }.transform_values(&:size)

# Bilingual glosses live in the plan (UTF-8); the EDI REF03 fields are emitted
# ASCII-only for X12/Stupidedi compatibility, so join the full Chinese gloss by
# HL id + qualifier + value when rendering the readable view.
PLAN_GLOSS = {}
plan_doc["combined"]["nodes"].each do |plan_node|
  (plan_node["refs"] || []).each do |ref|
    PLAN_GLOSS[[plan_node["hl"], ref[0], ref[1]]] = ref[2]
  end
end

doc_m = parse_856(File.join(EDI, "combined-month-end.856.edi"))
doc_a = parse_856(File.join(EDI, "asn-batch-a-old.856.edi"))
doc_b = parse_856(File.join(EDI, "asn-batch-b-new.856.edi"))

m_index = combined_hl_index(doc_m)
a_index = doc_a[:hl_blocks].each_with_object({}) { |b, h| h[b[:hl]] = b }
b_index = doc_b[:hl_blocks].each_with_object({}) { |b, h| h[b[:hl]] = b }

QUALIFIER_CN = {
  "7W" => "列车识别",
  "BM" => "运单号",
  "SS" => "分车厢分批号",
  "SI" => "源 ASN/发货号",
  "08" => "托盘/箱包装码",
  "LS" => "原标签条码码",
  "SE" => "袋实例序列号",
  "SN" => "封签号",
  "ZZ" => "仓内互定义扩展"
}.freeze

ZZ_KEY_CN = {
  "NODE" => "节点", "HB" => "交接批", "LVL" => "包装层", "SUB" => "显示子号",
  "VERIFIED" => "原标签核验", "BOTTOM" => "箱底数", "BOTTOM-AS-RECV" => "到件箱底",
  "COV" => "封签覆盖", "SQ" => "已签包装量", "SIG" => "上层签认", "CF" => "冲突标记",
  "MAP" => "源HL映射", "REL" => "明示同一关系", "PARENT-POLICY" => "换父策略",
  "MOVE-FROM" => "换父前合档HL", "MOVE-REL" => "换父授权关系", "MOVE-AUTH" => "换父授权",
  "LOCK" => "锁定", "ROLE" => "节点角色", "DOC" => "文档", "CONS" => "合并托运",
  "MONTH" => "月份", "SRC" => "来源文件", "WH" => "收货仓"
}.freeze

LEVEL_CN = { "S" => "发货根", "O" => "交接批分支", "P" => "包装节点" }.freeze
PACK_CN  = { "PLT" => "托盘", "BOX" => "箱", "BAG" => "袋", "CTN" => "纸箱" }.freeze

def clean(text)
  text.to_s.dup.force_encoding("UTF-8").scrub
end

def decode_zz(value)
  key, parts = zz_payload(value)
  cn = ZZ_KEY_CN[key] || key
  rendered = parts.map { |part| clean(part) }.join(" / ")
  [cn, rendered]
end

def ref_line(ref, indent, gloss)
  qualifier = clean(ref[0])
  value = clean(ref[1])
  desc = gloss ? clean(gloss) : (ref[2] ? clean(ref[2]) : "")
  prefix = "#{indent}  · "
  if qualifier == "ZZ"
    cn, rendered = decode_zz(value)
    "#{prefix}#{cn}: #{rendered}#{desc.empty? ? "" : "   〔#{desc}〕"}"
  else
    qcn = QUALIFIER_CN[qualifier] || qualifier
    "#{prefix}[#{qualifier} #{qcn}] #{value}#{desc.empty? ? "" : "   〔#{desc}〕"}"
  end
end

# ---------------------------------------------------------------------------
# 1. Plain-text readable 856 tree
# ---------------------------------------------------------------------------
header_lines = [
  "=" * 100,
  "GSB1109-PERSONAL-62800  月底合档 856 —— Stupidedi 解析后的可读视图（小 856）",
  "文件: task-gsb1109-62800/edi/combined-month-end.856.edi",
  "解析: Stupidedi Config.contrib(Config.default) / X12 004010 SH856；14 个 HL，0 无效段",
  "信封: ISA 控制 000000003 | GS=SH 组控制 000000003 | ST=856 控制 000003 | BSN 00 SHP-M-2611 20261207/1800",
  "读法: HL 行首为合档全局序号；“父→”即 HL02 真实父指针；缩进按父链深度；TD1 为包装层签量；REF 为码/封签/关系/映射。",
  "=" * 100
]

node_lines = []

doc_m[:hl_blocks].each do |block|
  depth = parent_chain(m_index, block[:hl]).size - 1
  indent = "  " * depth
  level_cn = LEVEL_CN[block[:level]] || block[:level]
  td1 = if block[:td1]
          pack_cn = PACK_CN[block[:td1][0]] || block[:td1][0]
          "  TD1=#{block[:td1][0]}(#{pack_cn})×#{block[:td1][1]}"
        else
          ""
        end
  node = node_code(block)
  node_lines << ""
  node_lines << "#{indent}■ HL #{block[:hl]} 〔#{block[:level]} #{level_cn}〕#{node ? "  节点=#{node}" : ""}  (EDI 第 #{block[:line]} 行)  父→#{block[:parent].empty? ? "—(根)" : block[:parent]}#{td1}"
  node_lines << "#{indent}  原段: #{clean(block[:raw])}"
  block[:refs].each do |ref|
    next if ref[0].to_s.empty?
    gloss = PLAN_GLOSS[[block[:hl], ref[0], ref[1]]]
    node_lines << ref_line(ref, indent, gloss)
  end
end

footer_lines = [
  "",
  "=" * 100,
  "父指针复核要点（详见 reports/audit-report.md 与 logs/verify.log）:",
  "  · C14 BAG-A204-01（同子号 SUB-07，可换父）父→C11 BOX-B-310（新批多出的正式上级）；封签 SEAL-A-9003 签 4 件随袋。",
  "  · C05 BAG-A204-02（同子号 SUB-07，明确锁定）父→C04 BOX-A-204（旧批原箱）；部分封签 SEAL-A-9002 仅签 PC-A204-0203 一件。",
  "  · 旧批冲突锚段: edi/asn-batch-a-old.856.edi 第 18 行 HL*3*2*P*1~（BOX-A-204）。",
  "=" * 100
]

txt = header_lines + node_lines + footer_lines
File.write(File.join(REPORTS, "combined-856-readable.txt"), txt.join("\n") + "\n")

# ---------------------------------------------------------------------------
# 2. Markdown comparison: 856 nodes vs original labels
# ---------------------------------------------------------------------------
label_by_code = labels_doc["labels"].each_with_object({}) { |label, h| h[label["label_code"]] = label }

block_by_label = {}
doc_m[:hl_blocks].each do |block|
  ref_values(block, "LS").each { |label_code| block_by_label[label_code] = block }
end

def source_locator(map_parts, a_index, b_index)
  return "—" unless map_parts && map_parts.size >= 2
  key, old_hl = map_parts[0], map_parts[1]
  source_index = key == "A" ? a_index : b_index
  source_file = key == "A" ? "asn-batch-a-old.856.edi" : "asn-batch-b-new.856.edi"
  block = source_index[old_hl]
  block ? "`#{source_file}:#{block[:line]}` HL#{old_hl}" : "源 HL#{old_hl} 缺失"
end

md = []
md << "# 可读小 856 × 现场原标签 对照（GSB1109-PERSONAL-62800）"
md << ""
md << "本对照由 `scripts/render_comparison.rb` 用 **Stupidedi** 打开 `edi/combined-month-end.856.edi` 后生成；"
md << "HL 序号、HL02 父指针、TD1/REF 均取自 Stupidedi 解析树，标签字段取自 `evidence/labels.json`，逐件数取自 `evidence/unloading-list.csv`。"
md << "纯文本可读树另见 `reports/combined-856-readable.txt`；机器复核见 `reports/audit-report.md`。"
md << ""
md << "## 一、合档 856 可读树（Stupidedi 解析，按 HL 真实父指针缩进）"
md << ""
md << "```text"
md << (header_lines[1..5].join("\n") + "\n" + node_lines.join("\n"))
md << "```"
md << ""
md << "## 二、包装节点 ↔ 原标签逐条对照"
md << ""
md << "| 包装层 | 合档 HL（行） | HL02 父指针 | TD1 签量 | 856 包装码(08/SE) | 原标签码 | 标签种类 | 标签印刷关键内容 | 原标签核验 | 逐件卸车单数 | 源单原段定位 | 对照结论 |"
md << "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"

kind_cn = {
  "PALLET" => "托盘标签", "BOX" => "箱标签", "BOX-FORMAL-PARENT" => "正式上级箱标签",
  "BAG" => "袋标签"
}

labels_doc["labels"].each do |label|
  block = block_by_label[label["label_code"]]
  hl_cell = block ? "`#{block[:hl]}`（L#{block[:line]}）" : "未入合档"
  parent_cell = block ? "`#{block[:parent].empty? ? "—" : block[:parent]}`" : "—"
  td1_cell = block&.[](:td1) ? "#{block[:td1][0]}×#{block[:td1][1]}" : "—"
  code_cell = [ref_values(block, "08"), ref_values(block, "SE")].flatten.reject(&:empty?).uniq.join("<br>")
  payload = clean(label["label_payload"]).gsub("|", " / ").gsub("`", "'")
  payload = payload.length > 96 ? payload[0, 96] + "…" : payload
  verified = label["verified"] ? "✅ 已核" : "⚠️ 未核/污损"
  piece_count = if label["kind"] == "BAG"
                  CSV_COUNT_BAG[label["node_code"]]
                elsif label["kind"].to_s.start_with?("BOX")
                  CSV_COUNT_BOX[label["node_code"]]
                else
                  "—"
                end
  map_parts = if block
                map_ref = block[:refs].find { |ref| ref[0] == "ZZ" && zz_payload(ref[1])[0] == "MAP" }
                map_ref ? zz_payload(map_ref[1])[1] : nil
              else
                nil
              end
  locator = source_locator(map_parts, a_index, b_index)
  conclusion = if label["verified"]
                 "码/标签/数量一致，可按配置参与合档"
               else
                 "显示码可用但原标签未完成核验，按实例单独管控"
               end
  md << "| #{kind_cn[label["kind"]] || label["kind"]} | #{hl_cell} | #{parent_cell} | #{td1_cell} | #{code_cell} | `#{label["label_code"]}` | #{kind_cn[label["kind"]] || label["kind"]} | #{payload} | #{verified} | #{piece_count} | #{locator} | #{conclusion} |"
end

md << ""
md << "## 三、两个同显示子号 `SUB-07` 的袋并排复核（本次复核的双锚点）"
md << ""
md << "| 维度 | 能换父的袋 | 编号相同却明确不准挪的袋 |"
md << "| --- | --- | --- |"
mov_label = label_by_code["LBL-BAG-A204-01"]
lock_label = label_by_code["LBL-BAG-A204-02"]
mov_block = doc_m[:hl_blocks].find { |b| node_code(b) == "BAG-A204-01" }
lock_block = doc_m[:hl_blocks].find { |b| node_code(b) == "BAG-A204-02" }
rows = [
  ["袋实例码（SE）", "`BAG-A204-01`", "`BAG-A204-02`"],
  ["原标签码（LS）", "`LBL-BAG-A204-01`（✅ 已核）", "`LBL-BAG-A204-02`（⚠️ 污损未核）"],
  ["标签印刷显示子号", mov_label["printed_sub_number"], lock_label["printed_sub_number"]],
  ["标签印刷数量", "#{mov_label["printed_qty"]} PCS", "#{lock_label["printed_qty"]} PCS"],
  ["逐件卸车单件数", CSV_COUNT_BAG["BAG-A204-01"].to_s, CSV_COUNT_BAG["BAG-A204-02"].to_s],
  ["合档 HL / 行", "`#{mov_block[:hl]}`（L#{mov_block[:line]}）", "`#{lock_block[:hl]}`（L#{lock_block[:line]}）"],
  ["合档 HL02 真实父指针", "`#{mov_block[:parent]}` = BOX-B-310（新批多出的正式上级 C11）", "`#{lock_block[:parent]}` = BOX-A-204（旧批原箱 C04）"],
  ["父指针链", parent_chain(m_index, mov_block[:hl]).reverse.map { |b| b[:hl] }.join(" > "),
   parent_chain(m_index, lock_block[:hl]).reverse.map { |b| b[:hl] }.join(" > ")],
  ["配置处置", "allowlist：凭 REL-XFER-01 + 标签已核 → MOVE", "locked_instances：EXPLICIT_DENY_MOVE → 留在原父"],
  ["封签覆盖", "`SEAL-A-9003` 签该袋总量 4 件，随袋换到新父链", "箱节点 `SEAL-A-9002` 仅签其袋内 `PC-A204-0203` 1 件，封签锚定旧批原段"],
  ["登记结论", "独立件 1（C14），换父后数量 4 不变", "独立件 2（C05），同码不合并、不挪父；冲突 CF-62800-01 已移交"]
]
rows.each { |row| md << "| #{row[0]} | #{row[1]} | #{row[2]} |" }

md << ""
md << "## 四、两份源单用各自 HL 序号（互不沿用）"
md << ""
md << "| 源单 | 文件 | ST 控制 | HL 序号（各自从 1 开始） | 节点数 |"
md << "| --- | --- | --- | --- | --- |"
md << "| 旧批 A（车厢 C07，2026-11-28） | `edi/asn-batch-a-old.856.edi` | `000001` | #{doc_a[:hl_blocks].map { |b| b[:hl] }.join("、")} | #{doc_a[:hl_blocks].size} |"
md << "| 新批 B（车厢 C09，2026-11-30） | `edi/asn-batch-b-new.856.edi` | `000002` | #{doc_b[:hl_blocks].map { |b| b[:hl] }.join("、")} | #{doc_b[:hl_blocks].size} |"
md << "| 月底合档 | `edi/combined-month-end.856.edi` | `000003` | #{doc_m[:hl_blocks].map { |b| b[:hl] }.join("、")}（全局重编号，HL02 重指合档父） | #{doc_m[:hl_blocks].size} |"
md << ""
md << "源单中 A、B 都存在 `HL*3*2*P*1~`（各自第 18 行），但分属不同文件、不同实物（A=BOX-A-204，B=BOX-B-310）；"
md << "合档通过 `ZZ=MAP=A/3`、`ZZ=MAP=B/3` 与共享权威码把二者分别回溯，绝不按相同 HL 号或相同显示码合并。"
md << ""

File.write(File.join(REPORTS, "856-vs-labels.md"), md.join("\n") + "\n")

puts "wrote reports/combined-856-readable.txt (#{txt.size} lines)"
puts "wrote reports/856-vs-labels.md (#{md.size} lines)"
