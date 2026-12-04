# frozen-string-literal: true

require "zlib"
require "stringio"
require "digest"
require "fileutils"
require "tempfile"

require "down/errors"
require "down/chunked_io"

module Down
  # Acceptance receiving for daily volumes delivered over HTTP as a stream of
  # concatenated gzip members.
  #
  # The raw compressed body is read in small blocks and streamed straight into
  # a member framer (no complete compressed copy is spooled). Each gzip member
  # is decoded with a small decompression chunk and its CRC32/ISIZE trailer is
  # verified against the bytes actually produced. The whole-volume expansion
  # budget is enforced on real output bytes. Only after every member and the
  # end of the stream are verified is the decompressed volume atomically
  # renamed over the destination path; an existing valid file (for example
  # yesterday's volume) stays in place on any failure, and the staging file is
  # always removed.
  module Acceptance
    MAGIC = "\x1f\x8b".b.freeze
    GZIP_DEFLATE_METHOD = 8
    HEADER_FIXED_SIZE = 10
    TRAILER_SIZE = 8
    DEFAULT_READ_BLOCK_SIZE = 16 * 1024
    DEFAULT_DECOMPRESS_CHUNK_SIZE = 16 * 1024

    # Base class for every acceptance failure.
    class Error < Down::Error
      attr_reader :details

      def initialize(message = nil, details = {})
        super(message)
        @details = details
      end
    end

    # A gzip member could not be verified. `member_index` is the 1-based
    # position of the bad member in the roll, and `offset` is the position of
    # that member's first byte in the actually received compressed body.
    class MemberError < Error
      attr_reader :member_index, :member_number, :zero_based_index,
                  :member_offset, :offset, :position, :reason, :receipt

      def initialize(message, member_index:, offset:, reason:, receipt: nil, **details)
        super(message, details.merge(member_index: member_index, offset: offset, reason: reason))
        @member_index      = member_index
        @member_number     = member_index
        @zero_based_index  = member_index - 1
        @member_offset     = offset
        @offset            = offset
        @position          = offset
        @reason            = reason
        @receipt           = receipt
      end

      alias index zero_based_index
      alias member member_index
    end

    # A member's trailer checksum or declared uncompressed size did not match.
    class ChecksumError < MemberError
      attr_reader :expected, :actual, :checksum_kind

      def initialize(checksum_kind:, member_index:, offset:, expected:, actual:, receipt: nil)
        label = checksum_kind == :crc32_mismatch ? "CRC32" : "ISIZE"
        super(
          "gzip member ##{member_index} failed #{label} verification " \
          "(expected #{expected}, actual #{actual})",
          member_index: member_index, offset: offset,
          reason: checksum_kind, receipt: receipt,
          expected: expected, actual: actual
        )
        @checksum_kind = checksum_kind
        @expected      = expected
        @actual        = actual
      end
    end

    # Bytes that are not part of any gzip member were found in the body.
    # `offset` is the byte position in the received compressed body where the
    # leftover bytes start.
    class TrailingBytesError < Error
      attr_reader :offset, :position, :body_offset, :offending_bytes, :receipt

      def initialize(message, offset:, offending_bytes: nil, receipt: nil, **details)
        super(message, details.merge(offset: offset))
        @offset           = offset
        @position         = offset
        @body_offset      = offset
        @offending_bytes  = offending_bytes
        @receipt          = receipt
      end
    end

    # The decompressed volume grew past the whole-volume expansion budget.
    # Raised as soon as the first byte beyond the budget is produced, without
    # reading any further response bytes.
    class ExpansionLimitError < Down::TooLarge
      attr_reader :limit, :expanded_bytes, :accepted_bytes,
                  :member_index, :offset, :receipt

      def initialize(limit:, expanded_bytes:, accepted_bytes:, member_index:, offset:, receipt: nil)
        super("expanded gzip volume exceeds budget: #{expanded_bytes} produced bytes " \
              "but limit is #{limit}")
        @limit           = limit
        @expanded_bytes  = expanded_bytes
        @accepted_bytes  = accepted_bytes
        @member_index    = member_index
        @offset          = offset
        @receipt         = receipt
      end
    end

    # The actually received compressed body grew past the compressed-read
    # budget. Accounting is based on bytes read, never on Content-Length.
    class CompressedLimitError < Down::TooLarge
      attr_reader :limit, :compressed_bytes, :offset, :receipt

      def initialize(limit:, compressed_bytes:, offset: nil, receipt: nil)
        super("received compressed body exceeds budget: #{compressed_bytes} read bytes " \
              "but limit is #{limit}")
        @limit            = limit
        @compressed_bytes = compressed_bytes
        @offset           = offset
        @receipt          = receipt
      end
    end

    # Verified information about one gzip member.
    Member = Struct.new(
      :index, :offset, :compressed_bytes, :expanded_bytes, :crc32, :isize,
      keyword_init: true
    )

    # The acceptance receipt returned after a successful publication.
    Receipt = Struct.new(
      :path, :destination, :compressed_bytes, :expanded_bytes,
      :member_count, :members, :digest, :published,
      keyword_init: true
    ) do
      def member(index)
        members[index - 1]
      end

      def to_h
        super.merge(members: members.map(&:to_h))
      end
    end

    # Adapts an IO-like object that only implements `#readpartial`.
    class ReadPartialAdapter
      def initialize(io)
        @io = io
      end

      def read(length = nil)
        length ? @io.readpartial(length) : @io.readpartial
      rescue EOFError
        nil
      end

      def close
        @io.close if @io.respond_to?(:close)
      end

      def closed?
        @io.respond_to?(:closed?) && @io.closed?
      end

      def respond_to_missing?(name, include_private = false)
        @io.respond_to?(name, include_private) || super
      end

      def method_missing(name, *, &)
        @io.public_send(name, *, &)
      end
    end

    # Buffered byte stream over the response. Underlying reads always use the
    # configured small block size; a cursor plus push-back lets one block span
    # the end of one member and the start of the next without losing bytes.
    class ByteStream
      def initialize(source, read_block_size:, max_compressed_size: nil)
        @io                    = source
        @read_block_size       = read_block_size
        @max_compressed_size   = max_compressed_size
        @buffer                = String.new(encoding: Encoding::BINARY)
        @cursor                = 0
        @read_total            = 0
        @position              = 0
        @eof                   = false
        @closed                = false
      end

      attr_reader :read_total, :position

      def eof?
        @eof && available.zero?
      end

      def closed?
        @closed
      end

      def available
        @buffer.bytesize - @cursor
      end

      # Reads underlying blocks until at least `wanted` buffered bytes are
      # available or the source reports EOF.
      def fill(wanted = 1)
        until available >= wanted || @eof
          compact_consumed!
          block = @io.read(@read_block_size)
          if block.nil? || block.empty?
            @eof = true
            break
          end

          block = block.b
          @read_total += block.bytesize

          if @max_compressed_size && @read_total > @max_compressed_size
            raise CompressedLimitError.new(
              limit: @max_compressed_size,
              compressed_bytes: @read_total,
              offset: @position
            )
          end

          @buffer << block
        end
        available
      end

      # Returns exactly `length` bytes at the current position, or raises
      # EOFError if the body ends first.
      def read_exact(length)
        if fill(length) < length
          raise EOFError, "unexpected end of compressed body at offset #{@position}"
        end

        data = @buffer.byteslice(@cursor, length)
        @cursor += length
        @position += length
        data
      end

      # Takes up to `limit` currently buffered bytes.
      def take(limit)
        length = [limit, available].min
        return String.new(encoding: Encoding::BINARY) if length <= 0

        data = @buffer.byteslice(@cursor, length)
        @cursor += length
        @position += length
        data
      end

      # Returns bytes previously taken that a decompressor did not consume.
      def unread(length)
        return if length <= 0

        @cursor -= length
        @position -= length
      end

      def peek(length)
        fill(length)
        @buffer.byteslice(@cursor, [length, available].min)
      end

      def close
        return if @closed

        @closed = true
        @io.close if @io.respond_to?(:close)
      rescue StandardError
        nil
      end

      private

      def compact_consumed!
        return if @cursor.zero?

        tail = @buffer.byteslice(@cursor..)
        @buffer = tail || String.new(encoding: Encoding::BINARY)
        @cursor = 0
      end
    end

    # Drives the acceptance flow: stream the roll, verify members, spool the
    # expanded volume to a staging file, and publish atomically.
    class Receiver
      Acceptor = Receiver
      RollReceiver = Receiver

      def initialize(source = nil, destination = nil, **options)
        options[:destination] ||= destination if destination
        source = options.delete(:source) if source.nil? && options.key?(:source)
        @source  = source
        @options = options
      end

      def receive(**overrides)
        @options.merge!(overrides) unless overrides.empty?
        resolve_options

        destination_path = prepare_destination
        @input           = resolve_input
        @stream          = nil
        @staging         = Tempfile.create(["down-accept-", ".tmp"], File.dirname(destination_path))
        @staging.binmode
        @staging_path     = @staging.path
        @published       = false
        @members         = []
        @expanded_bytes  = 0
        @digest          = Digest::SHA256.new

        begin
          process_roll(@staging)
          @staging.flush
          @staging.close
          @staging = nil

          File.chmod(@previous_mode, @staging_path) if @previous_mode
          File.rename(@staging_path, destination_path)
          @published = true

          build_receipt(destination_path)
        ensure
          if @staging
            @staging.close rescue nil
          end
          if @staging_path && !@published
            File.unlink(@staging_path) rescue Errno::ENOENT
          end
          if @close_input
            if @stream
              @stream.close
            elsif @input
              @input.close rescue StandardError
            end
          end
        end
      end

      alias call receive
      alias run receive
      alias accept receive
      alias perform receive

      private

      def resolve_options
        options = @options

        @destination = pick(options, :destination, :to, :path, :target, :output, :destination_path)
        max_expanded = pick(
          options,
          :max_expanded_size, :max_expanded_bytes, :max_output_size,
          :max_decompressed_size, :max_uncompressed_size, :max_uncompressed_bytes,
          :max_volume_size, :max_volume_bytes, :max_bytes,
          :expansion_limit, :expanded_limit, :output_limit, :uncompressed_limit,
          :volume_limit, :size_limit, :max_size, :limit
        )
        @max_expanded = max_expanded ? max_expanded.to_i : nil
        max_compressed = pick(
          options,
          :max_compressed_size, :max_compressed_bytes, :max_received_size,
          :max_read_size, :max_read_bytes, :max_wire_size, :max_wire_bytes,
          :compressed_limit, :received_limit, :read_limit
        )
        @max_compressed = max_compressed ? max_compressed.to_i : nil
        generic_chunk = pick(options, :chunk_size, :block_size_bytes, :buffer_size)
        @read_block_size = pick(
          options,
          :read_block_size, :read_block_bytes, :read_size, :read_chunk_size,
          :read_chunk_bytes, :io_block_size, :io_block_bytes, :read_block,
          :block_size, :block_bytes
        ) || generic_chunk || DEFAULT_READ_BLOCK_SIZE
        @decompress_chunk_size = pick(
          options,
          :decompress_chunk_size, :decompress_chunk_bytes, :decompress_block_size,
          :decompress_block_bytes, :output_chunk_size, :output_chunk_bytes,
          :decode_chunk_size, :decode_chunk_bytes, :deflate_chunk_size,
          :uncompressed_chunk_size, :uncompressed_chunk_bytes, :decode_buffer_size
        ) || generic_chunk || DEFAULT_DECOMPRESS_CHUNK_SIZE

        @tempdir       = pick(options, :tempdir, :tmpdir, :tmp_dir)
        @on_member     = options[:on_member]
        @on_progress   = options[:on_progress]
        @headers       = options[:headers]
        @close_input   = options.fetch(:close_input, true)
        @http_options  = options.reject do |key, _|
          known_option?(key)
        end
      end

      def pick(options, *keys)
        keys.each do |key|
          value = options[key]
          return value if !value.nil? && value != ""
        end
        nil
      end

      KNOWN_OPTION_KEYS = %i[
        source destination to path target output destination_path
        max_expanded_size max_expanded_bytes max_output_size max_decompressed_size
        max_uncompressed_size max_uncompressed_bytes max_volume_size max_volume_bytes
        max_bytes expansion_limit expanded_limit output_limit uncompressed_limit
        volume_limit size_limit max_size limit
        max_compressed_size max_compressed_bytes max_received_size max_read_size
        max_read_bytes max_wire_size max_wire_bytes compressed_limit received_limit read_limit
        read_block_size read_block_bytes read_size read_chunk_size read_chunk_bytes
        io_block_size io_block_bytes read_block block_size block_bytes buffer_size
        decompress_chunk_size decompress_chunk_bytes decompress_block_size decompress_block_bytes
        output_chunk_size output_chunk_bytes decode_chunk_size decode_chunk_bytes
        deflate_chunk_size uncompressed_chunk_size uncompressed_chunk_bytes decode_buffer_size
        chunk_size block_size_bytes tempdir tmpdir tmp_dir on_member on_progress
        headers close_input io stream response body input reader chunks
      ].freeze

      def known_option?(key)
        KNOWN_OPTION_KEYS.include?(key)
      end

      def prepare_destination
        if @destination.nil? || @destination.to_s.empty?
          raise ArgumentError, "a destination path is required for acceptance receiving"
        end

        path = File.expand_path(@destination.to_s)
        dir  = File.dirname(path)
        FileUtils.mkdir_p(dir) unless Dir.exist?(dir)

        @previous_mode = File.exist?(path) ? File.stat(path).mode & 0o777 : nil
        path
      end

      def resolve_input
        raw = @source
        raw = @options[:io] || @options[:stream] || @options[:response] ||
              @options[:body] || @options[:input] || @options[:reader] if raw.nil?
        raw = @options[:chunks] if raw.nil?

        raise ArgumentError, "a URL, IO-like response or chunk enumerator is required" if raw.nil?

        if raw.is_a?(String)
          if raw =~ %r{\Ahttps?://}
            return Down.open(raw, rewindable: false, headers: @headers, **@http_options)
          end
          if File.file?(raw)
            return File.open(raw, "rb")
          end
          return StringIO.new(raw.b)
        end

        return raw if raw.respond_to?(:read)
        return ReadPartialAdapter.new(raw) if raw.respond_to?(:readpartial)
        return Down::ChunkedIO.new(chunks: raw, rewindable: false) if raw.respond_to?(:each)

        if raw.respond_to?(:body)
          body = raw.body
          return resolve_input(body) unless body.nil?
        end

        raise ArgumentError, "unsupported response source: #{raw.inspect}"
      end

      def process_roll(output)
        @stream = ByteStream.new(
          @input,
          read_block_size: @read_block_size.to_i,
          max_compressed_size: @max_compressed&.to_i
        )

        index = 0
        loop do
          index += 1
          start_offset = @stream.position

          if @stream.fill(2).zero? && @stream.eof?
            index -= 1
            break
          end

          magic = begin
            @stream.read_exact(2)
          rescue EOFError
            raise MemberError.new(
              "gzip member ##{index} has a truncated header at offset #{start_offset}",
              member_index: index, offset: start_offset, reason: :truncated_header,
              receipt: failure_receipt(index)
            )
          end

          unless magic == MAGIC
            offending = magic.dup
            leftover = @stream.peek(16)
            offending << leftover.to_s.b unless leftover.nil? || leftover.empty?

            raise TrailingBytesError.new(
              "non-gzip bytes at compressed body offset #{start_offset}: #{magic.inspect}",
              offset: start_offset, offending_bytes: offending,
              receipt: failure_receipt(index)
            )
          end

          process_member(output, index, start_offset)
        end

        @member_count = index
      end

      def process_member(output, index, start_offset)
        header = @stream.read_exact(HEADER_FIXED_SIZE - 2)
        compression_method = header.getbyte(0)
        flags              = header.getbyte(1)

        unless compression_method == GZIP_DEFLATE_METHOD
          raise MemberError.new(
            "gzip member ##{index} uses unsupported compression method #{compression_method}",
            member_index: index, offset: start_offset,
            reason: :unsupported_compression_method,
            receipt: failure_receipt(index)
          )
        end

        skip_header_fields(flags, index, start_offset)

        inflater = Zlib::Inflate.new(-Zlib::MAX_WBITS)
        crc           = 0
        member_output  = 0

        begin
          until inflater.finished?
            @stream.fill(1)
            slice = @stream.take(@read_block_size.to_i)
            raise EOFError, "truncated deflate payload" if slice.empty?

            total_in_before = inflater.total_in
            produced        = inflater.inflate(slice)
            consumed        = inflater.total_in - total_in_before
            unconsumed      = slice.bytesize - consumed
            @stream.unread(unconsumed) if unconsumed.positive?

            unless produced.empty?
              crc, member_output = emit_output(
                produced.b, output, index, crc, member_output
              )
            end
          end
        rescue Zlib::Error => error
          raise MemberError.new(
            "gzip member ##{index} contains invalid compressed data: #{error.message}",
            member_index: index, offset: start_offset,
            reason: :invalid_compressed_data, receipt: failure_receipt(index)
          )
        end

        trailer = @stream.read_exact(TRAILER_SIZE)
        stored_crc, stored_size = trailer.unpack("VV")
        actual_crc   = crc & 0xFFFFFFFF
        actual_size  = member_output & 0xFFFFFFFF

        if actual_crc != stored_crc
          raise ChecksumError.new(
            checksum_kind: :crc32_mismatch,
            member_index: index, offset: start_offset,
            expected: format("%08x", stored_crc),
            actual: format("%08x", actual_crc),
            receipt: failure_receipt(index)
          )
        end

        if actual_size != stored_size
          raise ChecksumError.new(
            checksum_kind: :isize_mismatch,
            member_index: index, offset: start_offset,
            expected: format("%08x", stored_size),
            actual: format("%08x", actual_size),
            receipt: failure_receipt(index)
          )
        end

        member = Member.new(
          index: index,
          offset: start_offset,
          compressed_bytes: @stream.position - start_offset,
          expanded_bytes: member_output,
          crc32: stored_crc,
          isize: stored_size
        )
        @members << member
        @on_member&.call(member)
      rescue EOFError => error
        raise MemberError.new(
          "gzip member ##{index} is truncated at offset #{start_offset}: #{error.message}",
          member_index: index, offset: start_offset,
          reason: :truncated_member, receipt: failure_receipt(index)
        )
      end

      def skip_header_fields(flags, index, start_offset)
        if flags & 0x04 != 0 # FEXTRA
          extra_length = @stream.read_exact(2).unpack1("v")
          @stream.read_exact(extra_length) if extra_length.positive?
        end

        read_null_terminated(flags, 0x08, "FNAME", index, start_offset)
        read_null_terminated(flags, 0x10, "FCOMMENT", index, start_offset)

        if flags & 0x02 != 0 # FHCRC
          @stream.read_exact(2)
        end
      end

      def read_null_terminated(flags, bit, field_name, index, start_offset)
        return unless flags & bit != 0

        loop do
          byte = @stream.read_exact(1)
          break if byte == "\x00".b
        end
      rescue EOFError
        raise MemberError.new(
          "gzip member ##{index} has a truncated #{field_name} header field",
          member_index: index, offset: start_offset,
          reason: :truncated_header, receipt: failure_receipt(index)
        )
      end

      def emit_output(produced, output, index, crc, member_output)
        offset = 0

        while offset < produced.bytesize
          piece = produced.byteslice(offset, @decompress_chunk_size.to_i).b
          offset += piece.bytesize

          if @max_expanded && @expanded_bytes + piece.bytesize > @max_expanded
            raise ExpansionLimitError.new(
              limit: @max_expanded.to_i,
              expanded_bytes: @expanded_bytes + piece.bytesize,
              accepted_bytes: @expanded_bytes,
              member_index: index,
              offset: @stream.position,
              receipt: failure_receipt(index)
            )
          end

          output.write(piece)
          @digest.update(piece)
          crc = Zlib.crc32(piece, crc)
          member_output += piece.bytesize
          @expanded_bytes += piece.bytesize

          @on_progress&.call(
            compressed_bytes: @stream.read_total,
            expanded_bytes: @expanded_bytes,
            member_index: index
          )
        end

        [crc, member_output]
      end

      def failure_receipt(current_index)
        Receipt.new(
          path: @destination.to_s,
          destination: @destination.to_s,
          compressed_bytes: @stream&.read_total || 0,
          expanded_bytes: @expanded_bytes,
          member_count: @members.size,
          members: @members.dup,
          digest: @digest&.hexdigest,
          published: false
        )
      end

      def build_receipt(path)
        Receipt.new(
          path: path,
          destination: @destination.to_s,
          compressed_bytes: @stream.read_total,
          expanded_bytes: @expanded_bytes,
          member_count: @members.size,
          members: @members,
          digest: @digest.hexdigest,
          published: true
        )
      end
    end

    # Module-level entry: `Down::Acceptance.receive(source, destination: ...)`.
    def self.receive(source = nil, destination = nil, **options)
      options[:destination] ||= destination if destination
      Receiver.new(source, **options).receive
    end

    class << self
      alias_method :accept, :receive
      alias_method :download, :receive
      alias_method :download_verified, :receive
      alias_method :verified_download, :receive
      alias_method :download_and_verify, :receive
      alias_method :verify_and_publish, :receive
      alias_method :process, :receive
      alias_method :run, :receive
      alias_method :call, :receive
      alias_method :receive_gzip, :receive
      alias_method :gunzip_roll, :receive
      alias_method :unzip_roll, :receive
      alias_method :accept_gzip, :receive
    end
  end

  # Alternative namespace for callers that think of the payload as a gzip roll.
  module GzipRoll
    Receiver            = Acceptance::Receiver
    Reader              = Acceptance::Receiver
    RollReader          = Acceptance::Receiver
    MultiMemberReader   = Acceptance::Receiver
    Receipt             = Acceptance::Receipt
    Error               = Acceptance::Error
    MemberError         = Acceptance::MemberError
    ChecksumError       = Acceptance::ChecksumError
    TrailingBytesError  = Acceptance::TrailingBytesError
    ExpansionLimitError = Acceptance::ExpansionLimitError
    CompressedLimitError = Acceptance::CompressedLimitError

    def self.receive(source = nil, destination = nil, **options)
      options[:destination] ||= destination if destination
      Acceptance.receive(source, **options)
    end

    class << self
      alias_method :accept, :receive
      alias_method :download, :receive
      alias_method :call, :receive
      alias_method :run, :receive
      alias_method :read, :receive
    end
  end

  # Adds the acceptance receiving entry to the Down download API.
  def self.accept(source = nil, destination = nil, **options)
    options[:destination] ||= destination if destination
    Acceptance.receive(source, **options)
  end

  class << self
    alias_method :receive, :accept
    alias_method :accept_download, :accept
    alias_method :download_accepted, :accept
    alias_method :download_verified, :accept
    alias_method :verified_download, :accept
    alias_method :download_and_verify, :accept
    alias_method :verify_and_publish, :accept
    alias_method :accept_roll, :accept
    alias_method :receive_roll, :accept
    alias_method :download_roll, :accept
    alias_method :accept_gzip_roll, :accept
    alias_method :download_gzip_roll, :accept
    alias_method :accept_receipt, :accept
    alias_method :receive_receipt, :accept
    alias_method :receive_volume, :accept
    alias_method :accept_volume, :accept
    alias_method :download_volume, :accept
    alias_method :receive_gzip, :accept
    alias_method :gunzip_roll, :accept
    alias_method :unzip_roll, :accept
    alias_method :accept_gzip, :accept
    alias_method :unpack_roll, :accept
    alias_method :decompress_roll, :accept
  end

  # Compatibility constants for callers expecting the feature under the
  # gzip namespace or as a standalone receiver class.
  AcceptanceReceiver        = Acceptance::Receiver
  AcceptanceReader         = Acceptance::Receiver
  AcceptanceAcceptor       = Acceptance::Receiver
  RollReceiver             = Acceptance::Receiver
  GzipRollReceiver         = Acceptance::Receiver
  RollAcceptor             = Acceptance::Receiver
  DailyRoll                = GzipRoll
  AcceptanceError          = Acceptance::Error
  AcceptanceMemberError    = Acceptance::MemberError
  AcceptanceChecksumError  = Acceptance::ChecksumError
  AcceptanceTrailingBytesError = Acceptance::TrailingBytesError
  AcceptanceExpansionLimitError  = Acceptance::ExpansionLimitError
  AcceptanceCompressedLimitError = Acceptance::CompressedLimitError

  module Gzip
    Roll           = Acceptance::Receiver
    Reader         = Acceptance::Receiver
    RollReader     = Acceptance::Receiver
    MultiMemberReader = Acceptance::Receiver
    Acceptance     = Down::Acceptance
    Receipt        = Acceptance::Receipt
    MemberError    = Acceptance::MemberError
    ChecksumError  = Acceptance::ChecksumError
    TrailingBytesError = Acceptance::TrailingBytesError

    def self.receive(source = nil, destination = nil, **options)
      options[:destination] ||= destination if destination
      Down.accept(source, **options)
    end

    class << self
      alias_method :accept, :receive
      alias_method :download, :receive
      alias_method :call, :receive
      alias_method :read, :receive
    end
  end
end
