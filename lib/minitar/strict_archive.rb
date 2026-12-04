# frozen_string_literal: true

require "json"
require "digest"
require "securerandom"
require "fileutils"

# Strict, crash-resumable tar writing for inspection-style record pipelines.
#
# `Minitar::StrictArchive` writes members to a reopenable local staging volume
# while keeping three kinds of bytes strictly separate in its receipts:
#
# * the **original length** (`:original_length`) -- the real source bytes, read
#   sequentially from an input adapter or a block; every one of them must be
#   supplied;
# * the **approved zero-fill tail** (`:approved_tail`) -- zero bytes that the
#   inspection workflow explicitly approves appending to an item; these are
#   counted as member content and are included in the tar header size; and
# * the **format alignment zeros** -- the 512-byte block padding required by
#   the tar format; these count only as TAR bytes and never as item data.
#
# Each completed member is committed to a durable JSON receipt ledger with its
# original occurrence number (原发生号), name, lengths and exact archive
# intervals. If an output adapter short-writes or interrupts after a partial
# write, `StrictArchive.recover` scans the staging volume, verifies headers and
# boundaries, truncates the unconfirmed tail to the last truly complete member,
# and hands back an archive positioned at that boundary. A continuation ticket
# makes repeated recovery of the same submission idempotent: replaying a
# committed occurrence returns its receipt without appending a duplicate member
# and without re-reading the original input.
#
# The end-of-archive marker (two zero blocks, 1024 bytes) is written through
# the same reliable write path and verified before `#publish` atomically moves
# the staging volume to its final destination. A short/interrupted marker never
# produces a published half-volume.
class Minitar::StrictError < Minitar::Error
end

# Raised when a sequential original input ends before `:original_length` real
# bytes have been supplied. Approved tail zeros and tar alignment zeros are
# never substituted for missing original bytes.
class Minitar::StrictShortRead < Minitar::StrictError
  attr_reader :occurrence, :expected_length, :received_length

  def initialize(message = nil, occurrence: nil, expected_length: nil, received_length: nil)
    @occurrence = occurrence
    @expected_length = expected_length
    @received_length = received_length
    super(
      message ||
        "strict member #{occurrence.inspect}: expected #{expected_length} original " \
          "bytes but the sequential input supplied only #{received_length}"
    )
  end

  # The number of genuinely missing original bytes. Neither the approved tail
  # nor alignment padding can cover this gap.
  def missing_length = expected_length - received_length
end

# Raised when an output adapter interrupts a write after a partial write (for
# example a fault-injecting adapter simulating a device disconnect).
class Minitar::StrictWriteInterrupted < Minitar::StrictError
end

# Raised when the end-of-archive marker cannot be written or verified.
class Minitar::StrictSealError < Minitar::StrictError
end

# Raised when a staging volume is published without a verified complete archive.
class Minitar::StrictPublishError < Minitar::StrictError
end

# Raised when the on-disk volume and the receipt ledger disagree about a
# completed member.
class Minitar::StrictVerificationError < Minitar::StrictError
end

# A continuation (resubmission) ticket (续交票). The ticket id is persisted in
# the receipt ledger so that recovering the same ticket repeatedly replays the
# same committed members instead of duplicating them.
class Minitar::ContinuationTicket
  attr_reader :id

  def initialize(id = nil)
    @id = id || "CT-#{Time.now.utc.strftime("%Y%m%d%H%M%S")}-#{SecureRandom.hex(6)}"
  end

  def to_s = @id

  def to_str = @id

  # Coerces a String, a ticket-like object or `nil` into a ticket, registering
  # the id with `ledger` when one is available.
  def self.coerce(value, ledger = nil)
    return nil if value.nil?

    ticket = value.is_a?(self) ? value : new(value.to_s)
    ledger&.ensure_ticket(ticket.id)
    ticket
  end
end

