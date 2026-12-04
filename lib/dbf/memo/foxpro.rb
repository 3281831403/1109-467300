# frozen_string_literal: true

module DBF
  module Memo
    class Foxpro < Base
      FPT_HEADER_SIZE = 512

      def build_memo(start_block, io = data) # :nodoc:
        # Read the header's block size before seeking to the block: reading
        # it rewinds the file, which would otherwise leave the read below at
        # the header instead of at the block.
        size = block_size(io)
        io.seek offset(start_block)
        block = io.read(size)
        return nil unless block

        # memo_size is nil when the block header is truncated (< 8 bytes)
        memo_type, memo_size, memo_string = block.unpack('NNa*')
        return nil unless memo_type == 1 && memo_size.to_i.positive?

        read_memo_content(io, memo_string, limit(memo_size))
      rescue IOError, SystemCallError
        nil
      end

      private

      def read_memo_content(io, memo_string, memo_size) # :nodoc:
        return memo_string[0, memo_size] unless memo_size > block_content_size

        # Bound the read by the bytes remaining so a crafted 32-bit memo_size
        # cannot force a ~4 GiB allocation from a small memo file.
        length = content_size(memo_size)
        remaining = io.size - io.pos
        length = remaining if length > remaining
        memo_string << io.read(length) if length.positive?
        memo_string
      end

      def block_size(io = data) # :nodoc:
        @block_size ||= begin
          io.rewind
          header = io.read(FPT_HEADER_SIZE)
          # A header shorter than 8 bytes cannot contain the block size field
          header && header.bytesize >= 8 ? header.unpack1('x6n') : 0
        end
      end
    end
  end
end
