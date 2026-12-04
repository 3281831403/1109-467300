# frozen_string_literal: true

require 'digest'
require 'tempfile'

module JSON
  # Writes complete JSON records one at a time into an output that may already
  # hold other records.
  #
  #   writer = JSON::RecordWriter.new(io, validate_fragments: true)
  #   writer.write({"id" => 1, "payload" => fragment})
  #   writer.write({"id" => 2})
  #
  # A record is serialized and checked in a local temporary file before any
  # of its bytes reach +io+. On success those same bytes are streamed to
  # +io+ in chunks, so the expanded record is never held in memory. A record
  # rejected during validation leaves nothing after its starting offset.
  class RecordWriter
    DEFAULT_CHUNK_SIZE = 1 << 16

    attr_reader :io, :chunk_size

    def initialize(io, checksum: false, digest: 'SHA256', separator: "\n", chunk_size: DEFAULT_CHUNK_SIZE, **options)
      unless io.respond_to?(:write)
        raise TypeError, "output must respond to #write"
      end

      if separator && !separator.is_a?(String)
        raise TypeError, "separator must be a String or nil"
      end

      @io = io
      @checksum = checksum
      @digest = digest
      @separator = separator
      @chunk_size = chunk_size
      @options = options
      @locked = Mutex.new
    end

    # Serializes +record+, verifies it as a whole, then appends it to the
    # output. Returns a Receipt describing the bytes written.
    #
    # Raises the underlying generation error before writing anything if the
    # record is rejected.
    def write(record)
      @locked.synchronize do
        render(record) do |file, digest|
          append(file, digest)
        end
      end
    end

    alias_method :<<, :write
    alias_method :append, :write
    alias_method :write_record, :write

    # Writes several records, stopping the batch at the first rejection.
    # Records accepted before the rejection remain in the output.
    def write_all(records)
      receipts = []
      records.each do |record|
        receipts << write(record)
      end
      receipts
    end

    private

    def render(record)
      Tempfile.create(['json-record', '.tmp']) do |file|
        # The generator writes straight into the file, so the expanded record
        # is not accumulated in memory while it is being checked.
        JSON.dump(record, file, nil, @options)
        file.flush
        file.close

        digest = @checksum ? Digest.const_get(@digest).new : nil
        yield file, digest
      end
    end

    def append(file, digest)
      offset = current_offset
      bytes = 0
      committed = false

      File.open(file.path, 'rb') do |source|
        while (chunk = source.read(@chunk_size))
          digest&.update(chunk)
          written = write_chunk(chunk)
          unless written == chunk.bytesize
            raise IOError, "short write: wrote #{written} of #{chunk.bytesize} bytes"
          end
          bytes += written
        end
      end

      if @separator && !@separator.empty?
        digest&.update(@separator)
        written = write_chunk(@separator)
        unless written == @separator.bytesize
          raise IOError, "short write: wrote #{written} of #{@separator.bytesize} bytes"
        end
        bytes += written
      end

      @io.flush if @io.respond_to?(:flush)
      committed = true

      Receipt.new(offset, bytes, digest&.hexdigest)
    ensure
      rollback(offset) unless committed
    end

    def write_chunk(chunk)
      result = @io.write(chunk)
      result.is_a?(Integer) ? result : chunk.bytesize
    end

    def current_offset
      @io.pos if @io.respond_to?(:pos)
    rescue StandardError
      nil
    end


    def rollback(offset)
      return unless offset
      return unless @io.respond_to?(:truncate)

      begin
        @io.flush if @io.respond_to?(:flush)
        @io.truncate(offset)
      rescue StandardError
        # A one-way output cannot be rolled back after a write failure; the
        # caller still receives the original exception.
      end
    end

    # Details of one appended record.
    class Receipt
      attr_reader :offset, :bytes, :digest

      def initialize(offset, bytes, digest)
        @offset = offset
        @bytes = bytes
        @digest = digest
      end
    end
  end
end