# The receipt for one completed strict member. All interval pairs are
# half-open `[start, end)` byte offsets into the staging/published volume.
Minitar::MemberReceipt = Struct.new(
  :occurrence,
  :sequence,
  :name,
  :original_length,
  :approved_tail,
  :content_size,
  :alignment,
  :header_offset,
  :data_offset,
  :footprint_end,
  :original_interval,
  :approved_tail_interval,
  :tar_interval,
  :original_digest,
  :tar_digest,
  :ticket_id,
  :committed_at,
  :verified,
  keyword_init: true
) do
  def to_h = super

  def self.from_hash(hash)
    attributes = hash.transform_keys(&:to_sym)
    new(**attributes)
  rescue ArgumentError
    new(**attributes.slice(*members))
  end

  # Absolute archive interval occupied by the real original input bytes.
  def original_range = (original_interval[0]...original_interval[1])

  # Absolute archive interval occupied by the explicitly approved zero tail.
  def approved_tail_range = (approved_tail_interval[0]...approved_tail_interval[1])

  # Absolute archive interval of the whole member (header, extensions, content
  # and alignment blocks).
  def tar_range = (tar_interval[0]...tar_interval[1])

  # `true` when recovery re-verified this receipt against the volume bytes.
  def verified? = verified == true
end

# Durable JSON receipt journal (复核材料) for a staging volume. The ledger is
# written atomically (temp file + rename) after every committed member and after
# ticket registration, so an interrupted process never leaves a half-written
# journal.
class Minitar::ReceiptLedger
  VERSION = 1

  attr_reader :path, :batch_id, :members, :tickets

  def initialize(path:, batch_id: nil, members: nil, tickets: nil)
    @path = path
    @batch_id = batch_id || "BATCH-#{SecureRandom.uuid}"
    @members = members || []
    @tickets = tickets || {}
  end

  def self.load(path)
    return new(path: path) if path.nil? || !File.exist?(path)

    data = JSON.parse(File.read(path))
    new(
      path: path,
      batch_id: data["batch_id"],
      members: data.fetch("members", []),
      tickets: data.fetch("tickets", {})
    )
  rescue JSON::ParserError => e
    raise Minitar::StrictVerificationError,
      "receipt ledger #{path} is unreadable: #{e.message}"
  end

  def find_member(occurrence)
    key = occurrence.to_s
    @members.find { |member| member["occurrence"].to_s == key }
  end

  def member_receipt(occurrence)
    record = find_member(occurrence)
    record && Minitar::MemberReceipt.from_hash(record)
  end

  def ensure_ticket(ticket_id)
    @tickets[ticket_id.to_s] ||= {
      "id" => ticket_id.to_s,
      "created_at" => Time.now.utc.iso8601,
      "occurrences" => []
    }
  end

  def record_ticket_occurrence(ticket_id, occurrence)
    return if ticket_id.nil?

    ticket = ensure_ticket(ticket_id)
    key = occurrence.to_s
    ticket["occurrences"] << key unless ticket["occurrences"].include?(key)
  end

  # Records a committed receipt and persists the journal. Returns the
  # string-keyed hash stored in the journal.
  def add_receipt(receipt)
    record = receipt.to_h.transform_keys(&:to_s)
    @members << record
    record_ticket_occurrence(receipt.ticket_id, receipt.occurrence) if receipt.ticket_id
    save!
    record
  end

  def save!
    return if @path.nil?

    directory = File.dirname(@path)
    FileUtils.mkdir_p(directory) unless File.directory?(directory)

    payload = {
      "version" => VERSION,
      "batch_id" => @batch_id,
      "saved_at" => Time.now.utc.iso8601,
      "members" => @members,
      "tickets" => @tickets
    }
    temporary = "#{@path}.tmp-#{Process.pid}-#{SecureRandom.hex(6)}"
    File.write(temporary, JSON.generate(payload), encoding: "utf-8")
    File.rename(temporary, @path)
  end
end

