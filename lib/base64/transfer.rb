# frozen_string_literal: true

require "base64"
require "digest"
require "openssl"
require "securerandom"
require "stringio"

# A streaming, constant-memory repackager that turns the supplier's
# URL-safe (or strict) Base64 character stream into the standard,
# newline-wrapped Base64 produced by Base64.encode64.
#
# The original bytes are read exactly once: incoming character chunks are
# validated, decoded one quartet at a time, digested, and re-emitted as
# standard Base64 lines into a staging IO.  Nothing is published until the
# whole stream has been validated and finalized with Transfer::Receiver#finish.
#
# Two input modes are declared up front on the supply order:
#
# - +:urlsafe_unpadded+ accepts what Base64.urlsafe_decode64 accepts without
#   padding, but the order forbids the standard-alphabet-only characters
#   <tt>+</tt> and <tt>/</tt>, the padding character <tt>=</tt>, and any
#   whitespace.
# - +:strict+ accepts padded, standard-alphabet input validated exactly like
#   Base64.strict_decode64 over the whole stream; an unpadded tail is rejected.
module Base64
  module Transfer
    # Number of Base64 characters on a wrapped line, matching <tt>pack("m")</tt>.
    LINE_WIDTH = 60

    # Input mode for unpadded, URL-safe supply orders.
    URLSAFE_UNPADDED = :urlsafe_unpadded

    # Input mode for padded, strict standard-alphabet supply orders.
    STRICT = :strict

    MODES = [URLSAFE_UNPADDED, STRICT].freeze

    # Base class for transfer errors that are not plain Base64 failures.
    class Error < StandardError
    end

    # Raised when an incoming character or tail cannot be certified.
    #
    # #offset is the zero-based byte offset, in the original supplied stream,
    # of the first character that could not be certified.
    class InvalidInput < ArgumentError
      # The staging entry the failure belongs to.
      attr_reader :entry

      # The zero-based offset of the first uncertifiable supplied byte.
      attr_reader :offset

      def initialize(message, entry:, offset:)
        @entry = entry
        @offset = offset
        super(message)
      end
    end

    # Raised when resumption credentials name a different staged entry or do
    # not match the receiver's confirmed state.
    class Conflict < Error
      attr_reader :entry

      def initialize(message, entry:)
        @entry = entry
        super(message)
      end
    end

    # Immutable resumption credentials: a real, confirmed target offset, the
    # matching body-side read position, and a signature over the confirmed
    # prefix.
    class ResumeToken
      # Name of the staging entry this credential belongs to.
      attr_reader :entry

      # Confirmed zero-based offset in the produced (standard Base64) bytes.
      attr_reader :target_offset

      # Supplier body-side read position (supplied character offset).
      attr_reader :source_offset

      # Signature authenticating +entry+, +target_offset+ and +source_offset+.
      attr_reader :signature

      def initialize(entry:, target_offset:, source_offset:, signature:)
        @entry = entry
        @target_offset = target_offset
        @source_offset = source_offset
        @signature = signature
      end

      def to_h
        {
          entry: @entry,
          target_offset: @target_offset,
          source_offset: @source_offset,
          signature: @signature
        }
      end

      def ==(other)
        other.is_a?(ResumeToken) && other.to_h == to_h
      end
    end

    # The published result of a fully validated transfer.
    class Committed
      # The staging entry name.
      attr_reader :entry

      # Hex digest computed over the decoded original bytes.
      attr_reader :digest_hex

      # Total size of the produced standard Base64 staging bytes.
      attr_reader :bytesize

      # Total number of supplied characters that were consumed.
      attr_reader :source_offset

      def initialize(entry:, target:, digest_hex:, bytesize:, source_offset:)
        @entry = entry
        @target = target
        @digest_hex = digest_hex
        @bytesize = bytesize
        @source_offset = source_offset
      end

      # Rewinds the staging IO and returns every produced byte.
      def read
        @target.rewind
        @target.read
      end
    end

    # Local stand-in for the receiving warehouse.
    #
    # A receiver validates and stages the produced standard Base64 bytes but
    # never publishes them before #finish succeeds.  All working buffers are
    # bounded by a single Base64 line regardless of attachment length; the
    # produced bytes live in the spooling +target+ IO.
    class Receiver
      # The staging entry name.
      attr_reader :entry

      # The declared input mode.
      attr_reader :mode

      # Number of supplied characters ingested so far (body read position).
      attr_reader :source_offset

      # Number of produced standard Base64 bytes staged so far.
      attr_reader :target_offset

      # One of +:staging+, +:committed+ or +:aborted+.
      attr_reader :state

      def initialize(mode:, entry: "transfer", digest: Digest::SHA256.new, target: nil, secret: SecureRandom.bytes(32))
        raise ArgumentError, "unknown mode #{mode.inspect}" unless MODES.include?(mode)

        @mode = mode
        @entry = entry
        @digest = digest
        @target = target || StringIO.new(+"".b)
        @target.binmode if @target.respond_to?(:binmode)
        @secret = secret
        @hmac = OpenSSL::HMAC.new(secret, "SHA256")

        @source_offset = 0
        @target_offset = 0
        @line_buf = +"".b
        @carry = +"".b
        @padding_seen = false
        @state = :staging
        @checkpoint = nil
      end

      # Streams one arbitrary-sized supplier chunk.  Returns the number of
      # produced staging bytes written by this call.
      def push(chunk)
        ensure_staging
        data = chunk.to_str
        written_before = @target_offset
        data.each_byte do |byte|
          validate_byte(byte)
          @source_offset += 1
          @carry << byte
          consume_quartet if @carry.bytesize == 4
        end
        @target_offset - written_before
      end

      # True when the staged output is positioned on a whole-line boundary,
      # i.e. the receiver can safely confirm everything staged so far.
      def line_boundary?
        @line_buf.empty? && @carry.empty?
      end

      # Confirms the whole lines staged so far and returns resumption
      # credentials.  Partial lines cannot be confirmed.
      def confirm!
        ensure_staging
        unless line_boundary?
          raise Error, "cannot confirm a partial line for entry #{@entry.inspect}"
        end

        @checkpoint = {
          target_offset: @target_offset,
          source_offset: @source_offset,
          padding_seen: @padding_seen,
          digest: @digest.dup,
          hmac: @hmac.dup
        }
        resume_token
      end

      # Discards every staged byte past the last confirmation.  Returns the
      # supplied-character offset the supplier must restart from.
      def rollback!
        ensure_staging
        checkpoint = @checkpoint or raise Error, "no confirmed prefix for entry #{@entry.inspect}"
        restore(checkpoint)
        checkpoint[:source_offset]
      end

      # Verifies resumption credentials, rolls any unconfirmed tail back, and
      # returns the supplied-character offset the supplier should seek to.
      def resume(token)
        ensure_staging
        unless token.is_a?(ResumeToken)
          raise ArgumentError, "expected a Base64::Transfer::ResumeToken"
        end

        if token.entry != @entry
          raise Conflict.new(
            "credentials belong to entry #{token.entry.inspect}, not #{@entry.inspect}",
            entry: @entry
          )
        end

        checkpoint = @checkpoint
        if checkpoint.nil? ||
           checkpoint[:target_offset] != token.target_offset ||
           checkpoint[:source_offset] != token.source_offset
          raise Conflict.new(
            "credentials do not match the confirmed prefix of entry #{@entry.inspect}",
            entry: @entry
          )
        end

        expected = sign(checkpoint)
        unless secure_compare(expected, token.signature)
          raise InvalidInput.new(
            "resumption signature does not match entry #{@entry.inspect}",
            entry: @entry,
            offset: token.source_offset
          )
        end

        restore(checkpoint)
        checkpoint[:source_offset]
      end

      # Builds resumption credentials for the currently confirmed prefix.
      def resume_token
        checkpoint = @checkpoint or raise Error, "no confirmed prefix for entry #{@entry.inspect}"
        ResumeToken.new(
          entry: @entry,
          target_offset: checkpoint[:target_offset],
          source_offset: checkpoint[:source_offset],
          signature: sign(checkpoint)
        )
      end

      # Validates the tail, writes the final wrapped line, and publishes the
      # whole artifact.  Raises InvalidInput when the tail cannot be certified;
      # in that case nothing is committed and confirmed prefixes stay staged.
      def finish
        ensure_staging
        finalize_tail
        flush_final_line
        @state = :committed
        Committed.new(
          entry: @entry,
          target: @target,
          digest_hex: @digest.hexdigest,
          bytesize: @target_offset,
          source_offset: @source_offset
        )
      end

      # Cancels the transfer and empties the local staging spool.
      def abort
        @state = :aborted
        @line_buf.clear
        @carry.clear
        @checkpoint = nil
        @target.seek(0)
        @target.truncate(0) if @target.respond_to?(:truncate)
        @target_offset = 0
        @source_offset = 0
        nil
      end

      private

      def ensure_staging
        return if @state == :staging

        raise Error, "entry #{@entry.inspect} is already #{@state}"
      end

      def validate_byte(byte)
        if @mode == URLSAFE_UNPADDED
          if byte == 43 || byte == 47 || byte == 61 || whitespace?(byte) || !urlsafe_byte?(byte)
            raise_invalid(@source_offset, "character is not allowed by the unpadded URL-safe order")
          end
        else
          if @padding_seen
            raise_invalid(@source_offset, "no character may follow the padding quartet in strict mode")
          end
          unless strict_byte?(byte)
            raise_invalid(@source_offset, "character is not allowed by the strict order")
          end
        end
      end

      def whitespace?(byte)
        byte == 9 || byte == 10 || byte == 13 || byte == 32
      end

      def urlsafe_byte?(byte)
        (byte >= 65 && byte <= 90) ||
          (byte >= 97 && byte <= 122) ||
          (byte >= 48 && byte <= 57) ||
          byte == 45 || byte == 95
      end

      def strict_byte?(byte)
        (byte >= 65 && byte <= 90) ||
          (byte >= 97 && byte <= 122) ||
          (byte >= 48 && byte <= 57) ||
          byte == 43 || byte == 47 || byte == 61
      end

      def consume_quartet
        quartet = @carry.slice!(0, 4)
        start = @source_offset - 4

        decodable =
          if @mode == URLSAFE_UNPADDED
            quartet.tr("-_", "+/")
          else
            @padding_seen = true if quartet.include?("=")
            quartet
          end

        emit(decode_strict(decodable, start))
      end

      def finalize_tail
        if @mode == URLSAFE_UNPADDED
          unless @carry.empty?
            group_start = @source_offset - @carry.bytesize
            if @carry.bytesize == 1
              raise_invalid(group_start, "a single-character Base64 residual cannot be certified")
            end
            decodable = @carry.ljust(4, "=").tr("-_", "+/")
            raw = decode_strict(decodable, group_start)
            emit(raw)
            @carry.clear
          end
        elsif !@carry.empty?
          group_start = @source_offset - @carry.bytesize
          raise_invalid(group_start, "strict input must end on a complete quartet; unpadded tails are not accepted")
        end
      end

      def decode_strict(quartet, offset)
        Base64.strict_decode64(quartet)
      rescue ArgumentError
        raise_invalid(offset, "invalid Base64 quartet")
      end

      def emit(raw)
        @digest.update(raw)
        @line_buf << Base64.strict_encode64(raw)
        if @line_buf.bytesize == LINE_WIDTH
          write_target(@line_buf.slice!(0, LINE_WIDTH) << "\n")
        end
      end

      def flush_final_line
        unless @line_buf.empty?
          write_target(@line_buf.slice!(0, @line_buf.bytesize) << "\n")
        end
      end

      def write_target(text)
        @target.write(text)
        @hmac.update(text)
        @target_offset += text.bytesize
      end

      def restore(checkpoint)
        @target.seek(checkpoint[:target_offset])
        @target.truncate(checkpoint[:target_offset]) if @target.respond_to?(:truncate)
        @target_offset = checkpoint[:target_offset]
        @source_offset = checkpoint[:source_offset]
        @digest = checkpoint[:digest].dup
        @hmac = checkpoint[:hmac].dup
        @line_buf.clear
        @carry.clear
        @padding_seen = checkpoint[:padding_seen]
      end

      def sign(checkpoint)
        prefix_mac = checkpoint[:hmac].dup.hexdigest
        OpenSSL::HMAC.hexdigest(
          "SHA256",
          @secret,
          "#{@entry}\0#{checkpoint[:target_offset]}\0#{checkpoint[:source_offset]}\0#{prefix_mac}"
        )
      end

      def secure_compare(left, right)
        return false unless left.bytesize == right.bytesize

        left.each_byte.zip(right.each_byte).inject(0) do |difference, (a, b)|
          difference | (a ^ b)
        end.zero?
      end

      def raise_invalid(offset, reason)
        raise InvalidInput.new(
          "#{reason} at supplied byte offset #{offset} of entry #{@entry.inspect}",
          entry: @entry,
          offset: offset
        )
      end
    end

    # Local stand-in for the supplier side of the transfer.
    #
    # The source is an IO (a spooling Tempfile for large attachments), so the
    # retained retransmission window is measured in offsets rather than a
    # memory copy of the attachment.
    class Supplier
      # The supply order entry name.
      attr_reader :entry

      # Total characters already handed to the receiver.
      attr_reader :delivered_offset

      # Highest supplier offset the receiver has confirmed.
      attr_reader :confirmed_offset

      def initialize(source, entry: "transfer")
        @io = source.respond_to?(:read) ? source : StringIO.new(source.to_str.dup.b)
        @io.binmode if @io.respond_to?(:binmode)
        @entry = entry
        @delivered_offset = 0
        @confirmed_offset = 0
      end

      # Reads up to +max_characters+ from the current delivery position and
      # advances that position.
      def send_chunk(max_characters)
        @io.seek(@delivered_offset)
        chunk = @io.read(max_characters) || +"".b
        @delivered_offset += chunk.bytesize
        chunk
      end

      # Marks everything up to +offset+ as confirmed.
      def confirm!(offset)
        raise ArgumentError, "confirmation cannot move backwards" if offset < @confirmed_offset

        @confirmed_offset = offset
        @delivered_offset = offset if offset < @delivered_offset
        offset
      end

      # Moves delivery back to the last confirmation so the unacked tail is
      # retransmitted after an interruption.
      def retransmit!
        @delivered_offset = @confirmed_offset
      end

      # Skips delivery ahead to an already confirmed offset, used when
      # resumption credentials prove the receiver already holds that prefix.
      def seek(offset)
        raise ArgumentError, "cannot seek before the confirmed offset" if offset < @confirmed_offset

        @delivered_offset = offset
      end

      # True when the whole source has been delivered.
      def eof?
        @io.seek(0, IO::SEEK_END)
        @io.pos == @delivered_offset
      end
    end

    module_function

    # Convenience wrapper yielding a new Receiver for the declared input +mode+.
    def open(mode:, **options)
      receiver = Receiver.new(mode: mode, **options)
      yield receiver
    end
  end
end
