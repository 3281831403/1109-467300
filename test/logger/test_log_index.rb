# coding: US-ASCII
# frozen_string_literal: false
require 'logger'
require 'tempfile'
require 'tmpdir'
require 'fileutils'
require 'digest'
require 'stringio'

class TestLogIndex < Test::Unit::TestCase
  # Simulates a process that dies after the entry bytes are fully on disk
  # but before the index entry is confirmed.  Only the journal "begin" line
  # survives, which is exactly the on-disk artefact of such a crash.
  class CrashingIndex < Logger::LogIndex
    def confirm_record(token)
      if token['occurrence'] == 1 && !@crashed
        @crashed = true
        return nil
      end
      super
    end
  end

  class CrashingLogDevice < Logger::LogDevice
    private

    def build_index(filename)
      CrashingIndex.new(filename, dir: @index_dir)
    end
  end

  ENTRY = "E, [2026-12-05T00:00:00.000000 #1] ERROR -- : boom\n".freeze

  def setup
    @tempfile = Tempfile.new("logger-index")
    @tempfile.close
    @filename = @tempfile.path
    File.unlink(@filename)
  end

  def teardown
    @tempfile.close(true)
    # The index directory and rotated volumes are siblings of the tempfile
    # and therefore not removed by the Tempfile itself.
    Dir.glob("#{@filename}*").each do |path|
      FileUtils.rm_rf(path)
    end
  end

  def index_dir
    "#{@filename}#{Logger::LogIndex::INDEX_DIR_SUFFIX}"
  end

  def test_disabled_by_default
    logger = Logger.new(@filename)
    assert_nil(logger.logdev.index)
    assert_nil(logger.indexed_record(1))
    logger.close
    assert_not_path_exist(index_dir)
  end

  def test_nil_logger_lookup
    logger = Logger.new(nil, index: true)
    assert_nil(logger.indexed_record(1))
    assert_nil(logger.indexed_bytes(1))
  end

  def test_maps_occurrence_to_half_open_byte_interval
    logger = Logger.new(@filename, index: true, skip_header: true)
    logger.info("first")
    logger.info("second")
    logger.close

    content = File.binread(@filename)
    logger = Logger.new(@filename, index: true)
    r1 = logger.indexed_record(1)
    r2 = logger.indexed_record(2)

    assert_equal(1, r1.occurrence)
    assert_equal(0, r1.start)
    assert_equal(r1.finish, r2.start)
    assert_equal(r2.finish, content.bytesize)
    assert_equal(r1.start + r1.bytes, r1.finish)
    assert_equal(content[r1.start...r1.finish], logger.indexed_bytes(1))
    assert_equal(content[r2.start...r2.finish], logger.indexed_bytes(2))
    assert_equal(logger.indexed_bytes(1).bytesize, r1.bytes)
    logger.close
  end

  def test_lookup_is_direct_not_line_scan
    logger = Logger.new(@filename, index: true, skip_header: true)
    fake_header = "E, [1999-01-01T00:00:00.000000 #9]  ERROR -- : forged\n"
    logger << fake_header
    logger << ENTRY
    logger.close

    logger = Logger.new(@filename, index: true)
    record = logger.indexed_record(2)
    # The forged header is never mistaken for the indexed record.
    assert_equal(ENTRY, logger.indexed_bytes(2))
    assert_equal(ENTRY, File.binread(record.file)[record.start...record.finish])
    assert_equal(fake_header, logger.indexed_bytes(1))
    logger.close
  end

  def test_exception_backtrace_with_log_header_lookalike
    error = RuntimeError.new("boom")
    error.set_backtrace([
      "E, [2026-12-05T00:00:00.000000 #1] ERROR -- : lookalike header",
      "test_log_index.rb:1:in `block'",
    ])
    logger = Logger.new(@filename, index: true, skip_header: true)
    logger.error(error)
    logger.close

    logger = Logger.new(@filename, index: true)
    record = logger.indexed_record(1)
    bytes = logger.indexed_bytes(1)
    assert_equal(File.binread(@filename)[record.start...record.finish], bytes)
    assert(bytes.include?("lookalike header"))
    assert(bytes.end_with?("\n"))
    assert_equal(File.binread(@filename).bytesize, record.finish)
    logger.close
  end

  def test_custom_formatter_encoding_indexes_raw_bytes
    logger = Logger.new(@filename, index: true, skip_header: true)
    logger.formatter = proc do |severity, _time, _progname, msg|
      "HDR #{severity}: #{msg}\n".encode("UTF-16LE").force_encoding(Encoding::BINARY)
    end
    logger.error(ENTRY)
    logger.close

    expected = "HDR ERROR: #{ENTRY}\n".encode("UTF-16LE").force_encoding(Encoding::BINARY)
    logger = Logger.new(@filename, index: true)
    record = logger.indexed_record(1)
    assert_equal(expected.bytesize, record.bytes)
    assert_equal(expected, logger.indexed_bytes(1))
    logger.close
  end

  def test_level_filtered_message_is_never_evaluated_or_indexed
    logger = Logger.new(@filename, level: Logger::ERROR, index: true)
    evaluated = false
    logger.debug do
      evaluated = true
      "should not run"
    end
    assert_equal(false, evaluated)
    assert_equal(0, logger.logdev.index.size)
    assert_nil(logger.indexed_record(1))

    logger.error("kept")
    assert_equal(1, logger.logdev.index.size)
    assert_not_nil(logger.indexed_record(1))
    logger.close
  end

  def test_stream_without_stable_bytes_is_not_indexed
    reader, writer = IO.pipe
    logger = Logger.new(writer, index: true)
    assert_nil(logger.logdev.index)
    logger.error("to stream")
    writer.close
    assert(reader.read.include?("to stream"))
    reader.close
  end

  def test_recover_after_crash_then_rotate_identical_message
    # Phase 1: A is fully written, then the process dies before confirmation.
    device = CrashingLogDevice.new(@filename, index: true, skip_header: true)
    logger = Logger.new(device)
    logger << ENTRY
    logger.close

    records_path = File.join(index_dir, Logger::LogIndex::RECORDS_NAME)
    assert_not_path_exist(records_path)
    assert_path_exist(File.join(index_dir, Logger::LogIndex::JOURNAL_NAME))

    # Phase 2: reopen (recovery), force rotation, write the identical B.
    logger = Logger.new(@filename, 2, ENTRY.bytesize - 1, index: true, skip_header: true)
    assert_not_nil(logger.indexed_record(1))
    logger << ENTRY

    record_a = logger.indexed_record(1)
    record_b = logger.indexed_record(2)
    assert_not_equal(record_a.file, record_b.file)
    assert_equal("#{@filename}.0", record_a.file)
    assert_equal(@filename, record_b.file)
    assert_not_equal(record_a.volume_id['ino'], record_b.volume_id['ino'])
    assert_equal(0...ENTRY.bytesize, record_a.range)
    assert_equal(0...ENTRY.bytesize, record_b.range)
    assert_equal(ENTRY, logger.indexed_bytes(1))
    assert_equal(ENTRY, logger.indexed_bytes(2))
    logger.close

    # Phase 3: repeated recovery never adds a second A.
    logger = Logger.new(@filename, index: true)
    assert_equal(2, logger.logdev.index.size)
    assert_equal([1, 2], logger.logdev.index.each_record.map(&:occurrence))
    assert_equal(ENTRY, logger.indexed_bytes(1))
    assert_equal(ENTRY, logger.indexed_bytes(2))
    logger.close

    logger = Logger.new(@filename, index: true)
    assert_equal(2, logger.logdev.index.size)
    logger.close
  end

  def test_insufficient_evidence_keeps_pending_but_indexes_next_write
    device = CrashingLogDevice.new(@filename, index: true, skip_header: true)
    logger = Logger.new(device)
    logger << ENTRY
    logger.close

    # The tail of the old volume no longer proves the whole record landed.
    File.truncate(@filename, ENTRY.bytesize - 5)

    logger = Logger.new(@filename, 10, 1024 * 1024, index: true, skip_header: true)
    assert_nil(logger.indexed_record(1))
    assert_equal(true, logger.logdev.index.pending?(1))
    assert_equal([1], logger.logdev.index.pending_occurrences)

    logger << ENTRY
    record_b = logger.indexed_record(2)
    assert_not_nil(record_b)
    assert_equal(ENTRY, logger.indexed_bytes(2))
    assert_equal(true, logger.logdev.index.pending?(1))
    logger.close

    # The unresolved intent is retained as recovery material.
    journal = File.read(File.join(index_dir, Logger::LogIndex::JOURNAL_NAME))
    assert(journal.include?('"occurrence":1'))
  end

  def test_concurrent_writers_attribute_intervals_consistently
    # No rotation here: both supported write call sites (#add via #info and
    # #<<) run concurrently against one retained volume.  Rotation itself is
    # covered by the crash/recovery test above.
    logger = Logger.new(@filename, index: true)
    threads = 2.times.map do |thread_id|
      Thread.new do
        100.times do |i|
          if i.even?
            logger.info("thread-#{thread_id}-#{i}")
          else
            logger << "raw thread-#{thread_id}-#{i}\n"
          end
        end
      end
    end
    threads.each(&:join)
    logger.close

    logger = Logger.new(@filename, index: true)
    index = logger.logdev.index
    assert_equal(200, index.size)

    ranges = []
    index.each_record do |record|
      assert_path_exist(record.file)
      bytes = record.verify!(record.file)
      assert_equal(record.bytes, bytes.bytesize)
      assert(record.finish <= File.size(record.file))
      ranges << record.range
    end

    # Half-open intervals inside the volume stay disjoint and ordered.
    ranges.sort_by(&:begin).each_cons(2) do |left, right|
      assert_operator(left.end, :<=, right.begin)
    end

    # Direct occurrence lookup, independent of file contents.
    assert_equal(50, index.find(50).occurrence)
    logger.close
  end

  def test_rotation_attributes_records_to_retained_volumes
    # Large shift_age keeps every rotated volume so each indexed interval can
    # still be verified against the final on-disk contents.
    logger = Logger.new(@filename, 20, 64, index: true, skip_header: true)
    12.times do |i|
      if i.even?
        logger.info("entry number #{i}")
      else
        logger << "raw entry number #{i}\n"
      end
    end
    logger.close

    rotated = Dir.glob("#{@filename}.*").reject { |path| path.include?(Logger::LogIndex::INDEX_DIR_SUFFIX) }
    assert(!rotated.empty?, "expected at least one rotated volume")

    logger = Logger.new(@filename, index: true)
    index = logger.logdev.index
    assert_equal(12, index.size)

    files_seen = {}
    index.each_record do |record|
      assert_path_exist(record.file)
      bytes = record.verify!(record.file)
      assert_equal(File.binread(record.file)[record.start...record.finish], bytes)
      files_seen[record.file] = true
    end
    # Records are attributed to more than one concrete volume.
    assert(files_seen.size >= 2)
    logger.close
  end

  def test_occurrence_counter_continues_after_recovery
    logger = Logger.new(@filename, index: true)
    logger.info("one")
    logger.close

    logger = Logger.new(@filename, index: true)
    logger.info("two")
    logger.close

    logger = Logger.new(@filename, index: true)
    assert_nil(logger.indexed_record(3))
    assert_equal("two", logger.indexed_bytes(2).split.last.strip)
    logger.close
  end

  def test_custom_index_directory
    Dir.mktmpdir do |dir|
      custom = File.join(dir, 'custom-index')
      logger = Logger.new(@filename, index: true, index_dir: custom)
      logger.info("hello")
      logger.close

      assert_path_exist(custom)
      logger = Logger.new(@filename, index: true, index_dir: custom)
      assert_not_nil(logger.indexed_record(1))
      logger.close
    end
  end

  def test_corrupted_digest_is_detected
    logger = Logger.new(@filename, index: true)
    logger.info("original")
    logger.close

    logger = Logger.new(@filename, index: true)
    record = logger.indexed_record(1)
    File.binwrite(record.file, File.binread(record.file).tap { |content|
      content.setbyte(record.start, content.getbyte(record.start) ^ 0xFF)
    })
    assert_raise(Logger::LogIndex::IndexCorruptedError) do
      logger.indexed_bytes(1)
    end
    logger.close
  end

  def test_index_failure_never_blocks_the_log_write
    failing = Module.new do
      def prepare_record(*args)
        raise "index storage unavailable"
      end
    end

    device = Logger::LogDevice.new(@filename, index: true)
    device.index.singleton_class.prepend(failing)
    logger = Logger.new(device)

    stderr = capture_stderr { logger.error("still written") }
    assert_match(/log indexing failed/, stderr)
    logger.close
    assert(File.binread(@filename).include?("still written"))
  end

  private

  def capture_stderr
    original = $stderr
    $stderr = StringIO.new
    yield
    $stderr.string
  ensure
    $stderr = original
  end

  def assert_path_exist(path)
    assert(File.exist?(path), "expected #{path} to exist")
  end

  def assert_not_path_exist(path)
    assert(!File.exist?(path), "expected #{path} not to exist")
  end
end