# Walks a staging tar volume block by block and reports the last boundary that
# can be verified from the bytes alone. Used by recovery truncation and by the
# seal/publish gate.
class Minitar::StagingVolume
  BLOCK = Minitar::PosixHeader::BLOCK_SIZE
  EOA_SIZE = 1024 # two 512-byte zero blocks, as written by Minitar::Writer#close

  VerifiedMember = Struct.new(
    :sequence, :name, :header_offset, :data_offset, :size, :typeflag,
    :footprint_end, keyword_init: true
  )

  Scan = Struct.new(
    :status, :boundary, :size, :members, :eoa_offset, :eoa_complete, :reason,
    keyword_init: true
  )

  def self.scan_path(path)
    File.open(path, "rb") { |io| new(io).scan }
  end

  def initialize(io)
    @io = io
  end

  # Returns a Scan with one of the statuses:
  # * `:complete` -- every member and the full 1024-byte zero marker verify;
  # * `:clean_eof` -- the volume ends exactly at a member boundary (no marker);
  # * `:partial_header` -- a header block is shorter than 512 bytes;
  # * `:partial_member` -- a declared member footprint is missing bytes;
  # * `:partial_eoa` -- the end marker is missing or shorter than 1024 bytes;
  # * `:corrupt_header` -- a header fails magic or checksum verification.
  #
  # In every case `boundary` is the end offset of the last fully verified
  # member footprint -- the safe truncation/append point.
  def scan
    size = @io.respond_to?(:size) ? @io.size : @io.stat.size
    offset = 0
    members = []
    boundary = 0
    eoa_offset = nil
    status = :clean_eof
    reason = nil
    eoa_complete = false

    loop do
      header_block = read_at(offset, BLOCK)

      if header_block.nil?
        status = :clean_eof
        break
      end

      if header_block.bytesize < BLOCK
        if header_block.each_byte.all?(&:zero?)
          status = :partial_eoa
          reason = "end-of-archive marker at offset #{offset} is incomplete " \
                   "(#{header_block.bytesize}/#{EOA_SIZE} zero bytes)"
        else
          status = :partial_header
          reason = "header at offset #{offset} is only " \
                   "#{header_block.bytesize}/#{BLOCK} bytes"
        end
        break
      end

      header = parse_header(header_block)
      if header.nil?
        status = :corrupt_header
        reason = "invalid or corrupt header at offset #{offset}"
        break
      end

      if header.empty?
        eoa_offset = offset
        marker = read_at(offset, EOA_SIZE)
        if marker && marker.bytesize >= EOA_SIZE && marker[0, EOA_SIZE].each_byte.all?(&:zero?)
          status = :complete
          eoa_complete = true
        else
          status = :partial_eoa
          reason = "end-of-archive marker at offset #{offset} is incomplete " \
                   "(#{marker&.bytesize || 0}/#{EOA_SIZE} zero bytes)"
        end
        break
      end

      header_offset = offset

      if header.long_name?
        name_block_count = block_count(header.size)
        name_region_size = name_block_count * BLOCK
        name_region = read_at(offset + BLOCK, name_region_size)
        if name_region.nil? || name_region.bytesize < name_region_size
          status = :partial_member
          reason = "GNU long-name block at offset #{offset} is truncated"
          break
        end

        long_name = name_region.dup.force_encoding(Encoding::UTF_8).rstrip
        next_offset = offset + BLOCK + name_region_size
        data_header_block = read_at(next_offset, BLOCK)
        if data_header_block.nil? || data_header_block.bytesize < BLOCK
          status = :partial_header
          reason = "header following GNU long name at offset #{next_offset} is truncated"
          break
        end

        data_header = parse_header(data_header_block)
        if data_header.nil?
          status = :corrupt_header
          reason = "invalid header following GNU long name at offset #{next_offset}"
          break
        end

        data_header.long_name = long_name
        header = data_header
        header_offset = next_offset
      end

      data_offset = header_offset + BLOCK
      data_block_count = block_count(header.size)
      footprint_end = data_offset + data_block_count * BLOCK

      if size < footprint_end
        status = :partial_member
        reason = "member #{header.name.inspect} at offset #{header_offset} declares " \
                 "#{header.size} content bytes but the volume ends at #{size} " \
                 "(footprint ends at #{footprint_end})"
        break
      end

      members << VerifiedMember.new(
        sequence: members.length + 1,
        name: full_name(header),
        header_offset: header_offset,
        data_offset: data_offset,
        size: header.size,
        typeflag: header.typeflag,
        footprint_end: footprint_end
      )
      boundary = footprint_end
      offset = footprint_end
    end

    Scan.new(
      status: status,
      boundary: boundary,
      size: size,
      members: members,
      eoa_offset: eoa_offset,
      eoa_complete: eoa_complete,
      reason: reason
    )
  end

  private

  def block_count(byte_size)
    (byte_size + BLOCK - 1).div(BLOCK)
  end

  def read_at(offset, length)
    @io.seek(offset) if @io.respond_to?(:seek)
    @io.read(length)
  end

  def parse_header(block)
    header = Minitar::PosixHeader.from_data(block)
    # An all-zero block is the end-of-archive marker; its checksum field is
    # zero by convention and it must not be checksum-validated as a header.
    return header if header.empty?
    return nil unless header.valid?
    return nil unless checksum_valid?(block, header)

    header
  rescue ArgumentError
    nil
  end

  def checksum_valid?(block, header)
    probe = block.dup
    probe[148, 8] = " " * 8 # checksum field occupies bytes 148..155
    calculated = probe.unpack("C*").inject(0) { |sum, byte| sum + byte }
    calculated == header.checksum
  end

  def full_name(header)
    prefix = header.prefix.to_s
    prefix.empty? ? header.name : File.join(prefix, header.name)
  end
