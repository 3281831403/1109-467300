#!/usr/bin/env ruby
# frozen_string_literal: true

# GSB1109-PERSONAL-62800 acceptance audit.
#
# Opens the three 856 files with Stupidedi, walks the REAL HL02 parent
# pointers in the combined archive, resolves every seal's signed packaging
# quantity, recomputes box-bottom counts from the piece-by-piece unloading
# list, audits the two SUB-07 anchor bags (one movable, one locked), and
# localizes the unfulfillable pair of upper sign-offs to the OLD batch's
# original segment.
#
# Exit status is 0 when every integrity check passes AND the expected conflict
# is detected with its old-segment locator; otherwise 1.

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
LOGS    = File.join(PACKAGE, "logs")
FileUtils.mkdir_p([REPORTS, LOGS])

$checks = []
def record(id, title, ok, detail = "")
  $checks << { id: id, title: title, ok: !!ok, detail: detail.to_s }
  puts "[#{ok ? "PASS" : "FAIL"}] #{id}  #{title}#{detail.empty? ? "" : " — #{detail}"}"
  ok
end

def load_json(name)
  JSON.parse(File.read(File.join(EVI, name)))
end

labels_doc   = load_json("labels.json")
seals_doc    = load_json("seals.json")
identity_doc = load_json("handover-identity.json")
config_doc   = load_json("outbound-config.json")
signoff_doc  = load_json("signoffs.json")
plan_doc     = load_json("shipment-plan.json")

pieces = CSV.read(File.join(EVI, "unloading-list.csv"), headers: true).map(&:to_h)

# ---------------------------------------------------------------------------
# 1. Open all three 856 files with Stupidedi
# ---------------------------------------------------------------------------
puts "=" * 78
puts "GSB1109-PERSONAL-62800  Stupidedi HL parent-pointer audit"
puts "=" * 78

doc_a = parse_856(File.join(EDI, "asn-batch-a-old.856.edi"))
doc_b = parse_856(File.join(EDI, "asn-batch-b-new.856.edi"))
doc_m = parse_856(File.join(EDI, "combined-month-end.856.edi"))

record("P1", "三份 856 均被 Stupidedi 成功打开且无无效段",
       [doc_a, doc_b, doc_m].all? { |d| !d[:fatal] && d[:invalid_segments].empty? },
       "invalid A=#{doc_a[:invalid_segments].size} B=#{doc_b[:invalid_segments].size} M=#{doc_m[:invalid_segments].size}")

record("P2", "HL 节点数符合计划 (旧批8/新批5/合档14)",
       doc_a[:hl_blocks].size == 8 && doc_b[:hl_blocks].size == 5 && doc_m[:hl_blocks].size == 14,
       "A=#{doc_a[:hl_blocks].size} B=#{doc_b[:hl_blocks].size} M=#{doc_m[:hl_blocks].size}")

def transaction_segment_count(doc)
  segments = doc[:segments]
  st = segments.index { |s| s[:id] == :ST }
  se = segments.index { |s| s[:id] == :SE }
  st && se ? se - st + 1 : nil
end

