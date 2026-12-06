require "minitest/autorun"
require "json"
require "stringio"

LIB_DIR = File.expand_path("../../lib", __dir__)
$LOAD_PATH.unshift(LIB_DIR) unless $LOAD_PATH.include?(LIB_DIR)

require "csvlint"
require "csvlint/cli"

FIXTURE_DIR = File.expand_path("../fixtures/receipts", __dir__)
METADATA_PATH = File.join(FIXTURE_DIR, "csvw-metadata.json")

# Acceptance coverage for the sharded CSVW "接收回单" feature described in
# GSB1109-PERSONAL-62784:
#   * two child records share composite key 7/东, one quoted remark spans lines
#   * parent shard 1 carries one 7/东, parent shard 2 carries another, seal last
#   * mid-flight receipts stay 待核 even with a single hit
#   * after sealing each child gets its own 多条父件 receipt with coordinates
#   * a header-only sealed parent makes both children 实缺 (缺父)
#   * re-delivering a shard receipt never duplicates the report
#   * an already-final unrelated edge is not held back by a slow table
class ReceiptLedgerTest < Minitest::Test
  def setup
    @fixture_dir = FIXTURE_DIR
    @metadata = METADATA_PATH
  end

  def ledger(base_dir: @fixture_dir)
    Csvlint::Csvw::ReceiptLedger.new(@metadata, base_dir: base_dir)
  end

  def fixture(name)
    File.join(@fixture_dir, name)
  end

  def ingest_main_scenario(l)
    l.add_shard(id: "parents-001", table: "parents.csv", path: fixture("parents-001.csv"))
    l.add_shard(id: "children-001", table: "children.csv", path: fixture("children-001.csv"))
    l.add_shard(
      id: "parents-002", table: "parents.csv", path: fixture("parents-002.csv"),
      has_header: false, physical_offset: 2, logical_offset: 2
    )
    l.add_seal(id: "parents-seal-1", table: "parents.csv",
               shard_ids: %w[parents-001 parents-002])
    l
  end

  def test_multiline_quoted_remark_keeps_two_distinct_child_records
    l = ledger
    ack = l.add_shard(id: "children-001", table: "children.csv", path: fixture("children-001.csv"))

    assert_equal 3, ack.record_count # header + two logical records
    assert_equal 4, ack.physical_line_count
    assert_equal 2, ack.data_row_count
    child_rows = l.rows_for("children.csv")
    assert_equal 2, child_rows.size

    first = child_rows[0]
    assert_equal "C1", first.values[0]
    assert_equal "跨行吗？\n第二行备注", first.values[3]
    assert_equal 2, first.location.logical_row
    assert_equal 2, first.location.start_line
    assert_equal 3, first.location.end_line

    second = child_rows[1]
    assert_equal "C2", second.values[0]
    assert_equal "普通备注", second.values[3]
    assert_equal 3, second.location.logical_row
    assert_equal 4, second.location.start_line
    assert_equal 4, second.location.end_line
  end

  def test_pending_receipts_stay_pending_even_with_one_parent_hit
    l = ledger
    l.add_shard(id: "parents-001", table: "parents.csv", path: fixture("parents-001.csv"))
    l.add_shard(id: "children-001", table: "children.csv", path: fixture("children-001.csv"))

    pending = l.pending_receipts
    assert_equal 2, pending.size
    pending.each do |receipt|
      assert_equal :pending, receipt.status
      assert_equal "待核", receipt.status_label
      assert receipt.pending?
      refute receipt.final?
      assert_equal "7/东", receipt.key_label
    end

    by_logical_row = pending.map { |r| [r.logical_row, r] }.to_h
    first = by_logical_row[2]
    second = by_logical_row[3]

    # Exactly one parent candidate has arrived, but the parent is still open:
    # the receipt must not claim a determined unique match.
    assert_equal 1, first.match_count
    assert_equal 1, second.match_count
    assert_equal :pending, first.status
    assert_equal :pending, second.status

    # Every pending receipt already carries 原表 / 逻辑行 / 始末物理行.
    report = JSON.parse(JSON.generate(l.report))
    pending_json = report["pending"]
    assert_equal 2, pending_json.size
    pending_json.each do |entry|
      assert_equal "children.csv", entry["table"]
      assert_kind_of Integer, entry["logical_row"]
      assert_kind_of Integer, entry["start_line"]
      assert_kind_of Integer, entry["end_line"]
      assert_equal "待核", entry["status_label"]
      assert entry["end_line"] >= entry["start_line"]
    end
    assert_equal [2, 3], pending_json.find { |e| e["logical_row"] == 2 }["physical_lines"]
    assert_equal [4, 4], pending_json.find { |e| e["logical_row"] == 3 }["physical_lines"]
  end

  def test_after_seal_each_child_gets_its_own_multiple_parent_receipt
    l = ingest_main_scenario(ledger)

    main_receipts = l.final_receipts.select { |r| r.table_name == "children.csv" }
    assert_equal 2, main_receipts.size

    main_receipts.each do |receipt|
      assert_equal :multiple_parents, receipt.status
      assert_equal "多条父件", receipt.status_label
      assert_equal :multiple_matched_rows, receipt.error_type
      assert receipt.final?
      assert_equal "7/东", receipt.key_label
      assert_equal 2, receipt.parents.size
    end

    by_row = main_receipts.map { |r| [r.logical_row, r] }.to_h
    first = by_row[2]
    second = by_row[3]

    assert_equal [2, 3], [first.start_line, first.end_line]
    assert_equal [4, 4], [second.start_line, second.end_line]
    assert_equal "children-001", first.location.shard_id
    assert_equal "children-001", second.location.shard_id

    # The two parent pieces are each independently queryable with coordinates.
    parents = l.parents_for("parents.csv", "7/东")
    assert_equal 2, parents.size
    parent_one = parents.find { |p| p.location.shard_id == "parents-001" }
    parent_two = parents.find { |p| p.location.shard_id == "parents-002" }
    refute_nil parent_one
    refute_nil parent_two

    assert_equal "parents.csv", parent_one.location.table_name
    assert_equal 2, parent_one.location.logical_row
    assert_equal [2, 2], [parent_one.location.start_line, parent_one.location.end_line]

    assert_equal "parents.csv", parent_two.location.table_name
    assert_equal 3, parent_two.location.logical_row
    assert_equal [3, 3], [parent_two.location.start_line, parent_two.location.end_line]
    assert_equal false, l.seals.first.header_only

    # JSON report exposes both parents under the composite key label.
    report = JSON.parse(JSON.generate(l.report))
    assert_equal 2, report["parents"]["7/东"].size
    parent_entries = report["parents"]["7/东"]
    assert_equal [2, 3], parent_entries.map { |p| p["logical_row"] }.sort
    parent_entries.each do |entry|
      assert_equal "parents.csv", entry["table"]
      assert_kind_of Integer, entry["start_line"]
      assert_kind_of Integer, entry["end_line"]
    end

    # One multiple_matched_rows error per child row, at the child logical rows.
    fk_errors = l.errors.select { |e| e.type == :multiple_matched_rows }
    assert_equal 2, fk_errors.size
    assert_equal [2, 3], fk_errors.map(&:row).sort
    assert l.errors.any? { |e| e.type == :duplicate_key && e.row == 3 }
    refute l.valid?
  end

  def test_header_only_sealed_parent_reports_both_children_actually_missing
    l = ledger
    l.add_shard(id: "parents-header-only", table: "parents.csv",
                path: fixture("parents-header-only.csv"))
    l.add_shard(id: "children-001", table: "children.csv", path: fixture("children-001.csv"))
    seal = l.add_seal(id: "parents-header-seal", table: "parents.csv")

    assert_equal true, seal.header_only
    assert_equal 0, l.rows_for("parents.csv").size

    receipts = l.receipts
    assert_equal 2, receipts.size
    receipts.each do |receipt|
      assert_equal :missing_parent, receipt.status
      assert_equal "缺父", receipt.status_label
      assert_equal :unmatched_foreign_key_reference, receipt.error_type
      assert_equal 0, receipt.match_count
      assert_equal [], receipt.parents
      assert receipt.final?
    end

    assert_equal [2, 3], receipts.map(&:logical_row).sort
    assert_equal [2, 3], receipts.find { |r| r.logical_row == 2 }&.physical_range
    assert_equal [4, 4], receipts.find { |r| r.logical_row == 3 }&.physical_range

    unmatched = l.errors.select { |e| e.type == :unmatched_foreign_key_reference }
    assert_equal [2, 3], unmatched.map(&:row).sort
    assert_equal({}, l.parent_map)

    report = JSON.parse(JSON.generate(l.report))
    assert_equal 2, report["summary"]["missing_parent"]
    assert_equal 0, report["summary"]["multiple_parents"]
  end

  def test_redelivered_shard_receipt_does_not_report_another_set
    l = ingest_main_scenario(ledger)
    receipt_ids_before = l.receipts.map(&:id)
    parent_map_before = l.parent_map["7/东"].size

    # Re-deliver every shard with the same receipt ids (the same 回执重到).
    l.add_shard(id: "parents-001", table: "parents.csv", path: fixture("parents-001.csv"))
    l.add_shard(id: "children-001", table: "children.csv", path: fixture("children-001.csv"))
    l.add_shard(
      id: "parents-002", table: "parents.csv", path: fixture("parents-002.csv"),
      has_header: false, physical_offset: 2, logical_offset: 2
    )
    l.add_seal(id: "parents-seal-1", table: "parents.csv",
               shard_ids: %w[parents-001 parents-002])

    assert_equal 2, l.rows_for("children.csv").size
    assert_equal 2, l.rows_for("parents.csv").size
    assert_equal 2, l.receipts.size
    assert_equal receipt_ids_before, l.receipts.map(&:id)
    assert_equal parent_map_before, l.parent_map["7/东"].size
    assert_equal 1, l.seals.size

    replayed_shards = l.shards.select(&:duplicate?)
    assert_equal 3, replayed_shards.size
    assert_equal [2, 2, 2], l.shards.map(&:delivery_count)
    assert l.seals.first.duplicate?

    # The same child shard re-arriving without an explicit id is still folded
    # in by its table/position/content fingerprint.
    ack = l.add_shard(table: "children.csv", path: fixture("children-001.csv"))
    assert ack.duplicate?
    assert_equal 2, l.rows_for("children.csv").size
    assert_equal 2, l.receipts.size
  end

  def test_unrelated_final_receipt_is_not_held_by_slow_parent_table
    l = ledger

    # Independent edge (sites -> regions) is fully delivered and sealed first.
    l.add_shard(id: "regions-001", table: "regions.csv", path: fixture("regions.csv"))
    l.add_shard(id: "sites-001", table: "sites.csv", path: fixture("sites.csv"))
    l.add_seal(id: "regions-seal-1", table: "regions.csv")

    site_receipt = l.receipts.find { |r| r.table_name == "sites.csv" }
    refute_nil site_receipt
    assert_equal :one_to_one, site_receipt.status
    assert_equal "一对一", site_receipt.status_label
    assert_equal "R1", site_receipt.key_label
    assert_equal 1, site_receipt.parents.size
    site_id = site_receipt.id

    # The 7/东 parent edge then starts receiving and stays open.
    l.add_shard(id: "parents-001", table: "parents.csv", path: fixture("parents-001.csv"))
    l.add_shard(id: "children-001", table: "children.csv", path: fixture("children-001.csv"))

    assert_equal 2, l.pending_receipts.size
    site_after = l.receipts.find { |r| r.id == site_id }
    assert_equal :one_to_one, site_after.status
    assert_includes l.final_receipts.map(&:id), site_id
    assert_equal [site_id], l.final_receipts.map(&:id)

    # Sealing the slow parent only finalises its own edge.
    l.add_shard(id: "parents-002", table: "parents.csv", path: fixture("parents-002.csv"),
               has_header: false, physical_offset: 2, logical_offset: 2)
    l.add_seal(id: "parents-seal-1", table: "parents.csv")
    statuses = l.receipts.map { |r| [r.table_name, r.status] }
    assert_includes statuses, ["sites.csv", :one_to_one]
    assert_equal 2, l.receipts.count { |r| r.table_name == "children.csv" && r.status == :multiple_parents }
  end

  def test_from_manifest_final_bundle_produces_full_report
    l = Csvlint::Csvw::ReceiptLedger.from_manifest(fixture("manifest-final.json"))
    report = JSON.parse(JSON.generate(l.report))

    summary = report["summary"]
    assert_equal 3, summary["receipts"]
    assert_equal 2, summary["multiple_parents"]
    assert_equal 1, summary["one_to_one"]
    assert_equal 0, summary["pending"]
    assert_equal 5, summary["shards"]
    assert_equal 2, summary["seals"]
    assert_equal %w[parents.csv regions.csv], summary["sealed_tables"].sort

    report["receipts"].each do |entry|
      assert_equal true, entry["final"]
      assert entry["table"] && entry["logical_row"] && entry["start_line"] && entry["end_line"]
      assert_kind_of Array, entry["physical_lines"]
      entry["parents"].each do |parent|
        assert parent["table"] && parent["logical_row"] && parent["start_line"] && parent["end_line"]
      end
    end

    assert_equal 2, report["parents"]["7/东"].size
    assert_equal 1, report["parents"]["R1"].size
  end

  def test_from_manifest_header_only_bundle
    l = Csvlint::Csvw::ReceiptLedger.from_manifest(fixture("manifest-header-only.json"))
    report = JSON.parse(JSON.generate(l.report))
    assert_equal 2, report["summary"]["missing_parent"]
    assert_equal 0, report["pending"].size
    missing = report["final"].select { |r| r["status"] == "missing_parent" }
    assert_equal 2, missing.size
    missing.each { |r| assert_equal "缺父", r["status_label"] }
  end

  def test_manifest_accepts_inline_content_and_absolute_metadata
    manifest = {
      "metadata" => METADATA_PATH,
      "shards" => [
        { "id" => "inline-parent", "table" => "parents.csv",
          "content" => "code,dir,label\n7,东,inline父件\n" },
        { "id" => "inline-child", "table" => "children.csv",
          "content" => "child_id,parent_code,parent_dir,remark\nX1,7,东,inline备注\n" }
      ],
      "seals" => [{ "id" => "inline-seal", "table" => "parents.csv" }]
    }
    l = Csvlint::Csvw::ReceiptLedger.from_manifest(manifest, base_dir: @fixture_dir)
    receipt = l.receipts.first
    assert_equal :one_to_one, receipt.status
    assert_equal "7/东", receipt.key_label
    assert_equal "inline父件", receipt.parents.first.row.values[2]
  end

  def test_from_directory_bundle_discovers_manifest
    directory = File.join(FIXTURE_DIR, "dir-bundle")
    l = Csvlint::Csvw::ReceiptLedger.from_directory(directory)
    report = JSON.parse(JSON.generate(l.report))
    assert_equal 2, report["summary"]["missing_parent"]
    assert_equal 1, l.seals.size
    assert_equal "dir-bundle-header-seal", l.seals.first.id
  end

  def test_cli_receipt_command_emits_json_report
    output = StringIO.new
    original_stdout = $stdout
    $stdout = output
    begin
      Csvlint::Cli.start(["receipt", fixture("manifest-header-only.json")])
    ensure
      $stdout = original_stdout
    end
    report = JSON.parse(output.string)
    assert_equal "csvw-receipt", report["report"]
    assert_equal 2, report["summary"]["missing_parent"]
  end
end
