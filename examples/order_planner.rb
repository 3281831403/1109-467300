# frozen_string_literal: true

require_relative "../lib/zip_kit"

# 打包前的成员顺序规划示例（GSB1109-PERSONAL-59349）。
#
# 场景：工单顺序为 报告 A、一件本身超过 4 GiB 的原镜像、报告 B；两份报告的
# 原始数据都很短。旧归档终端认得 ZIP64 卷尾，但只肯读仍用普通 32 位字段的
# 中央目录项。下面用“模拟写数”让尺寸越过真实 4 GiB 界（不准备巨文件），
# 并在最后用真实的小 ZIP 核对 SizeEstimator 口径的总字节数。

def section(title)
  puts
  puts "=" * 78
  puts title
  puts "=" * 78
end

def check(condition, message)
  raise "核对失败：#{message}" unless condition

  puts "  ✓ #{message}"
end

GIB = 1024**3
IMAGE_SIZE = 4 * GIB + 1 # 严格大于 4 GiB，也大于 ZipKit 的 0xFFFFFFFF 切换界

# 工单原件顺序（数组顺序即工单顺序，同字节时按它定序）。
work_order_members = [
  { name: "report-a.txt", uncompressed_size: 12, compressed_size: 12, method: :stored },
  { name: "original-image.img", uncompressed_size: IMAGE_SIZE, compressed_size: IMAGE_SIZE, method: :stored },
  { name: "report-b.txt", uncompressed_size: 14, compressed_size: 20,
    use_data_descriptor: true, method: :deflated }
]

section "例一：两份报告都允许排在镜像之前 —— 旧终端应能开"

plan_free = ZipKit::OrderPlanner.plan(
  members: work_order_members,
  constraints: [],
  must_open: %w[report-a.txt report-b.txt]
)

puts plan_free.render
check(plan_free.feasible?, "存在合法顺序，且两份受限报告的中央目录都是 ZIP32 普通字段")
check(plan_free.recommended_order == %w[report-a.txt report-b.txt original-image.img],
  "字节最少的顺序把 A、B 都放到镜像之前：#{plan_free.recommended_order.inspect}")

# 与既有 ZipKit::SizeEstimator 口径逐字节对账（同一顺序、同一组尺寸/描述符约定）。
estimator_total = ZipKit::SizeEstimator.estimate do |estimator|
  plan_free.selected.order.each do |member|
    if member.stored?
      estimator.add_stored_entry(filename: member.name,
        size: member.uncompressed_size, use_data_descriptor: member.use_data_descriptor)
    else
      estimator.add_deflated_entry(filename: member.name,
        uncompressed_size: member.uncompressed_size,
        compressed_size: member.compressed_size,
        use_data_descriptor: member.use_data_descriptor)
    end
  end
end
check(estimator_total == plan_free.total_bytes,
  "规划器总量 #{plan_free.total_bytes} 与 ZipKit::SizeEstimator 同口径结果 #{estimator_total} 完全一致")

work_order_candidate = plan_free.evaluations.find do |evaluation|
  evaluation.order_names == %w[report-a.txt original-image.img report-b.txt]
end
b_in_work_order = work_order_candidate.report_for("report-b.txt")
puts
puts "对照：若死守工单原件顺序 [A, 镜像, B]，B 的本地头偏移被镜像推到 " \
     "#{b_in_work_order.local_header_offset}，中央目录被迫使用 ZIP64（CD 记录 " \
     "#{b_in_work_order.central_header_bytes} 字节，而排在镜像前只有 " \
     "#{plan_free.selected.report_for("report-b.txt").central_header_bytes} 字节）。"

section "例二：工单要求镜像必须先于报告 B —— 应拒这种出件"

plan_locked = ZipKit::OrderPlanner.plan(
  members: work_order_members,
  constraints: [{ before: "original-image.img", after: "report-b.txt" }],
  must_open: %w[report-a.txt report-b.txt]
)

puts plan_locked.render
check(!plan_locked.feasible?, "带“镜像先于 B”约束时无解，规划器拒绝出件")
check(plan_locked.diagnosis.kind == :predecessor_offset_overflow,
  "无解原因定位为“必须先放的镜像把 B 推过偏移限”，而不是 B 自身超范围")
pushed = plan_locked.diagnosis.details[:pushed].first
check(pushed[:name] == "report-b.txt" && pushed[:excess_over_limit] == 79,
  "B 自身只有 14/20 字节；最早可能偏移 #{pushed[:earliest_offset]} 比 " \
  "0xFFFFFFFF 限多 #{pushed[:excess_over_limit]} 字节")
check(plan_locked.best_effort.report_for("report-b.txt").central_format == :zip64,
  "最佳尽力顺序里 B 的真实中央目录字段确为 ZIP64（旧终端读不了）")

