# frozen_string_literal: false

require_relative "../helper"

class TestCSVParseLotLines < Test::Unit::TestCase
  include CSVHelper

  class SmallChunkIO
    def initialize(bytes, chunk_size)
      @bytes = bytes
      @chunk_size = chunk_size
      @position = 0
    end

    def read(length = nil)
      return nil if @position >= @bytes.bytesize

      size = @chunk_size
      size = [length, size].min if length && length > 0
      chunk = @bytes.byteslice(@position, size)
      @position += chunk.bytesize
      chunk
    end

    def gets(_separator = nil, _limit = nil)
      read
    end

    def eof?
      @position >= @bytes.bytesize
    end
  end

  # The scroll from the task statement: A opens the scroll, the three-line
  # remark contains a decoy "# lot=B" on its second physical line, then
  # C and D follow outside records, one normal record belongs to D, and E
  # trails the end without producing a record.
  LF_LINES = [
    "# lot=A",
    '"remark line one',
    "# lot=B",
    'remark line three"',
    "# lot=C",
    "# lot=D",
    "normal,record",
    "# lot=E",
  ].freeze

  CRLF_LINES = [
    "# lot=A",
    '"备注第一行',
    "# lot=B",
    '备注第三行"',
    "# lot=C",
    "# lot=D-甲",
    "普通,记录",
    "# lot=E-乙",
  ].freeze

  def build_scroll(lines, ending)
    lines.map { |line| line + ending }.join
  end

  # Independent byte-span oracle built from the physical lines themselves.
  def line_spans(lines, ending)
    offset = 0
    lines.map do |line|
      text = line + ending
      span = [offset, offset + text.bytesize]
      offset += text.bytesize
      [line, span, text]
    end
  end

  def lf_scroll
    build_scroll(LF_LINES, "\n")
  end

  def crlf_scroll
    build_scroll(CRLF_LINES, "\r\n").force_encoding("UTF-8")
  end

  def ledger_summary(ledger)
    {
      lots: ledger.lot_values,
      annotation_ranges: ledger.annotations.map(&:byte_range),
      records: ledger.records.map do |record|
        [
          record.row.is_a?(CSV::Row) ? record.row.to_a : record.row,
          record.lot_value,
          record.byte_range,
          record.line,
          record.converter_line,
        ]
      end,
    }
  end

  def test_default_option_disabled
    assert_equal(false, CSV::DEFAULT_OPTIONS[:lot_lines])
    csv = CSV.new(lf_scroll)
    assert_nil(csv.lot_ledger)
  end

  def test_parse_lots_returns_ledger_with_annotations
    ledger = CSV.parse_lots(lf_scroll)

    assert_kind_of(CSV::LotLedger, ledger)
    assert_equal(%w[A C D E], ledger.lot_values)
    assert_equal(%w[A C D E], ledger.annotations.map(&:value))
    assert_equal([1, 5, 6, 8], ledger.annotations.map(&:line))

    spans = line_spans(LF_LINES, "\n")
    expected_values = %w[A C D E]
    [0, 4, 5, 7].each_with_index do |line_index, annotation_index|
      line, expected_range, raw = spans[line_index]
      annotation = ledger.annotations[annotation_index]
      assert_equal(expected_values[annotation_index], annotation.value)
      assert_equal(line.delete_prefix(CSV::LotLedger::LOT_LINE_PREFIX),
                   annotation.value)
      assert_equal(expected_range, annotation.byte_range)
      assert_equal(expected_range, [annotation.byte_start, annotation.end_byte])
      assert_equal(raw, annotation.raw)
      sliced = lf_scroll.byteslice(expected_range.first,
                                   expected_range.last - expected_range.first)
      assert_equal(sliced, annotation.raw)
    end
  end

  def test_business_records_carry_current_lot_and_positions
    ledger = CSV.parse_lots(lf_scroll)
    spans = line_spans(LF_LINES, "\n")

    assert_equal(2, ledger.records.size)

    remark = ledger.records[0]
    assert_equal(["remark line one\n# lot=B\nremark line three"], remark.row)
    assert_equal("A", remark.lot.value)
    assert_equal("A", remark.lot)
    assert_true(remark.labeled?)
    assert_equal(2, remark.line)
    assert_equal(1, remark.converter_line)
    expected_remark_range = [spans[1][1].first, spans[3][1].last]
    assert_equal(expected_remark_range, remark.byte_range)
    assert_equal(spans[1][2] + spans[2][2] + spans[3][2], remark.raw)
    assert_equal(3, remark.raw.lines.size)
    assert_include(remark.raw, "# lot=B")

    normal = ledger.records[1]
    assert_equal(["normal", "record"], normal.row)
    assert_equal("D", normal.lot.value)
    assert_true(normal.labeled?)
    assert_equal(7, normal.line)
    assert_equal(4, normal.converter_line)
    assert_equal(spans[6][1], normal.byte_range)
    assert_equal(spans[6][2], normal.raw)
  end

  def test_annotation_relationship_and_annotations_without_records
    ledger = CSV.parse_lots(lf_scroll)
    annotations = ledger.annotations
    records = ledger.records

    assert_equal([records[0]], annotations[0].records)
    assert_equal(records[0], annotations[0].record)
    assert_true(annotations[0].produced_record?)

    assert_equal([records[1]], annotations[2].records)
    assert_true(annotations[2].produced_record?)
    assert_equal("D", annotations[2].value)

    assert_equal([], annotations[1].records)
    assert_false(annotations[1].produced_record?)
    assert_equal("C", annotations[1].value)

    assert_equal([], annotations[3].records)
    assert_false(annotations[3].produced_record?)
    assert_equal("E", annotations[3].value)
  end

  def test_lookup_by_original_byte_position
    data = lf_scroll
    ledger = CSV.parse_lots(data)
    spans = line_spans(LF_LINES, "\n")

    c_start = spans[4][1].first
    assert_equal("C", ledger.annotation_at(c_start).value)
    assert_equal("C", ledger.entry_at(c_start).value)

    e_middle = spans[7][1].first + 3
    assert_equal("E", ledger.annotation_at(e_middle).value)
    assert_equal("E", ledger.entry_at(e_middle).value)

    normal_start = spans[6][1].first
    assert_equal(ledger.records[1], ledger.record_at(normal_start))
    assert_equal(ledger.records[1], ledger.entry_at(normal_start))
    assert_equal("D", ledger.record_starting_at(normal_start).lot_value)

    # The decoy marker inside the three-line remark is inside the record
    # span, so no annotation exists at its position.
    decoy_offset = spans[2][1].first + 1
    assert_nil(ledger.annotation_at(decoy_offset))
    entry = ledger.entry_at(decoy_offset)
    assert_kind_of(CSV::LotRecord, entry)
    assert_equal("A", entry.lot_value)
    assert_equal(ledger.records[0], entry)

    assert_equal(
      %w[A CSV::LotRecord C D CSV::LotRecord E],
      ledger.entries.map { |entry| entry.is_a?(CSV::LotAnnotation) ? entry.value : "CSV::LotRecord" }
    )
  end

  def test_embedded_marker_does_not_become_annotation_and_rows_match_skip_lines
    data = lf_scroll
    skipped = CSV.parse(data, skip_lines: /\A# lot=/)

    ledger = CSV.parse_lots(data)
    assert_equal(skipped, ledger.records.map(&:row))

    # The remark keeps its original three physical lines as one record,
    # including the decoy marker line and the surrounding quotes/endings.
    remark_row = skipped[0]
    assert_equal("remark line one\n# lot=B\nremark line three", remark_row[0])

    remark_slice = data.byteslice(
      ledger.records[0].byte_start,
      ledger.records[0].byte_end - ledger.records[0].byte_start
    )
    assert_equal(3, remark_slice.lines.size)
    assert_include(remark_slice, "# lot=B\n")
    assert_equal(remark_slice, ledger.records[0].raw)
  end

  def test_converter_line_numbers_match_skip_lines
    data = lf_scroll

    skip_lines_seen = []
    skip_converter = lambda do |field, info|
      skip_lines_seen << [field, info.index, info.line]
      field
    end
    CSV.parse(data, skip_lines: /\A# lot=/, converters: [skip_converter])

    lot_seen = []
    lot_converter = lambda do |field, info|
      lot_seen << [field, info.index, info.line]
      field
    end
    CSV.parse_lots(data, converters: [lot_converter])

    assert_equal(skip_lines_seen, lot_seen)
    assert_equal(
      [
        ["remark line one\n# lot=B\nremark line three", 0, 1],
        ["normal", 0, 4],
        ["record", 1, 4],
      ],
      lot_seen
    )
  end

  def test_segment_without_any_lot_is_explicitly_unlabeled
    lines = ["first,row", "second,row", "# lot=X", "third,row"]
    data = build_scroll(lines, "\n")
    ledger = CSV.parse_lots(data)

    assert_equal(["X"], ledger.lot_values)
    assert_equal(3, ledger.records.size)

    first = ledger.records[0]
    second = ledger.records[1]
    third = ledger.records[2]

    assert_nil(first.lot)
    assert_nil(first.lot_value)
    assert_false(first.labeled?)
    assert_equal(1, first.line)

    assert_nil(second.lot)
    assert_false(second.labeled?)
    assert_equal(2, second.line)

    assert_equal("X", third.lot.value)
    assert_true(third.labeled?)
    assert_equal(4, third.line)

    assert_equal([first, second], ledger.unlabeled_records)
  end

  def test_scroll_without_any_annotation_is_entirely_unlabeled
    data = "alpha,1\nbeta,2\ngamma,3\n"
    ledger = CSV.parse_lots(data)

    assert_equal([], ledger.lot_values)
    assert_equal(3, ledger.records.size)
    assert_equal(3, ledger.unlabeled_records.size)
    ledger.records.each do |record|
      assert_nil(record.lot)
      assert_nil(record.lot_value)
      assert_false(record.labeled?)
    end
    assert_equal(data, ledger.source)
    assert_equal(data.byteslice(0, 8), ledger.source_slice([0, 8]))
  end

  def test_crlf_and_utf8_multibyte_lot_byte_intervals
    data = crlf_scroll
    spans = line_spans(CRLF_LINES, "\r\n")
    ledger = CSV.parse_lots(data)

    assert_equal(["A", "C", "D-甲", "E-乙"], ledger.lot_values)
    ledger.annotations.each_with_index do |annotation, index|
      line_index = [0, 4, 5, 7][index]
      line, expected_range, raw = spans[line_index]
      assert_equal(line.delete_prefix(CSV::LotLedger::LOT_LINE_PREFIX),
                   annotation.value)
      assert_equal(Encoding::UTF_8, annotation.value.encoding)
      assert_equal(expected_range, annotation.byte_range)
      sliced = data.byteslice(expected_range.first,
                              expected_range.last - expected_range.first)
      assert_equal(raw.b, sliced.b)
      assert_equal(raw, annotation.raw)
    end

    remark = ledger.records[0]
    assert_equal("A", remark.lot_value)
    assert_equal(["备注第一行\r\n# lot=B\r\n备注第三行"], remark.row)
    expected_remark_range = [spans[1][1].first, spans[3][1].last]
    assert_equal(expected_remark_range, remark.byte_range)
    assert_equal(
      "\"备注第一行\r\n# lot=B\r\n备注第三行\"\r\n",
      remark.raw
    )
    assert_equal(3, remark.raw.lines.size)

    normal = ledger.records[1]
    assert_equal(["普通", "记录"], normal.row)
    assert_equal("D-甲", normal.lot_value)
    assert_equal(Encoding::UTF_8, normal.lot.encoding)
    assert_equal(spans[6][1], normal.byte_range)
    assert_equal("普通,记录\r\n", normal.raw)

    # The multibyte lot bytes are inside the reported interval.
    d_annotation = ledger.annotations[2]
    assert_equal(13, d_annotation.byte_end - d_annotation.byte_start)
    assert_include(data.byteslice(*d_annotation.byte_range).b, "甲".b)
  end

  def test_tiny_chunk_input_reads_same_ledger
    data = crlf_scroll
    expected = ledger_summary(CSV.parse_lots(data))

    [1, 2, 3, 5, 7, 13].each do |chunk_size|
      io = SmallChunkIO.new(data.b, chunk_size)
      ledger = CSV.parse_lots(io)
      assert_equal(expected, ledger_summary(ledger), "chunk size #{chunk_size}")
      assert_true(io.eof?)

      ledger.annotations.each do |annotation|
        assert_equal(
          data.byteslice(annotation.byte_start,
                         annotation.byte_end - annotation.byte_start),
          annotation.raw
        )
      end
    end

    lf_expected = ledger_summary(CSV.parse_lots(lf_scroll))
    [1, 2].each do |chunk_size|
      io = SmallChunkIO.new(lf_scroll.b, chunk_size)
      assert_equal(lf_expected, ledger_summary(CSV.parse_lots(io)),
                   "LF chunk size #{chunk_size}")
    end
  end

  def test_tempfile_input_with_chunk_environment
    with_chunk_size("1") do
      Tempfile.open(["lot", ".csv"]) do |file|
        file.binmode
        file.print(crlf_scroll.b)
        file.close

        ledger = CSV.open(file.path, lot_lines: true) do |csv|
          csv.read
          csv.lot_ledger
        end

        assert_equal(["A", "C", "D-甲", "E-乙"], ledger.lot_values)
        assert_equal(2, ledger.records.size)
        assert_equal("D-甲", ledger.records[1].lot_value)
      end
    end
  end

  def test_csv_new_lot_lines_option_decorates_rows
    rows = []
    csv = CSV.new(lf_scroll, lot_lines: true)
    csv.each do |row|
      rows << row
      assert_respond_to(row, :lot)
      assert_respond_to(row, :lot_record)
      assert_respond_to(row, :lot_byte_range)
    end

    assert_equal([["remark line one\n# lot=B\nremark line three"],
                  ["normal", "record"]], rows)
    assert_equal("A", rows[0].lot.value)
    assert_equal("D", rows[1].lot.value)
    assert_equal([8, 52], rows[0].lot_byte_range)
    assert_equal([68, 82], rows[1].lot_byte_range)

    ledger = csv.lot_ledger
    assert_equal(%w[A C D E], csv.lots.map(&:value))
    assert_same(ledger.records[0], rows[0].lot_record)
    assert_same(ledger.records[1], rows[1].lot_record)
  end

  def test_lot_keyword_alias_enables_mode
    csv = CSV.new(lf_scroll, lot: true)
    csv.read
    assert_equal(%w[A C D E], csv.lot_ledger.lot_values)
  end

  def test_lot_ledger_class_parse_matches_singleton
    ledger = CSV::LotLedger.parse(lf_scroll)
    assert_equal(CSV.parse_lots(lf_scroll).lot_values, ledger.lot_values)
    assert_equal(2, ledger.records.size)
  end

  def test_strict_whole_line_grammar
    # Leading whitespace means the line is ordinary CSV, not an annotation.
    data = " # lot=A\nplain\n"
    ledger = CSV.parse_lots(data)
    assert_equal([], ledger.lot_values)
    assert_equal([[" # lot=A"], ["plain"]], ledger.records.map(&:row))
    assert_nil(ledger.records[0].lot)

    # Missing the space after '#' is not the fixed marker.
    data = "#lot=A\nplain\n"
    ledger = CSV.parse_lots(data)
    assert_equal([], ledger.lot_values)
    assert_equal([["#lot=A"], ["plain"]], ledger.records.map(&:row))

    # Trailing text becomes part of the lot value because the whole line
    # after the fixed prefix is the batch number.
    data = "# lot=A-extra\nplain\n"
    ledger = CSV.parse_lots(data)
    assert_equal(["A-extra"], ledger.lot_values)
    assert_equal("A-extra", ledger.records[0].lot_value)
  end

  def test_headers_are_not_business_records_but_lot_still_applies
    data = "# lot=A\nid,note\n1,\"x\"\n# lot=B\n2,\"y\"\n"
    ledger = CSV.parse_lots(data, headers: true)

    assert_equal(%w[A B], ledger.lot_values)
    assert_equal(2, ledger.records.size)
    first, second = ledger.records
    assert_kind_of(CSV::Row, first.row)
    assert_equal("1", first.row["id"])
    assert_equal("x", first.row["note"])
    assert_equal("A", first.lot_value)
    assert_equal("B", second.lot_value)
    assert_equal("2", second.row["id"])
  end

  def test_rewind_rebuilds_ledger
    csv = CSV.new(lf_scroll, lot_lines: true)
    csv.read
    first_summary = ledger_summary(csv.lot_ledger)

    csv.rewind
    csv.read
    second_summary = ledger_summary(csv.lot_ledger)
    assert_equal(first_summary, second_summary)
  end
end