record("P3", "SE01 段计数与 ST..SE 实际段数一致",
       [doc_a, doc_b, doc_m].all? { |d| d[:se_segment_count] == transaction_segment_count(d) },
       %W[A:#{doc_a[:se_segment_count]}/#{transaction_segment_count(doc_a)}
          B:#{doc_b[:se_segment_count]}/#{transaction_segment_count(doc_b)}
          M:#{doc_m[:se_segment_count]}/#{transaction_segment_count(doc_m)}].join(" "))

a_ids = doc_a[:hl_blocks].map { |b| b[:hl] }
b_ids = doc_b[:hl_blocks].map { |b| b[:hl] }
m_ids = doc_m[:hl_blocks].map { |b| b[:hl] }

record("P4", "两份单用各自独立 HL 序号(均从1起)，合档全局唯一 C01..C14",
       a_ids == %w[1 2 3 4 5 6 7 8] &&
       b_ids == %w[1 2 3 4 5] &&
       m_ids == ("C01".."C14").to_a &&
       m_ids.uniq.size == 14,
       "A=#{a_ids.join(",")} | B=#{b_ids.join(",")} | M=#{m_ids.first}..#{m_ids.last}")

m_index = combined_hl_index(doc_m)
dangling = doc_m[:hl_blocks].reject { |b| b[:parent].empty? || m_index.key?(b[:parent]) }
roots = doc_m[:hl_blocks].select { |b| b[:parent].empty? }
cycle = doc_m[:hl_blocks].any? { |b| parent_chain(m_index, b[:hl]).map { |chain_block| chain_block[:hl] }.size > m_ids.size }

record("P5", "合档 HL02 真实父指针全部可解析且为单根无环树",
       dangling.empty? && roots.size == 1 && roots.first[:hl] == "C01" && !cycle,
       "roots=#{roots.map { |b| b[:hl] }.join(",")} dangling=#{dangling.map { |b| b[:hl] }.join(",")}")

# ---------------------------------------------------------------------------
# Indexes over the site evidence
# ---------------------------------------------------------------------------
box_code_to_node = pieces.each_with_object({}) { |r, h| h[r["box_code"]] = r["box_node"] }
bag_codes        = pieces.map { |r| r["bag_code"] }.uniq
box_nodes        = pieces.map { |r| r["box_node"] }.uniq

csv_box_counts = box_nodes.each_with_object({}) do |node, h|
  h[node] = pieces.count { |r| r["box_node"] == node }
end
csv_bag_counts = bag_codes.each_with_object({}) do |code, h|
  h[code] = pieces.count { |r| r["bag_code"] == code }
end
csv_sub_groups = pieces.group_by { |r| r["sub_number"] }

label_by_code = labels_doc["labels"].each_with_object({}) { |l, h| h[l["label_code"]] = l }
seal_by_id    = seals_doc["seals"].each_with_object({}) { |s, h| h[s["seal_id"]] = s }

def canonical_identity(code, box_code_to_node)
  box_code_to_node[code] || code
end

def block_identity(block, box_code_to_node)
  node = node_code(block)
  canonical_identity(node, box_code_to_node)
end

# Stable identity codes carried by an HL block (standard REF qualifiers plus
# the NODE=/HB= ZZ extensions). Two MAP-linked blocks must share at least
# one of these physical/batch codes; display sub-numbers are deliberately
# excluded because they are the duplicate-code trap.
def block_codes(block)
  codes = []
  %w[08 SE LS SI SS BM 7W SN].each do |qualifier|
    codes.concat(ref_values(block, qualifier))
  end
  block[:refs].each do |ref|
    next unless ref[0] == "ZZ"
    key, parts = zz_payload(ref[1])
    codes << parts[0].to_s if %w[NODE HB].include?(key)
  end
  codes.reject(&:empty?).uniq
end

def zz(block, key)
  block[:refs].each do |ref|
    next unless ref[0] == "ZZ"
    k, parts = zz_payload(ref[1])
    return parts if k == key
  end
  nil
end

def zz_value(block, key)
  parts = zz(block, key)
  parts ? parts[0] : nil
end

# ---------------------------------------------------------------------------
# 2. Threading: every physical code and every source HL mapping reaches combined
# ---------------------------------------------------------------------------
combined_package_values = doc_m[:hl_blocks].flat_map { |b| b[:refs].select { |r| %w[08 SE LS SN].include?(r[0]) }.map { |r| r[1] } }

missing_box_codes = box_code_to_node.keys.reject { |code| combined_package_values.include?(code) }
missing_bag_codes = bag_codes.reject { |code| combined_package_values.include?(code) }

record("T1", "三个箱码均进入合档 856",
       missing_box_codes.empty?, "missing=#{missing_box_codes.join(",") || "无"}")
record("T2", "六个袋实例码均进入合档 856",
       missing_bag_codes.empty?, "missing=#{missing_bag_codes.join(",") || "无"}")

map_failures = []
doc_by_key = { "A" => doc_a, "B" => doc_b }
doc_file_by_key = { "A" => "edi/asn-batch-a-old.856.edi", "B" => "edi/asn-batch-b-new.856.edi" }
doc_index_by_key = { "A" => doc_a[:hl_blocks].each_with_object({}) { |b, h| h[b[:hl]] = b },
                     "B" => doc_b[:hl_blocks].each_with_object({}) { |b, h| h[b[:hl]] = b } }

doc_m[:hl_blocks].each do |block|
  map_parts = zz(block, "MAP")
  next unless map_parts
  dockey, old_hl = map_parts[0], map_parts[1]
  source_block = doc_index_by_key[dockey]&.[](old_hl)
  unless source_block
    map_failures << "#{block[:hl]} MAP=#{dockey}/#{old_hl} 源段缺失"
    next
  end
  shared = block_codes(block) & block_codes(source_block)
  map_failures << "#{block[:hl]} MAP=#{dockey}/#{old_hl} 无共享权威码" if shared.empty?
end

record("T3", "合档每条 MAP 回溯到两份源单的原 HL 且共享托盘/箱/袋/标签/交接批权威码",
       map_failures.empty?, map_failures.empty? ? "13 条 MAP 全部可回溯且身份码一致（显示子号不参与身份）" : map_failures.join("; "))

rel_ids = identity_doc["relations"].map { |r| r["rel_id"] }
combined_zz_values = doc_m[:hl_blocks].flat_map { |b| ref_values(b, "ZZ") }
missing_rels = rel_ids.reject { |rid| combined_zz_values.any? { |v| v.include?(rid) } }
record("T4", "现场明示同一关系均在合档中以 ZZ/REL 留痕",
       missing_rels.empty?, "relations=#{rel_ids.join(",")} missing=#{missing_rels.join(",") || "无"}")

# ---------------------------------------------------------------------------
# 3. Box-bottom numbers reconciled with the piece-by-piece unloading list
# ---------------------------------------------------------------------------
box_checks = []
box_nodes.each do |node|
  box_code = box_code_to_node.invert[node]
  batch_key = node.start_with?("BOX-A") ? "A" : "B"
  source_doc = doc_by_key[batch_key]
  source_block = source_doc[:hl_blocks].find do |b|
    ref_values(b, "08").include?(box_code)
  end
  source_td1_qty = source_block&.dig(:td1, 1)&.to_i
  label = labels_doc["labels"].find { |l| l["node_code"] == node && l["kind"].to_s.start_with?("BOX") }
  csv_qty = csv_box_counts[node]
  label_qty = label&.dig("printed_bottom_qty")
  box_checks << { node: node, box_code: box_code, csv: csv_qty, source_td1: source_td1_qty, label: label_qty }
end

bx_bad = box_checks.reject { |c| c[:csv] == c[:source_td1] && c[:csv] == c[:label] }
record("B1", "箱底数字三方同算：逐件卸车单=源856 TD1=原标签箱底数",
       bx_bad.empty?, box_checks.map { |c| "#{c[:node]} CSV#{c[:csv]}/TD1#{c[:source_td1]}/标签#{c[:label]}" }.join(" ; "))

bag_td1_failures = []
[doc_a, doc_b, doc_m].each do |doc|
  doc[:hl_blocks].each do |b|
    next unless b[:td1] && b[:td1][0] == "BAG"
    code = ref_map(b)["SE"] || node_code(b)
    expected = csv_bag_counts[code]
    next if expected.nil?
    bag_td1_failures << "#{doc[:relative_path]} #{b[:hl]} #{code} TD1=#{b[:td1][1]} CSV=#{expected}" if b[:td1][1].to_i != expected
  end
end
record("B2", "每个袋节点 TD1 袋量与逐件卸车单按袋汇总一致",
       bag_td1_failures.empty?, bag_td1_failures.empty? ? "全部袋节点一致" : bag_td1_failures.join("; "))

# Move-adjusted box roll-up through the combined REAL parent pointers.
children_map = doc_m[:hl_blocks].each_with_object(Hash.new { |h, k| h[k] = [] }) do |b, h|
  h[b[:parent]] << b[:hl] unless b[:parent].empty?
end

def descendant_blocks(index, children_map, hl_id)
  result = []
  stack = children_map[hl_id].dup
  until stack.empty?
    current = stack.shift
    block = index[current]
    next unless block
    result << block
    stack.concat(children_map[current])
  end
  result
end

rollups = []
%w[C04 C06 C11].each do |box_hl|
  box_block = m_index[box_hl]
  node = node_code(box_block)
  subtree_bags = descendant_blocks(m_index, children_map, box_hl).select { |b| b[:td1] && b[:td1][0] == "BAG" }
  subtree_pieces = subtree_bags.sum { |b| b[:td1][1].to_i }
  moved_out = doc_m[:hl_blocks].select do |b|
    zz_value(b, "PARENT-POLICY") == "MOVED-FORMAL" && zz_value(b, "MOVE-FROM") == box_hl
  end
  moved_out_pieces = moved_out.sum { |b| b[:td1]&.[](1).to_i }
  moved_in = doc_m[:hl_blocks].select do |b|
    zz_value(b, "PARENT-POLICY") == "MOVED-FORMAL" && b[:parent] == box_hl
  end
  bottom_ref = zz_value(box_block, "BOTTOM-AS-RECV") || zz_value(box_block, "BOTTOM")
  rollups << {
    box_hl: box_hl, node: node, td1_bottom: box_block[:td1]&.[](1).to_i,
    bottom_ref: bottom_ref&.to_i, csv: csv_box_counts[node],
    subtree_pieces: subtree_pieces, subtree_bags: subtree_bags.map { |b| "#{node_code(b)}=#{b[:td1][1]}" },
    moved_out_pieces: moved_out_pieces, moved_out: moved_out.map { |b| node_code(b) },
    moved_in_pieces: moved_in.sum { |b| b[:td1]&.[](1).to_i },
    moved_in: moved_in.map { |b| node_code(b) }
  }
end

c04 = rollups.find { |r| r[:box_hl] == "C04" }
c06 = rollups.find { |r| r[:box_hl] == "C06" }
c11 = rollups.find { |r| r[:box_hl] == "C11" }

record("B3", "换父调整后原箱 C04(BOX-A-204) 到件箱底 = 合档子树6 + 授权移出4 = 卸车单10",
       c04[:subtree_pieces] == 6 && c04[:moved_out_pieces] == 4 &&
       c04[:subtree_pieces] + c04[:moved_out_pieces] == c04[:csv] && c04[:csv] == 10 &&
       c04[:td1_bottom] == 10,
       "子树袋=#{c04[:subtree_bags].join("+")} 移出=#{c04[:moved_out].join(",")}(#{c04[:moved_out_pieces]}) CSV=#{c04[:csv]}")

record("B4", "未换父箱 C06(BOX-A-205) 子树 5+3=8 与箱底/卸车单一致",
       c06[:subtree_pieces] == 8 && c06[:csv] == 8 && c06[:td1_bottom] == 8 && c06[:moved_out_pieces] == 0,
       "子树袋=#{c06[:subtree_bags].join("+")}")

record("B5", "新正式父 C11(BOX-B-310) 原生 3+2=5 与箱底/卸车单一致；另接纳授权换父袋4(合并视图9)",
       c11[:subtree_pieces] == 9 && c11[:moved_in_pieces] == 4 && c11[:csv] == 5 &&
       c11[:td1_bottom] == 5 && c11[:bottom_ref] == 5,
       "当前子树=#{c11[:subtree_bags].join("+")}；原生箱底仍=#{c11[:csv]}，换入=#{c11[:moved_in].join(",")}")

# ---------------------------------------------------------------------------
# 4. Seal ledger: resolve each signed quantity by following HL parent pointers
# ---------------------------------------------------------------------------
puts "-" * 78
puts "Seal ledger (resolved through the combined HL parent pointers)"
puts "-" * 78

seal_rows = []
seal_check_failures = []

seals_doc["seals"].each do |seal|
  block = doc_m[:hl_blocks].find { |b| ref_values(b, "SN").include?(seal["seal_id"]) }
  unless block
    seal_check_failures << "#{seal["seal_id"]}: 合档中找不到 SN 引用"
    next
  end

  cov = zz(block, "COV")
  sq_edi = zz_value(block, "SQ")&.to_i
  chain = parent_chain(m_index, block[:hl]).reverse
  chain_text = chain.map { |b| "#{b[:hl]}[#{b[:level]}]#{node_code(b) || ""}#{b[:td1] ? "(TD1#{b[:td1][0]}*#{b[:td1][1]})" : ""}" }.join(" > ")

  if seal["scope"] == "NODE_TOTAL"
    attached_rows = if seal["attached_node"].start_with?("BAG-")
                     pieces.select { |r| r["bag_code"] == seal["attached_node"] }
                   else
                     pieces.select { |r| r["box_node"] == seal["attached_node"] }
                   end
    recomputed = attached_rows.size
    cov_ok = cov && cov[0] == "TOTAL"
  else
    covered = seal["covered_piece_ids"]
    recomputed = covered.size
    missing_pieces = covered.reject { |pid| pieces.any? { |r| r["piece_id"] == pid } }
    cov_ok = cov && cov[0] == "PIECE" && covered.all? { |pid| cov.include?(pid) } && missing_pieces.empty?
    anchor_row = pieces.find { |r| r["piece_id"] == covered.first }
    seal_check_failures << "#{seal["seal_id"]}: 覆盖件不属于挂载箱 #{seal["attached_node"]}" if anchor_row && anchor_row["box_node"] != seal["attached_node"]
  end

  qty_ok = sq_edi == seal["signed_qty"] && sq_edi == recomputed
  seal_check_failures << "#{seal["seal_id"]}: EDI SQ=#{sq_edi} 签认=#{seal["signed_qty"]} 复算=#{recomputed} cov=#{cov.inspect}" unless qty_ok && cov_ok

  seal_rows << {
    seal_id: seal["seal_id"], node: seal["attached_node"], scope: seal["scope"],
    block_hl: block[:hl], line: block[:line], edi_sq: sq_edi, signed: seal["signed_qty"],
    recomputed: recomputed, chain: chain_text, qty_ok: qty_ok && cov_ok,
    note: seal["note"]
  }

  puts format("  %-12s @HL %-4s L%-3d %-10s scope=%-10s EDI_SQ=%-2d signed=%-2d recompute=%-2d %s",
              seal["seal_id"], block[:hl], block[:line], seal["attached_node"],
              seal["scope"], sq_edi, seal["signed_qty"], recomputed,
              qty_ok && cov_ok ? "OK" : "MISMATCH")
  puts "      parent chain: #{chain_text}"
end

record("S1", "四条封签在合档中的 SQ/COV 与封签记录、逐件单复算完全一致",
       seal_check_failures.empty?, seal_check_failures.empty? ? "9001=8(箱总量) 9002=1(箱内单件) 9003=4(袋总量/已换父) 9101=5(新正式箱总量)" : seal_check_failures.join("; "))

s9003 = seal_rows.find { |r| r[:seal_id] == "SEAL-A-9003" }
s9002 = seal_rows.find { |r| r[:seal_id] == "SEAL-A-9002" }
record("S2", "换父袋封签 SEAL-A-9003(4件) 沿真实父指针落在新正式父 C11(BOX-B-310) 链下",
       s9003 && s9003[:block_hl] == "C14" && m_index["C14"][:parent] == "C11" &&
       s9003[:chain].include?("C11[P]BOX-B-310"),
       s9003 ? s9003[:chain] : "missing")

record("S3", "部分封签 SEAL-A-9002 只签 1 件，未被外推为箱底 10；覆盖件在锁定袋 C05 下且仍属原箱 C04",
       s9002 && s9002[:edi_sq] == 1 && m_index["C04"][:td1][1].to_i == 10 &&
       m_index["C05"][:parent] == "C04" &&
       pieces.find { |r| r["piece_id"] == "PC-A204-0203" }&.[]("bag_code") == "BAG-A204-02",
       "封签块=C04(箱TD1=10) SQ=1；覆盖件 PC-A204-0203 ∈ C05(BAG-A204-02) → 父 C04")

# ---------------------------------------------------------------------------
# 5. The two SUB-07 anchor bags: one movable, one explicitly locked
# ---------------------------------------------------------------------------
movable = config_doc["move_allowlist"].first
locked  = config_doc["locked_instances"].first

mov_block = doc_m[:hl_blocks].find { |b| node_code(b) == movable["node_code"] }
lock_block = doc_m[:hl_blocks].find { |b| node_code(b) == locked["node_code"] }
target_block = doc_m[:hl_blocks].find { |b| node_code(b) == movable["to_parent_node"] }

mov_ok = mov_block && mov_block[:hl] == "C14" &&
         mov_block[:parent] == movable["to_combined_hl"] &&
         mov_block[:parent] == target_block[:hl] &&
         zz_value(mov_block, "PARENT-POLICY") == "MOVED-FORMAL" &&
         zz_value(mov_block, "MOVE-FROM") == "C04" &&
         zz_value(mov_block, "MOVE-REL") == movable["authorization_rel"] &&
         zz_value(mov_block, "SUB") == "SUB-07" &&
         zz_value(mov_block, "VERIFIED") == "1" &&
         mov_block[:td1][1].to_i == movable["piece_count"] &&
         label_by_code["LBL-BAG-A204-01"]["verified"] == true
record("M1", "能换父的袋 BAG-A204-01：合档 HL=C14 真实父指针→C11(BOX-B-310)，授权/标签/封签随袋齐备",
       mov_ok,
       mov_block ? "C14 parent=#{mov_block[:parent]} policy=#{zz_value(mov_block, "PARENT-POLICY")} rel=#{zz_value(mov_block, "MOVE-REL")}" : "节点缺失")

lock_chain_ids = lock_block ? parent_chain(m_index, lock_block[:hl]).map { |chain_block| chain_block[:hl] } : []
lock_ok = lock_block && lock_block[:hl] == locked["combined_hl"] &&
          lock_block[:parent] == locked["must_remain_parent_combined_hl"] &&
          lock_block[:parent] == "C04" &&
          !lock_chain_ids.include?("C11") &&
          zz_value(lock_block, "PARENT-POLICY") == "LOCK-ORIGINAL" &&
          zz_value(lock_block, "SUB") == "SUB-07" &&
          zz_value(lock_block, "VERIFIED") == "0" &&
          lock_block[:td1][1].to_i == locked["piece_count"] &&
          label_by_code["LBL-BAG-A204-02"]["verified"] == false
record("M2", "同编号却明确不准挪的袋 BAG-A204-02：合档 HL=C05 父指针仍=C04(BOX-A-204)，不在 C11 链下",
       lock_ok,
       lock_block ? "C05 parent=#{lock_block[:parent]} chain=#{lock_chain_ids.reverse.join(">")} policy=#{zz_value(lock_block, "PARENT-POLICY")}" : "节点缺失")

# Duplicate display code must never collapse two independent registrations.
sub07_csv = csv_sub_groups["SUB-07"]
sub07_bags = sub07_csv.map { |r| r["bag_code"] }.uniq.sort
sub07_edi_blocks = doc_m[:hl_blocks].select { |b| zz_value(b, "SUB") == "SUB-07" }
sub07_edi_instances = sub07_edi_blocks.map { |b| ref_map(b)["SE"] }.sort
naive_merged_qty = sub07_csv.size
registry_ok = sub07_bags == %w[BAG-A204-01 BAG-A204-02] &&
              sub07_edi_blocks.map { |b| b[:hl] }.sort == %w[C05 C14] &&
              sub07_edi_instances == %w[BAG-A204-01 BAG-A204-02] &&
              sub07_csv.group_by { |r| r["bag_code"] }.transform_values(&:size) ==
                { "BAG-A204-01" => 4, "BAG-A204-02" => 6 } &&
              label_by_code["LBL-BAG-A204-01"]["label_code"] != label_by_code["LBL-BAG-A204-02"]["label_code"]
record("M3", "同显示子号 SUB-07 的两袋按袋实例独立登记(4+6=10)，未因显示码相同合并为共用件",
       registry_ok,
       "EDI 两个独立 HL=#{sub07_edi_blocks.map { |b| "#{b[:hl]}:#{ref_map(b)["SE"]}" }.join(" , ")}；" \
       "若按显示码粗暴合并只会得到一条 SUB-07=#{naive_merged_qty} 件的共用记录(已被本复核否决)")

# Cross-branch isolation: only the sanctioned bag crosses A->B branch.
branch_of = {}
doc_m[:hl_blocks].each do |b|
  chain_ids = parent_chain(m_index, b[:hl]).map { |chain_block| chain_block[:hl] }
  branch_of[b[:hl]] = chain_ids.include?("C02") ? "A" : chain_ids.include?("C09") ? "B" : "ROOT"
end
cross_failures = []
doc_m[:hl_blocks].each do |b|
  map_parts = zz(b, "MAP")
  next unless map_parts
  dockey = map_parts[0]
  branch = branch_of[b[:hl]]
  next if dockey == branch
  allowed_cross = b[:hl] == "C14" && dockey == "A" && branch == "B" &&
                  zz_value(b, "PARENT-POLICY") == "MOVED-FORMAL"
  cross_failures << "#{b[:hl]} MAP=#{dockey} 现处 #{branch} 分支且无授权" unless allowed_cross
end
record("M4", "跨批分支仅 C14(BAG-A204-01) 凭 REL-XFER-01 从旧批 A 进入新批 B 正式父，其余节点不串支",
       cross_failures.empty?, cross_failures.empty? ? "跨支节点仅 C14" : cross_failures.join("; "))

# ---------------------------------------------------------------------------
# 6. Conflict between the two upper sign-offs, localized at the OLD segment
# ---------------------------------------------------------------------------
expected_conflict = signoff_doc["expected_conflict"]
new_demand = signoff_doc["signoffs"].find { |s| s["signoff_id"] == "SIG-NEW-B" }["parent_demands"].first
old_keep   = signoff_doc["signoffs"].find { |s| s["signoff_id"] == "SIG-OLD-A" }["parent_demands"].first

matching_instances = pieces.select { |r| r["sub_number"] == new_demand["match_value"] }
                          .map { |r| r["bag_code"] }.uniq
locked_codes = config_doc["locked_instances"].map { |l| l["node_code"] }
collision_code = matching_instances.find { |code| locked_codes.include?(code) }

# Stupidedi-derived old-batch locator (primary, as required by the task).
old_anchor_hl = expected_conflict["old_segment_locator_primary"]["hl_id"]
old_anchor_block = doc_a[:hl_blocks].find { |b| b[:hl] == old_anchor_hl }
old_raw_on_disk = File.readlines(File.join(EDI, "asn-batch-a-old.856.edi"))[old_anchor_block[:line] - 1].chomp
old_locator_ok = old_anchor_block &&
                 old_anchor_block[:line] == 18 &&
                 old_anchor_block[:raw] == "HL*3*2*P*1~" &&
                 old_raw_on_disk == "HL*3*2*P*1~" &&
                 ref_values(old_anchor_block, "ZZ").any? { |v| v.include?("SIG=SIG-OLD-A") } &&
                 ref_values(old_anchor_block, "ZZ").any? { |v| v.include?("CF=CF-62800-01") } &&
                 ref_values(old_anchor_block, "SN").include?("SEAL-A-9002")

new_anchor_hl = expected_conflict["new_segment_locator_secondary"]["hl_id"]
new_anchor_block = doc_b[:hl_blocks].find { |b| b[:hl] == new_anchor_hl }
new_locator_ok = new_anchor_block &&
                 new_anchor_block[:line] == 18 &&
                 new_anchor_block[:raw] == "HL*3*2*P*1~" &&
                 ref_values(new_anchor_block, "ZZ").any? { |v| v.include?("SIG=SIG-NEW-B") }

conflict_detected = collision_code == "BAG-A204-02" &&
                     matching_instances.sort == %w[BAG-A204-01 BAG-A204-02] &&
                     old_keep["action"] == "KEEP_UNDER_ORIGINAL_PARENT" &&
                     new_demand["action"] == "MOVE_ALL_MATCHING_TO_FORMAL_PARENT"

record("C1", "冲突可复现：SIG-NEW-B 按显示码 SUB-07 要求移动两袋，与 SIG-OLD-A/配置锁定在 BAG-A204-02 上互斥",
       conflict_detected,
       "新签认匹配实例=#{matching_instances.sort.join(",")}；碰撞袋=#{collision_code}")

record("C2", "冲突按旧批原段定位：asn-batch-a-old.856.edi:18 由 Stupidedi 解析位置与原文双重确认",
       old_locator_ok,
       old_anchor_block ? "#{doc_a[:relative_path]}:#{old_anchor_block[:line]} #{old_anchor_block[:raw]}（挂 SIG-OLD-A / CF-62800-01 / SEAL-A-9002）" : "旧批锚段未找到")

record("C3", "新批侧锚段同样定位：asn-batch-b-new.856.edi:18 HL*3*2*P*1~（挂 SIG-NEW-B）",
       new_locator_ok,
       new_anchor_block ? "#{doc_b[:relative_path]}:#{new_anchor_block[:line]} #{new_anchor_block[:raw]}" : "新批锚段未找到")

cf_markers = doc_m[:hl_blocks].select { |b| ref_values(b, "ZZ").any? { |v| v.include?("CF=CF-62800-01") } }.map { |b| b[:hl] }.sort
record("C4", "合档以 CF=CF-62800-01 在 C04/C05/C11 标记冲突，且按配置执行 M1/M2 的分化父指针",
       cf_markers == %w[C04 C05 C11] && mov_ok && lock_ok,
       "冲突标记 HL=#{cf_markers.join(",")}")

# ---------------------------------------------------------------------------
# 6. Machine-readable result + Markdown reports
# ---------------------------------------------------------------------------
passed = $checks.count { |c| c[:ok] }
failed = $checks.count { |c| !c[:ok] }

audit_result = {
  generated_at: Time.now.iso8601,
  task: "GSB1109-PERSONAL-62800",
  tool: "Stupidedi #{Stupidedi::VERSION rescue "unknown"} (Config.contrib default, X12 004010 SH856)",
  files: {
    old_batch_a: "edi/asn-batch-a-old.856.edi",
    new_batch_b: "edi/asn-batch-b-new.856.edi",
    combined: "edi/combined-month-end.856.edi"
  },
  summary: { checks_total: $checks.size, passed: passed, failed: failed, expected_conflicts: 1 },
  checks: $checks,
  seal_ledger: seal_rows,
  box_rollups: rollups,
  conflict: {
    id: expected_conflict["conflict_id"],
    title: expected_conflict["title"],
    collision_node: collision_code,
    old_segment: {
      file: "edi/asn-batch-a-old.856.edi",
      line: old_anchor_block&.[](:line),
      segment: old_anchor_block&.[](:raw),
      hl_id: old_anchor_hl
    },
    new_segment: {
      file: "edi/asn-batch-b-new.856.edi",
      line: new_anchor_block&.[](:line),
      segment: new_anchor_block&.[](:raw),
      hl_id: new_anchor_hl
    },
    resolution: expected_conflict["resolution_in_combined_856"]
  }
}
File.write(File.join(LOGS, "audit-result.json"), JSON.pretty_generate(audit_result))

def md_escape(text)
  text.to_s.gsub("|", "\\|")
end

audit_md = []
audit_md << "# GSB1109-PERSONAL-62800 856 合档复核报告（Stupidedi 实跑）"
audit_md << ""
audit_md << "- 生成时间：#{Time.now.iso8601}"
audit_md << "- 解析工具：Stupidedi（`Config.contrib(Config.default)`，X12 004010 `SH*856` 文法）"
audit_md << "- 合档：`task-gsb1109-62800/edi/combined-month-end.856.edi`（14 个 HL，0 无效段）"
audit_md << "- 检查结果：**#{passed}/#{$checks.size} 通过**，失败 #{failed}；预期冲突 1 起已按旧批原段定位（见 `reports/conflict-report.md`）"
audit_md << ""
audit_md << "## 检查项"
audit_md << ""
audit_md << "| ID | 检查内容 | 结果 | 证据 |"
audit_md << "| --- | --- | --- | --- |"
$checks.each do |c|
  audit_md << "| #{c[:id]} | #{md_escape(c[:title])} | #{c[:ok] ? "✅ PASS" : "❌ FAIL"} | #{md_escape(c[:detail])} |"
end
audit_md << ""
audit_md << "## 每条已签包装量（沿合档 HL 真实父指针）"
audit_md << ""
audit_md << "| 封签 | 挂载节点 | 合档HL/行 | 覆盖方式 | EDI SQ | 签认量 | 逐件复算 | 父指针链（根→节点） |"
audit_md << "| --- | --- | --- | --- | --- | --- | --- | --- |"
seal_rows.each do |r|
  scope_cn = r[:scope] == "NODE_TOTAL" ? "节点总量" : "箱内指定件"
  audit_md << "| #{r[:seal_id]} | #{r[:node]} | #{r[:block_hl]}:#{r[:line]} | #{scope_cn} | #{r[:edi_sq]} | #{r[:signed]} | #{r[:recomputed]} | #{md_escape(r[:chain])} |"
end
audit_md << ""
audit_md << "## 箱底数字与逐件卸车单同算"
audit_md << ""
audit_md << "| 箱节点 | 箱码 | 卸车单件数 | 源856 TD1 | 原标签箱底 | 合档TD1 | 合档当前子树 | 授权移出/换入 |"
audit_md << "| --- | --- | --- | --- | --- | --- | --- | --- |"
box_checks.each do |c|
  r = rollups.find { |x| x[:node] == c[:node] }
  move = if r && r[:moved_out_pieces].positive?
           "移出 #{r[:moved_out].join(",")}(#{r[:moved_out_pieces]})"
         elsif r && r[:moved_in_pieces].positive?
           "换入 #{r[:moved_in].join(",")}(#{r[:moved_in_pieces]})"
         else
           "—"
         end
  audit_md << "| #{c[:node]} | #{c[:box_code]} | #{c[:csv]} | #{c[:source_td1]} | #{c[:label]} | #{r&.[](:td1_bottom)} | #{r&.[](:subtree_pieces)}（#{md_escape((r&.[](:subtree_bags) || []).join("+"))}） | #{move} |"
end
audit_md << ""
audit_md << "## 双袋复核（同一显示子号 SUB-07）"
audit_md << ""
audit_md << "- 能换父的袋：`BAG-A204-01`（原标签 `LBL-BAG-A204-01` 已核，4 件，封签 `SEAL-A-9003`）→ 合档 `C14`，HL02 真实父指针 = `C11`（新批多出的正式上级 `BOX-B-310`），凭 `REL-XFER-01` 与出库配置 allowlist 换父；封签 4 件沿新父链复核无误。"
audit_md << "- 编号相同却明确不准挪的袋：`BAG-A204-02`（原标签未核，6 件，同子号 `SUB-07`，部分封签 `SEAL-A-9002` 覆盖其袋内 `PC-A204-0203`）→ 合档 `C05`，HL02 仍 = `C04`（原箱 `BOX-A-204`），配置 `locked_instances` 显式拒绝换父，且不在 `C11` 父链下。"
audit_md << "- 两个同码袋在合档中是 `C14`/`C05` 两个独立 HL、两个袋实例码、两套件号集合（4+6=10），未登记为共用。"
audit_md << ""
File.write(File.join(REPORTS, "audit-report.md"), audit_md.join("\n") + "\n")

# ---- conflict report (hand-over artifact) ----
cr = []
cr << "# 冲突移交单 CF-62800-01：两张上层签认不能同时兑现"
cr << ""
cr << "- 任务：GSB1109-PERSONAL-62800（同一列车 G1109 分车厢两次接卸的月底 856 合档）"
cr << "- 冲突编号：#{expected_conflict["conflict_id"]}"
cr << "- 冲突标题：#{expected_conflict["title"]}"
cr << "- 碰撞实物：袋 `#{collision_code}`（显示子号 `#{new_demand["match_value"]}`）"
cr << ""
cr << "## 旧批原段定位（主定位，Stupidedi 解析位置 + 原文行双重确认）"
cr << ""
cr << "| 项 | 值 |"
cr << "| --- | --- |"
cr << "| 文件 | `task-gsb1109-62800/#{doc_a[:relative_path]}` |"
cr << "| 行号 | #{old_anchor_block&.[](:line)} |"
cr << "| 原段 | `#{old_anchor_block&.[](:raw)}` |"
cr << "| HL 要素 | HL01=#{old_anchor_block[:hl]}（本批序号） HL02=#{old_anchor_block[:parent]}（父=托盘 PAL-A-01 的 HL2） HL03=P（包装层/箱） HL04=1（有下属） |"
cr << "| 同段挂载 | `REF*SN*SEAL-A-9002`、`REF*ZZ*SIG=SIG-OLD-A`、`REF*ZZ*CF=CF-62800-01`、`TD1*BOX*10` |"
cr << ""
cr << "该段即旧批 856 中箱 `BOX-A-204`（箱码 `BX-A204-7710`，箱底 10 件）的原始 HL 段；旧批上层签认 `SIG-OLD-A` 签在该节点，要求同子号两袋为两次独立件、`BAG-A204-02` 维持原父，并确认 `SEAL-A-9002` 仅签箱内 `PC-A204-0203` 一件。"
cr << ""
cr << "## 新批侧对应段（次定位）"
cr << ""
cr << "| 项 | 值 |"
cr << "| --- | --- |"
cr << "| 文件 | `task-gsb1109-62800/#{doc_b[:relative_path]}` |"
cr << "| 行号 | #{new_anchor_block&.[](:line)} |"
cr << "| 原段 | `#{new_anchor_block&.[](:raw)}` |"
cr << "| 挂载 | `REF*ZZ*SIG=SIG-NEW-B`、`REF*SN*SEAL-B-9101`、`TD1*BOX*5`（新批多出的正式上级箱 `BOX-B-310`） |"
cr << ""
cr << "## 为什么不能同时兑现"
cr << ""
cr << "- `SIG-NEW-B`（#{signoff_doc["signoffs"][1]["signed_at"]}，#{signoff_doc["signoffs"][1]["signer"]}）按**显示子号** `SUB-07` 签发 `MOVE_ALL_MATCHING_TO_FORMAL_PARENT → BOX-B-310`；逐件卸车单中 `SUB-07` 实际对应两个独立袋：`BAG-A204-01`（4 件，标签已核）与 `BAG-A204-02`（6 件，标签未核，含部分封签件 `PC-A204-0203`）。"
cr << "- `SIG-OLD-A`（#{signoff_doc["signoffs"][0]["signed_at"]}，#{signoff_doc["signoffs"][0]["signer"]}）与 `evidence/outbound-config.json` 的 `locked_instances` 要求 `BAG-A204-02` 的 HL 父指针保持在旧批原箱 `BOX-A-204`（合档 `C04`）之下。"
cr << "- 一个 HL 节点只能有一个 HL02 父指针：若满足新签认把 `BAG-A204-02` 改挂 `BOX-B-310`（合档 `C11`），就会把部分封签 `SEAL-A-9002` 实际覆盖的 `PC-A204-0203` 随袋换到另一箱，违反“封签实际覆盖的货不能被顺手换到另一箱”，并使旧批箱底 10 件账失真；若满足旧签认，则新签认“把 SUB-07 两袋归到同一正式箱”无法对第二袋兑现。"
cr << ""
cr << "## 合档已采取的可执行处置（不静默消解冲突）"
cr << ""
cr << "- 按 `outbound-config.json` 层规则与明示同一关系 `REL-XFER-01`：`BAG-A204-01` 换父至 `C11`（`BOX-B-310`），其封签 `SEAL-A-9003` 的 4 件随袋走，Stupidedi 沿新父指针复核通过。"
cr << "- `BAG-A204-02` 锁定在 `C04`（`BOX-A-204`）原父下，`SEAL-A-9002` 仍只签 `PC-A204-0203` 1 件；旧批箱底按“当前子树 6 + 授权移出 4 = 10”与逐件卸车单同算闭合。"
cr << "- 合档在 `C04`、`C05`、`C11` 三处写入 `REF*ZZ*CF=CF-62800-01` 标记；本移交单与 `logs/audit-result.json` 记录完整定位，需业务/签认双方对 `BAG-A204-02` 的最终归属重新签认后才能关闭该冲突。"
cr << ""
File.write(File.join(REPORTS, "conflict-report.md"), cr.join("\n") + "\n")

puts "=" * 78
puts "AUDIT SUMMARY: #{passed}/#{$checks.size} checks passed, #{failed} failed; conflict CF-62800-01 located at " \
     "#{doc_a[:relative_path]}:#{old_anchor_block&.[](:line)}"
puts "reports/audit-report.md, reports/conflict-report.md, logs/audit-result.json written"
puts "=" * 78

exit(failed.zero? ? 0 : 1)
