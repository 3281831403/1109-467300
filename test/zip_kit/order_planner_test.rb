# frozen_string_literal: true

$LOAD_PATH.unshift(File.expand_path("../../lib", __dir__))

require "minitest/autorun"
require "zip_kit"
require "zip"
require "tempfile"
require "zlib"
require "json"

class OrderPlannerTest < Minitest::Test
  U32_MAX = ZipKit::OrderPlanner::UINT32_MAX
  FOUR_GIB_PLUS_ONE = 4 * 1024**3 + 1

  # The exact mini-example from the work order: report A, an image that itself
  # exceeds 4 GiB (simulated sizes only), then report B.
  def headline_members
    [
      { name: "report-a.txt", uncompressed_size: 12, compressed_size: 12, method: :stored },
      { name: "original-image.img", uncompressed_size: FOUR_GIB_PLUS_ONE,
        compressed_size: FOUR_GIB_PLUS_ONE, method: :stored },
      { name: "report-b.txt", uncompressed_size: 14, compressed_size: 20,
        use_data_descriptor: true, method: :deflated }
    ]
  end

  def size_estimator_total(order)
    ZipKit::SizeEstimator.estimate do |estimator|
      order.each do |member|
        if member.stored?
          estimator.add_stored_entry(filename: member.name,
            size: member.uncompressed_size,
            use_data_descriptor: member.use_data_descriptor)
        else
          estimator.add_deflated_entry(filename: member.name,
            uncompressed_size: member.uncompressed_size,
            compressed_size: member.compressed_size,
            use_data_descriptor: member.use_data_descriptor)
        end
      end
    end
  end

  def central_chunks(evaluation)
    evaluation.chunks.select { |chunk| chunk.start_with?(ZipKit::OrderPlanner::SIGNATURE_CENTRAL_DIRECTORY) }
  end

  def test_unconstrained_reports_are_moved_before_the_oversized_image
    result = ZipKit::OrderPlanner.plan(
      members: headline_members,
      constraints: [],
      must_open: %w[report-a.txt report-b.txt]
    )

    assert result.feasible?
    assert_equal %w[report-a.txt report-b.txt original-image.img], result.recommended_order

    winner = result.selected
    assert_equal 4_294_967_887, result.total_bytes
    assert_equal size_estimator_total(winner.order), result.total_bytes

    reports = winner.entry_reports.map { |report| [report.name, report] }.to_h
    assert_equal :zip32, reports["report-a.txt"].central_format
    assert_equal :zip32, reports["report-b.txt"].central_format
    assert reports["report-a.txt"].classic_central?
    assert reports["report-b.txt"].classic_central?

    image = reports["original-image.img"]
    assert_equal :zip64, image.central_format
    assert image.central_zip64
    assert_equal 45, image.central_version_needed
    assert_equal :zip64, image.local_format

    assert_equal :zip64, winner.tail_report.format
    assert winner.tail_report.zip64?
    assert_equal 3, winner.tail_report.entry_count
    assert_equal 124, winner.tail_report.tail_bytes
    assert_equal 4_294_967_524, winner.tail_report.central_directory_offset
    assert_equal 239, winner.tail_report.central_directory_size

    # The work-order sequence [A, image, B] is still evaluated as a candidate:
    # B is pushed past the offset limit and needs a ZIP64 central entry.
    work_order = result.evaluations.find { |evaluation| evaluation.order_names == %w[report-a.txt original-image.img report-b.txt] }
    assert_equal 4_294_967_919, work_order.total_bytes
    work_b = work_order.report_for("report-b.txt")
    assert_equal :zip64, work_b.central_format
    assert_equal 99, work_b.central_header_bytes
    assert_equal 4_294_967_437, work_b.local_header_offset

    # Tie-break: the two feasible orders have identical bytes; the one with the
    # lexicographically smallest work-order index sequence wins.
    tied = result.evaluations.select { |evaluation| evaluation.total_bytes == result.total_bytes }
    assert_equal 2, tied.length
    assert_equal [0, 2, 1], winner.rank_key
  end

  def test_image_before_report_b_constraint_is_rejected_with_predecessor_diagnosis
    result = ZipKit::OrderPlanner.plan(
      members: headline_members,
      constraints: [{ "before" => "original-image.img", "after" => "report-b.txt" }],
      must_open: %w[report-a.txt report-b.txt]
    )

    refute result.feasible?
    assert_nil result.selected
    assert_equal :predecessor_offset_overflow, result.diagnosis.kind

    pushed = result.diagnosis.details[:pushed]
    assert_equal 1, pushed.length
    item = pushed.first
    assert_equal "report-b.txt", item[:name]
    assert_equal 14, item[:uncompressed_size]
    assert_equal 20, item[:compressed_size]
    assert_equal U32_MAX, item[:offset_limit]
    assert_equal 79, item[:excess_over_limit]
    assert_equal 4_294_967_374, item[:earliest_offset]
    predecessor = item[:mandatory_predecessors].first
    assert_equal "original-image.img", predecessor[:name]
    assert_equal 4_294_967_374, predecessor[:footprint_bytes]
    assert predecessor[:own_zip64_sizes]
  end

  def test_diagnosis_numbers_and_real_central_fields_for_rejected_case
    result = ZipKit::OrderPlanner.plan(
      members: headline_members,
      constraints: [{ before: "original-image.img", after: "report-b.txt" }],
      must_open: %w[report-a.txt report-b.txt]
    )

    item = result.diagnosis.details[:pushed].first
    assert_equal 4_294_967_374, item[:earliest_offset]
    assert_equal U32_MAX, item[:offset_limit]
    assert_equal 79, item[:excess_over_limit]
    predecessor = item[:mandatory_predecessors].first
    assert_equal "original-image.img", predecessor[:name]
    assert_equal 4_294_967_374, predecessor[:footprint_bytes]
    assert predecessor[:own_zip64_sizes]

    best = result.best_effort
    assert_equal %w[report-a.txt original-image.img report-b.txt], best.order_names
    assert_equal 4_294_967_919, best.total_bytes
    assert_equal size_estimator_total(best.order), best.total_bytes

    b_report = best.report_for("report-b.txt")
    assert_equal :zip64, b_report.central_format
    assert_equal 4_294_967_437, b_report.local_header_offset
    assert_equal 4_294_967_437, b_report.zip64_extra[:local_header_offset]

    # The actual central directory bytes carry the sentinel in the classic
    # offset field, 0xFFFF disk start and a parsed 0x0001 ZIP64 extra block.
    cd_chunk = central_chunks(best)[2]
    record = ZipKit::OrderPlanner.parse_central_record(cd_chunk)
    assert_equal 0xFFFFFFFF, record[:local_offset_raw]
    assert_equal 0xFFFF, record[:disk_start_raw]
    assert_equal 45, record[:version_needed]
    zip64_block = record[:extra_blocks].find { |block| block[:tag] == ZipKit::OrderPlanner::ZIP64_EXTRA_TAG }
    refute_nil zip64_block
    assert_equal 28, zip64_block[:size]
    assert_equal 4_294_967_437, record[:zip64_extra][:local_header_offset]
    assert_equal 20, record[:zip64_extra][:compressed_size]
    assert_equal 14, record[:zip64_extra][:uncompressed_size]

    a_report = best.report_for("report-a.txt")
    assert a_report.classic_central?
    assert_equal 0, a_report.local_header_offset

    rendered = result.render
    assert_includes rendered, "Decision: REJECTED"
    assert_includes rendered, "predecessor"
    assert_includes rendered, "4,294,967,374"
    assert_includes rendered, "report-b.txt"
    assert_includes rendered, "ZIP64"

    json = JSON.parse(result.to_json)
    assert_equal false, json["feasible"]
    assert_equal "predecessor_offset_overflow", json["diagnosis"]["kind"]
    assert_equal 3, json["candidates"].length
  end

  def test_member_itself_over_range_is_diagnosed_as_self_overflow
    members = [
      { name: "small-note.txt", uncompressed_size: 10, compressed_size: 10, method: :stored },
      { name: "huge-mirror.img", uncompressed_size: U32_MAX + 1, compressed_size: U32_MAX + 1, method: :stored,
        must_open: true }
    ]

    result = ZipKit::OrderPlanner.plan(members: members, constraints: [], must_open: [])
    refute result.feasible?
    assert_equal :member_self_out_of_range, result.diagnosis.kind
    overflow = result.diagnosis.details[:self_overflow]
    assert_equal ["huge-mirror.img"], overflow.map { |item| item[:name] }

    # Even placing the oversized member first cannot give it classic fields.
    evaluation = ZipKit::OrderPlanner.evaluate([members[1], members[0]])
    huge = evaluation.report_for("huge-mirror.img")
    assert_equal :zip64, huge.central_format
    assert_equal :zip64, huge.local_format
    assert_equal 45, huge.central_version_needed
    assert_equal U32_MAX + 1, huge.zip64_extra[:uncompressed_size]
    assert_includes result.render, "itself exceeds the ZIP32 size range"
  end

  def test_small_member_before_and_after_boundary_image_compare_cdir_bytes_and_total
    note = { name: "note.txt", uncompressed_size: 7, compressed_size: 7, method: :stored }
    big = { name: "big.bin", uncompressed_size: U32_MAX + 1, compressed_size: U32_MAX + 1, method: :stored }

    before = ZipKit::OrderPlanner.evaluate([note, big])
    after = ZipKit::OrderPlanner.evaluate([big, note])

    note_before = before.report_for("note.txt")
    note_after = after.report_for("note.txt")

    assert_equal :zip32, note_before.central_format
    assert_equal 63, note_before.central_header_bytes
    assert_equal 0, note_before.local_header_offset
    assert_equal :zip64, before.tail_report.format

    assert_equal :zip64, note_after.central_format
    assert_equal 95, note_after.central_header_bytes
    assert_equal 4_294_967_362, note_after.local_header_offset
    assert_equal 32, note_after.central_header_bytes - note_before.central_header_bytes

    # The only byte difference between the two placements is the 32-byte
    # central-directory ZIP64 extra of the moved small member; the tail is
    # ZIP64 in both because the big body already passes the volume boundary.
    assert_equal 32, after.total_bytes - before.total_bytes
    assert_equal :zip64, after.tail_report.format
    assert_equal size_estimator_total(before.order), before.total_bytes
    assert_equal size_estimator_total(after.order), after.total_bytes

    cd_after = central_chunks(after).find { |chunk| chunk.bytesize == 95 }
    record = ZipKit::OrderPlanner.parse_central_record(cd_after)
    assert_equal "note.txt", record[:name]
    assert_equal 0xFFFFFFFF, record[:local_offset_raw]
    assert_equal 0xFFFF, record[:disk_start_raw]
    # Extra area is the 32-byte ZIP64 block (4-byte header + 28-byte data)
    # followed by the 9-byte extended-timestamp block.
    assert_equal 41, record[:extra].bytesize
    zip64_block = record[:extra_blocks].find { |block| block[:tag] == ZipKit::OrderPlanner::ZIP64_EXTRA_TAG }
    assert_equal 28, zip64_block[:size]
    assert_equal 32, 4 + zip64_block[:size]

    # At exactly 0xFFFFFFFF ZipKit still uses the classic size fields
    # (strict > predicate), but a successor's offset crosses the limit.
    edge = ZipKit::OrderPlanner.evaluate([
      { name: "big.bin", uncompressed_size: U32_MAX, compressed_size: U32_MAX, method: :stored },
      note
    ])
    assert_equal :zip32, edge.report_for("big.bin").central_format
    assert_equal :zip32, edge.report_for("big.bin").local_format
    edge_note = edge.report_for("note.txt")
    assert_equal :zip64, edge_note.central_format
    assert_equal 4_294_967_341, edge_note.local_header_offset
    assert_operator edge_note.local_header_offset, :>, U32_MAX
  end

  def test_tie_break_uses_work_order_while_respecting_constraints
    members = [
      { name: "a.txt", uncompressed_size: 5, compressed_size: 5, method: :stored },
      { name: "b.txt", uncompressed_size: 6, compressed_size: 6, method: :stored },
      { name: "c.txt", uncompressed_size: 7, compressed_size: 7, method: :stored }
    ]

    free = ZipKit::OrderPlanner.plan(members: members, must_open: %w[a.txt b.txt c.txt])
    assert free.feasible?
    assert_equal %w[a.txt b.txt c.txt], free.recommended_order
    totals = free.evaluations.map(&:total_bytes).uniq
    assert_equal 1, totals.length, "all-small orders should differ only by ordering-invariant parts"

    constrained = ZipKit::OrderPlanner.plan(
      members: members,
      constraints: [["c.txt", "a.txt"]],
      must_open: %w[a.txt b.txt c.txt]
    )
    assert constrained.feasible?
    assert_equal %w[b.txt c.txt a.txt], constrained.recommended_order
    winner_positions = constrained.selected.order.map { |member| member.name }
    assert winner_positions.index("c.txt") < winner_positions.index("a.txt")
    assert_equal size_estimator_total(constrained.selected.order), constrained.total_bytes
  end

  def test_cyclic_constraints_are_reported_as_cycle
    members = [
      { name: "a.txt", uncompressed_size: 1, compressed_size: 1 },
      { name: "b.txt", uncompressed_size: 1, compressed_size: 1 }
    ]
    result = ZipKit::OrderPlanner.plan(
      members: members,
      constraints: [{ before: "a.txt", after: "b.txt" }, { before: "b.txt", after: "a.txt" }]
    )

    refute result.feasible?
    assert_equal :constraint_cycle, result.diagnosis.kind
    assert_empty result.evaluations
    assert_includes result.render, "cyclic"
    assert_includes result.diagnosis.details[:cycle].join(" -> "), "a.txt"
  end

  def test_unknown_constraint_name_and_duplicate_names_raise
    members = [{ name: "a.txt", uncompressed_size: 1, compressed_size: 1 }]
    assert_raises(ArgumentError) do
      ZipKit::OrderPlanner.plan(members: members, constraints: [{ before: "nope.txt", after: "a.txt" }])
    end
    assert_raises(ArgumentError) do
      ZipKit::OrderPlanner.plan(
        members: [
          { name: "dup.txt", uncompressed_size: 1, compressed_size: 1 },
          { name: "dup.txt", uncompressed_size: 2, compressed_size: 2 }
        ]
      )
    end
  end

  def test_predicted_total_matches_a_real_small_zip_and_rubyzip_can_read_it
    body_a = "Alpha report: short raw data.\n" * 2
    body_b = "Beta report with compressible repetitive content. " * 12
    body_c = "Gamma descriptor report body."
    # ZIP method 8 stores a raw DEFLATE stream (no zlib header/trailer).
    deflater = Zlib::Deflate.new(Zlib::DEFAULT_COMPRESSION, -Zlib::MAX_WBITS)
    compressed_b = deflater.deflate(body_b) + deflater.finish

    members = [
      { name: "reports/report-a.txt", uncompressed_size: body_a.bytesize,
        compressed_size: body_a.bytesize, method: :stored, use_data_descriptor: false },
      { name: "data/compressed.bin", uncompressed_size: body_b.bytesize,
        compressed_size: compressed_b.bytesize, method: :deflated, use_data_descriptor: false },
      { name: "notes/descriptor.txt", uncompressed_size: body_c.bytesize,
        compressed_size: body_c.bytesize, method: :stored, use_data_descriptor: true }
    ]

    result = ZipKit::OrderPlanner.plan(members: members, must_open: members.map { |m| m[:name] })
    assert result.feasible?
    assert_equal members.map { |m| m[:name] }, result.recommended_order

    tempfile = Tempfile.new(["order-planner-crosscheck", ".zip"])
    tempfile.binmode
    begin
      ZipKit::Streamer.open(tempfile) do |zip|
        zip.add_stored_entry(filename: members[0][:name],
          size: body_a.bytesize, crc32: Zlib.crc32(body_a))
        zip << body_a

        zip.add_deflated_entry(filename: members[1][:name],
          compressed_size: compressed_b.bytesize,
          uncompressed_size: body_b.bytesize,
          crc32: Zlib.crc32(body_b))
        zip << compressed_b

        zip.write_stored_file(members[2][:name]) do |sink|
          sink << body_c
        end
      end
      tempfile.close

      actual_size = File.size(tempfile.path)
      assert_equal result.total_bytes, actual_size,
        "planner total #{result.total_bytes} must equal real ZIP size #{actual_size}"

      inspection = ZipKit::OrderPlanner.inspect_archive_file(tempfile.path)
      assert_equal :zip32, inspection[:tail].format
      assert_equal 3, inspection[:entries].length
      inspection[:entries].each do |record|
        refute record[:zip64_extra], "small real archive must have classic central entries"
      end

      Zip::File.open(tempfile.path) do |zip_file|
        assert_equal members.map { |m| m[:name] }, zip_file.entries.map(&:name)
        assert_equal body_a, zip_file.read("reports/report-a.txt")
        assert_equal body_b, zip_file.read("data/compressed.bin")
        assert_equal body_c, zip_file.read("notes/descriptor.txt")
      end
    ensure
      tempfile.close!
    end
  end

  def test_hash_inputs_string_keys_and_array_constraint_forms
    result = ZipKit::OrderPlanner.plan(
      members: [
        { "filename" => "x.txt", "size" => 3 },
        { "filename" => "y.txt", "uncompressed_size" => 4, "compressed_size" => 4,
          "descriptor" => true, "compression" => "stored" }
      ],
      constraints: [["x.txt", "y.txt", "<"]],
      must_open: ["x.txt"]
    )
    assert result.feasible?
    assert_equal %w[x.txt y.txt], result.recommended_order
    y_report = result.selected.report_for("y.txt")
    assert y_report.descriptor_used
    assert_equal :zip32, y_report.descriptor_format
    assert_equal 16, y_report.descriptor_bytes
  end
end
