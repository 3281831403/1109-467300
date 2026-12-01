#!/usr/bin/env ruby
# encoding: utf-8
# frozen_string_literal: true

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__))

require "csv"
require "digest"
require "fileutils"
require "tmpdir"

module GsbAcceptance
  @checks = 0
  @failures = []

  def self.check(condition, label)
    @checks += 1
    if condition
      puts "  PASS  #{label}"
    else
      @failures << label
      puts "  FAIL  #{label}"
    end
  end

  def self.section(title)
    puts "\n#{title}"
    puts "-" * title.length
  end

  def self.summary
    puts "\n共执行 #{@checks} 项检查，失败 #{@failures.size} 项。"
    @failures.each { |label| puts "  - #{label}" }
    @failures.empty?
  end
end

HEADER = %w[流水 原件号 户名 金额].freeze

def bad_string
  "坏账#{[0xD800].pack("U")}尾"
end

def serial_values(snapshot)
  snapshot.rows.map { |row| row[0] }
end

def utf16le_binary(text)
  text.encode(CSV::Ledger::ENCODING).b
end

class TwoPartyBarrier
  def initialize(party_count)
    @party_count = party_count
    @mutex = Mutex.new
    @condition = ConditionVariable.new
    @arrived = 0
  end

  def wait
    @mutex.synchronize do
      @arrived += 1
      if @arrived >= @party_count
        @condition.broadcast
      else
        @condition.wait(@mutex)
      end
    end
  end
end

def scenario_preamble
  GsbAcceptance.section("准备：先写表头和一个有效包（v1 已签版）")
  root = Dir.mktmpdir("gsb-ledger-pre-")
  store = CSV::Ledger::Store.new(root)
  receipt = store.bootstrap!(
    HEADER,
    [["ORIG-INIT", "收旧账总卷", "100.00"]],
    original_no: "ORIG-INIT"
  )
  console = CSV::Ledger::Console.new(root)
  snapshot = console.latest

  GsbAcceptance.check(receipt.version == 1 && receipt.range_label == "1-1",
                       "第一个有效包经转换器填流水 1 并盖章为 v1")
  GsbAcceptance.check(snapshot.header == HEADER, "卷首表头为 #{HEADER.inspect}")
  GsbAcceptance.check(serial_values(snapshot) == ["1"], "v1 实际数据行编号只有流水 1")
  bytes = store.volume_bytes
  GsbAcceptance.check(bytes.start_with?(CSV::Ledger::BOM_BYTES),
                       "文件以 UTF-16LE BOM（FF FE）开头")
  GsbAcceptance.check(CSV::Ledger.bom_marker_count(bytes) == 1,
                       "全卷有且仅有最前面的一次 BOM")
  FileUtils.rm_rf(root)
end

