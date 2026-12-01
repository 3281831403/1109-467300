# frozen_string_literal: true

require "net/imap"
require "test/unit"
require "json"
require "stringio"
require "digest/sha2"

class AttachmentAcceptanceSectionKeyTest < Net::IMAP::TestCase
  Module = Net::IMAP::AttachmentAcceptance

  def parse(key)
    Module.parse_section_key(key)
  end

  test "parses a folded BODY fragment key with its raw origin offset" do
    spec = parse("BODY[2]<0>")
    assert_equal :body, spec[:kind]
    assert_equal "2", spec[:section]
    assert_equal 0, spec[:offset]
  end

  test "parses a later BODY fragment offset that crosses the fold" do
    spec = parse("BODY[2]<3>")
    assert_equal :body, spec[:kind]
    assert_equal "2", spec[:section]
    assert_equal 3, spec[:offset]
  end

  test "parses BINARY segment keys using the decoded offset domain" do
    spec = parse("BINARY[2]<2>")
    assert_equal :binary, spec[:kind]
    assert_equal "2", spec[:section]
    assert_equal 2, spec[:offset]
  end

  test "parses BINARY.SIZE metadata keys" do
    spec = parse("BINARY.SIZE[2]")
    assert_equal :binary_size, spec[:kind]
    assert_equal "2", spec[:section]
    assert_equal 0, spec[:offset]
  end

  test "keeps nested part paths and large offsets" do
    spec = parse("BODY[1.2.3]<7654>")
    assert_equal :body, spec[:kind]
    assert_equal "1.2.3", spec[:section]
    assert_equal 7654, spec[:offset]
  end

  test "accepts the PEEK suffix even though responses omit it" do
    spec = parse("BODY.PEEK[2]<10>")
    assert_equal :body, spec[:kind]
    assert_equal "2", spec[:section]
    assert_equal 10, spec[:offset]
  end

  test "ignores unrelated fetch attributes" do
    assert_nil parse("UID")
    assert_nil parse("FLAGS")
    assert_nil parse("BODYSTRUCTURE")
  end
end

