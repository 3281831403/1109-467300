# frozen_string_literal: true

require "test/unit"
require "json"
require "tmpdir"
require "stringio"

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__)) unless $LOAD_PATH.include?(File.expand_path("../lib", __dir__))
require "marc"

class YearCheckDateMaskTest < Test::Unit::TestCase
  def test_u_only_stands_for_the_single_digit_position
    mask = MARC::YearCheck::DateMask.new("19u5")
    assert_equal [1905, 1915, 1925, 1935, 1945, 1955, 1965, 1975, 1985, 1995],
                 mask.candidates
    assert_true mask.wildcard?
    assert_equal [2], mask.wildcard_positions
    assert_true mask.matches_year?(1985)
    assert_true mask.matches_year?(1975)
    assert_false mask.matches_year?(1986)
    assert_equal "1985", mask.resolve(1985)
    assert_equal "1975", mask.resolve(1975)
  end

  def test_trailing_u_expands_one_digit
    assert_equal (1970..1979).to_a, MARC::YearCheck::DateMask.new("197u").candidates
    assert_equal "1975", MARC::YearCheck::DateMask.new("197u").resolve(1975)
  end

  def test_mask_rejects_non_digit_non_u_characters_and_wrong_length
    assert_raise(ArgumentError) { MARC::YearCheck::DateMask.new("19x5") }
    assert_raise(ArgumentError) { MARC::YearCheck::DateMask.new("195") }
    assert_raise(ArgumentError) { MARC::YearCheck::DateMask.new("200?") }
  end

  def test_parse_extracts_four_character_token_from_free_text
    assert_equal "1985", MARC::YearCheck::DateMask.parse("c1985.").pattern
    assert_equal "19u5", MARC::YearCheck::DateMask.parse("日期 19u5 年").pattern
    assert_nil MARC::YearCheck::DateMask.parse(nil)
    assert_nil MARC::YearCheck::DateMask.parse("no date here")
  end
end

