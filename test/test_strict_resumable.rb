# frozen_string_literal: true

require "minitest_helper"

require "open3"
require "json"
require "tmpdir"

# End-to-end coverage for the strict, crash-resumable tar mode requested by the
# inspection equipment workflow: separately accounted original length and
# approved zero tail, reopenable staging volume, short-writing/interrupting
# output adapters, boundary recovery, idempotent continuation tickets, strict
# short-input rejection and the publish gate for a truncated end marker.
class TestStrictResumable < Minitest::Test
  NAME1 = "inspect/member-one.dat"
  NAME2 = "inspect/member-two.dat"

  # 510 original bytes whose final ten bytes are genuinely zero, so the real
  # original tail is indistinguishable by eye from the approved/alignment zeros
  # unless the accounted intervals are used.
  ORIG1 = ("A" * 500 + "\0" * 10).b.freeze
  SHORT_ORIG1 = ("A" * 502 + "\0" * 7).b.freeze # 509 bytes: one short of 510
  ORIG2 = ("B" * 180 + "Z" * 20).b.freeze # 200 bytes

  MEMBER1_FOOTPRINT = 3 * 512 # header 512 + 513 content rounded to 1024

  # Output adapter that passes every byte through until the second member's
  # 512-byte header is offered at logical offset 1536; it persists only the
  # first `partial` header bytes and then interrupts.
  class HalfHeaderInterruptAdapter
    def initialize(io, arm_after:, partial:)
      @io = io
      @arm_after = arm_after
      @partial = partial
      @offered = 0
      @crashed = false
    end

    def write(data)
      payload = data.to_s.b

      if !@crashed && @offered >= @arm_after && payload.bytesize >= @partial
        prefix = payload.byteslice(0, @partial)
        @io.write(prefix)
        @io.flush
        @crashed = true
        raise Minitar::StrictWriteInterrupted,
          "output adapter interrupted after a #{@partial}-byte partial header write"
      end

      accepted = @io.write(payload)
      @io.flush
      @offered += payload.bytesize
      accepted
    end

    def flush = @io.flush
    def fsync = @io.fsync
    def close = @io.close
  end

  # Output adapter that honors short writes: each write is accepted in small
  # prefixes and the accepted count is returned instead of retrying internally.
  class ChunkedShortWriteAdapter
    def initialize(io, chunk_size: 37)
      @io = io
      @chunk_size = chunk_size
    end

    def write(data)
      payload = data.to_s.b
      prefix = payload.byteslice(0, [@chunk_size, payload.bytesize].min)
      @io.write(prefix)
      @io.flush
      prefix.bytesize
    end

    def flush = @io.flush
    def fsync = @io.fsync
    def close = @io.close
  end

  # Output adapter that writes member bytes normally but interrupts the
  # 1024-byte all-zero end-of-archive marker after persisting `persist` bytes.
  class EoaInterruptAdapter
    def initialize(io, persist:)
      @io = io
      @persist = persist
      @crashed = false
    end

    def write(data)
      payload = data.to_s.b

      if !@crashed && payload.bytesize == 1024 && payload.each_byte.all? { |byte| byte.zero? }
        prefix = payload.byteslice(0, @persist)
        @io.write(prefix)
        @io.flush
        @crashed = true
        raise Minitar::StrictWriteInterrupted,
          "output adapter interrupted during the end-of-archive marker write"
      end

      accepted = @io.write(payload)
      @io.flush
      accepted
    end

    def flush = @io.flush
    def fsync = @io.fsync
    def close = @io.close
  end

  # A sequential input that must never be read for an already-committed member.
  class BoomInput
    def read(*)
      raise "the original input must not be fetched again for a committed occurrence"
    end
  end

  def setup
    @tmpdir = Dir.mktmpdir("minitar-strict-resume-")
    @staging = File.join(@tmpdir, "staging.tar")
    @final = File.join(@tmpdir, "published.tar")
  end

  def teardown
    FileUtils.remove_entry(@tmpdir) if @tmpdir && Dir.exist?(@tmpdir)
  end

  def test_first_member_510_plus_3_crosses_512_boundary_with_exact_intervals
    archive = Minitar::StrictArchive.create(@staging)

    receipt = archive.add_member(
      occurrence: "occ-1",
      name: NAME1,
      original_length: 510,
      approved_tail: 3,
      input: StringIO.new(ORIG1)
    )

    assert_equal 510, receipt.original_length
    assert_equal 3, receipt.approved_tail
    assert_equal 513, receipt.content_size
    assert_equal 511, receipt.alignment
    assert_equal 0, receipt.header_offset
    assert_equal 512, receipt.data_offset
    assert_equal MEMBER1_FOOTPRINT, receipt.footprint_end
    assert_equal [512, 1022], receipt.original_interval
    assert_equal [1022, 1025], receipt.approved_tail_interval
    assert_equal [0, MEMBER1_FOOTPRINT], receipt.tar_interval
    assert_equal Digest::SHA256.hexdigest(ORIG1), receipt.original_digest

    raw = File.binread(@staging)
    header = Minitar::PosixHeader.from_data(raw[0, 512])
    assert_equal NAME1, header.name
    assert_equal 513, header.size
    assert_equal ORIG1, raw[512, 510]
    assert_equal "\0" * 3, raw[1022, 3] # approved tail straddles the 512 content boundary
    assert_equal "\0" * 511, raw[1025, 511] # alignment is tar-only padding
    assert_equal MEMBER1_FOOTPRINT, raw.bytesize

    scan = Minitar::StagingVolume.scan_path(@staging)
    assert_equal :clean_eof, scan.status
    assert_equal MEMBER1_FOOTPRINT, scan.boundary
    assert_equal 1, scan.members.length
    archive.close
  end

  def test_crash_after_complete_first_tail_half_second_header_recovers_and_resumes
    ticket = nil
    File.open(@staging, "wb") do |file|
      adapter = HalfHeaderInterruptAdapter.new(
        file,
        arm_after: MEMBER1_FOOTPRINT,
        partial: 256
      )
      archive = Minitar::StrictArchive.new(@staging, output: adapter)
      ticket = archive.issue_ticket

      archive.add_member(
        occurrence: "occ-1",
        name: NAME1,
        original_length: 510,
        approved_tail: 3,
        input: StringIO.new(ORIG1),
        ticket: ticket
      )

      error = assert_raises(Minitar::StrictWriteInterrupted) do
        archive.add_member(
          occurrence: "occ-2",
          name: NAME2,
          original_length: 200,
          approved_tail: 0,
          input: StringIO.new(ORIG2),
          ticket: ticket
        )
      end
      assert_match(/partial header/, error.message)
      archive.close
    end

    # The interrupted header prefix is durably present: 1536 complete bytes
    # plus exactly 256 bytes of the second header.
    raw_after_crash = File.binread(@staging)
    assert_equal MEMBER1_FOOTPRINT + 256, raw_after_crash.bytesize
    second_header = Minitar::PosixHeader.new(
      name: NAME2, prefix: "", mode: 0o644, size: 200
    ).to_s.b
    assert_equal second_header[0, 256], raw_after_crash[MEMBER1_FOOTPRINT, 256]

    # Reopen: only the first occurrence is signed, and the unconfirmed tail is
    # truncated to the verified boundary.
    recovered = Minitar::StrictArchive.recover(@staging, ticket: ticket.id)
    assert_equal :partial_header, recovered.scan.status
    assert_equal MEMBER1_FOOTPRINT, recovered.boundary
    assert_equal ["occ-1"], recovered.completed_occurrences
    assert_equal 1, recovered.receipts.length
    assert_equal [512, 1022], recovered.receipts.first.original_interval
    assert_equal MEMBER1_FOOTPRINT, File.size(@staging)
    recovered.close

    # Resume from the first member's boundary with the complete second member.
    resumed = Minitar::StrictArchive.recover(@staging, ticket: ticket.id)
    receipt2 = resumed.add_member(
      occurrence: "occ-2",
      name: NAME2,
      original_length: 200,
      approved_tail: 0,
      input: StringIO.new(ORIG2),
      ticket: ticket
    )
    assert_equal [MEMBER1_FOOTPRINT + 512, MEMBER1_FOOTPRINT + 512 + 200],
      receipt2.original_interval
    assert_equal MEMBER1_FOOTPRINT + 1024, receipt2.footprint_end
    resumed.finalize!
    published = resumed.publish(@final)
    resumed.close

    assert_equal @final, published
    assert_file_readable_by_standard_tar(@final, [NAME1, NAME2])
    entries = read_tar_entries(@final)
    assert_equal [NAME1, NAME2], entries.keys
    assert_equal ORIG1 + ("\0" * 3), entries[NAME1]
    assert_equal 513, entries[NAME1].bytesize
    assert_equal ORIG2, entries[NAME2]
    assert_equal 200, entries[NAME2].bytesize
  end

  def test_repeating_same_continuation_ticket_leaves_one_member
    ticket = nil
    File.open(@staging, "wb") do |file|
      adapter = HalfHeaderInterruptAdapter.new(
        file,
        arm_after: MEMBER1_FOOTPRINT,
        partial: 256
      )
      archive = Minitar::StrictArchive.new(@staging, output: adapter)
      ticket = archive.issue_ticket
      archive.add_member(
        occurrence: "occ-1", name: NAME1, original_length: 510, approved_tail: 3,
        input: StringIO.new(ORIG1), ticket: ticket
      )
      assert_raises(Minitar::StrictWriteInterrupted) do
        archive.add_member(
          occurrence: "occ-2", name: NAME2, original_length: 200, approved_tail: 0,
          input: StringIO.new(ORIG2), ticket: ticket
        )
      end
      archive.close
    end

    recovered = Minitar::StrictArchive.recover(@staging, ticket: ticket.id)
    recovered.add_member(
      occurrence: "occ-2", name: NAME2, original_length: 200, approved_tail: 0,
      input: StringIO.new(ORIG2), ticket: ticket
    )
    recovered.close

    size_after_commit = File.size(@staging)

    # Recover the same continuation ticket three more times and replay the
    # second submission; the committed occurrence must be returned, not rewritten.
    3.times do
      replay = Minitar::StrictArchive.recover(@staging, ticket: ticket.id)
      receipt = replay.add_member(
        occurrence: "occ-2", name: NAME2, original_length: 200, approved_tail: 0,
        input: BoomInput.new, ticket: ticket
      )
      assert_equal "occ-2", receipt.occurrence
      assert_equal 2, replay.receipts.length
      scan = Minitar::StagingVolume.scan_path(@staging)
      assert_equal 2, scan.members.length
      assert_equal [NAME1, NAME2], scan.members.map(&:name)
      replay.close
    end

    assert_equal size_after_commit, File.size(@staging)

    ledger = JSON.parse(File.read("#{@staging}.receipt.json"))
    assert_equal ["occ-1", "occ-2"], ledger["members"].map { |member| member["occurrence"] }
    assert_equal ["occ-1", "occ-2"], ledger["tickets"][ticket.id]["occurrences"]

    final_archive = Minitar::StrictArchive.recover(@staging, ticket: ticket.id)
    final_archive.finalize!
    final_archive.publish(@final)
    final_archive.close

    entries = read_tar_entries(@final)
    assert_equal [NAME1, NAME2], entries.keys
    assert_equal ORIG1 + ("\0" * 3), entries[NAME1]
    assert_equal ORIG2, entries[NAME2]
  end

  def test_strict_mode_rejects_input_short_by_one_original_byte
    archive = Minitar::StrictArchive.create(@staging)

    error = assert_raises(Minitar::StrictShortRead) do
      archive.add_member(
        occurrence: "occ-short",
        name: "inspect/short-one.dat",
        original_length: 510,
        approved_tail: 3,
        input: StringIO.new(SHORT_ORIG1)
      )
    end

    assert_equal "occ-short", error.occurrence
    assert_equal 510, error.expected_length
    assert_equal 509, error.received_length
    assert_equal 1, error.missing_length
    assert archive.ledger.members.empty?
    archive.close

    # Only the 512 header and 509 real bytes reached the volume: strict mode
    # never wrote the approved tail or alignment zeros to cover the gap.
    assert_equal 512 + 509, File.size(@staging)
    refute File.exist?("#{@staging}.receipt.json")

    # Recovery verifies the partial member and clears it back to offset zero.
    recovered = Minitar::StrictArchive.recover(@staging)
    assert_equal :partial_member, recovered.scan.status
    assert_equal 0, recovered.boundary
    assert_equal [], recovered.completed_occurrences
    assert_equal 0, File.size(@staging)
    recovered.close

    # Re-submitting the complete original produces a valid two-region member.
    resumed = Minitar::StrictArchive.recover(@staging)
    receipt = resumed.add_member(
      occurrence: "occ-short",
      name: "inspect/short-one.dat",
      original_length: 510,
      approved_tail: 3,
      input: StringIO.new(ORIG1)
    )
    assert_equal [512, 1022], receipt.original_interval
    resumed.finalize!
    resumed.publish(@final)
    resumed.close

    entries = read_tar_entries(@final)
    assert_equal ["inspect/short-one.dat"], entries.keys
    assert_equal 513, entries["inspect/short-one.dat"].bytesize
    assert_equal ORIG1 + ("\0" * 3), entries["inspect/short-one.dat"]
    assert_file_readable_by_standard_tar(@final, ["inspect/short-one.dat"])
  end

  def test_legacy_add_file_simple_still_silently_zero_fills_short_block
    io = StringIO.new
    Minitar::Writer.open(io) do |writer|
      writer.add_file_simple("legacy.dat", size: 513) do |stream|
        stream.write(SHORT_ORIG1) # 509 bytes against a declared 513-byte member
      end
    end

    entries = read_tar_entries_from_string(io.string)
    content = entries["legacy.dat"]
    assert_equal 513, content.bytesize
    # The old author fills the four-byte gap (one missing original plus the
    # three approved-style zeros that strict mode accounts separately) silently.
    assert_equal SHORT_ORIG1 + ("\0" * 4), content
  end

  def test_partial_end_marker_is_never_published_as_openable_half_volume
    File.open(@staging, "wb") do |file|
      adapter = EoaInterruptAdapter.new(file, persist: 300)
      archive = Minitar::StrictArchive.new(@staging, output: adapter)
      archive.add_member(
        occurrence: "occ-eoa",
        name: "inspect/eoa.dat",
        original_length: 100,
        approved_tail: 0,
        input: StringIO.new("E" * 100)
      )

      error = assert_raises(Minitar::StrictWriteInterrupted) { archive.finalize! }
      assert_match(/end-of-archive marker/, error.message)
      refute archive.finalized?

      publish_error = assert_raises(Minitar::StrictPublishError) { archive.publish(@final) }
      assert_match(/verified end-of-archive marker/, publish_error.message)
      archive.close
    end

    refute File.exist?(@final)
    assert_equal 1024 + 300, File.size(@staging)

    # The half volume is leniently readable by a standard reader (the partial
    # zero marker looks like an empty header) -- which is exactly why the publish
    # gate must refuse it.
    lenient_entries = read_tar_entries(@staging)
    assert_equal ["inspect/eoa.dat"], lenient_entries.keys
    assert_equal "E" * 100, lenient_entries["inspect/eoa.dat"]

    # Recovery truncates the partial marker, re-seals and publishes safely.
    recovered = Minitar::StrictArchive.recover(@staging)
    assert_equal :partial_eoa, recovered.scan.status
    assert_equal 1024, recovered.boundary
    assert_equal 1024, File.size(@staging)
    recovered.finalize!
    recovered.publish(@final)
    recovered.close

    assert File.exist?(@final)
    assert_equal 2048, File.size(@final) # 512 header + 512 content block + 1024 marker
    entries = read_tar_entries(@final)
    assert_equal ["inspect/eoa.dat"], entries.keys
    assert_equal "E" * 100, entries["inspect/eoa.dat"]
    assert_file_readable_by_standard_tar(@final, ["inspect/eoa.dat"])
  end

  def test_short_writing_adapter_is_retried_until_member_complete
    File.open(@staging, "wb") do |file|
      adapter = ChunkedShortWriteAdapter.new(file, chunk_size: 37)
      archive = Minitar::StrictArchive.new(@staging, output: adapter)
      archive.add_member(
        occurrence: "occ-1", name: NAME1, original_length: 510, approved_tail: 3,
        input: StringIO.new(ORIG1)
      )
      archive.add_member(
        occurrence: "occ-2", name: NAME2, original_length: 200, approved_tail: 0,
        input: StringIO.new(ORIG2)
      )
      archive.finalize!
      archive.publish(@final)
      archive.close
    end

    entries = read_tar_entries(@final)
    assert_equal [NAME1, NAME2], entries.keys
    assert_equal ORIG1 + ("\0" * 3), entries[NAME1]
    assert_equal ORIG2, entries[NAME2]
    assert_file_readable_by_standard_tar(@final, [NAME1, NAME2])
  end

  def test_block_form_streams_original_bytes_with_strict_accounting
    archive = Minitar::StrictArchive.create(@staging)

    receipt = archive.add_member(
      occurrence: "occ-block",
      name: "inspect/block.dat",
      original_length: 510,
      approved_tail: 3
    ) do |sink|
      source = StringIO.new(ORIG1)
      until source.eof?
        sink.write(source.read(128))
      end
    end

    assert_equal 510, receipt.original_length
    assert_equal MEMBER1_FOOTPRINT, receipt.footprint_end
    archive.finalize!
    archive.publish(@final)
    archive.close

    entries = read_tar_entries(@final)
    assert_equal ORIG1 + ("\0" * 3), entries["inspect/block.dat"]
  end

  def test_plain_add_file_simple_calls_and_filename_order_keep_working
    io = StringIO.new
    Minitar::Output.open(io) do |output|
      %w[alpha.txt beta.txt gamma.txt].each do |filename|
        output.tar.add_file_simple(filename, data: "payload-for-#{filename}")
      end
    end

    entries = read_tar_entries_from_string(io.string)
    assert_equal %w[alpha.txt beta.txt gamma.txt], entries.keys
    assert_equal "payload-for-alpha.txt", entries["alpha.txt"]
    assert_equal "payload-for-beta.txt", entries["beta.txt"]
    assert_equal "payload-for-gamma.txt", entries["gamma.txt"]
  end

  def test_strict_archive_is_also_available_under_strict_writer_alias
    assert_equal Minitar::StrictArchive, Minitar::StrictWriter
    archive = Minitar::StrictWriter.create(@staging)
    receipt = archive.add_member(
      occurrence: "occ-alias",
      name: "alias.dat",
      original_length: 4,
      approved_tail: 0,
      data: "data"
    )
    assert_equal "occ-alias", receipt.occurrence
    archive.close
  end

  def test_resume_alias_and_receipt_ticket_accessors
    ticket = Minitar::ContinuationTicket.new("CT-FIXED-ID")
    Minitar::StrictArchive.open(@staging, ticket: ticket) do |archive|
      issued = archive.issue_ticket
      assert_match(/\ACT-/, issued.id)

      receipt = archive.add_member(
        occurrence: "occ-access",
        name: "access.dat",
        original_length: 7,
        approved_tail: 1,
        data: "abcdefg"
      )
      assert_same receipt, archive.last_receipt
      assert_equal "occ-access", archive.receipt_for("occ-access").occurrence
      assert_equal issued.id, archive.continuation_ticket.id
    end

    resumed = Minitar::StrictArchive.resume(@staging, ticket: "CT-FIXED-ID")
    assert_equal :clean_eof, resumed.scan.status
    assert_equal ["occ-access"], resumed.completed_occurrences
    assert_equal "CT-FIXED-ID", resumed.continuation_ticket.id
    replay = resumed.add_member(
      occurrence: "occ-access",
      name: "access.dat",
      original_length: 7,
      approved_tail: 1,
      input: BoomInput.new,
      ticket: "CT-FIXED-ID"
    )
    assert_equal 1, resumed.receipts.length
    assert_equal replay.footprint_end, resumed.last_receipt.footprint_end
    resumed.close
  end

  private

  def read_tar_entries(path)
    File.open(path, "rb") { |io| read_tar_entries_from_io(io) }
  end

  def read_tar_entries_from_string(tar_string)
    read_tar_entries_from_io(StringIO.new(tar_string))
  end

  def read_tar_entries_from_io(io)
    entries = {}
    Minitar::Input.open(io) do |input|
      input.each do |entry|
        next if entry.directory?

        entries[entry.full_name] = entry.read
      end
    end
    entries
  end

  def assert_file_readable_by_standard_tar(path, expected_names)
    list_output, status = Open3.capture2e("tar", "-tf", path)
    assert_predicate status, :success?, "system tar cannot list #{path}: #{list_output}"
    expected_names.each do |name|
      assert_includes list_output.lines.map(&:strip), name,
        "system tar listing missing #{name.inspect}: #{list_output}"
    end

    extract_dir = File.join(@tmpdir, "extract-#{Process.pid}-#{SecureRandom.hex(4)}")
    FileUtils.mkdir_p(extract_dir)
    _, extract_status = Open3.capture2e("tar", "-xf", path, "-C", extract_dir)
    assert_predicate extract_status, :success?, "system tar cannot extract #{path}"

    expected_names.each do |name|
      extracted = File.join(extract_dir, name)
      assert File.file?(extracted), "extracted file missing for #{name}"
      yield extracted if block_given?
    end
  end
end
