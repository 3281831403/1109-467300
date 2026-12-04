# frozen_string_literal: true

require 'json'
require 'fileutils'
require_relative 'record'

class Logger
  # Local, on-disk index for locating written log entries.
  #
  # The index maps an occurrence number to the exact bytes of one formatted
  # entry inside a concrete (possibly rotated) log volume.  Positions are
  # measured in bytes actually written, never characters or parsed lines, and
  # intervals are half-open: an entry occupies <tt>[start, finish)</tt>.
  #
  # Recovery is based solely on byte facts (offset, length, digest and volume
  # identity).  The formatted message and the user formatter are never stored
  # or re-invoked, and messages are never replayed.
  class LogIndex
    # Raised when index data cannot be read or no longer matches the volume.
    class IndexCorruptedError < StandardError; end

    INDEX_DIR_SUFFIX = '.logger-index'
    JOURNAL_NAME = 'pending.journal'
    RECORDS_NAME = 'records.log'

    # Plain ASCII line tags.  Index metadata therefore can never be confused
    # with a log-header look-alike printed inside a message body (for example
    # an exception backtrace).
    JOURNAL_BEGIN = 'J'
    JOURNAL_COMMIT = 'C'
    JOURNAL_CANCEL = 'X'
    RECORD_ENTRY = 'R'

    # The journal is compacted once it accumulates this many lines while no
    # unresolved intent remains.
    JOURNAL_COMPACT_LIMIT = 256

    # @param log_filename [String] path of the named log file managed by a
    #   single Logger.  Recovery only ever touches this device family.
    # @param dir [String, nil] directory holding index files; defaults to a
    #   hidden directory next to the log.
    def initialize(log_filename, dir: nil)
      raise ArgumentError, 'log_filename is required' if log_filename.nil?

      @log_filename = log_filename
      @dir = dir || default_dir
      @journal_path = File.join(@dir, JOURNAL_NAME)
      @records_path = File.join(@dir, RECORDS_NAME)
      @records = {}
      @pending = {}
      @counter = 0
      @journal_lines = 0
      @mutex = Thread::Mutex.new
      @loaded = false
    end

    attr_reader :dir, :log_filename

    # Loads confirmed records and resolves any leftover write intents.
    # Safe to call repeatedly; a confirmed occurrence is never published
    # twice.
    def recover!
      @mutex.synchronize { load! }
      self
    end

    # Captures an intent to index +message+ immediately before it is written.
    #
    # The token carries only byte facts.  Returns +nil+ (and publishes no
    # position) when the device cannot report stable physical bytes.
    def prepare_record(message, dev:, filename:)
      bytes = message.to_s
      return nil if bytes.empty?

      @mutex.synchronize do
        ensure_loaded
        return nil unless positionable?(dev)

        stat = dev.stat
        volume_id = volume_identity(stat)
        return nil unless volume_id

        @counter += 1
        token = {
          'occurrence' => @counter,
          'file' => String(filename),
          'start' => stat.size,
          'bytes' => bytes.bytesize,
          'volume' => volume_id,
          'sha256' => Digest::SHA256.hexdigest(bytes),
        }
        append_line(@journal_path, JOURNAL_BEGIN, token)
        @pending[token['occurrence']] = token
        token
      end
    end

    # Marks an intent as abandoned when its write did not land completely.
    # The occurrence number is never reused.
    def cancel_record(token)
      return nil if token.nil?

      occurrence = token['occurrence']
      @mutex.synchronize do
        ensure_loaded
        append_line(@journal_path, JOURNAL_CANCEL, occurrence)
        @pending.delete(occurrence)
      end
      nil
    end

    # Publishes the index entry only after the token's full byte interval is
    # verifiable in its volume.  Insufficient evidence leaves the intent
    # pending instead of publishing a guess.
    def confirm_record(token)
      return nil if token.nil?

      occurrence = token['occurrence']
      @mutex.synchronize do
        ensure_loaded
        return @records[occurrence] if @records.key?(occurrence)

        if read_evidence(token) == :confirmed
          record = publish(token)
          append_line(@journal_path, JOURNAL_COMMIT, occurrence)
          @pending.delete(occurrence)
          compact_journal_if_needed
          record
        else
          @pending[occurrence] = token
          nil
        end
      end
    end

    def pending?(occurrence)
      @mutex.synchronize { ensure_loaded; @pending.key?(Integer(occurrence)) }
    end

    def pending_occurrences
      @mutex.synchronize { ensure_loaded; @pending.keys.sort }
    end

    # @return [Record, nil] the located entry, or +nil+ if absent/unresolved.
    def find(occurrence)
      @mutex.synchronize do
        ensure_loaded
        record = @records[Integer(occurrence)]
        locate(record)
      end
    end

    def record?(occurrence)
      !find(occurrence).nil?
    end

    def size
      @mutex.synchronize { ensure_loaded; @records.size }
    end

    def each_record
      return to_enum(__method__) unless block_given?

      @mutex.synchronize { @records.values.sort_by(&:occurrence) }.each do |record|
        yield locate(record)
      end
    end

    # Drops every index artefact.  Log files themselves are untouched.
    def reset!
      @mutex.synchronize do
        FileUtils.rm_f(@journal_path)
        FileUtils.rm_f(@records_path)
        @records.clear
        @pending.clear
        @counter = 0
        @journal_lines = 0
        @loaded = true
      end
      self
    end

    private

    def load!
      FileUtils.mkdir_p(@dir)
      load_records
      replay_journal
      @loaded = true
    end

    def default_dir
      "#{@log_filename}#{INDEX_DIR_SUFFIX}"
    end

    def ensure_loaded
      load! unless @loaded
    end

    # Only real, seekable regular files that can be reopened later give
    # stable physical bytes.  Pipes, sockets and other streams are skipped.
    def positionable?(dev)
      stat = dev.stat
      stat.file? && dev.respond_to?(:pread) && dev.respond_to?(:path)
    rescue SystemCallError, IOError
      false
    end

    def volume_identity(stat)
      { 'dev' => stat.dev, 'ino' => stat.ino, 'size_at_write' => stat.size }
    rescue SystemCallError
      nil
    end

    # Finds the current path of a volume by its stable device/inode identity,
    # checking the base name and its rotated siblings.  Only filenames are
    # stated; volume contents are never scanned for header look-alikes.
    def resolve_volume_path(file, volume_id)
      dirname = File.dirname(file)
      sibling_prefix = "#{File.basename(file)}."
      candidates =
        begin
          names = Dir.entries(dirname).reject { |name| name == '.' || name == '..' }
          names.map { |name| File.join(dirname, name) }
               .select { |path| path == file || File.basename(path).start_with?(sibling_prefix) }
        rescue SystemCallError
          [file]
        end
      candidates.unshift(file) unless candidates.include?(file)
      candidates.find do |path|
        begin
          stat = File.stat(path)
          stat.file? && stat.dev == volume_id['dev'] && stat.ino == volume_id['ino']
        rescue SystemCallError
          false
        end
      end
    end

    def read_evidence(token)
      path = resolve_volume_path(token['file'], token['volume'])
      return :missing unless path

      File.open(path, 'rb') do |file|
        start = token['start']
        bytes = token['bytes']
        return :incomplete if file.size < start + bytes

        actual =
          begin
            file.pread(bytes, start)
          rescue EOFError, Errno::ESPIPE, SystemCallError
            return :incomplete
          end
        return :mismatch unless actual.bytesize == bytes
        return :mismatch unless Digest::SHA256.hexdigest(actual) == token['sha256']

        :confirmed
      end
    rescue Errno::ENOENT
      :missing
    end

    def publish(token)
      record = build_record(token)
      record.file = resolve_volume_path(token['file'], token['volume']) || record.file
      append_line(@records_path, RECORD_ENTRY, token)
      @records[token['occurrence']] = record
    end

    # Returns a record whose +file+ points at the volume's current path.
    # The stored record is not mutated; an unresolved volume keeps its
    # recorded path so the caller can still attempt verification.
    def locate(record)
      return nil unless record

      resolved = resolve_volume_path(record.file, record.volume_id)
      if resolved && resolved != record.file
        record.dup.tap { |copy| copy.file = resolved }
      else
        record
      end
    end

    def append_line(path, tag, payload)
      FileUtils.mkdir_p(@dir)
      File.open(path, 'ab') do |file|
        file.write("#{tag} #{JSON.generate(payload)}\n")
        file.flush
        file.fsync rescue nil
      end
      @journal_lines += 1 if path == @journal_path
      fsync_dir
    end

    def compact_journal_if_needed
      return if @pending.any? || @journal_lines < JOURNAL_COMPACT_LIMIT

      rewrite_journal
    end

    def fsync_dir
      dir_io = File.open(@dir, 'rb')
      dir_io.fsync
    rescue SystemCallError, IOError
      nil
    ensure
      dir_io&.close
    end

    def load_records
      @counter = 0
      return unless File.exist?(@records_path)

      foreach_payload(@records_path, RECORD_ENTRY) do |token|
        occurrence = token['occurrence']
        @records[occurrence] = build_record(token)
        @counter = occurrence if occurrence > @counter
      end
    end

    def replay_journal
      return unless File.exist?(@journal_path)

      begins = {}
      foreach_payload(@journal_path) do |tag, payload|
        case tag
        when JOURNAL_BEGIN
          begins[payload['occurrence']] = payload
        when JOURNAL_CANCEL
          begins.delete(payload)
        end
      end

      begins.each do |occurrence, token|
        @counter = occurrence if occurrence > @counter
        next if @records.key?(occurrence)

        # Confirmation is only published when the full byte interval can be
        # verified in its volume; otherwise the intent stays pending.
        if read_evidence(token) == :confirmed
          publish(token)
        else
          @pending[occurrence] = token
        end
      end

      rewrite_journal
    end

    def rewrite_journal
      tmp = "#{@journal_path}.tmp"
      File.open(tmp, 'wb') do |file|
        @pending.each_value do |token|
          file.write("#{JOURNAL_BEGIN} #{JSON.generate(token)}\n")
        end
        file.flush
        file.fsync rescue nil
      end
      File.rename(tmp, @journal_path)
      @journal_lines = @pending.size
      fsync_dir
    rescue SystemCallError
      File.unlink(tmp) rescue nil
    end

    def foreach_payload(path, expected_tag = nil)
      File.foreach(path, encoding: 'UTF-8') do |line|
        tag, payload = parse_line(line)
        next if expected_tag && tag != expected_tag

        if expected_tag
          yield payload
        else
          yield tag, payload
        end
      end
    end

    def parse_line(line)
      tag, raw = line.split(' ', 2)
      [tag, JSON.parse(raw.to_s)]
    rescue JSON::ParserError
      raise IndexCorruptedError, "unparseable index line: #{line.inspect}"
    end

    def build_record(token)
      start = token['start']
      finish = start + token['bytes']
      Record.new(
        occurrence: token['occurrence'],
        file: token['file'],
        start: start,
        finish: finish,
        bytes: token['bytes'],
        volume_id: token['volume'],
        digest: token['sha256'],
      )
    end
  end
end