class YearCheckScenarioTest < Test::Unit::TestCase
  PACKAGE_DIR = File.expand_path("../examples/yearcheck", __dir__)

  def setup
    @package = MARC::YearCheck::Package.from_directory(PACKAGE_DIR)
    @checker = MARC::YearCheck::Checker.new(@package)
  end

  def test_package_reads_real_marc_tickets_by_001
    assert_equal 8, @package.records.size
    rep_a = @package.record("GSB1109-A-REP")
    assert_not_nil rep_a
    assert_equal "GSB1109-A-REP", rep_a["001"].value
    read = MARC::YearCheck::FieldRef.new(ticket: "GSB1109-A-REP", tag: "008", slot: "date2")
                                    .read_date(rep_a)
    assert_true read.present
    assert_equal "199u", read.characters
    read_b = MARC::YearCheck::FieldRef.new(ticket: "GSB1109-B-REP", tag: "008", slot: "date2")
                                         .read_date(@package.record("GSB1109-B-REP"))
    assert_equal "198u", read_b.characters
  end

  def test_dublin_core_table_still_maps_as_before
    record = @package.record("GSB1109-A-ORIG")
    dc = record.to_dublin_core
    assert_equal record["245"]["a"], dc["title"]
    table = MARC::YearCheck::DublinCoreTable.records_json(@package)
    assert_equal 8, table.size
    assert_equal "GSB1109-A-ORIG", table.first { |row| row["001"] == "GSB1109-A-ORIG" }["001"]
  end

  def test_version_one_each_group_passes_but_both_cannot_stamp_together
    report = @checker.run("1")
    data = report.data

    assert_equal "cannot_stamp_all", report.verdict
    assert_equal 0, data["global_solutions_count"]
    assert_equal ["GSB1109-C-SOLO"], report.stamps.map { |stamp| stamp["original_ticket"] }
    assert_equal 1992, report.stamps.first["year"]

    conflict = data["conflicts"]
    assert_equal %w[GSB1109-A-REP GSB1109-B-REP].sort,
                 conflict["minimal_affected_volume_group"].sort
    assert_false conflict["can_cover_all_conflicts"]

    jia = conflict["conflicting_slots"].find { |slot| slot["group_id"] == "jia" }
    yi = conflict["conflicting_slots"].find { |slot| slot["group_id"] == "yi" }
    assert_equal "199u", jia["raw_characters"]
    assert_equal [1985], jia["established_original_years"]
    assert_equal "198u", yi["raw_characters"]
    assert_equal [1975], yi["established_original_years"]

    alone_jia = data["group_alone"].find { |entry| entry["group_id"] == "jia" }
    alone_yi = data["group_alone"].find { |entry| entry["group_id"] == "yi" }
    assert_equal 1985, alone_jia["resolutions"].first["original_year"]
    assert_equal "KS-59324-E1",
                 alone_jia["resolutions"].first["assignments"].first["erratum"]["sheet_id"]
    assert_equal "GSB1109-A-REP",
                 alone_jia["resolutions"].first["assignments"].first["target"]["ticket"]
    assert_equal 1975, alone_yi["resolutions"].first["original_year"]
    assert_equal "GSB1109-B-REP",
                 alone_yi["resolutions"].first["assignments"].first["target"]["ticket"]

    e1 = data["errata"].first
    assert_equal "19u5", e1["mask"]
    assert_equal 2, e1["genuine_correspondence_count"]
    chars = e1["correspondences"].map { |corr| corr["characters"] }.sort
    assert_equal ["198u", "199u"], chars
  end

  def test_version_two_forces_e1_to_jia_and_e2_to_yi_and_stamps_both
    report = @checker.run("2")
    data = report.data

    assert_equal "can_stamp_all", report.verdict
    assert_equal 1, data["global_solutions_count"]

    years = report.stamps.map { |stamp| [stamp["group_id"], stamp["year"]] }.to_h
    assert_equal 1985, years["jia"]
    assert_equal 1975, years["yi"]
    assert_equal 1992, years["bing-solo"]

    assignments = data["assignments"]
    e1_use = assignments.find { |a| a["erratum"]["sheet_id"] == "KS-59324-E1" }
    e2_use = assignments.find { |a| a["erratum"]["sheet_id"] == "KS-59324-E2" }
    assert_not_nil e1_use
    assert_not_nil e2_use
    assert_equal "GSB1109-A-REP", e1_use["target"]["ticket"]
    assert_equal "date2", e1_use["target"]["slot"]
    assert_equal "GSB1109-B-REP", e2_use["target"]["ticket"]
    assert_equal "date2", e2_use["target"]["slot"]
    assert_equal "197u", e2_use["erratum"]["mask"]

    # The report still enumerates E1's two genuine correspondences even though
    # its unique global use is the Jia reprint.
    e1 = data["errata"].find { |erratum| erratum["sheet_id"] == "KS-59324-E1" }
    assert_equal 2, e1["genuine_correspondence_count"]
  end

  def test_unknown_direction_relation_and_copyright_264_are_not_year_evidence
    report = @checker.run("2")
    ignored = report.data["ignored_evidence"]

    unknown = ignored["unknown_direction_relations"].first
    assert_equal "GSB1109-X-RELATED", unknown["from_ticket"]
    assert_true unknown["verified_link"]
    assert_false unknown["used_for_year"]

    copyright_tickets = ignored["copyright_264"].map { |item| item["ticket"] }
    assert_include copyright_tickets, "GSB1109-A-ORIG"
    a_orig_copyright = ignored["copyright_264"].find { |item| item["ticket"] == "GSB1109-A-ORIG" }
    assert_equal "1999", a_orig_copyright["c"]
    assert_false a_orig_copyright["used_for_stamp"]

    # The decoy 1970 record linked by the unknown 787 did not drag Jia to 1970.
    jia = report.data["groups"].find { |group| group["group_id"] == "jia" }
    assert_equal [1985], jia["feasible_dates"]["original"]
  end

  def test_report_files_and_stamped_marc_are_written_and_source_is_untouched
    Dir.mktmpdir do |out|
      v2 = @checker.run("2")
      paths = v2.write(out, apply: true, package: @package)

      assert File.file?(paths[:markdown])
      assert File.file?(paths[:json])
      assert File.file?(paths[:stamps_markdown])
      assert File.file?(paths[:stamped_marc])

      markdown = File.read(paths[:markdown], encoding: "UTF-8")
      assert_include markdown, "离线核年报告 · 勘误版本 v2"
      assert_include markdown, "1985"
      assert_include markdown, "1975"
      assert_include markdown, "同一目标存在多种真实对应"

      readback = {}
      MARC::Reader.new(paths[:stamped_marc]).each do |record|
        ticket = record["001"]&.value
        readback[ticket] = record["008"].value[11, 4] if ticket =~ /-REP$/
      end
      assert_equal "1985", readback["GSB1109-A-REP"]
      assert_equal "1975", readback["GSB1109-B-REP"]

      source = {}
      MARC::Reader.new(File.join(PACKAGE_DIR, "data", "records.mrc")).each do |record|
        ticket = record["001"]&.value
        source[ticket] = record["008"].value[11, 4] if ticket =~ /-REP$/
      end
      assert_equal "199u", source["GSB1109-A-REP"]
      assert_equal "198u", source["GSB1109-B-REP"]
    end
  end