class AttachmentAcceptanceScenarioTest < Net::IMAP::TestCase
  Module = Net::IMAP::AttachmentAcceptance
  Scenario = Module::Scenario

  def setup
    super
    @result = Scenario.run
    @ledger = @result[:ledger]
    @stages = @result[:stages]
    @s17 = @ledger.report_for(
      mailbox: Scenario::MAILBOX,
      uidvalidity: Scenario::UIDVALIDITY,
      uid: Scenario::UID,
      part: Scenario::PART
    )
  end

  def coverage(report, offset)
    report.coverage(offset)
  end

  def binary_locators(conflict)
    conflict.candidates.flat_map do |candidate|
      candidate.evidence.flat_map(&:sources)
    end
  end

  test "generated packets are real IMAP wire responses parsed by Net::IMAP" do
    fold_packet = Scenario.batch["packets"][1]
    assert_equal "body-d-fold", fold_packet["id"]
    parsed = Net::IMAP::ResponseParser.new.parse(fold_packet["raw_response"])
    fetch_data = parsed.data
    assert_equal "D\r\n", fetch_data.attr["BODY[2]<3>"]
    assert_equal 3, fetch_data.attr["BODY[2]<3>"].bytesize

    first = Net::IMAP::ResponseParser.new.parse(Scenario.batch["packets"][0]["raw_response"]).data
    assert_equal "QUJ", first.attr["BODY[2]<0>"]
  end

  test "after QUJ and D CRLF the cut first Base64 group is stitched across packets" do
    report = @stages[1][:report] # after body-quj + body-d-fold
    assert_nil report.size_hint
    assert_equal [0, 1, 2], report.offsets.map(&:offset)
    assert_equal [65, 66, 67], report.offsets.map(&:value)
    assert_equal %w[A B C], report.offsets.map { |entry| [entry.value].pack("C") }

    c = coverage(report, 2)
    assert_equal :verified, c.status
    assert_equal 1, c.evidence.size
    body_evidence = c.evidence.first
    assert_equal "base64_quantum", body_evidence.derivation["type"]
    assert_equal "QUJD", body_evidence.derivation["group"]
    assert_equal [0, 1, 2, 3], body_evidence.sources.map(&:raw_offset)
    assert_equal ["body-quj", "body-quj", "body-quj", "body-d-fold"],
                 body_evidence.sources.map(&:packet_id)

    d_char = body_evidence.sources.last
    assert_equal "BODY[2]<3>", d_char.attribute
    assert_equal 0, d_char.index
    assert_equal 3, d_char.raw_offset
    assert_equal 68, d_char.byte
    assert_equal "D\r\n", d_char.excerpt

    fragment = report.fragments.first
    assert_equal 0, fragment.start_offset
    assert_equal 2, fragment.end_offset
    assert_equal "ABC", fragment.data
    assert_equal ["body-base64"], fragment.evidence_kinds
    assert_equal %w[body-d-fold body-quj], fragment.packet_ids
    assert_equal Digest::SHA256.hexdigest("ABC"), fragment.sha256
  end

  test "BINARY CDE at decoded offset 2 corroborates C and backs D E" do
    report = @stages[2][:report] # after binary-cde + BINARY.SIZE=6
    assert_equal 6, report.size_hint
    assert_equal "binary-cde", report.size_hint_sources.last[:packet_id]
    assert_equal "BINARY.SIZE[2]", report.size_hint_sources.last[:attribute]

    assert_equal (0..5).to_a, report.offsets.map(&:offset)
    assert_equal [:verified, :verified, :verified, :verified, :verified, :missing],
                 report.offsets.map(&:status)

    c = coverage(report, 2)
    assert_equal 67, c.value
    assert_equal 2, c.evidence.size
    assert_includes c.evidence.map { |e| e.derivation.nil? }, true
    binary_c = c.evidence.find { |e| e.derivation.nil? }
    locator = binary_c.sources.first
    assert_equal :binary, locator.kind
    assert_equal "BINARY[2]<2>", locator.attribute
    assert_equal 2, locator.segment_offset
    assert_equal 0, locator.index
    assert_equal 2, locator.decoded_offset
    assert_nil locator.raw_offset
    assert_equal 67, locator.byte
    assert_equal "CDE", locator.excerpt

    d = coverage(report, 3)
    e = coverage(report, 4)
    assert_equal 68, d.value
    assert_equal 1, d.evidence.first.sources.first.index
    assert_equal 3, d.evidence.first.sources.first.decoded_offset
    assert_equal 69, e.value
    assert_equal 2, e.evidence.first.sources.first.index
    assert_equal 4, e.evidence.first.sources.first.decoded_offset

    f = coverage(report, 5)
    assert_equal :missing, f.status
    assert_empty f.evidence

    assert_equal 1, report.fragments.size
    fragment = report.fragments.first
    assert_equal [0, 4], [fragment.start_offset, fragment.end_offset]
    assert_equal "ABCDE", fragment.data
    assert_includes fragment.evidence_kinds, "body-base64"
    assert_includes fragment.evidence_kinds, "binary"
    assert_equal %w[binary-cde body-d-fold body-quj], fragment.packet_ids

    # BINARY.SIZE=6 is not read coverage: F must not appear.
    assert_equal [5], report.missing_offsets
    assert_nil report.to_h["offsets"][5]["value"]
    json = JSON.parse(report.to_json)
    assert_equal "missing", json["offsets"][5]["status"]
    assert_nil json["offsets"][5]["value"]
    assert_equal 6, json["binary_size_hint"]["value"]
    assert_equal false, json["binary_size_hint"]["proves_byte_coverage"]
  end

  test "overlapping XDE response makes decoded offset 2 an explicit conflict" do
    report = @stages[3][:report] # after binary-xde-conflict
    assert_equal [2], report.conflict_offsets
    conflict = report.conflicts.first
    assert_equal 2, conflict.offset

    c2 = coverage(report, 2)
    assert_equal :conflict, c2.status
    assert_nil c2.value
    assert_equal [67, 88], c2.candidates.map(&:value)
    assert_equal %w[C X], c2.candidates.map { |candidate| [candidate.value].pack("C") }

    c_candidate = c2.candidates.find { |candidate| candidate.value == 67 }
    x_candidate = c2.candidates.find { |candidate| candidate.value == 88 }
    assert c_candidate.evidence.any? { |e| e.derivation.nil? } # CDE BINARY
    assert c_candidate.evidence.any? { |e| e.derivation&.[]("group") == "QUJD" } # BODY
    assert_equal 1, x_candidate.evidence.size
    assert_nil x_candidate.evidence.first.derivation

    locators = binary_locators(conflict)
    cde = locators.find { |locator| locator.packet_id == "binary-cde" && locator.kind == :binary }
    xde = locators.find { |locator| locator.packet_id == "binary-xde-conflict" && locator.kind == :binary }
    assert_not_nil cde, "CDE response position must be locatable"
    assert_not_nil xde, "XDE response position must be locatable"

    assert_equal "BINARY[2]<2>", cde.attribute
    assert_equal 3, cde.response_seq
    assert_equal 2, cde.segment_offset
    assert_equal 0, cde.index
    assert_equal 2, cde.decoded_offset
    assert_equal 67, cde.byte
    assert_equal "CDE", cde.excerpt

    assert_equal "BINARY[2]<2>", xde.attribute
    assert_equal 4, xde.response_seq
    assert_equal 2, xde.segment_offset
    assert_equal 0, xde.index
    assert_equal 2, xde.decoded_offset
    assert_equal 88, xde.byte
    assert_equal "XDE", xde.excerpt

    # D and E are agreed by both overlapping responses.
    [3, 4].each do |offset|
      entry = coverage(report, offset)
      assert_equal :verified, entry.status
      assert_equal 2, entry.evidence.size, "offset #{offset} has CDE + XDE witnesses"
      assert_equal ["binary-cde", "binary-xde-conflict"],
                   entry.evidence.map { |e| e.sources.first.packet_id }.sort
    end

    # Conflicts and the missing F break the run into exactly two fragments.
    assert_equal 2, report.fragments.size
    first, second = report.fragments
    assert_equal [0, 1, "AB"], [first.start_offset, first.end_offset, first.data]
    assert_equal ["body-base64"], first.evidence_kinds
    assert_equal %w[body-d-fold body-quj], first.packet_ids
    assert_equal [3, 4, "DE"], [second.start_offset, second.end_offset, second.data]
    assert_equal ["binary"], second.evidence_kinds
    assert_equal %w[binary-cde binary-xde-conflict], second.packet_ids

    assert_equal [2], report.conflict_offsets
    assert_equal [5], report.missing_offsets

    json = JSON.parse(report.to_json)
    conflict_json = json["conflicts"].first
    assert_equal 2, conflict_json["offset"]
    location_packets = conflict_json["candidates"].flat_map { |c| c["locations"] }.map { |l| l["packet_id"] }
    assert_includes location_packets, "binary-cde"
    assert_includes location_packets, "binary-xde-conflict"
    assert json["fragments"].none? { |f| f["data"] == "ABCDEF" }
  end

  test "same UID and part under another UIDVALIDITY stays in its own scope" do
    assert_equal 2, @ledger.sources.size
    assert_equal [
      ["INBOX", 17, 42, "2"],
      ["INBOX", 73, 42, "2"],
    ], @ledger.sources.map(&:key).sort_by { |key| key[1] }

    foreign = @ledger.report_for(
      mailbox: Scenario::MAILBOX,
      uidvalidity: Scenario::FOREIGN_UIDVALIDITY,
      uid: Scenario::UID,
      part: Scenario::PART
    )
    assert_equal [0, 1, 2, 3, 4, 5], foreign.offsets.map(&:offset)
    assert_equal [:missing, :missing, :missing, :verified, :verified, :verified],
                 foreign.offsets.map(&:status)
    assert_equal [68, 69, 70], foreign.offsets[3..5].map(&:value)
    fragment = foreign.fragments.first
    assert_equal [3, 5], [fragment.start_offset, fragment.end_offset]
    assert_equal "DEF", fragment.data
    assert_equal ["foreign-revg"], fragment.packet_ids

    # The foreign REVG must not fill scope 17's unproven F.
    assert_equal :missing, coverage(@s17, 5).status
    assert_equal [5], @s17.missing_offsets
    assert_equal [2], @s17.conflict_offsets
    s17_packets = @s17.fragments.flat_map(&:packet_ids)
    assert_not_includes s17_packets, "foreign-revg"
    assert @s17.offsets.all? { |entry|
      entry.status != :verified || entry.value != 70 || entry.offset != 5
    }
  end

  test "the stored batch JSON fixture ingests to the same acceptance record" do
    fixture = File.expand_path(
      "../fixtures/attachment_acceptance/batch.json", __dir__
    )
    assert File.file?(fixture)
    ledger = Net::IMAP::AttachmentAcceptance::Ledger.new.ingest_batch_file(fixture)
    reports = ledger.reports
    assert_equal 2, reports.size

    s17 = reports.find { |report| report.source.uidvalidity == 17 }
    s73 = reports.find { |report| report.source.uidvalidity == 73 }
    assert_equal [2], s17.conflict_offsets
    assert_equal [5], s17.missing_offsets
    assert_equal ["AB", "DE"], s17.fragments.map(&:data)
    assert_equal ["DEF"], s73.fragments.map(&:data)

    record = JSON.parse(ledger.to_json)
    assert_equal 2, record["scopes"].size
    offsets = record["scopes"].first["offsets"]
    assert_equal "conflict", offsets[2]["status"]
    assert_equal [67, 88], offsets[2]["candidates"].map { |c| c["value"] }
  end

  test "CLI demo prints the record and can emit JSON to stdout" do
    stdout = StringIO.new
    stderr = StringIO.new
    status = Module::CLI.new(stdout: stdout, stderr: stderr).run(["demo", "--json", "-"])
    assert_equal 0, status
    text = stdout.string
    assert_includes text, "单附件验收覆盖记录"
    assert_includes text, "CONFLICT"
    assert_includes text, "binary-cde"
    assert_includes text, "binary-xde-conflict"
    assert_includes text, "XDE"
    assert_includes text, "MISSING"
    assert_includes text, "确已能入仓的片段"
    assert_includes text, "storable fragments"
    assert_equal "", stderr.string
  end

  test "CLI ingest reads the fixture and writes a JSON report" do
    fixture = File.expand_path(
      "../fixtures/attachment_acceptance/batch.json", __dir__
    )
    stdout = StringIO.new
    status = Module::CLI.new(stdout: stdout).run(["ingest", fixture, "--format", "json"])
    assert_equal 0, status
    record = JSON.parse(stdout.string)
    assert_equal 2, record["scopes"].size
  end

  test "CLI help and unknown command use stable exit codes" do
    stdout = StringIO.new
    stderr = StringIO.new
    cli = Module::CLI.new(stdout: stdout, stderr: stderr)
    assert_equal 0, cli.run(["--help"])
    assert_includes stdout.string, "attachment-acceptance COMMAND"
    assert_equal 2, cli.run(["bogus-command"])
    assert_includes stderr.string, "unknown command"
  end

  test "CLI ingest --out writes the JSON artifact under tmp" do
    fixture = File.expand_path(
      "../fixtures/attachment_acceptance/batch.json", __dir__
    )
    out_path = File.expand_path("../../../tmp/attachment_acceptance_cli_test.json", __dir__)
    File.delete(out_path) if File.exist?(out_path)
    begin
      stdout = StringIO.new
      status = Module::CLI.new(stdout: stdout).run(
        ["ingest", fixture, "--out", out_path]
      )
      assert_equal 0, status
      assert File.file?(out_path)
      record = JSON.parse(File.read(out_path))
      assert_equal 2, record["scopes"].size
      assert_includes stdout.string, "wrote coverage record"
    ensure
      File.delete(out_path) if File.exist?(out_path)
    end
  end
