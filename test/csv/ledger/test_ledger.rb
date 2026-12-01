# -*- coding: utf-8 -*-
# frozen_string_literal: false

require_relative "../helper"

require "fileutils"
require "tmpdir"

class TestCsvLedger < Test::Unit::TestCase
  HEADER = %w[流水 原件号 户名 金额].freeze

  class Barrier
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

  def setup
    @root = Dir.mktmpdir("gsb-ledger-test-")
    @store = CSV::Ledger::Store.new(@root)
    @console = CSV::Ledger::Console.new(@root)
  end

  def teardown
    FileUtils.rm_rf(@root)
  end

  def bad_string
    "坏账#{[0xD800].pack("U")}尾"
  end

  def serials(snapshot)
    snapshot.rows.map { |row| row[0] }
  end

  def test_converter_builds_row_from_original_fields_and_write_number
    converter = CSV::Ledger::Converter.new

    assert_equal([7, "DOC-1", "甲", "100"],
                 converter.build_row(["DOC-1", "甲", "100"], 7))

    prepared = converter.prepare(
      "DOC-1",
      [["DOC-1", "甲", "1"], ["DOC-1", "乙", "2"]],
      3
    )

    assert_equal(4, prepared.first_serial)
    assert_equal(5, prepared.last_serial)
    assert_equal(2, prepared.row_count)
    assert_equal(3, prepared.base_data_count)

    parsed = CSV::Ledger.parse_volume_bytes(prepared.body_bytes)
    assert_equal(
      [["4", "DOC-1", "甲", "1"], ["5", "DOC-1", "乙", "2"]],
      parsed
    )

    again = converter.prepare(
      "DOC-1",
      [["DOC-1", "甲", "1"], ["DOC-1", "乙", "2"]],
      3
    )
    assert_equal(prepared.body_bytes, again.body_bytes)
  end

  def test_converter_rejects_bad_string_at_the_offending_row
    converter = CSV::Ledger::Converter.new

    error = assert_raise(CSV::Ledger::BadStringError) do
      converter.prepare(
        "DOC-BAD",
        [["DOC-BAD", "第一条正常", "1"], ["DOC-BAD", bad_string, "2"]],
        0
      )
    end

    assert_equal(1, error.row_index)
  end

  def test_bootstrap_writes_single_leading_bom_header_and_first_serial
    receipt = @store.bootstrap!(
      HEADER,
      [["ORIG-INIT", "东街老店", "100.00"]],
      original_no: "ORIG-INIT"
    )

    assert_equal(1, receipt.version)
    assert_equal("1-1", receipt.range_label)

    bytes = @store.volume_bytes
    assert_true(bytes.start_with?(CSV::Ledger::BOM_BYTES))
    assert_equal(1, CSV::Ledger.bom_marker_count(bytes))

    snapshot = @console.open(version: 1)
    assert_equal(HEADER, snapshot.header)
    assert_equal([["1", "ORIG-INIT", "东街老店", "100.00"]], snapshot.rows)
    assert_equal([1], @console.versions)
  end

  def test_failed_writer_does_not_consume_numbers_for_concurrent_writer
    @store.bootstrap!(
      HEADER,
      [["ORIG-INIT-1", "东街老店", "100.00"]],
      original_no: "ORIG-INIT-1"
    )

    writer_jia = CSV::Ledger::Writer.new("甲", @store)
    writer_yi = CSV::Ledger::Writer.new("乙", @store)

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

    barrier = Barrier.new(2)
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

    assert_kind_of(CSV::Ledger::BadStringError, jia_error)
    assert_equal(1, jia_error.row_index)
    assert_equal(2, yi_prepared.first_serial)
    assert_equal(3, yi_prepared.last_serial)
    assert_false(@store.committed?("ORIG-JIA-1"))
    assert_equal([], @store.partial_fragments)
    assert_equal([], @store.staged_bodies)

    receipt = writer_yi.stage_and_publish(yi_prepared)
    assert_equal(2, receipt.version)
    assert_equal("2-3", receipt.range_label)

    latest = @console.latest
    assert_equal(2, latest.version)
    assert_equal(HEADER, latest.header)
    assert_equal(%w[1 2 3], serials(latest))
    assert_equal(
      ["ORIG-INIT-1", "ORIG-YI-1"],
      latest.rows.map { |row| row[1] }.uniq.sort
    )
    assert_equal(
      ["2", "ORIG-YI-1", "乙的第一笔旧账", "210.00"],
      latest.rows[1]
    )

    bytes = @store.volume_bytes
    assert_true(bytes.start_with?(CSV::Ledger::BOM_BYTES))
    assert_equal(1, CSV::Ledger.bom_marker_count(bytes))
    header_needle = CSV::Ledger.encode_csv_row(HEADER)
    assert_equal(2, bytes.index(header_needle))
    assert_equal(2, bytes.rindex(header_needle))
  end

  def test_conflicting_stale_body_is_rebased_and_lost_reply_is_idempotent
    @store.bootstrap!(
      HEADER,
      [["ORIG-INIT-2", "换个小样的总卷", "100.00"]],
      original_no: "ORIG-INIT-2"
    )

    writer_jia = CSV::Ledger::Writer.new("甲", @store)
    writer_yi = CSV::Ledger::Writer.new("乙", @store)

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

    barrier = Barrier.new(2)
    jia_prepared = nil
    yi_stale = nil
    threads = [
      Thread.new { barrier.wait; jia_prepared = writer_jia.prepare(correction_jia) },
      Thread.new { barrier.wait; yi_stale = writer_yi.prepare(correction_yi) }
    ]
    threads.each(&:join)

    jia_receipt = writer_jia.stage_and_publish(jia_prepared)
    assert_equal(2, jia_receipt.version)
    assert_equal("2-3", jia_receipt.range_label)

    conflict = assert_raise(CSV::Ledger::VersionConflict) do
      writer_yi.stage_and_publish(yi_stale)
    end
    assert_equal(1, conflict.expected_version)
    assert_equal(2, conflict.actual_version)
    assert_equal(%w[1 2 3], serials(@console.latest))

    yi_rebased = writer_yi.prepare(correction_yi)
    assert_equal(2, yi_rebased.base_version)
    assert_equal(4, yi_rebased.first_serial)
    assert_equal(5, yi_rebased.last_serial)

    @store.drop_reply_once("ORIG-YI-2")
    lost = assert_raise(CSV::Ledger::ResponseLost) do
      writer_yi.stage_and_publish(yi_rebased)
    end
    assert_equal(3, lost.receipt.version)
    assert_equal("4-5", lost.receipt.range_label)
    assert_equal(%w[1 2 3 4 5], serials(@console.latest))

    digest_before_retry = Digest::SHA256.hexdigest(@store.volume_bytes)
    retried = writer_yi.resend(yi_rebased)
    digest_after_retry = Digest::SHA256.hexdigest(@store.volume_bytes)

    assert_equal("ORIG-YI-2", retried.original_no)
    assert_equal(3, retried.version)
    assert_equal("4-5", retried.range_label)
    assert_equal(digest_before_retry, digest_after_retry)
    assert_equal(%w[1 2 3 4 5], serials(@console.latest))
    assert_equal(retried, @store.receipt_for("ORIG-YI-2"))

    bytes = @store.volume_bytes
    assert_equal(1, CSV::Ledger.bom_marker_count(bytes))
    utf8_text = bytes.b.byteslice(2..).force_encoding(CSV::Ledger::ENCODING).encode("UTF-8")
    assert_equal(1, utf8_text.lines.count { |line| line.start_with?("流水,") })
  end

  def test_accept_latest_rebases_after_conflict
    @store.bootstrap!(HEADER, [["O-INIT", "总卷", "1"]], original_no: "O-INIT")
    writer_jia = CSV::Ledger::Writer.new("甲", @store)
    writer_yi = CSV::Ledger::Writer.new("乙", @store)

    correction_jia = CSV::Ledger::Correction.new(
      original_no: "O-JIA",
      records: [["O-JIA", "甲一", "1"], ["O-JIA", "甲二", "2"]]
    )
    correction_yi = CSV::Ledger::Correction.new(
      original_no: "O-YI",
      records: [["O-YI", "乙一", "3"], ["O-YI", "乙二", "4"]]
    )

    jia_receipt = writer_jia.stage_and_publish(writer_jia.prepare(correction_jia))
    assert_equal("2-3", jia_receipt.range_label)

    stale = writer_yi.prepare(correction_yi, base: @store.seal(1))
    receipt, rebased, fresh = writer_yi.accept_latest(correction_yi, stale)

    assert_true(rebased)
    assert_equal(1, stale.base_version)
    assert_equal("2-3", "#{stale.first_serial}-#{stale.last_serial}")
    assert_equal(2, fresh.base_version)
    assert_equal("4-5", receipt.range_label)
    assert_equal(%w[1 2 3 4 5], serials(@console.latest))
  end

  def test_half_written_staging_never_becomes_business_rows
    fault_store = CSV::Ledger::Store.new(
      @root,
      stage_fault: CSV::Ledger::StageFault.new(fraction: 0.5, original_no: "ORIG-HALF")
    )
    fault_console = CSV::Ledger::Console.new(@root)

    fault_store.bootstrap!(
      HEADER,
      [["ORIG-INIT-3", "旧账房", "100.00"]],
      original_no: "ORIG-INIT-3"
    )
    writer = CSV::Ledger::Writer.new("甲", fault_store)

    good = CSV::Ledger::Correction.new(
      original_no: "ORIG-OK-3",
      records: [
        ["ORIG-OK-3", "先前收清的第一笔", "10.00"],
        ["ORIG-OK-3", "先前收清的第二笔", "20.00"]
      ]
    )
    good_receipt = writer.stage_and_publish(writer.prepare(good))
    assert_equal("2-3", good_receipt.range_label)
    assert_equal([1, 2], fault_console.versions)

    [1, 2].each do |version|
      snapshot = fault_console.open(version: version)
      expected_count = version == 1 ? 1 : 3
      assert_equal(HEADER, snapshot.header)
      assert_equal(expected_count, snapshot.rows.size)
      assert_equal((1..expected_count).map(&:to_s), serials(snapshot))
    end

    marker = "写到一半停住的未收新账标记"
    half = CSV::Ledger::Correction.new(
      original_no: "ORIG-HALF",
      records: [
        ["ORIG-HALF", marker, "999.00"],
        ["ORIG-HALF", "第二条还没写到", "888.00"]
      ]
    )
    half_prepared = writer.prepare(half)

    error = assert_raise(CSV::Ledger::StageWriteError) do
      fault_store.stage(half.original_no, half_prepared.body_bytes)
    end

    fragments = fault_store.partial_fragments
    assert_equal(1, fragments.size)
    assert_true(File.file?(error.partial_path))
    partial_bytes = File.binread(fragments.first)
    assert_equal(
      half_prepared.body_bytes.byteslice(0, partial_bytes.bytesize),
      partial_bytes
    )
    assert_true(partial_bytes.bytesize < half_prepared.body_bytes.bytesize)

    marker_needle = marker.encode(CSV::Ledger::ENCODING).b
    assert_false(fault_store.volume_bytes.include?(marker_needle))

    fault_console.versions.each do |version|
      snapshot = fault_console.open(version: version)
      assert_false(snapshot.rows.flatten.join("|").include?(marker))
    end

    assert_equal(2, fault_store.current_version)
    assert_equal(%w[1 2 3], serials(fault_console.latest))

    old_header, old_rows = CSV::Ledger.read_volume_file(fault_console.open(version: 1).path)
    assert_equal(HEADER, old_header)
    assert_equal(1, old_rows.size)
    assert_equal("1", old_rows.first.first)

    assert_raise(CSV::Ledger::MissingVersion) { fault_console.open(version: 99) }
  end

  def test_repeated_same_original_no_publishes_only_once
    @store.bootstrap!(HEADER, [["O-0", "总卷", "1"]], original_no: "O-0")
    correction = CSV::Ledger::Correction.new(
      original_no: "O-DUP",
      records: [["O-DUP", "唯一一份更正", "9"]]
    )
    prepared = CSV::Ledger::Writer.new("甲", @store).prepare(correction)

    first = @store.publish(
      original_no: "O-DUP",
      base_version: 1,
      body_bytes: prepared.body_bytes
    )
    second = @store.publish(
      original_no: "O-DUP",
      base_version: 1,
      body_bytes: prepared.body_bytes
    )

    assert_equal(2, first.version)
    assert_equal(first, second)
    assert_equal(%w[1 2], serials(@console.latest))
  end

  def test_legacy_single_writer_row_by_row_csv_api_remains_available
    path = File.join(@root, "legacy-row-by-row.csv")

    CSV.open(path, "w") do |csv|
      csv << %w[流水 户名 金额]
      csv << ["1", "旧的单手逐行写法", "5.00"]
      csv << ["2", "仍然照留", "6.00"]
    end

    rows = CSV.read(path)
    assert_equal(
      [
        %w[流水 户名 金额],
        ["1", "旧的单手逐行写法", "5.00"],
        ["2", "仍然照留", "6.00"]
      ],
      rows
    )
  end
end