end

class YearCheckRulesTest < Test::Unit::TestCase
  def marc_record(ticket, o008_value, extra_fields = [])
    record = MARC::Record.new
    record.leader[9] = "a"
    record.append(MARC::ControlField.new("001", ticket))
    record.append(MARC::ControlField.new("008", o008_value))
    extra_fields.each { |field| record.append(field) }
    record
  end

  def o008(date_type, date1, date2 = "    ", entry = "800101")
    value = "#{entry}#{date_type}#{date1.to_s.ljust(4, " ")[0, 4]}" \
            "#{date2.to_s.ljust(4, " ")[0, 4]}#{" " * 25}"
    raise "bad 008 length #{value.length}" unless value.length == 40
    value
  end

  def pub_date(date, indicator2 = "1")
    MARC::DataField.new("264", " ", indicator2, ["c", date])
  end

  def link(tag, target)
    MARC::DataField.new(tag, "0", "0", ["w", target])
  end

  def package_with(records:, groups:, errata:)
    errata_list = Array(errata).map { |hash| MARC::YearCheck::Erratum.new(hash) }
    errata_list.each { |erratum| erratum.receipt_version = "1" }
    alignment = { "title" => "in-memory rules package", "groups" => groups,
                  "standalone" => [], "relations" => [] }
    MARC::YearCheck::Package.new(records: records, alignment: alignment,
                                 errata_versions: { "1" => errata_list })
  end

  def test_identical_wording_errata_are_kept_separate_by_original_ticket
    records = {
      "P-ORIG" => marc_record("P-ORIG", o008("s", "19u5"), [pub_date("19u5")]),
      "P-TRANS" => marc_record("P-TRANS", o008("s", "1990"),
                                [pub_date("1990"), link("765", "P-ORIG")]),
      "P-REP" => marc_record("P-REP", o008("r", "2000", "199u"),
                              [pub_date("2000"), link("775", "P-ORIG")]),
      "Q-ORIG" => marc_record("Q-ORIG", o008("s", "19u5"), [pub_date("19u5")]),
      "Q-TRANS" => marc_record("Q-TRANS", o008("s", "1980"),
                                [pub_date("1980"), link("765", "Q-ORIG")]),
      "Q-REP" => marc_record("Q-REP", o008("r", "2000", "198u"),
                              [pub_date("2000"), link("775", "Q-ORIG")])
    }
    groups = [
      {
        "id" => "p", "label" => "P", "original_ticket" => "P-ORIG",
        "proven_ranges" => [{ "ticket" => "P-ORIG", "min" => 1980, "max" => 1999 }],
        "volumes" => [
          { "role" => "original", "ticket" => "P-ORIG",
            "date_refs" => [{ "tag" => "008", "slot" => "date1" },
                            { "tag" => "264", "ind2" => "1", "subfield" => "c" }] },
          { "role" => "translation", "ticket" => "P-TRANS",
            "date_refs" => [{ "tag" => "008", "slot" => "date1" },
                            { "tag" => "264", "ind2" => "1", "subfield" => "c" }],
            "relation" => { "kind" => "translation_of", "direction" => "known",
                            "target_ticket" => "P-ORIG",
                            "ref" => { "tag" => "765", "subfield" => "w" } } },
          { "role" => "reprint", "ticket" => "P-REP",
            "date_refs" => [{ "tag" => "008", "slot" => "date1" },
                            { "tag" => "264", "ind2" => "1", "subfield" => "c" }],
            "original_date_ref" => { "tag" => "008", "slot" => "date2" },
            "relation" => { "kind" => "reprint_of", "direction" => "known",
                            "target_ticket" => "P-ORIG",
                            "ref" => { "tag" => "775", "subfield" => "w" } } }
        ]
      },
      {
        "id" => "q", "label" => "Q", "original_ticket" => "Q-ORIG",
        "proven_ranges" => [{ "ticket" => "Q-ORIG", "min" => 1970, "max" => 1989 }],
        "volumes" => [
          { "role" => "original", "ticket" => "Q-ORIG",
            "date_refs" => [{ "tag" => "008", "slot" => "date1" },
                            { "tag" => "264", "ind2" => "1", "subfield" => "c" }] },
          { "role" => "translation", "ticket" => "Q-TRANS",
            "date_refs" => [{ "tag" => "008", "slot" => "date1" },
                            { "tag" => "264", "ind2" => "1", "subfield" => "c" }],
            "relation" => { "kind" => "translation_of", "direction" => "known",
                            "target_ticket" => "Q-ORIG",
                            "ref" => { "tag" => "765", "subfield" => "w" } } },
          { "role" => "reprint", "ticket" => "Q-REP",
            "date_refs" => [{ "tag" => "008", "slot" => "date1" },
                            { "tag" => "264", "ind2" => "1", "subfield" => "c" }],
            "original_date_ref" => { "tag" => "008", "slot" => "date2" },
            "relation" => { "kind" => "reprint_of", "direction" => "known",
                            "target_ticket" => "Q-ORIG",
                            "ref" => { "tag" => "775", "subfield" => "w" } } }
        ]
      }
    ]
    identical_wording = "两张词形完全相同的勘误"
    errata = [
      { "sheet_id" => "S1", "source_ticket" => "P-REP", "wording" => identical_wording,
        "mask" => "19u5", "targets" => [{ "ticket" => "P-REP", "tag" => "008", "slot" => "date2" }] },
      { "sheet_id" => "S2", "source_ticket" => "Q-REP", "wording" => identical_wording,
        "mask" => "19u5", "targets" => [{ "ticket" => "Q-REP", "tag" => "008", "slot" => "date2" }] }
    ]

    package = package_with(records: records, groups: groups, errata: errata)
    report = MARC::YearCheck::Checker.new(package).run("1")

    assert_equal "can_stamp_all", report.verdict
    assert_equal 2, report.data["errata"].size
    assert_equal 2, report.data["errata"].map { |e| e["uid"] }.uniq.size
    used = report.data["assignments"].map { |a| [a["erratum"]["sheet_id"], a["target"]["ticket"]] }.sort
    assert_equal [["S1", "P-REP"], ["S2", "Q-REP"]], used
    years = report.stamps.map { |s| [s["group_id"], s["year"]] }.to_h
    assert_equal 1985, years["p"]
    assert_equal 1975, years["q"]
  end

  def test_translation_earlier_than_original_is_rejected
    build_translation_package = lambda do |translation_year|
      records = {
        "T-ORIG" => marc_record("T-ORIG", o008("s", "19u5"), [pub_date("19u5")]),
        "T-TRANS" => marc_record("T-TRANS", o008("s", translation_year.to_s),
                                 [pub_date(translation_year.to_s), link("765", "T-ORIG")])
      }
      groups = [
        {
          "id" => "t", "label" => "T", "original_ticket" => "T-ORIG",
          "proven_ranges" => [{ "ticket" => "T-ORIG", "min" => 1980, "max" => 1999 }],
          "volumes" => [
            { "role" => "original", "ticket" => "T-ORIG",
              "date_refs" => [{ "tag" => "008", "slot" => "date1" },
                              { "tag" => "264", "ind2" => "1", "subfield" => "c" }] },
            { "role" => "translation", "ticket" => "T-TRANS",
              "date_refs" => [{ "tag" => "008", "slot" => "date1" },
                              { "tag" => "264", "ind2" => "1", "subfield" => "c" }],
              "relation" => { "kind" => "translation_of", "direction" => "known",
                              "target_ticket" => "T-ORIG",
                              "ref" => { "tag" => "765", "subfield" => "w" } } }
          ]
        }
      ]
      package_with(records: records, groups: groups, errata: [])
    end

    early = MARC::YearCheck::Checker.new(build_translation_package.call(1970)).run("1")
    assert_equal "cannot_stamp_all", early.verdict
    assert_false early.data["groups"].first["stampable"]

    on_time = MARC::YearCheck::Checker.new(build_translation_package.call(1990)).run("1")
    assert_equal "can_stamp_all", on_time.verdict
    assert_equal 1985, on_time.stamps.first["year"]
  end

  def test_copyright_and_other_indicator2_264_do_not_set_year
    records = {
      "U-ORIG" => marc_record("U-ORIG", o008("s", "19u5"),
                               [pub_date("19u5", "1"), pub_date("1970", "4"),
                                pub_date("1960", "0")]),
      "U-TRANS" => marc_record("U-TRANS", o008("s", "1990"),
                                [pub_date("1990"), link("765", "U-ORIG")])
    }
    groups = [
      {
        "id" => "u", "label" => "U", "original_ticket" => "U-ORIG",
        "proven_ranges" => [{ "ticket" => "U-ORIG", "min" => 1980, "max" => 1999 }],
        "volumes" => [
          { "role" => "original", "ticket" => "U-ORIG",
            "date_refs" => [{ "tag" => "008", "slot" => "date1" },
                            { "tag" => "264", "ind2" => "1", "subfield" => "c" }] },
          { "role" => "translation", "ticket" => "U-TRANS",
            "date_refs" => [{ "tag" => "008", "slot" => "date1" },
                            { "tag" => "264", "ind2" => "1", "subfield" => "c" }],
            "relation" => { "kind" => "translation_of", "direction" => "known",
                            "target_ticket" => "U-ORIG",
                            "ref" => { "tag" => "765", "subfield" => "w" } } }
        ]
      }
    ]
    package = package_with(records: records, groups: groups, errata: [])
    report = MARC::YearCheck::Checker.new(package).run("1")

    assert_equal "can_stamp_all", report.verdict
    assert_equal 1985, report.stamps.first["year"]
    copyright = report.data["ignored_evidence"]["copyright_264"]
    assert_equal ["1970"], copyright.map { |item| item["c"] }
    non_publication = report.data["ignored_evidence"]["non_publication_264"]
    assert_equal ["1960"], non_publication.map { |item| item["c"] }
  end
