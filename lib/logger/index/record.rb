# frozen_string_literal: true

require 'digest'

class Logger
  # Local, on-disk index for locating written log entries.
  #
  # The index maps a user supplied occurrence number to the exact bytes of
  # one formatted entry inside a concrete rotated log file.  Positions are
  # measured in bytes actually written (never characters or parsed lines),
  # and intervals are half-open: an entry occupies <tt>[start, finish)</tt>.
  class LogIndex
    # One located entry.
    #
    # +file+:: Path of the concrete (possibly rotated) volume containing the
    #          entry.
    # +start+:: Byte offset of the first byte of the entry, inclusive.
    # +finish+:: Byte offset one past the last byte of the entry, exclusive.
    # +bytes+:: Number of bytes in the interval (+finish - start+).
    # +volume_id+:: Stable identity of the volume at write time, or +nil+
    #               when the device cannot provide stable physical bytes.
    # +digest+:: SHA-256 of the exact bytes that were written.
    Record = Struct.new(:occurrence, :file, :start, :finish, :bytes,
                        :volume_id, :digest, keyword_init: true) do
      # Half-open byte interval <tt>[start, finish)</tt>.
      def range
        start...finish
      end

      # Reads and verifies the located bytes from +io_or_path+.
      #
      # Raises IndexCorruptedError when the stored bytes no longer match.
      def verify!(io_or_path)
        actual =
          if io_or_path.respond_to?(:pread)
            io_or_path.pread(bytes, start)
          else
            File.open(io_or_path, 'rb') { |file| file.pread(bytes, start) }
          end
        unless actual.bytesize == bytes &&
               Digest::SHA256.digest(actual) == digest_binary
          raise IndexCorruptedError,
                "indexed bytes for occurrence #{occurrence} do not match #{file}"
        end
        actual
      end

      def digest_binary
        [digest].pack('H*')
      end
    end
  end
end
