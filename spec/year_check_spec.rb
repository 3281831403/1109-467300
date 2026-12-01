require "marc"
require "tmpdir"

RSpec.describe MARC::YearCheck do
  PACKAGE_DIR = File.expand_path("../examples/yearcheck", __dir__)

  let(:package) { MARC::YearCheck::Package.from_directory(PACKAGE_DIR) }
  let(:checker) { described_class::Checker.new(package) }

  describe MARC::YearCheck::DateMask do
    it "expands each u as exactly one digit position" do
      expect(described_class.new("19u5").candidates).to eq(
        [1905, 1915, 1925, 1935, 1945, 1955, 1965, 1975, 1985, 1995]
      )
      expect(described_class.new("197u").resolve(1975)).to eq("1975")
      expect { described_class.new("19x5") }.to raise_error(ArgumentError)
    end
  end

  describe "the GSB1109 two-batch scenario" do
    it "v1 lets each group pass alone but cannot stamp both together" do
      report = checker.run("1")
      expect(report.verdict).to eq("cannot_stamp_all")
      expect(report.data["global_solutions_count"]).to eq(0)
      expect(report.stamps.map { |s| [s["group_id"], s["year"]] }).to eq([["bing-solo", 1992]])

      conflict = report.data["conflicts"]
      expect(conflict["minimal_affected_volume_group"].sort).to eq(%w[GSB1109-A-REP GSB1109-B-REP].sort)
      jia = conflict["conflicting_slots"].find { |s| s["group_id"] == "jia" }
      yi = conflict["conflicting_slots"].find { |s| s["group_id"] == "yi" }
      expect(jia["raw_characters"]).to eq("199u")
      expect(jia["established_original_years"]).to eq([1985])
      expect(yi["raw_characters"]).to eq("198u")
      expect(yi["established_original_years"]).to eq([1975])

      alone_jia = report.data["group_alone"].find { |e| e["group_id"] == "jia" }
      alone_yi = report.data["group_alone"].find { |e| e["group_id"] == "yi" }
      expect(alone_jia["resolutions"].first["original_year"]).to eq(1985)
      expect(alone_yi["resolutions"].first["original_year"]).to eq(1975)

      e1 = report.data["errata"].first
      expect(e1["genuine_correspondence_count"]).to eq(2)
    end

    it "v2 assigns E1 to Jia reprint and E2 to Yi reprint and stamps both" do
      report = checker.run("2")
      expect(report.verdict).to eq("can_stamp_all")
      expect(report.data["global_solutions_count"]).to eq(1)

      years = report.stamps.map { |s| [s["group_id"], s["year"]] }.to_h
      expect(years).to eq("jia" => 1985, "yi" => 1975, "bing-solo" => 1992)

      by_sheet = report.data["assignments"].map { |a| [a["erratum"]["sheet_id"], a["target"]] }.to_h
      expect(by_sheet["KS-59324-E1"]["ticket"]).to eq("GSB1109-A-REP")
      expect(by_sheet["KS-59324-E1"]["slot"]).to eq("date2")
      expect(by_sheet["KS-59324-E2"]["ticket"]).to eq("GSB1109-B-REP")
      expect(by_sheet["KS-59324-E2"]["slot"]).to eq("date2")
    end

    it "does not use the direction-unknown 787 link or copyright 264 dates" do
      report = checker.run("2")
      unknown = report.data["ignored_evidence"]["unknown_direction_relations"].first
      expect(unknown["from_ticket"]).to eq("GSB1109-X-RELATED")
      expect(unknown["used_for_year"]).to be false
      jia = report.data["groups"].find { |g| g["group_id"] == "jia" }
      expect(jia["feasible_dates"]["original"]).to eq([1985])
    end

    it "writes versioned markdown/json reports and a stamped MARC copy" do
      Dir.mktmpdir do |out|
        report = checker.run("2")
        paths = report.write(out, apply: true, package: package)
        expect(File.file?(paths[:markdown])).to be true
        expect(File.file?(paths[:json])).to be true
        expect(File.file?(paths[:stamped_marc])).to be true

        readback = {}
        MARC::Reader.new(paths[:stamped_marc]).each do |record|
          ticket = record["001"]&.value
          readback[ticket] = record["008"].value[11, 4] if ticket =~ /-REP$/
        end
        expect(readback["GSB1109-A-REP"]).to eq("1985")
        expect(readback["GSB1109-B-REP"]).to eq("1975")
      end
    end
  end
end