end

class YearCheckCLITest < Test::Unit::TestCase
  PACKAGE_DIR = File.expand_path("../examples/yearcheck", __dir__)

  def capture_stdout
    original = $stdout
    captured = StringIO.new
    $stdout = captured
    result = yield
    result
  ensure
    $stdout = original
  end

  def test_cli_check_writes_versioned_reports_and_strict_exit
    Dir.mktmpdir do |out|
      code = capture_stdout do
        MARC::YearCheck::CLI.run(["check", "--dir", PACKAGE_DIR, "--version", "1", "--out", out])
      end
      assert_equal 0, code
      assert File.file?(File.join(out, "year-check-report-v1.md"))
      assert File.file?(File.join(out, "year-check-report-v1.json"))
      assert File.file?(File.join(out, "stamps-v1.md"))
      assert File.file?(File.join(out, "dublin-core.json"))

      strict_code = capture_stdout do
        MARC::YearCheck::CLI.run(["check", "--dir", PACKAGE_DIR, "--version", "1",
                                  "--out", out, "--strict"])
      end
      assert_equal 1, strict_code
    end

    Dir.mktmpdir do |out|
      code = capture_stdout do
        MARC::YearCheck::CLI.run(["check", "--dir", PACKAGE_DIR, "--out", out, "--apply"])
      end
      assert_equal 0, code
      assert File.file?(File.join(out, "year-check-report-v2.md"))
      assert File.file?(File.join(out, "records.stamped-v2.mrc"))

      dc_path = File.join(out, "dc.json")
      dc_code = capture_stdout do
        MARC::YearCheck::CLI.run(["dc", "--marc", File.join(PACKAGE_DIR, "data", "records.mrc"),
                                  "--out", dc_path])
      end
      assert_equal 0, dc_code
      rows = JSON.parse(File.read(dc_path))
      assert_equal 8, rows.size
      assert_not_nil rows.find { |row| row["001"] == "GSB1109-A-ORIG" }
    end
  end
end
