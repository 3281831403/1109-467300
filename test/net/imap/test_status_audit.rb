# frozen_string_literal: true

require "net/imap/status_audit"
require_relative "net_imap_test_helpers"

class StatusAuditTest < Net::IMAP::TestCase
  FIXTURE_PATH = File.join(__dir__, "..", "..", "fixtures", "status_audit")
  Audit = Net::IMAP::StatusAudit

  def read_fixture(name)
    File.read(File.join(FIXTURE_PATH, name))
  end

  def audit(fixture_prefix)
    Audit.audit(
      read_fixture("#{fixture_prefix}_transcript.txt"),
      read_fixture("#{fixture_prefix}_registry.yml"),
    )
  end

  def registry_yaml(body)
    "---\nrequests:\n#{body}"
  end

  def request_entry(tag:, sent_at: "2026-12-02T10:00:00Z", mailboxes:)
    { tag: tag, sent_at: sent_at, mailboxes: mailboxes }
  end

  # The transcript is parsed entirely through Net::IMAP::ResponseParser.
  def test_transcript_is_parsed_into_typed_records
    records = Audit.parse_transcript(<<~TRANSCRIPT)
      [2026-12-02T10:00:00Z] C: A1 LIST "" *
      [2026-12-02T10:00:01Z] * LIST () "/" A
      [2026-12-02T10:00:02Z] * STATUS A (UNSEEN 3)
      [2026-12-02T10:00:03Z] A1 OK LIST completed
      # NOTIFICATION: independent system notice
      # a plain comment is ignored
    TRANSCRIPT

    kinds = records.group_by(&:kind).transform_values(&:length)
    assert_equal({ command: 1, list: 1, status: 1, tagged: 1, notification: 1 }, kinds)
    assert_kind_of Net::IMAP::MailboxList, records[1].response.data
    assert_kind_of Net::IMAP::StatusData, records[2].response.data
    assert_kind_of Net::IMAP::TaggedResponse, records[3].response
    assert_equal "independent system notice", records[4].notification
  end

  def test_malformed_transcript_reports_the_offending_line
    error = assert_raise(Audit::MalformedTranscript) do
      Audit.parse_transcript("* STATUS A (UNSEEN 3)\r\nnot an imap response\r\n")
    end
    assert_equal 2, error.lineno
  end

  def test_registry_must_contain_requests
    assert_raise(Audit::MalformedRegistry) { Audit.parse_registry("---\n") }
    assert_raise(Audit::MalformedRegistry) do
      Audit.parse_registry(registry_yaml("- tag: 1\n"))
    end
  end

  def test_registry_accepts_scalar_or_list_attributes
    requests = Audit.parse_registry(registry_yaml(<<~YAML))
      - tag: A1
        sent_at: "2026-12-02T10:00:00Z"
        mailboxes:
          A: UNSEEN
          B:
            - unseen
    YAML
    assert_equal({ "A" => ["UNSEEN"], "B" => ["UNSEEN"] },
                 requests.first[:mailboxes])
    assert_equal 1, requests.length
  end

  # Fixture scenario 1: a one-attribute request and a two-attribute request.
  def test_certified_fixture_signs_only_the_matching_status
    report = audit(:certified)

    assert report[:certified]
    assert_equal 1, report[:assignments].length
    by_tag = report[:requests].to_h { [_1[:tag], _1] }
    assert by_tag["A1"][:signed]
    assert by_tag["A2"][:signed]

    a1 = by_tag["A1"][:signed_status].first
    assert_equal "A", a1[:mailbox]
    assert_equal({ "UNSEEN" => 3 }, a1[:attr])

    a2 = by_tag["A2"][:signed_status].to_h { [_1[:mailbox], _1[:attr]] }
    assert_equal({ "UNSEEN" => 4, "MESSAGES" => 9 }, a2["A"])
    assert_equal({ "UNSEEN" => 0 }, a2["B"])
  end

  def test_certified_fixture_keeps_list_items_without_status_in_report
    report = audit(:certified)
    a1_items = report[:requests].first[:list_items]

    assert_equal %w[A B D], a1_items.map { _1[:mailbox] }
    refute a1_items.find { _1[:mailbox] == "B" }[:needs_status]
    noselect = a1_items.find { _1[:mailbox] == "D" }
    assert noselect[:no_select]
    refute noselect[:needs_status]
  end

  def test_notification_lines_never_become_candidates
    report = audit(:certified)
    assert_equal [14], report[:notifications]
    assert_empty report[:unassigned_status_records]
  end

  # Fixture scenario 2: both STATUS lines carry both attributes and both time
  # windows cover both lines, so A has two complete partitionings.
  def test_contested_fixture_enumerates_both_full_partitionings
    report = audit(:contested)

    refute report[:certified]
    assert_equal 2, report[:assignments].length
    a1_picks = report[:assignments].map do |assignment|
      assignment.find { _1[:tag] == "A1" }[:lineno]
    end.sort
    assert_equal [7, 8], a1_picks

    report[:assignments].each do |assignment|
      a1_line = assignment.find { _1[:tag] == "A1" }[:lineno]
      a2_a = assignment.find { _1[:tag] == "A2" && _1[:mailbox] == "A" }
      a2_b = assignment.find { _1[:tag] == "A2" && _1[:mailbox] == "B" }
      assert_equal [7, 8] - [a1_line], [a2_a[:lineno]]
      assert_equal 9, a2_b[:lineno]
      linenos = assignment.map { _1[:lineno] }
      assert_equal linenos, linenos.uniq
    end

    assert_equal [7, 8], report[:contested_records].map { _1[:lineno] }
    assert_empty report[:missing_evidence]
    assert(report[:requests].none? { _1[:signed] })
  end

  # A request whose own slot is unique still appears (in every assignment);
  # local passability must not be treated as a global signature.
  def test_contested_fixture_keeps_uniquely_covered_request_visible
    report = audit(:contested)
    report[:assignments].each do |assignment|
      b = assignment.find { _1[:tag] == "A2" && _1[:mailbox] == "B" }
      assert_equal 9, b[:lineno]
      assert_equal({ "UNSEEN" => 0 }, b[:attr])
    end
  end

  # Fixture scenario 3: one STATUS line deleted while both requests ended OK.
  def test_missing_fixture_does_not_mistake_ok_for_present_data
    report = audit(:missing)

    refute report[:certified]
    assert_empty report[:assignments]
    assert_equal %w[OK OK], report[:requests].map { _1[:terminal][:name] }
    assert(report[:requests].none? { _1[:signed] })

    missing = report[:missing_evidence]
    assert_equal [%w[A1 A], %w[A2 A]].sort,
                 missing.map { [_1[:tag], _1[:mailbox]] }.sort
    assert(missing.all? { _1[:reason] == "no_joint_assignment" })
    assert_equal [[7], [7]], missing.map { _1[:candidate_linenos] }
  end

  def test_status_outside_window_or_without_required_attrs_is_rejected
    transcript = <<~TRANSCRIPT
      [2026-12-02T09:59:59Z] * STATUS A (UNSEEN 1 MESSAGES 1)
      [2026-12-02T10:00:00Z] C: A1 LIST "" *
      [2026-12-02T10:00:01Z] * LIST () "/" A
      [2026-12-02T10:00:02Z] * STATUS A (UNSEEN 3)
      [2026-12-02T10:00:03Z] A1 OK done
      [2026-12-02T10:00:04Z] * STATUS A (UNSEEN 9 MESSAGES 9)
    TRANSCRIPT
    registry = registry_yaml(<<~YAML)
      - tag: A1
        sent_at: "2026-12-02T10:00:00Z"
        mailboxes:
          A:
            - UNSEEN
            - MESSAGES
    YAML

    report = Audit.audit(transcript, registry)
    slot = report[:requests].first[:slots].first
    assert_empty slot[:candidates]
    assert_equal "no_in_window_status",
                 report[:missing_evidence].first[:reason]
  end

  def test_partial_attribute_status_only_matches_the_smaller_request
    transcript = <<~TRANSCRIPT
      [2026-12-02T10:00:00Z] C: A1 LIST "" *
      [2026-12-02T10:00:01Z] * LIST () "/" A
      [2026-12-02T10:00:02Z] * STATUS A (UNSEEN 3)
      [2026-12-02T10:00:03Z] A1 OK done
    TRANSCRIPT
    registry = registry_yaml(<<~YAML)
      - tag: A1
        sent_at: "2026-12-02T10:00:00Z"
        mailboxes:
          A:
            - UNSEEN
            - MESSAGES
    YAML

    report = Audit.audit(transcript, registry)
    assert_empty report[:requests].first[:slots].first[:candidates]
  end

  def test_same_status_record_cannot_serve_two_requests
    transcript = <<~TRANSCRIPT
      [2026-12-02T10:00:00Z] C: A1 LIST "" *
      [2026-12-02T10:00:00Z] C: A2 LIST "" *
      [2026-12-02T10:00:01Z] * LIST () "/" A
      [2026-12-02T10:00:01Z] * LIST () "/" A
      [2026-12-02T10:00:02Z] * STATUS A (UNSEEN 3)
      [2026-12-02T10:00:03Z] A1 OK done
      [2026-12-02T10:00:03Z] A2 OK done
    TRANSCRIPT
    registry = registry_yaml(<<~YAML)
      - tag: A1
        sent_at: "2026-12-02T10:00:00Z"
        mailboxes:
          A:
            - UNSEEN
      - tag: A2
        sent_at: "2026-12-02T10:00:00Z"
        mailboxes:
          A:
            - UNSEEN
    YAML

    report = Audit.audit(transcript, registry)
    assert_empty report[:assignments]
    tags = report[:missing_evidence].map { _1[:tag] }.sort
    assert_equal %w[A1 A2], tags
  end

  def test_failed_and_open_terminals_are_never_signed
    transcript = <<~TRANSCRIPT
      [2026-12-02T10:00:00Z] C: A1 LIST "" *
      [2026-12-02T10:00:01Z] * LIST () "/" A
      [2026-12-02T10:00:02Z] * STATUS A (UNSEEN 3)
      [2026-12-02T10:00:03Z] A1 NO unavailable
      [2026-12-02T10:00:10Z] C: A2 LIST "" *
      [2026-12-02T10:00:11Z] * LIST () "/" A
      [2026-12-02T10:00:12Z] * STATUS A (UNSEEN 4)
    TRANSCRIPT
    registry = registry_yaml(<<~YAML)
      - tag: A1
        sent_at: "2026-12-02T10:00:00Z"
        mailboxes:
          A:
            - UNSEEN
      - tag: A2
        sent_at: "2026-12-02T10:00:10Z"
        mailboxes:
          A:
            - UNSEEN
    YAML

    report = Audit.audit(transcript, registry)
    states = report[:requests].to_h { [_1[:tag], _1[:state]] }
    assert_equal({ "A1" => "failed", "A2" => "open" }, states)
    assert(report[:requests].none? { _1[:signed] })
    reasons = report[:missing_evidence].map { [_1[:tag], _1[:reason]] }.to_h
    assert_equal "request_failed", reasons["A1"]
    assert_equal "request_open", reasons["A2"]
  end

  def test_zero_is_a_valid_status_value
    transcript = <<~TRANSCRIPT
      [2026-12-02T10:00:00Z] C: A1 LIST "" *
      [2026-12-02T10:00:01Z] * LIST () "/" B
      [2026-12-02T10:00:02Z] * STATUS B (UNSEEN 0)
      [2026-12-02T10:00:03Z] A1 OK done
    TRANSCRIPT
    registry = registry_yaml(<<~YAML)
      - tag: A1
        sent_at: "2026-12-02T10:00:00Z"
        mailboxes:
          B:
            - UNSEEN
    YAML

    report = Audit.audit(transcript, registry)
    assert report[:certified]
    assert_equal 0, report[:signed].first[:attr]["UNSEEN"]
  end

  def test_requested_mailbox_absent_from_list_is_flagged
    transcript = <<~TRANSCRIPT
      [2026-12-02T10:00:00Z] C: A1 LIST "" *
      [2026-12-02T10:00:01Z] * LIST () "/" A
      [2026-12-02T10:00:03Z] A1 OK done
    TRANSCRIPT
    registry = registry_yaml(<<~YAML)
      - tag: A1
        sent_at: "2026-12-02T10:00:00Z"
        mailboxes:
          A:
            - UNSEEN
          Z:
            - UNSEEN
    YAML

    request = Audit.audit(transcript, registry)[:requests].first
    assert_equal %w[Z], request[:requested_without_list]
  end

  def test_audit_without_any_status_slots_is_certified
    transcript = <<~TRANSCRIPT
      [2026-12-02T10:00:00Z] C: A1 LIST "" *
      [2026-12-02T10:00:01Z] * LIST () "/" A
      [2026-12-02T10:00:03Z] A1 OK done
    TRANSCRIPT
    registry = registry_yaml(<<~YAML)
      - tag: A1
        sent_at: "2026-12-02T10:00:00Z"
        mailboxes: {}
    YAML

    report = Audit.audit(transcript, registry)
    assert report[:certified]
    assert_empty report[:assignments].first
  end
end