def scenario_one
  GsbAcceptance.section("场景一：甲乙同时按 v1 准备；甲第二条编码失败，乙紧邻原卷发布")
  root = Dir.mktmpdir("gsb-ledger-s1-")
  store = CSV::Ledger::Store.new(root)
  store.bootstrap!(HEADER, [["ORIG-INIT-1", "东街老店", "100.00"]],
                   original_no: "ORIG-INIT-1")
  console = CSV::Ledger::Console.new(root)

  writer_jia = CSV::Ledger::Writer.new("甲", store)
  writer_yi = CSV::Ledger::Writer.new("乙", store)

  correction_jia = CSV::Ledger::Correction.new(
    original_no: "ORIG-JIA-1",
    records: [
      ["ORIG-JIA-1", "甲的第一笔旧账", "200.00"],
      ["ORIG-JIA-1", bad_string, "300.00"]
    ]
  )
  correction_yi = CSV::Ledger::Correction.new(
    original_no: "ORIG-YI-1",
    records: [
      ["ORIG-YI-1", "乙的第一笔旧账", "210.00"],
      ["ORIG-YI-1", "乙的第二笔旧账", "220.00"]
    ]
  )

  barrier = TwoPartyBarrier.new(2)
  jia_error = nil
  yi_prepared = nil
  threads = [
    Thread.new do
      barrier.wait
      begin
        writer_jia.prepare(correction_jia)
      rescue CSV::Ledger::BadStringError => error
        jia_error = error
      end
    end,
    Thread.new do
      barrier.wait
      yi_prepared = writer_yi.prepare(correction_yi)
    end
  ]
  threads.each(&:join)

  GsbAcceptance.check(jia_error.is_a?(CSV::Ledger::BadStringError),
                       "甲的坏字符串在编码时被转换器拒绝")
  GsbAcceptance.check(jia_error&.row_index == 1,
                       "甲恰在第二条数据（零基索引 1）编码时失败")
  GsbAcceptance.check(yi_prepared&.first_serial == 2 && yi_prepared&.last_serial == 3,
                       "乙按原卷实际行数取得紧邻号码 2、3")
  GsbAcceptance.check(!store.committed?("ORIG-JIA-1"),
                       "甲的坏件整份失败，没有任何发布/盖章记录")
  GsbAcceptance.check(store.partial_fragments.empty? && store.staged_bodies.size == 0,
                       "甲失败在编码阶段，未留下暂存正文")

  yi_receipt = writer_yi.stage_and_publish(yi_prepared)
  GsbAcceptance.check(yi_receipt.version == 2 && yi_receipt.range_label == "2-3",
                       "乙用 CAS 条件（仍是 v1）发布成功，实际追加范围 2-3")

  latest = console.latest
  GsbAcceptance.check(latest.version == 2, "读者控制台打开的最新已签版是 v2")
  GsbAcceptance.check(latest.header == HEADER, "v2 的标题仍是原卷开头那份，未重复表头")
  GsbAcceptance.check(serial_values(latest) == %w[1 2 3],
                       "最终流水连续为 1、2、3，甲没有消耗预留空号")
  GsbAcceptance.check(latest.rows.map { |row| row[1] }.uniq.sort == %w[ORIG-INIT-1 ORIG-YI-1],
                       "卷内只并入初始包与乙的整份更正")
  GsbAcceptance.check(latest.rows[1] == ["2", "ORIG-YI-1", "乙的第一笔旧账", "210.00"],
                       "乙第一条数据正好落在紧邻原卷的流水 2")

  bytes = store.volume_bytes
  header_needle = CSV::Ledger.encode_csv_row(HEADER)
  GsbAcceptance.check(bytes.start_with?(CSV::Ledger::BOM_BYTES), "发布后 BOM 仍只在最前面")
  GsbAcceptance.check(CSV::Ledger.bom_marker_count(bytes) == 1, "发布后全卷仍只有一次 BOM")
  GsbAcceptance.check(bytes.index(header_needle) == 2 && bytes.rindex(header_needle) == 2,
                       "UTF-16LE 表头字节紧跟 BOM 且全卷只位于卷首")

  FileUtils.rm_rf(root) unless ENV["KEEP_GSB_DIRS"]
end