section "界面对照：一个不受限小件放在边界大成员的前/后，目录项字节与总量差异"

small_note = { name: "note.txt", uncompressed_size: 7, compressed_size: 7, method: :stored }
boundary_big = { name: "big-at-boundary.bin", uncompressed_size: 0xFFFFFFFF + 1,
  compressed_size: 0xFFFFFFFF + 1, method: :stored }

placed_before = ZipKit::OrderPlanner.evaluate([small_note, boundary_big])
placed_after = ZipKit::OrderPlanner.evaluate([boundary_big, small_note])
note_before = placed_before.report_for("note.txt")
note_after = placed_after.report_for("note.txt")

puts "小件在前：note.txt central=#{note_before.central_format}，中央目录项 " \
     "#{note_before.central_header_bytes} B，本地头偏移 #{note_before.local_header_offset}，" \
     "卷尾=#{placed_before.tail_report.format}，整卷 #{placed_before.total_bytes} B"
puts "小件在后：note.txt central=#{note_after.central_format}，中央目录项 " \
     "#{note_after.central_header_bytes} B（含 32 B 的 0x0001 ZIP64 extra），" \
     "本地头偏移 #{note_after.local_header_offset}，卷尾=#{placed_after.tail_report.format}，" \
     "整卷 #{placed_after.total_bytes} B"
cd_delta = note_after.central_header_bytes - note_before.central_header_bytes
total_delta = placed_after.total_bytes - placed_before.total_bytes
check(cd_delta == 32 && total_delta == 32,
  "换位只让该小件的中央目录项多 32 B（ZIP64 extra），整卷总量差异也是 #{total_delta} B")

section "真实小材料落 ZIP 后比对（不准备巨文件）"

require "tempfile"
require "zlib"

real_members = [
  { name: "reports/report-a.txt", body: "报告 A 的短原文。" * 3, method: :stored, descriptor: false },
  { name: "data/note.bin", body: "可压缩的重复内容 " * 20, method: :deflated, descriptor: false },
  { name: "notes/descriptor.txt", body: "带描述符的短报告。", method: :stored, descriptor: true }
]

deflater = Zlib::Deflate.new(Zlib::DEFAULT_COMPRESSION, -Zlib::MAX_WBITS)
compressed_note = deflater.deflate(real_members[1][:body]) + deflater.finish

planner_members = [
  { name: real_members[0][:name], uncompressed_size: real_members[0][:body].bytesize,
    compressed_size: real_members[0][:body].bytesize, method: :stored, use_data_descriptor: false },
  { name: real_members[1][:name], uncompressed_size: real_members[1][:body].bytesize,
    compressed_size: compressed_note.bytesize, method: :deflated, use_data_descriptor: false },
  { name: real_members[2][:name], uncompressed_size: real_members[2][:body].bytesize,
    compressed_size: real_members[2][:body].bytesize, method: :stored, use_data_descriptor: true }
]
small_plan = ZipKit::OrderPlanner.plan(members: planner_members,
  must_open: planner_members.map { |member| member[:name] })

tempfile = Tempfile.new(["zipkit-order-plan-real", ".zip"])
tempfile.binmode
begin
  ZipKit::Streamer.open(tempfile) do |zip|
    first = real_members[0]
    zip.add_stored_entry(filename: first[:name], size: first[:body].bytesize,
      crc32: Zlib.crc32(first[:body]))
    zip << first[:body]

    second = real_members[1]
    zip.add_deflated_entry(filename: second[:name], compressed_size: compressed_note.bytesize,
      uncompressed_size: second[:body].bytesize, crc32: Zlib.crc32(second[:body]))
    zip << compressed_note

    third = real_members[2]
    zip.write_stored_file(third[:name]) { |sink| sink << third[:body] }
  end
  tempfile.close

  real_size = File.size(tempfile.path)
  check(real_size == small_plan.total_bytes,
    "真实写出的小 ZIP 为 #{real_size} B，规划器按 SizeEstimator 口径预测 #{small_plan.total_bytes} B")

  inspection = ZipKit::OrderPlanner.inspect_archive_file(tempfile.path)
  check(inspection[:tail].format == :zip32 && inspection[:entries].all? { |record| record[:zip64_extra].nil? },
    "回读真实 ZIP：卷尾与三个单件中央目录全部为 ZIP32 普通字段")
  puts "  真实文件路径：#{tempfile.path}（脚本结束后删除）"
ensure
  tempfile.close!
end

section "全部核对通过"
puts "结论：顺序规划器按 ZipKit 真实落字节口径枚举合法顺序，取总字节最少者（同字节按工单顺序），"
puts "并能明确区分“某件自身超范围”与“必须先放的其它文件把受限件推过偏移限”。"
