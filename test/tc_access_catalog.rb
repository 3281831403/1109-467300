require "test/unit"
require "marc"
require "marc/access_catalog"
require "tmpdir"
require "json"
require "time"

class AccessCatalogTestCase < Test::Unit::TestCase
  include MARC::AccessCatalog

  T1 = Time.utc(2026, 1, 1, 9, 0, 0)
  T2 = Time.utc(2026, 2, 1, 9, 0, 0)
  T3 = Time.utc(2026, 3, 1, 9, 0, 0)
  T4 = Time.utc(2026, 4, 1, 9, 0, 0)
  T5 = Time.utc(2026, 5, 1, 9, 0, 0)

  def setup
    @dir = Dir.mktmpdir("access-catalog")
    @jsonl = File.join(@dir, "corpus.jsonl")
    write_corpus(@jsonl)
    @catalog = MARC::AccessCatalog::PublicCatalog.from_jsonl(@jsonl)
    @librarian = Identity.librarian
    @public = Identity.public_reader
  end

  def teardown
    FileUtils.remove_entry(@dir) if File.directory?(@dir)
  end

  def write_corpus(path)
    writer = MARC::JSONLWriter.new(path)
    writer.write(record("b1",
      [MARC::ControlField.new("001", "b1"),
       MARC::DataField.new("245", "0", "0", ["a", "Oceans"]),
       MARC::DataField.new("650", " ", "0", ["a", "Oceans"]),
       MARC::DataField.new("650", " ", "0", ["a", " oceans "])]))
    writer.write(record("b2",
      [MARC::ControlField.new("001", "b2"),
       MARC::DataField.new("245", "0", "0", ["a", "Currents"]),
       MARC::DataField.new("650", " ", "0", ["a", "OCEANS"])]))
    writer.write(record("b3",
      [MARC::ControlField.new("001", "b3"),
       MARC::DataField.new("245", "0", "0", ["a", "Tides"]),
       MARC::DataField.new("650", " ", "0", ["a", " oceans "])]))
    writer.close
  end

  def record(id, fields)
    MARC::Record.new.tap { |r| fields.each { |f| r << f } }
  end

  def grant_timeline
    # b1 title, b1 second 650 (A-003), b2/b3 titles go public first.
    @catalog.grant("A-001", at: T1)
    @catalog.grant("A-003", at: T1)
    @catalog.grant("A-004", at: T1)
    @catalog.grant("A-006", at: T1)
    # b2 subject approved later; b1 first 650 (A-002) is never licensed.
    @catalog.grant("A-005", at: T2)
    # b3's byte-identical 650 is approved last.
    @catalog.grant("A-007", at: T4)
  end

  def test_jsonl_round_trip_for_internal_catalog
    ids = []
    MARC::JSONLReader.new(@jsonl).each { |r| ids << r["001"].value }
    assert_equal(%w[b1 b2 b3], ids)
    internal = @catalog.internal_catalog(@librarian)
    internal.each do |entry|
      reparsed = MARC::Record.new_from_hash(JSON.parse(entry["raw_jsonl"]))
      assert_equal(entry["record_id"], reparsed["001"].value)
      assert_equal("sha256:#{Digest::SHA256.hexdigest(entry["raw_jsonl"])}", entry["line_digest"])
    end
  end

  def test_internal_catalog_requires_librarian_and_keeps_both_650s
    assert_raise(MARC::AccessCatalog::AccessDenied) { @catalog.internal_catalog(@public) }
    b1 = @catalog.internal_record(@librarian, "b1")
    subjects = b1["occurrences"].select { |o| o["tag"] == "650" }
    assert_equal(["A-002", "A-003"], subjects.map { |o| o["accession"] })
    assert_equal(["Oceans", " oceans "], subjects.map { |o| o["value"] })
  end

  def test_subjects_merge_on_whitespace_insensitive_key
    keys = @catalog.registry.subjects.map(&:key).uniq
    assert_equal(["oceans"], keys)
  end

  def test_first_snapshot_display_and_links_use_only_licensed_occurrence
    grant_timeline
    snapshot = @catalog.take_snapshot("S1", at: T1 + 1)
    heading = snapshot.heading("oceans")
    assert_equal(" oceans ", heading["display"])
    assert_equal("A-003", heading["based_on_accession"])
    assert_equal([{"record_id" => "b1", "accession" => "A-003",
                   "digest" => @catalog.registry["A-003"].provenance.digest}], heading["links"])
    # The internal-only 650 must not appear anywhere in the public bytes.
    refute(snapshot.canonical_json.include?("A-002"))
  end

  def test_second_snapshot_keeps_earliest_display_and_adds_link
    grant_timeline
    s1 = @catalog.take_snapshot("S1", at: T1 + 1)
    s2 = @catalog.take_snapshot("S2", at: T2 + 1)
    assert_equal(" oceans ", s2.heading("oceans")["display"])
    assert_equal("A-003", s2.heading("oceans")["based_on_accession"])
    assert_equal(%w[b1 b2], s2.heading("oceans")["links"].map { |l| l["record_id"] })
    # Two accessible snapshots agree on index position and display.
    assert_equal(0, s1.keys.index("oceans"))
    assert_equal(0, s2.keys.index("oceans"))
  end

  def test_revocation_switches_source_drops_b1_link_but_keeps_internal_650s
    grant_timeline
    @catalog.take_snapshot("S1", at: T1 + 1)
    s2 = @catalog.take_snapshot("S2", at: T2 + 1)
    b1_link = @catalog.publish_link("S2", "b1")
    b2_link = @catalog.publish_link("S2", "b2")

    receipt = @catalog.revoke("A-003", at: T3, reason: "license corrected: internal-only")
    s3 = @catalog.take_snapshot("S3", at: T3 + 1)

    assert_equal("OCEANS", s3.heading("oceans")["display"])
    assert_equal("A-005", s3.heading("oceans")["based_on_accession"])
    assert_equal(%w[b2], s3.heading("oceans")["links"].map { |l| l["record_id"] })
    assert(receipt.withdrawn_publication_ids.include?(b1_link.id))
    assert(receipt.withdrawn_publication_ids.any? { |id| id.start_with?("PUB-S") })
    refute(receipt.withdrawn_publication_ids.include?(b2_link.id))

    # Internal catalog still carries both original 650 occurrences.
    subjects = @catalog.internal_record(@librarian, "b1")["occurrences"].select { |o| o["tag"] == "650" }
    assert_equal(["A-002", "A-003"], subjects.map { |o| o["accession"] })
  end

  def test_public_reader_denied_withdrawn_artifacts_via_receipt_librarian_keeps_history
    grant_timeline
    @catalog.take_snapshot("S1", at: T1 + 1)
    @catalog.take_snapshot("S2", at: T2 + 1)
    old_link = @catalog.publish_link("S2", "b1")
    @catalog.revoke("A-003", at: T3, reason: "license corrected")

    error = assert_raise(MARC::AccessCatalog::ArtifactWithdrawn) do
      @catalog.read_publication(@public, old_link.id)
    end
    assert_equal("W-0001", error.receipt.receipt_id)
    assert_nothing_raised { @catalog.read_publication(@librarian, old_link.id) }
    assert_raise(MARC::AccessCatalog::AccessDenied) { @catalog.read_snapshot(@public, "S1") }
    assert_nothing_raised { @catalog.read_snapshot(@librarian, "S1") }
    refute_includes(@catalog.list_publications(@public).map(&:id), old_link.id)
    assert_include(@catalog.list_publications(@librarian).map(&:id), old_link.id)
  end

  def test_no_leakage_of_unlicensed_occurrence_counts_or_sort_keys
    grant_timeline
    snapshot = @catalog.take_snapshot("S1", at: T1 + 1)
    body = snapshot.canonical_json
    refute(body.include?("A-002"))
    refute(body.include?(@catalog.registry["A-002"].provenance.locator))
    # Only one merged heading: total occurrence count (4) is not exposed.
    assert_equal(1, snapshot.headings.length)
    # The later, unlicensed-at-T1 spellings must not drive any sort/display.
    refute(body.include?("OCEANS"))
  end

  def test_audit_returns_signed_display_decisions_and_byte_provenance
    grant_timeline
    snapshot = @catalog.take_snapshot("S2", at: T2 + 1)
    evidence = @catalog.audit_heading("S2", "oceans")
    assert_equal(snapshot.digest, evidence["snapshot_digest"])
    assert_equal(" oceans ", evidence["display"])
    assert_equal("A-003", evidence["based_on_accession"])
    assert_equal(["grant"], evidence["license_decisions"].map { |e| e["action"] }.uniq)
    assert(evidence["provenance_verified"])
    assert_equal("#{@jsonl}#L1:f3", evidence["provenance"]["locator"])
  end

  def test_identical_650_distinct_occurrences_staggered_approvals
    grant_timeline
    s1 = @catalog.take_snapshot("S1", at: T1 + 1)
    @catalog.revoke("A-003", at: T3, reason: "license corrected: internal-only")
    s3 = @catalog.take_snapshot("S3", at: T4 + 1)
    a3 = @catalog.registry["A-003"]
    a7 = @catalog.registry["A-007"]
    # Same field bytes, different source position and accession.
    assert_equal(a3.provenance.digest, a7.provenance.digest)
    refute_equal(a3.provenance.locator, a7.provenance.locator)
    assert_equal("A-005", s3.heading("oceans")["based_on_accession"])
    assert_equal(%w[b2 b3], s3.heading("oceans")["links"].map { |l| l["record_id"] })
    assert(s1.digest != s3.digest)
    [a3, a7].each { |occ| assert(@catalog.verify_provenance(occ)) }
  end

  def test_title_is_independent_from_subject_licensing
    grant_timeline
    dc = @catalog.public_dublin_core(T1 + 1).find { |r| r["record_id"] == "b1" }
    assert_equal(["Oceans"], dc["title"])
    assert_equal([" oceans "], dc["subject"])
  end

  def test_ledger_hash_chain_tamper_evident
    grant_timeline
    events = @catalog.ledger.events
    events.each_cons(2) { |prev, cur| assert_equal(prev.digest, cur.prev_digest) }
    receipt = @catalog.revoke("A-003", at: T3, reason: "x")
    assert_match(/\Asha256:[0-9a-f]{64}\z/, receipt.digest)
  end

  def test_ledger_round_trip_preserves_decisions_and_status
    grant_timeline
    @catalog.revoke("A-003", at: T3, reason: "corrected")
    restored = MARC::AccessCatalog::LicenseLedger.from_h(JSON.parse(JSON.generate(@catalog.ledger.to_h)))
    assert_equal(@catalog.ledger.events.map(&:digest), restored.events.map(&:digest))
    assert(restored.public?("A-005", T3 + 1))
    refute(restored.public?("A-003", T3 + 1))
    refute(restored.public?("A-002", T3 + 1))
    assert_equal(:granted, restored.status("A-003", T2))
    assert_equal(:revoked, restored.status("A-003", T3 + 1))
  end

  def test_internal_keeps_all_occurrences_while_public_merges_and_filters
    grant_timeline
    internal = @catalog.internal_record(@librarian, "b1")
    assert_equal(3, internal["occurrences"].length)
    public_dc = @catalog.public_dublin_core(T1 + 1).find { |r| r["record_id"] == "b1" }
    assert_equal([" oceans "], public_dc["subject"])
    full_dc = @catalog.internal_dublin_core(@librarian).find { |r| r["record_id"] == "b1" }
    assert_equal("Oceans", full_dc["dublin_core"]["title"])
  end

  def test_revocation_receipt_lists_every_artifact_that_must_be_pulled
    grant_timeline
    @catalog.take_snapshot("S1", at: T1 + 1)
    @catalog.take_snapshot("S2", at: T2 + 1)
    link_b1 = @catalog.publish_link("S2", "b1")
    link_b2 = @catalog.publish_link("S2", "b2")
    receipt = @catalog.revoke("A-003", at: T3, reason: "corrected")
    assert_include(receipt.withdrawn_publication_ids, link_b1.id)
    refute_includes(receipt.withdrawn_publication_ids, link_b2.id)
    assert_equal(%w[S1 S2], receipt.reissue_snapshot_ids)
    assert_equal(receipt, @catalog.receipt(receipt.receipt_id))
  end
end