def scenario_two
  GsbAcceptance.section("场景二：甲先真正发布；乙旧号码正文冲突后按新最后行重基；丢回话同号重送")
  root = Dir.mktmpdir("gsb-ledger-s2-")
  store = CSV::Ledger::Store.new(root)
  store.bootstrap!(HEADER, [["ORIG-INIT-2", "换个小样的总卷", "100.00"]],
                   original_no: "ORIG-INIT-2")
  console = CSV::Ledger::Console.new(root)

  writer_jia = CSV::Ledger::Writer.new("甲", store)
  writer_yi = CSV::Ledger::Writer.new("乙", store)

  correction_jia = CSV::Ledger::Correction.new(
    original_no: "ORIG-JIA-2",
    records: [
      ["ORIG-JIA-2", "甲先发布的第一笔", "11.00"],
      ["ORIG-JIA-2", "甲先发布的第二笔", "12.00"]
    ]
  )
  correction_yi = CSV::Ledger::Correction.new(
    original_no: "ORIG-YI-2",
    records: [
      ["ORIG-YI-2", "乙按旧号码准备的第一笔", "21.00"],
      ["ORIG-YI-2", "乙按旧号码准备的第二笔", "22.00"]
    ]
  )

  barrier = TwoPartyBarrier.new(2)
  jia_prepared = nil
  yi_stale = nil
  threads = [
    Thread.new { barrier.wait; jia_prepared = writer_jia.prepare(correction_jia) },
    Thread.new { barrier.wait; yi_stale = writer_yi.prepare(correction_yi) }
  ]
  threads.each(&:join)

  GsbAcceptance.check(jia_prepared.first_serial == 2 && yi_stale.first_serial == 2,
                       "甲乙按同一 v1 各自准备出流水 2、3")

  jia_receipt = writer_jia.stage_and_publish(jia_prepared)
  GsbAcceptance.check(jia_receipt.version == 2 && jia_receipt.range_label == "2-3",
                       "甲真正先发布，v2 追加范围 2-3")

  conflict = nil
  begin
    writer_yi.stage_and_publish(yi_stale)
  rescue CSV::Ledger::VersionConflict => error
    conflict = error
  end
  GsbAcceptance.check(conflict.is_a?(CSV::Ledger::VersionConflict),
                       "乙按旧号码准备的正文挂上时被“还是原来那一版才发布”条件拒绝")
  GsbAcceptance.check(conflict&.expected_version == 1 && conflict&.actual_version == 2,
                       "冲突信息为期望 v1、当前已签 v2")
  GsbAcceptance.check(serial_values(console.latest) == %w[1 2 3],
                       "冲突的乙旧正文没有接上去，已签卷仍是 1、2、3")

  yi_rebased = writer_yi.prepare(correction_yi)
  GsbAcceptance.check(yi_rebased.base_version == 2 &&
                       yi_rebased.first_serial == 4 && yi_rebased.last_serial == 5,
                       "乙接受新状态，按 v2 新的最后行 3 重新编号为 4、5")

  store.drop_reply_once("ORIG-YI-2")
  lost_receipt = nil
  begin
    writer_yi.stage_and_publish(yi_rebased)
  rescue CSV::Ledger::ResponseLost => error
    lost_receipt = error.receipt
  end
  GsbAcceptance.check(lost_receipt&.version == 3 && lost_receipt.range_label == "4-5",
                       "乙的发布实际已成功（v3，追加 4-5），但发布回话丢失")
  GsbAcceptance.check(serial_values(console.latest) == %w[1 2 3 4 5],
                       "盖章 v3 已包含乙重基后的两条，流水 1..5 连续")

  bytes_after_commit = store.volume_bytes
  digest_after_commit = Digest::SHA256.hexdigest(bytes_after_commit)
  GsbAcceptance.check(CSV::Ledger.bom_marker_count(bytes_after_commit) == 1 &&
                       bytes_after_commit.start_with?(CSV::Ledger::BOM_BYTES),
                       "合并后 BOM 和标题仍只在原卷开头")
  utf8_text = bytes_after_commit.b.byteslice(2..).force_encoding(CSV::Ledger::ENCODING).encode("UTF-8")
  header_line_count = utf8_text.lines.count { |line| line.start_with?("流水,") }
  GsbAcceptance.check(header_line_count == 1, "标题行在整卷中只出现一次")

  retried_receipt = writer_yi.resend(yi_rebased)
  digest_after_retry = Digest::SHA256.hexdigest(store.volume_bytes)
  GsbAcceptance.check(retried_receipt.original_no == "ORIG-YI-2" &&
                       retried_receipt.version == 3 && retried_receipt.range_label == "4-5",
                       "重送同一原件号只回它这次实际追加的正文范围 4-5（原回执）")
  GsbAcceptance.check(digest_after_retry == digest_after_commit,
                       "重送幂等：卷字节逐字节不变，不再发一份")
  GsbAcceptance.check(serial_values(console.latest) == %w[1 2 3 4 5],
                       "重送后业务行仍是 5 条，没有重复追加")
  GsbAcceptance.check(store.receipt_for("ORIG-YI-2") == retried_receipt,
                       "替身按原件号保存了唯一回执")

  FileUtils.rm_rf(root) unless ENV["KEEP_GSB_DIRS"]
end