end

class AttachmentAcceptanceUnitTest < Net::IMAP::TestCase
  Module = Net::IMAP::AttachmentAcceptance

  def source(**overrides)
    Module::Source.new(
      mailbox: "INBOX", uidvalidity: 17, uid: 42, part: "2", **overrides
    )
  end

  test "BINARY.SIZE alone never creates byte coverage or fragments" do
    acceptor = Module::Acceptor.new(source)
    acceptor.add_binary_size(6, packet_id: "size-only", attribute: "BINARY.SIZE[2]")
    report = acceptor.report
    assert_equal 6, report.size_hint
    assert_equal (0...6).to_a, report.offsets.map(&:offset)
    assert report.offsets.all? { |entry| entry.status == :missing }
    assert_empty report.fragments
    json = JSON.parse(report.to_json)
    assert json["offsets"].all? { |entry| entry["status"] == "missing" }
    assert_empty json["fragments"]
    assert_equal false, json["binary_size_hint"]["proves_byte_coverage"]
  end

  test "BINARY offsets map to the decoded body domain" do
    acceptor = Module::Acceptor.new(source)
    acceptor.add_binary_segment(
      packet_id: "p-bin", attribute: "BINARY[2]<2>", offset: 2, data: "CDE"
    )
    report = acceptor.report
    assert_equal [0, 1, 2, 3, 4], report.offsets.map(&:offset)
    assert_equal %i[missing missing verified verified verified],
                 report.offsets.map(&:status)
    c = report.coverage(2)
    assert_equal 67, c.value
    locator = c.evidence.first.sources.first
    assert_equal 2, locator.decoded_offset
    assert_nil locator.raw_offset
    assert_equal 0, locator.index
    assert_equal "CDE", locator.excerpt
    assert_equal [2, 4], [report.fragments.first.start_offset,
                          report.fragments.first.end_offset]
    assert_equal "CDE", report.fragments.first.data
  end

  test "BODY offsets count folded raw bytes and adjacent segments stitch a cut group" do
    acceptor = Module::Acceptor.new(source)
    acceptor.add_anchor(raw_offset: 0, decoded_offset: 0)
    acceptor.add_body_segment(
      packet_id: "p1", attribute: "BODY[2]<0>", offset: 0, data: "QU"
    )
    acceptor.add_body_segment(
      packet_id: "p2", attribute: "BODY[2]<2>", offset: 2, data: "JD"
    )
    report = acceptor.report
    assert_equal %w[A B C], report.offsets.map { |e| [e.value].pack("C") }
    sources = report.coverage(0).evidence.first.sources
    assert_equal [0, 1, 2, 3], sources.map(&:raw_offset)
    assert_equal %w[p1 p1 p2 p2], sources.map(&:packet_id)
    j_locator = sources[2]
    d_locator = sources[3]
    assert_equal "p2", d_locator.packet_id
    assert_equal 1, d_locator.index
    assert_equal 3, d_locator.raw_offset
    assert_equal 74, j_locator.byte
  end

  test "a segment spanning the CRLF fold places the next quantum at raw offset 6" do
    acceptor = Module::Acceptor.new(source)
    acceptor.add_anchor(raw_offset: 6, decoded_offset: 3)
    # offset 4: CR(4) LF(5) R(6) E(7) V(8) G(9)
    acceptor.add_body_segment(
      packet_id: "p-fold", attribute: "BODY[2]<4>", offset: 4, data: "\r\nREVG"
    )
    report = acceptor.report
    fragment = report.fragments.first
    assert_equal [3, 5], [fragment.start_offset, fragment.end_offset]
    assert_equal "DEF", fragment.data
    r_locator = report.coverage(3).evidence.first.sources.first
    assert_equal 6, r_locator.raw_offset
    assert_equal 2, r_locator.index
    assert_equal 82, r_locator.byte
  end

  test "unanimous overlapping re-reads corroborate instead of conflicting" do
    acceptor = Module::Acceptor.new(source)
    acceptor.add_binary_segment(
      packet_id: "p1", attribute: "BINARY[2]<2>", offset: 2, data: "CDE"
    )
    acceptor.add_binary_segment(
      packet_id: "p2", attribute: "BINARY[2]<2>", offset: 2, data: "CDE"
    )
    report = acceptor.report
    assert_empty report.conflicts
    assert_equal :verified, report.coverage(2).status
    assert_equal 2, report.coverage(2).evidence.size
    assert_equal "CDE", report.fragments.first.data
  end

  test "a raw BODY character disagreement propagates to decoded conflict" do
    acceptor = Module::Acceptor.new(source)
    acceptor.add_anchor(raw_offset: 0, decoded_offset: 0)
    acceptor.add_body_segment(
      packet_id: "p-good", attribute: "BODY[2]<0>", offset: 0, data: "QUJD"
    )
    acceptor.add_body_segment(
      packet_id: "p-bad", attribute: "BODY[2]<0>", offset: 0, data: "XUJD"
    )
    report = acceptor.report
    assert_equal [0], report.conflict_offsets
    offset0 = report.coverage(0)
    assert_equal :conflict, offset0.status
    assert_equal [65, 93], offset0.candidates.map(&:value).sort
    # The unchanged tail bytes of the quantum stay verified.
    assert_equal :verified, report.coverage(1).status
    assert_equal :verified, report.coverage(2).status
  end

  test "the four source coordinates scope evidence independently" do
    ledger = Module::Ledger.new
    ledger.ingest_attrs(
      { "UID" => 1, "BINARY[2]<0>" => "A" },
      mailbox: "INBOX", uidvalidity: 10
    )
    ledger.ingest_attrs(
      { "UID" => 1, "BINARY[2]<0>" => "A" },
      mailbox: "Archive", uidvalidity: 10
    )
    ledger.ingest_attrs(
      { "UID" => 1, "BINARY[3]<0>" => "A" },
      mailbox: "INBOX", uidvalidity: 10
    )
    ledger.ingest_attrs(
      { "UID" => 2, "BINARY[2]<0>" => "A" },
      mailbox: "INBOX", uidvalidity: 10
    )
    ledger.ingest_attrs(
      { "UID" => 1, "BINARY[2]<0>" => "A" },
      mailbox: "INBOX", uidvalidity: 11
    )
    assert_equal 5, ledger.sources.size
    keys = ledger.sources.map(&:key)
    assert_includes keys, ["INBOX", 10, 1, "2"]
    assert_includes keys, ["Archive", 10, 1, "2"]
    assert_includes keys, ["INBOX", 10, 1, "3"]
    assert_includes keys, ["INBOX", 10, 2, "2"]
    assert_includes keys, ["INBOX", 11, 1, "2"]

    # The foreign UIDVALIDITY scope does not touch the original one.
    original = ledger.report_for(mailbox: "INBOX", uidvalidity: 10, uid: 1, part: "2")
    foreign = ledger.report_for(mailbox: "INBOX", uidvalidity: 11, uid: 1, part: "2")
    assert_equal "A", original.fragments.first.data
    assert_equal ["packet-001"], original.fragments.first.packet_ids
    assert_equal ["packet-005"], foreign.fragments.first.packet_ids
  end

  test "ingest_fetch_results consumes Net::IMAP fetch result objects" do
    fetch_data = Net::IMAP::FetchData.new(
      7,
      "UID" => 42,
      "BINARY[2]<2>" => "CDE",
      "BINARY.SIZE[2]" => 6
    )
    ledger = Module::Ledger.new
    ledger.ingest_fetch_results([fetch_data], mailbox: "INBOX", uidvalidity: 17)
    report = ledger.report_for(mailbox: "INBOX", uidvalidity: 17, uid: 42, part: "2")
    assert_equal ["CDE"], report.fragments.map(&:data)
    fragment = report.fragments.first
    assert_equal [2, 4], [fragment.start_offset, fragment.end_offset]
    assert_equal "CDE", fragment.data
    assert_equal ["fetch-result-1"], fragment.packet_ids
    locator = report.coverage(2).evidence.first.sources.first
    assert_equal 7, locator.response_seq
    assert_equal "BINARY[2]<2>", locator.attribute
  end

  test "anchor conflicts are rejected" do
    acceptor = Module::Acceptor.new(source)
    acceptor.add_anchor(raw_offset: 0, decoded_offset: 0)
    assert_raise(Module::Error) do
      acceptor.add_anchor(raw_offset: 0, decoded_offset: 9)
    end
  end

  test "batch input requires packets" do
    assert_raise(Module::Error) { Module::Ledger.new.ingest_batch({ "mailbox" => "INBOX" }) }
  end

  test "text report contains every decoded offset status" do
    result = Module::Scenario.run
    text = Module::TextReport.render_all(result[:ledger])
    assert_includes text, "[ 0] OK      A"
    assert_includes text, "[ 2] CONFLICT"
    assert_includes text, "[ 5] MISSING"
    assert_includes text, "[3..4] len=2 data=\"DE\""
    assert_includes text, "[3..5] len=3 data=\"DEF\""
  end
end
