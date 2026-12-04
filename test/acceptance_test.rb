# frozen-string-literal: true

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__)) unless $LOAD_PATH.include?(File.expand_path("../lib", __dir__))

require "down"

require "minitest/autorun"
require "zlib"
require "stringio"
require "tmpdir"
require "fileutils"
require "digest"
require "socket"

# One-shot, non-rewindable response double. Serves the fixed body through
# `read(length)` blocks (optionally capped to `serve_chunk` bytes per call),
# records every read and reports whether it was fully drained / closed.
class Gsb59460OneShotResponse
  attr_reader :read_count, :read_lengths, :body, :served_chunks
  attr_reader :closed

  def initialize(body, serve_chunk: nil)
    @body = body.b
    @pos = 0
    @serve_chunk = serve_chunk
    @read_count = 0
    @read_lengths = []
    @served_chunks = []
    @closed = false
  end

  def read(length = nil)
    raise IOError, "read on closed response" if @closed

    @read_count += 1
    @read_lengths << length

    return nil if @pos >= @body.bytesize

    wanted = length ? length.to_i : (@serve_chunk || @body.bytesize)
    wanted = [wanted, @serve_chunk || wanted, @body.bytesize - @pos].min
    wanted = 1 if wanted.nil? || wanted <= 0

    chunk = @body.byteslice(@pos, wanted)
    @pos += chunk.bytesize
    @served_chunks << chunk
    chunk
  end

  def readpartial(length = nil)
    chunk = read(length)
    raise EOFError, "end of response" if chunk.nil?
    chunk
  end

  def close
    @closed = true
  end

  def closed?
    @closed
  end

  def drained?
    @pos >= @body.bytesize
  end

  def served_bytes
    @pos
  end

  # A misleading length header must never be used for quota accounting.
  def content_length
    @body.bytesize + 10_000
  end

  def headers
    { "Content-Length" => content_length.to_s }
  end
end

# Minimal Down backend double that returns a canned response IO from #open.
class Gsb59460FakeBackend
  def initialize(response)
    @response = response
    @open_calls = []
  end

  attr_reader :open_calls

  def open(url, **options)
    @open_calls << [url, options]
    @response
  end

  def last_url
    @open_calls.first&.first
  end

  def last_options
    @open_calls.first&.last
  end
end