def scenario_three
  GsbAcceptance.section("场景三：替身暂存写一半停住；旧盖章卷仍可读完整 CSV，未盖章片段不算业务行")
  root = Dir.mktmpdir("gsb-ledger-s3-")
  store = CSV::Ledger::Store.new(
    root,
    stage_fault: CSV::Ledger::StageFault.new(fraction: 0.5, original_no: "ORIG-HALF-3")
  )
  store.bootstrap!(HEADER, [["ORIG-INIT-3", "旧账房", "100.00"]],
                   original_no: "ORIG-INIT-3")
  writer = CSV::Ledger::Writer.new("甲", store)

  good_correction = CSV::Ledger::Correction.new(
    original_no: "ORIG-OK-3",
    records: [
      ["ORIG-OK-3", "先前收清的第一笔", "10.00"],
      ["ORIG-OK-3", "先前收清的第二笔", "20.00"]
    ]
  )
  good_prepared = writer.prepare(good_correction)
  good_receipt = writer.stage_and_publish(good_prepared)
  GsbAcceptance.check(good_receipt.version == 2 && good_receipt.range_label == "2-3",
                       "先正常整份发布一个更正，形成可翻开的 v2 旧盖章卷")

  console = CSV::Ledger::Console.new(root)
  GsbAcceptance.check(console.versions == [1, 2], "控制台只列出已盖章的 v1、v2")

  [1, 2].each do |version|
    snapshot = console.open(version: version)
    expected_count = version == 1 ? 1 : 3
    GsbAcceptance.check(snapshot.header == HEADER, "任取旧版 v#{version}，表头完整")
    GsbAcceptance.check(snapshot.rows.size == expected_count,
                         "旧版 v#{version} 能读到一份完整 CSV（#{expected_count} 条业务行）")
    GsbAcceptance.check(serial_values(snapshot) == (1..expected_count).map(&:to_s),
                         "旧版 v#{version} 流水从 1 连续到 #{expected_count}")
  end

  marker = "写到一半停住的未收新账标记-#{Process.pid}"
  half_correction = CSV::Ledger::Correction.new(
    original_no: "ORIG-HALF-3",
    records: [
      ["ORIG-HALF-3", marker, "999.00"],
      ["ORIG-HALF-3", "第二条还没来得及编码", "888.00"]
    ]
  )
  half_prepared = writer.prepare(half_correction)

  stage_error = nil
  begin
    store.stage(half_correction.original_no, half_prepared.body_bytes)
  rescue CSV::Ledger::StageWriteError => error
    stage_error = error
  end
  GsbAcceptance.check(stage_error.is_a?(CSV::Ledger::StageWriteError),
                       "替身暂存写到一半出错并停住（StageWriteError）")
  fragments = store.partial_fragments
  GsbAcceptance.check(fragments.size == 1 && File.file?(fragments.first),
                       "磁盘上留下一个未写完的 .partial 片段")
  partial_bytes = File.binread(fragments.first)
  GsbAcceptance.check(partial_bytes == half_prepared.body_bytes.byteslice(0, partial_bytes.bytesize),
                       "片段是待并入连续正文的真实前缀，长度小于整份正文")
  GsbAcceptance.check(partial_bytes.bytesize < half_prepared.body_bytes.bytesize,
                       "片段确实只写了一半")

  marker_needle = utf16le_binary(marker)
  GsbAcceptance.check(!store.volume_bytes.include?(marker_needle),
                       "未盖章片段的内容没有进入原卷")
  console.versions.each do |version|
    snapshot = console.open(version: version)
    GsbAcceptance.check(!snapshot.rows.flatten.join("|").include?(marker),
                         "已签 v#{version} 的业务行中不含未收完片段")
  end
  GsbAcceptance.check(store.current_version == 2, "半截暂存没有产生新的盖章版本")
  GsbAcceptance.check(serial_values(console.latest) == %w[1 2 3],
                       "控制台最新已签版仍是完整的 v2（流水 1、2、3）")

  old_snapshot_path = console.open(version: 1).path
  old_header, old_rows = CSV::Ledger.read_volume_file(old_snapshot_path)
  GsbAcceptance.check(old_header == HEADER && old_rows.size == 1 && old_rows.first.first == "1",
                       "直接翻开先前盖章的 v1 快照，仍是一份完整可读 CSV")

  FileUtils.rm_rf(root) unless ENV["KEEP_GSB_DIRS"]
end

def main
  puts "GSB1109-PERSONAL-41890 收旧账连续卷 · 转换器与并发发布验收"
  scenario_preamble
  scenario_one
  scenario_two
  scenario_three
  exit(GsbAcceptance.summary ? 0 : 1)
end

main if __FILE__ == $PROGRAM_NAME