end

# The strict, resumable archive session.
#
# Typical crash-safe flow:
#
# ```ruby
# archive = Minitar::StrictArchive.open(staging_path) do |tar|
#   ticket = tar.issue_ticket
#   tar.add_member(
#     occurrence: "device-event-0001",
#     name: "events/0001.dat",
#     original_length: 510,
#     approved_tail: 3,
#     input: sequential_source,
#     ticket: ticket
#   )
#   # ... a later member write may be interrupted by the output adapter ...
# end
#
# # In the next run (possibly a new process):
# recovered = Minitar::StrictArchive.recover(staging_path, ticket: ticket.id)
# recovered.add_member(occurrence: "device-event-0002", ..., ticket: ticket)
# recovered.finalize!
# recovered.publish(final_path)
# recovered.close
# ```
class Minitar::StrictArchive
  BLOCK = Minitar::PosixHeader::BLOCK_SIZE
  READ_CHUNK = 4096

  attr_reader :path, :output, :ledger, :ticket, :offset, :scan, :published_path,
    :receipts

  # Opens a fresh staging archive at `path`. Any extra options (such as
  # `output:` for a fault-injecting write adapter, `ledger_path:` or `ticket:`)
  # are forwarded to #initialize. If a block is given, the archive is closed
  # when the block finishes (the end marker is NOT written automatically; call
  # #finalize! for a sealed archive).
  def self.open(path, **options, &block)
    archive = new(path, **options)
    return archive unless block_given?

    begin
      yield archive
    ensure
      archive.close
    end
  end

  # Creates a fresh staging archive (alias for #new with a path-owned file).
  def self.create(path, **options) = new(path, **options)

  # Alias for #recover that reads naturally for continuation-ticket recovery.
  def self.resume(path, **options) = recover(path, **options)

  # Reopens an existing staging volume: scans it, truncates any unconfirmed
  # tail to the verified boundary, loads the receipt ledger and positions the
  # archive for appending. Pass `ticket` to bind the recovery to a
  # continuation ticket.
  def self.recover(path, ledger_path: nil, ticket: nil, truncate: true)
    scan = Minitar::StagingVolume.scan_path(path)
    size = File.size(path)

    if truncate && scan.boundary < size
      File.truncate(path, scan.boundary)
    end

    io = File.open(path, "r+b")
    io.seek(scan.boundary)

    ledger_path ||= "#{path}.receipt.json"
    ledger = Minitar::ReceiptLedger.load(ledger_path)
    ticket_object = Minitar::ContinuationTicket.coerce(ticket, ledger)

    archive = new(
      path,
      output: io,
      ledger: ledger,
      ticket: ticket_object,
      scan: scan,
      offset: scan.boundary
    )
    archive.reconcile_receipts!
    archive
  end

  def initialize(path = nil, output: nil, ledger_path: nil, ledger: nil,
                 ticket: nil, scan: nil, offset: 0)
    @path = path && File.expand_path(path)
    @ledger_path = ledger_path || (@path ? "#{@path}.receipt.json" : nil)
    @ledger = ledger || Minitar::ReceiptLedger.load(@ledger_path)
    @ticket = Minitar::ContinuationTicket.coerce(ticket, @ledger) if ticket
    @output = output || File.open(@path, "wb")
    @owns_output = output.nil?
    @scan = scan
    @offset = offset
    @closed = false
    @poisoned = false
    @finalized = false
    @published_path = nil
    @receipts = @ledger.members.map { |record| Minitar::MemberReceipt.from_hash(record) }
  end

  # The current continuation ticket (续交票) object, or `nil` if none was
  # issued or supplied.
  def continuation_ticket = @ticket

  # The current continuation ticket id, or `nil`.
  def ticket_id = @ticket&.id

  # Issues and durably records a new continuation ticket for this session.
  def issue_ticket
    ticket = Minitar::ContinuationTicket.new
    @ledger.ensure_ticket(ticket.id)
    @ledger.save!
    @ticket = ticket
    ticket
  end

  # Returns the committed receipt for an original occurrence number (原发生号),
  # or `nil` if it has not been completed and durably recorded.
  def receipt_for(occurrence) = @ledger.member_receipt(occurrence)

  # The most recently committed receipt, or `nil`.
  def last_receipt = @receipts.last

  # Occurrence numbers (原发生号) with committed, verified receipts, in order.
  def completed_occurrences = @receipts.map { |receipt| receipt.occurrence.to_s }

  # Receipts signed/confirmed for the members currently verified in the volume.
  def signed_receipts = @receipts

  # The byte offset at which the next member will be appended.
  def boundary = @offset

  def closed? = @closed

  def finalized? = @finalized

  # Adds one strict member. The original bytes come from `input` (an IO-like
  # object responding to `#read`), from `data` (a String), or from the yielded
  # `StrictOriginalSink` block. Exactly `original_length` real original bytes
  # are required; `approved_tail` zeros are appended as approved content and the
  # remainder is filled with tar alignment zeros.
  #
  # Returns the durable `MemberReceipt`. Replaying an occurrence already in the
  # ledger (for example when recovering the same continuation ticket) returns
  # its receipt immediately without writing bytes or reading the original input.
  def add_member(
    occurrence: nil, occurrence_id: nil, orig_no: nil, original_no: nil,
    source_occurrence: nil, name: nil, entry_name: nil, filename: nil,
    original_length: nil, orig_length: nil, raw_length: nil,
    source_length: nil, original_size: nil,
    approved_tail: 0, tail_length: nil, approved_zero_tail: nil, zero_tail: nil,
    input: nil, data: nil, ticket: :default,
    mode: 0o644, mtime: nil, uid: nil, gid: nil, &block
  )
    raise Minitar::ClosedStream if @closed
    raise Minitar::StrictError, "archive is interrupted; call StrictArchive.recover before adding members" if @poisoned

    occurrence ||= occurrence_id || orig_no || original_no || source_occurrence
    name ||= entry_name || filename
    original_length ||= orig_length || raw_length || source_length || original_size
    approved_tail ||= tail_length || approved_zero_tail || zero_tail || 0

    if original_length.nil? && !data.nil?
      original_length = data.to_s.b.bytesize
    end

    raise ArgumentError, "occurrence (original occurrence number 原发生号) is required" if occurrence.nil? || occurrence.to_s.empty?
    raise ArgumentError, "name is required" if name.nil? || name.to_s.empty?
    raise ArgumentError, "original_length (原长) is required" if original_length.nil?

    original_length = Integer(original_length)
    approved_tail = Integer(approved_tail)
    raise ArgumentError, "original_length must be non-negative" if original_length.negative?
    raise ArgumentError, "approved_tail must be non-negative" if approved_tail.negative?

    ticket_id = resolve_ticket_id(ticket)

    if (existing = @ledger.member_receipt(occurrence))
      assert_same_submission!(existing, name, original_length, approved_tail)
      @ledger.record_ticket_occurrence(ticket_id, occurrence) if ticket_id
      @ledger.save! if ticket_id
      @receipts << existing unless @receipts.any? { |receipt| receipt.occurrence.to_s == occurrence.to_s }
      return existing
    end

    member_start = @offset
    content_size = original_length + approved_tail
    blocks, data_header_offset_in_blocks = build_entry_blocks(
      name.to_s,
      header_size: content_size,
      mode: mode,
      mtime: mtime,
      uid: uid,
      gid: gid
    )
    data_offset = member_start + blocks.bytesize

    original_digest = Digest::SHA256.new
    tar_digest = Digest::SHA256.new

    begin
      write_member_bytes(blocks, tar_digest)

      received =
        if block_given?
          sink = StrictOriginalSink.new(self, original_length, original_digest, tar_digest)
          yield sink
          sink.written
        else
          source = input || StringIO.new(data.to_s.b)
          stream_original(source, original_length, original_digest) do |chunk|
            write_member_bytes(chunk, tar_digest)
          end
        end

      if received != original_length
        raise Minitar::StrictShortRead.new(
          occurrence: occurrence,
          expected_length: original_length,
          received_length: received
        )
      end

      if approved_tail.positive?
        write_member_bytes(("\0" * approved_tail).b, tar_digest)
      end

      alignment = (BLOCK - (content_size % BLOCK)) % BLOCK
      if alignment.positive?
        write_member_bytes(("\0" * alignment).b, tar_digest)
      end
    rescue Minitar::StrictShortRead
      mark_interrupted!
      raise
    rescue StandardError
      mark_interrupted!
      raise
    end

    flush_output
    fsync_output

    footprint_end = @offset
    receipt = Minitar::MemberReceipt.new(
      occurrence: occurrence.to_s,
      sequence: @receipts.length + 1,
      name: name.to_s,
      original_length: original_length,
      approved_tail: approved_tail,
      content_size: content_size,
      alignment: alignment,
      header_offset: member_start + data_header_offset_in_blocks,
      data_offset: data_offset,
      footprint_end: footprint_end,
      original_interval: [data_offset, data_offset + original_length],
      approved_tail_interval: [data_offset + original_length, data_offset + content_size],
      tar_interval: [member_start, footprint_end],
      original_digest: original_digest.hexdigest,
      tar_digest: tar_digest.hexdigest,
      ticket_id: ticket_id,
      committed_at: Time.now.utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
      verified: true
    )

    @ledger.add_receipt(receipt)
    @receipts << receipt
    receipt
  end

  # Writes the 1024-byte end-of-archive marker through the reliable write path,
  # flushes and fsyncs, then re-scans the volume to verify the complete archive
  # and ledger agreement. Returns the scan result.
  def finalize!
    raise Minitar::ClosedStream if @closed
    raise Minitar::StrictError, "archive is interrupted; call StrictArchive.recover before sealing" if @poisoned

    write_member_bytes(("\0" * Minitar::StagingVolume::EOA_SIZE).b, nil)
    flush_output
    fsync_output

    scan = verify_volume!
    @finalized = true
    scan
  end

  # Atomically publishes the verified staging volume at `destination` (rename)
  # and copies the receipt ledger next to it. Raises unless #finalize! has
  # verified a complete end marker.
  def publish(destination)
    raise Minitar::ClosedStream if @closed
    unless @finalized
      raise Minitar::StrictPublishError,
        "cannot publish #{@path.inspect}: the archive has no verified end-of-archive marker"
    end

    verify_volume!

    destination = File.expand_path(destination)
    directory = File.dirname(destination)
    FileUtils.mkdir_p(directory) unless File.directory?(directory)

    File.rename(@path, destination)
    @published_path = destination

    if @ledger_path && File.exist?(@ledger_path)
      FileUtils.cp(@ledger_path, "#{destination}.receipt.json")
    end

    destination
  end

  # Flushes and closes the wrapped output. Does not write an end marker; use
  # #finalize! first for a sealed archive.
  def close
    return if @closed

    flush_output rescue nil
    @output.close if @output.respond_to?(:close)
    @closed = true
  end

  # Re-scans the staging volume and marks each ledger receipt against the
  # verified members at its recorded interval.
  def reconcile_receipts!
    return unless @scan

    @receipts.each_with_index do |receipt, index|
      member = @scan.members[index]
      receipt.verified =
        !member.nil? &&
        member.name == receipt.name &&
        member.header_offset == receipt.header_offset &&
        member.footprint_end == receipt.footprint_end &&
        member.size == receipt.content_size
    end
  end

  # Verifies that the staging volume is a complete tar whose members exactly
  # match the committed receipts.
  def verify_volume!
    raise Minitar::StrictVerificationError, "cannot verify a staging volume without a path" if @path.nil?

    scan = Minitar::StagingVolume.scan_path(@path)
    unless scan.status == :complete
      raise Minitar::StrictSealError,
        "staging volume #{@path} is not sealed: #{scan.status}#{scan.reason ? " (#{scan.reason})" : ""}"
    end

    if scan.members.length != @receipts.length
      raise Minitar::StrictVerificationError,
        "staging volume has #{scan.members.length} verified members but the ledger " \
          "records #{@receipts.length} receipts"
    end

    @receipts.each_with_index do |receipt, index|
      member = scan.members[index]
      next if member.name == receipt.name &&
              member.header_offset == receipt.header_offset &&
              member.footprint_end == receipt.footprint_end &&
              member.size == receipt.content_size

      raise Minitar::StrictVerificationError,
        "receipt for occurrence #{receipt.occurrence.inspect} (#{receipt.name}) does not " \
          "match volume member ##{index + 1} (#{member&.name} at " \
          "#{member&.header_offset}..#{member&.footprint_end}, size #{member&.size})"
    end

    @scan = scan
    scan
  end

  # Writes `data` through the adapter with a full-write loop so ordinary short
  # writes are retried until the whole payload is accepted. Updates the member
  # tar digest when one is provided and advances the logical append offset.
  # Public so the block-form StrictOriginalSink can stream original bytes.
  def write_member_bytes(data, tar_digest)
    payload = data.to_s.b
    tar_digest&.update(payload)
    write_all(payload)
    @offset += payload.bytesize
  end

  private

  # Sink yielded by the block form of #add_member. It counts only genuine
  # original bytes; approved tails and alignment are added by the archive after
  # the block returns.
  class StrictOriginalSink
    def initialize(archive, expected_length, original_digest, tar_digest)
      @archive = archive
      @expected_length = expected_length
      @original_digest = original_digest
      @tar_digest = tar_digest
      @written = 0
    end

    attr_reader :written

    def write(data)
      bytes = data.to_s.b
      raise Minitar::StrictError, "more original bytes supplied than original_length #{@expected_length}" \
        if @written + bytes.bytesize > @expected_length

      @original_digest.update(bytes)
      @archive.write_member_bytes(bytes, @tar_digest)
      @written += bytes.bytesize
      bytes.bytesize
    end

    def <<(data) = write(data)

    def eof? = @written >= @expected_length

    def close = nil
  end

  def resolve_ticket_id(ticket)
    case ticket
    when :default
      @ticket&.id
    when nil
      nil
    else
      Minitar::ContinuationTicket.coerce(ticket, @ledger).id
    end
  end

  def assert_same_submission!(receipt, name, original_length, approved_tail)
    conflicts = []
    conflicts << "name #{receipt.name.inspect} vs #{name.inspect}" if receipt.name != name.to_s
    conflicts << "original_length #{receipt.original_length} vs #{original_length}" if receipt.original_length != original_length
    conflicts << "approved_tail #{receipt.approved_tail} vs #{approved_tail}" if receipt.approved_tail != approved_tail
    return if conflicts.empty?

    raise Minitar::StrictVerificationError,
      "occurrence #{receipt.occurrence.inspect} was already committed with different " \
        "accounting: #{conflicts.join("; ")}"
  end

  def mark_interrupted!
    @poisoned = true
    flush_output rescue nil
  end

  def flush_output
    @output.flush if @output.respond_to?(:flush)
  end

  def fsync_output
    @output.fsync if @output.respond_to?(:fsync)
  end

  def write_all(payload)
    total = payload.bytesize
    written = 0

    while written < total
      chunk = payload.byteslice(written, total - written)
      accepted = @output.write(chunk)

      unless accepted.is_a?(Integer) && accepted.positive?
        raise Minitar::StrictWriteInterrupted,
          "output adapter accepted #{accepted.inspect} of #{chunk.bytesize} bytes"
      end

      written += accepted
    end

    written
  end

  # Reads exactly `length` original bytes from a sequential IO-like source,
  # accumulating short reads and returning the total received (which may be
  # less than `length` at EOF).
  def stream_original(source, length, digest)
    received = 0

    while received < length
      want = [length - received, READ_CHUNK].min
      chunk = source.read(want)
      break if chunk.nil? || chunk.empty?

      chunk = chunk.b
      digest.update(chunk)
      yield chunk
      received += chunk.bytesize
    end

    received
  end

  # Encodes the header blocks for one member, including a GNU LongLink extension
  # when the name cannot fit the 100/155-byte ustar fields. Returns the encoded
  # blocks and the byte offset of the data header within those blocks.
  def build_entry_blocks(name, header_size:, mode:, mtime:, uid:, gid:)
    short_name, prefix, needs_long_name = split_name(name)
    blocks = +""

    if needs_long_name
      long_header = Minitar::PosixHeader.new(
        name: Minitar::PosixHeader::GNU_EXT_LONG_LINK,
        prefix: "",
        typeflag: "L",
        size: name.bytesize + 1,
        mode: 0
      )
      blocks << long_header.to_s.b

      long_name = name.b + "\0"
      blocks << long_name
      blocks << "\0" * ((BLOCK - (long_name.bytesize % BLOCK)) % BLOCK)
    end

    header = Minitar::PosixHeader.new(
      name: short_name,
      prefix: prefix,
      mode: mode,
      mtime: mtime,
      uid: uid,
      gid: gid,
      size: header_size,
      typeflag: "0"
    )
    blocks << header.to_s.b

    [blocks, blocks.bytesize - BLOCK]
  end

  # Mirrors Minitar::Writer#split_name so strict members use the same portable
  # long-name handling and ordering.
  def split_name(name)
    if name.bytesize <= 100
      prefix = ""
    else
      parts = name.split("/")
      newname = parts.pop
      nxt = ""

      loop do
        nxt = parts.pop || ""
        break if newname.bytesize + 1 + nxt.bytesize >= 100

        newname = "#{nxt}/#{newname}"
      end

      prefix = (parts + [nxt]).join("/")
      name = newname
    end

    [name, prefix, name.bytesize > 100 || prefix.bytesize > 155]
  end
end

# Convenience entry point on the Minitar namespace.
class << Minitar
  def strict_archive(path, **options, &block)
    Minitar::StrictArchive.open(path, **options, &block)
  end
end

# Descriptive aliases for the strict/resumable writer facade.
Minitar::StrictWriter = Minitar::StrictArchive unless defined?(Minitar::StrictWriter)
Minitar::ResumableArchive = Minitar::StrictArchive unless defined?(Minitar::ResumableArchive)