class AcceptanceReceiverTest < Minitest::Test
  def gzip_member(content)
    io = StringIO.new
    writer = Zlib::GzipWriter.new(io)
    writer.mtime = 0
    writer.write(content)
    writer.close
    io.string.b
  end

  def corrupt_crc(member, member_position)
    corrupted = member.dup
    crc_offset = member_position + member.bytesize - 8
    corrupted.setbyte(crc_offset - member_position, corrupted.getbyte(crc_offset - member_position) ^ 0xFF)
    corrupted
  end

  def with_target
    Dir.mktmpdir("down-accept-test-") do |dir|
      target = File.join(dir, "daily-volume.dat")
      yield dir, target
    end
  end

  def leftover_artifacts(dir, allowed = ["daily-volume.dat"])
    inside_dir = Dir.glob(File.join(dir, "*")).reject do |path|
      File.directory?(path) || allowed.include?(File.basename(path))
    end
    in_tmpdir = Dir.glob(File.join(Dir.tmpdir, "down-accept-*")).reject do |path|
      File.directory?(path) || File.expand_path(path).start_with?(File.expand_path(dir))
    end
    inside_dir + in_tmpdir
  end

  def old_volume
    "YESTERDAY-VALID-VOLUME-CONTENT-#{Random.new(42).rand(1_000_000)}"
  end

  def drain_http_headers(socket)
    while (line = socket.gets)
      break if line.strip.empty?
    end
  end

  def loopback_available?
    server = TCPServer.new("127.0.0.1", 0)
    server.close
    true
  rescue Errno::EPERM, Errno::EACCES
    false
  end

  def with_fake_backend(backend)
    original = Down.backend
    Down.backend backend
    yield
  ensure
    Down.backend original
  end

  def test_publishes_when_budget_exactly_covers_two_nonempty_members_and_empty_members_follow
    first = "first-member-text-" * 4
    second = "second-member-text-" * 5
    empty = ""

    member1 = gzip_member(first)
    member2 = gzip_member(second)
    member3 = gzip_member(empty)
    member4 = gzip_member(empty)
    roll = member1 + member2 + member3 + member4

    with_target do |dir, target|
      File.write(target, old_volume)

      response = Gsb59460OneShotResponse.new(roll, serve_chunk: 3)
      budget = first.bytesize + second.bytesize

      receipt = Down.accept(
        response,
        destination: target,
        max_expanded_size: budget,
        read_block_size: 4,
        decompress_chunk_size: 2
      )

      assert File.exist?(target)
      assert_equal first + second, File.binread(target)
      assert_equal true, receipt.published
      assert_equal 4, receipt.member_count
      assert_equal roll.bytesize, receipt.compressed_bytes
      assert_equal budget, receipt.expanded_bytes
      assert_equal Digest::SHA256.hexdigest(first + second), receipt.digest
      assert_equal [first.bytesize, second.bytesize, 0, 0],
                   receipt.members.map(&:expanded_bytes)
      assert_equal [member1.bytesize, member2.bytesize, member3.bytesize, member4.bytesize],
                   receipt.members.map(&:compressed_bytes)
      assert_equal [0, member1.bytesize, member1.bytesize + member2.bytesize,
                   member1.bytesize + member2.bytesize + member3.bytesize],
                   receipt.members.map(&:offset)
      assert response.closed?
      assert response.drained?
      assert_equal [], leftover_artifacts(dir)
    end
  end

  def test_straddle_block_contains_first_member_end_and_second_member_start
    first = "A" * 64
    second = "B" * 96

    member1 = gzip_member(first)
    member2 = gzip_member(second)
    roll = member1 + member2

    with_target do |dir, target|
      response = Gsb59460OneShotResponse.new(roll)
      straddle_block = member1.bytesize + 4

      receipt = Down::Acceptance.receive(
        response,
        destination: target,
        max_size: first.bytesize + second.bytesize,
        read_block_size: straddle_block,
        decompress_chunk_size: 7
      )

      assert_equal first + second, File.binread(target)
      assert_equal 2, receipt.member_count

      first_block = response.served_chunks.first
      assert_equal straddle_block, first_block.bytesize
      assert_equal member1, first_block.byteslice(0, member1.bytesize)
      assert_equal "\x1f\x8b".b, first_block.byteslice(member1.bytesize, 2)
      assert_equal member1.bytesize, receipt.member(1).compressed_bytes
      assert_equal member2.bytesize, receipt.member(2).compressed_bytes
      assert response.closed?
      assert_equal [], leftover_artifacts(dir)
    end
  end

  def test_tiny_blocks_cut_through_headers_and_trailers_arbitrarily
    contents = ["alpha-alpha-alpha", "beta-beta-beta-beta", ""]
    members = contents.map { |content| gzip_member(content) }
    roll = members.join

    [1, 2, 3, 5, 8, 13].each do |block_size|
      with_target do |dir, target|
        response = Gsb59460OneShotResponse.new(roll, serve_chunk: block_size)
        receipt = Down::GzipRoll::Receiver.new(
          response,
          destination: target,
          max_expanded_size: contents.sum(&:bytesize),
          read_block_size: block_size,
          decompress_chunk_size: block_size
        ).receive
        assert_equal contents.join, File.binread(target), "block_size=#{block_size}"
        assert_equal roll.bytesize, receipt.compressed_bytes, "block_size=#{block_size}"
        assert_equal 3, receipt.member_count
        assert_equal [], leftover_artifacts(dir), "block_size=#{block_size}"
      end
    end
  end

  def test_stops_reading_response_at_first_over_budget_byte_and_keeps_old_volume
    first = "F" * 40
    second = "S" * 40
    extra = "X"

    member1 = gzip_member(first)
    member2 = gzip_member(second)
    member3 = gzip_member(extra)
    roll = member1 + member2 + member3
    budget = first.bytesize + second.bytesize

    with_target do |dir, target|
      previous = old_volume
      File.write(target, previous)

      response = Gsb59460OneShotResponse.new(roll, serve_chunk: 2)

      error = assert_raises(Down::Acceptance::ExpansionLimitError) do
        Down.accept(
          response,
          destination: target,
          max_expanded_size: budget,
          read_block_size: 2,
          decompress_chunk_size: 1
        )
      end

      assert_kind_of Down::TooLarge, error
      assert_equal budget, error.limit
      assert_equal 3, error.member_index
      assert_equal budget, error.accepted_bytes
      assert_equal budget + 1, error.expanded_bytes
      assert response.closed?, "response must be closed after budget abort"
      refute response.drained?, "response must not be fully read after the excess byte"
      assert File.exist?(target)
      assert_equal previous, File.binread(target), "yesterday's volume must survive"
      assert_equal [], leftover_artifacts(dir)
    end
  end

  def test_crc_error_is_attributed_to_actual_bad_member_and_keeps_old_volume
    first = "one-one-one" * 4
    second = "two-two-two" * 4
    empty = ""

    member1 = gzip_member(first)
    member2 = gzip_member(second)
    member3 = gzip_member(empty)
    roll = member1 + corrupt_crc(member2, member1.bytesize) + member3

    with_target do |dir, target|
      previous = old_volume
      File.write(target, previous)
      response = Gsb59460OneShotResponse.new(roll, serve_chunk: 3)

      error = assert_raises(Down::Acceptance::ChecksumError) do
        Down.accept(response, destination: target, max_expanded_size: 10_000,
                   read_block_size: 3, decompress_chunk_size: 3)
      end

      assert_equal :crc32_mismatch, error.reason
      assert_equal 2, error.member_index
      assert_equal 2, error.member_number
      assert_equal 1, error.zero_based_index
      assert_equal member1.bytesize, error.offset
      assert_equal member1.bytesize, error.member_offset
      assert_kind_of Down::Acceptance::MemberError, error
      assert response.closed?
      assert_equal previous, File.binread(target)
      assert_equal [], leftover_artifacts(dir)
    end
  end

  def test_crc_error_on_first_member_reports_member_one
    member1 = corrupt_crc(gzip_member("first"), 0)
    member2 = gzip_member("second")
    roll = member1 + member2

    with_target do |dir, target|
      File.write(target, old_volume)
      error = assert_raises(Down::Acceptance::ChecksumError) do
        Down::Acceptance.receive(Gsb59460OneShotResponse.new(roll), destination: target,
                                 max_expanded_size: 10_000)
      end
      assert_equal 1, error.member_index
      assert_equal 0, error.offset
      assert_equal [], leftover_artifacts(dir)
    end
  end

  def test_trailing_non_gzip_bytes_report_actual_body_position
    first = "aaa" * 10
    second = "bbb" * 10
    empty = gzip_member("")
    member1 = gzip_member(first)
    member2 = gzip_member(second)
    garbage = "RESIDUE-NOT-A-GZIP-MEMBER-#{Time.now.to_i}"
    roll = member1 + member2 + empty + garbage

    with_target do |dir, target|
      previous = old_volume
      File.write(target, previous)
      response = Gsb59460OneShotResponse.new(roll, serve_chunk: 4)

      error = assert_raises(Down::Acceptance::TrailingBytesError) do
        Down.accept(response, destination: target, max_expanded_size: 10_000,
                   read_block_size: 4, decompress_chunk_size: 4)
      end

      expected_offset = member1.bytesize + member2.bytesize + empty.bytesize
      assert_equal expected_offset, error.offset
      assert_equal expected_offset, error.position
      assert_includes error.offending_bytes.b, "RESIDUE"
      assert response.closed?
      assert_equal previous, File.binread(target)
      assert_equal [], leftover_artifacts(dir)
    end
  end

  def test_truncated_member_is_reported_as_member_error
    member1 = gzip_member("complete")
    member2 = gzip_member("this-member-is-cut")
    roll = member1 + member2.byteslice(0, member2.bytesize - 6)

    with_target do |dir, target|
      previous = old_volume
      File.write(target, previous)
      error = assert_raises(Down::Acceptance::MemberError) do
        Down.accept(StringIO.new(roll), destination: target, max_expanded_size: 10_000)
      end
      assert_equal 2, error.member_index
      assert_equal previous, File.binread(target)
      assert_equal [], leftover_artifacts(dir)
    end
  end

  def test_one_shot_chunked_io_with_enumerator_cleanup_leaves_no_temp_files
    cleanup_ran = false
    roll = gzip_member("enumerator-body") + gzip_member("")
    enumerator = Enumerator.new do |yielder|
      roll.bytes.each_slice(5) { |slice| yielder << slice.pack("C*") }
    ensure
      cleanup_ran = true
    end

    io = Down::ChunkedIO.new(chunks: enumerator, rewindable: false)

    with_target do |dir, target|
      File.write(target, old_volume)
      error = assert_raises(Down::Acceptance::ExpansionLimitError) do
        Down.accept(io, destination: target, max_expanded_size: 1,
                   read_block_size: 3, decompress_chunk_size: 1)
      end
      assert_equal 1, error.member_index
      assert io.closed?
      assert cleanup_ran, "one-shot enumerator ensure block must run on close"
      assert_equal old_volume, File.binread(target)
      assert_equal [], leftover_artifacts(dir)
    end
  end

  def test_url_entry_uses_configured_backend_open_with_one_shot_stream
    content = "backend-url-roll-" * 15
    roll = gzip_member(content) + gzip_member("")
    response = Gsb59460OneShotResponse.new(roll, serve_chunk: 6)
    fake_backend = Gsb59460FakeBackend.new(response)

    with_fake_backend(fake_backend) do
      with_target do |dir, target|
        receipt = Down.accept(
          "http://vendor.example/daily.gz",
          destination: target,
          max_expanded_size: content.bytesize,
          read_block_size: 6,
          decompress_chunk_size: 6
        )
        assert_equal content, File.binread(target)
        assert_equal roll.bytesize, receipt.compressed_bytes
        assert response.closed?
        assert_equal "http://vendor.example/daily.gz", fake_backend.last_url
        assert_equal false, fake_backend.last_options[:rewindable]
        assert_equal [], leftover_artifacts(dir)
      end
    end
  end

  def test_success_via_url_entry_against_raw_http_server
    skip "loopback bind is unavailable in this sandbox" unless loopback_available?

    content = "http-roll-body-" * 20
    roll = gzip_member(content) + gzip_member("")

    server = TCPServer.new("127.0.0.1", 0)
    port = server.addr[1]
    thread = Thread.new do
      socket = server.accept
      drain_http_headers(socket)
      response = +"HTTP/1.1 200 OK\r\n"
      response << "Content-Type: application/gzip\r\n"
      response << "Content-Length: #{roll.bytesize}\r\n"
      response << "Connection: close\r\n\r\n"
      socket.write(response)
      socket.write(roll)
      socket.close
    end

    begin
      with_target do |dir, target|
        receipt = Down.accept(
          "http://127.0.0.1:#{port}/daily-volume.gz",
          destination: target,
          max_expanded_size: content.bytesize,
          read_block_size: 7,
          decompress_chunk_size: 7
        )
        assert_equal content, File.binread(target)
        assert_equal roll.bytesize, receipt.compressed_bytes
        assert_equal [], leftover_artifacts(dir)
      end
    ensure
      thread.kill rescue nil
      server.close rescue nil
    end
  end

  def test_existing_plain_and_gzip_down_downloads_still_work
    skip "loopback bind is unavailable in this sandbox" unless loopback_available?

    plain = "plain-download-body" * 50
    gzipped = Zlib.gzip("gzip-download-body" * 50)

    server = TCPServer.new("127.0.0.1", 0)
    port = server.addr[1]
    thread = Thread.new do
      socket = server.accept
      drain_http_headers(socket)
      socket.write(
        "HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n" \
        "Content-Length: #{plain.bytesize}\r\nConnection: close\r\n\r\n"
      )
      socket.write(plain)
      socket.close

      socket2 = server.accept
      drain_http_headers(socket2)
      socket2.write(
        "HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n" \
        "Content-Encoding: gzip\r\nContent-Length: #{gzipped.bytesize}\r\n" \
        "Connection: close\r\n\r\n"
      )
      socket2.write(gzipped)
      socket2.close
    end

    begin
      plain_tempfile = Down.download("http://127.0.0.1:#{port}/plain")
      assert_equal plain, plain_tempfile.read

      gzip_tempfile = Down.download("http://127.0.0.1:#{port}/gzip")
      downloaded = gzip_tempfile.read
      decoded = downloaded.start_with?("\x1f\x8b".b) ? Zlib.gunzip(downloaded) : downloaded
      assert_equal "gzip-download-body" * 50, decoded
    ensure
      thread.kill rescue nil
      server.close rescue nil
    end
  end

  def test_compressed_budget_counts_actual_read_bytes
    roll = gzip_member("x" * 100)
    response = Gsb59460OneShotResponse.new(roll, serve_chunk: 4)

    with_target do |dir, target|
      error = assert_raises(Down::Acceptance::CompressedLimitError) do
        Down.accept(response, destination: target, max_compressed_size: 10,
                   read_block_size: 4)
      end
      assert_operator error.compressed_bytes, :>, 10
      assert response.closed?
      refute File.exist?(target)
      assert_equal [], leftover_artifacts(dir)
    end
  end

  def test_module_namespace_aliases_share_behavior
    content = "alias-check" * 10
    roll = gzip_member(content)

    with_target do |dir, target|
      receipt = Down::GzipRoll.accept(StringIO.new(roll), destination: target)
      assert_equal content, File.binread(target)
      assert_equal 1, receipt.member_count

      target2 = File.join(dir, "second.dat")
      Down::Acceptance.call(StringIO.new(roll), destination: target2)
      assert_equal content, File.binread(target2)
      assert_equal [], leftover_artifacts(dir, ["daily-volume.dat", "second.dat"])
    end
  end

  # Response double whose pre-cut chunks are served regardless of the requested
  # read length, like a chunked HTTP body enumerator wrapped in an IO.
  class QueueResponse
    def initialize(chunks)
      @chunks = chunks.dup
      @closed = false
      @reads = 0
    end

    attr_reader :reads

    def read(_length = nil)
      @reads += 1
      chunk = @chunks.shift
      return nil if chunk.nil?

      chunk.b
    end

    def close
      @closed = true
    end

    def closed?
      @closed
    end

    def exhausted?
      @chunks.empty?
    end
  end

  def test_queue_style_double_with_arbitrary_precut_chunks
    first = "queue-first-" * 8
    second = "queue-second-" * 8
    roll = gzip_member(first) + gzip_member(second) + gzip_member("")
    chunks = roll.bytes.each_slice(4).map { |slice| slice.pack("C*") }

    with_target do |dir, target|
      response = QueueResponse.new(chunks)
      receipt = Down.accept(
        response,
        destination: target,
        max_expanded_size: first.bytesize + second.bytesize,
        read_block_size: 1,
        decompress_chunk_size: 1
      )
      assert_equal first + second, File.binread(target)
      assert_equal roll.bytesize, receipt.compressed_bytes
      assert response.closed?
      assert response.exhausted?
      assert_equal [], leftover_artifacts(dir)
    end
  end

  def test_accepts_a_local_gzip_file_path_as_source
    content = "file-path-roll-" * 12
    roll = gzip_member(content) + gzip_member("")

    Dir.mktmpdir("down-accept-file-") do |dir|
      source = File.join(dir, "roll.gz")
      target = File.join(dir, "volume.dat")
      File.binwrite(source, roll)

      receipt = Down.accept(source, destination: target, max_expanded_size: content.bytesize)
      assert_equal content, File.binread(target)
      assert_equal roll.bytesize, receipt.compressed_bytes
      assert_equal [], Dir.children(dir).sort - ["roll.gz", "volume.dat"]
    end
  end
end
