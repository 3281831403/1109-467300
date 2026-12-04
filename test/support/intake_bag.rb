# frozen_string_literal: true

require "stringio"
require "zlib"

# Builds intake-bag fixtures for the prefixed ZIP reader: original ZIP packages, an outer
# registration prefix prepended to them, the older batches with offsets rewritten to absolute
# bag addresses, a lookalike prefix whose second local header diverges from the directory, and
# sparse (optionally Zip64) bags. Also provides an IO that remembers which byte ranges were
# touched, to prove the reader never downloads the attachment payloads.
module IntakeBag
  LOCAL_HEADER_SIGNATURE = [0x04034b50].pack("V")
  CENTRAL_HEADER_SIGNATURE = [0x02014b50].pack("V")
  EOCD_SIGNATURE = [0x06054b50].pack("V")

  module_function

  # Builds a stored (uncompressed) ZIP from [name, payload] pairs.
  def build_zip(entries)
    buf = StringIO.new
    ZipKit::Streamer.open(buf) do |zip|
      entries.each do |name, payload|
        zip.add_stored_entry(filename: name, size: payload.bytesize, crc32: Zlib.crc32(payload))
        zip << payload
      end
    end
    buf.string.b
  end

  # Prepends the outer registration envelope.
  def prefix(prefix_bytes, zip_bytes)
    prefix_bytes.b + zip_bytes.b
  end

  # Rewrites the offsets of a standalone package to absolute addresses within a bag that starts
  # +origin+ bytes earlier. Only used for the non-Zip64 "old batch" convention.
  def rewrite_offsets_to_absolute(zip_bytes, origin)
    bytes = zip_bytes.dup
    eocd = bytes.rindex(EOCD_SIGNATURE)
    cdir = bytes.index(CENTRAL_HEADER_SIGNATURE)

    # EOCD field "offset of start of central directory" lives 16 bytes into the record.
    bytes[eocd + 16, 4] = [origin + cdir].pack("V")

    each_central_header(bytes, cdir, eocd) do |position, _name_len, _extra_len, _comment_len|
      recorded_local_header_offset = bytes[position + 42, 4].unpack1("V")
      bytes[position + 42, 4] = [origin + recorded_local_header_offset].pack("V")
    end
    bytes
  end

  # Builds a bag that tempts the reader with a wrong origin. The leading region is a copy of the
  # package with its *second* local header deliberately corrupted - local headers and central
  # directory included, but no end-of-central-directory record (so the bag keeps a single EOCD,
  # the genuine one). Its first header stays byte-identical to the genuine one (same name, size and
  # CRC32). The intact genuine package follows at the returned origin. Returns [bag, genuine_origin].
  def build_lookalike_bag(genuine_zip)
    eocd = genuine_zip.rindex(EOCD_SIGNATURE)
    leading = genuine_zip.byteslice(0, eocd).dup
    corrupt_second_local_header!(leading, second_local_header_position(leading))
    genuine_origin = leading.bytesize
    [leading + genuine_zip, genuine_origin]
  end

  # Builds a one-entry stored ZIP inside a sparse file, leaving a gap before the central
  # directory. With +central_start+ below the 32-bit limit the result is a normal ZIP; above it
  # ZipKit emits the Zip64 records. Only the metadata regions take up disk - the gap is a hole.
  #
  # Returns [file, origin, central_start, payload_inner_offset, payload_size].
  def build_sparse_stored_bag(prefix_bytes, central_start, payload, filename: "entry.bin")
    file = ManagedTempfile.new("sparse-bag")
    file.binmode
    file.write(prefix_bytes.b)
    origin = file.tell

    writer = ZipKit::ZipWriter.new
    writer.write_local_file_header(io: file, filename: filename,
      compressed_size: payload.bytesize, uncompressed_size: payload.bytesize,
      crc32: Zlib.crc32(payload), gp_flags: 0, mtime: Time.now, storage_mode: 0)
    payload_inner_offset = file.tell - origin
    file.write(payload)

    file.seek(origin + central_start)
    writer.write_central_directory_file_header(io: file,
      local_file_header_location: 0, gp_flags: 0, storage_mode: 0,
      compressed_size: payload.bytesize, uncompressed_size: payload.bytesize,
      mtime: Time.now, crc32: Zlib.crc32(payload), filename: filename)
    central_size = file.tell - (origin + central_start)
    writer.write_end_of_central_directory(io: file,
      start_of_central_directory_location: central_start,
      central_directory_size: central_size, num_files_in_archive: 1)
    file.flush

    [file, origin, central_start, payload_inner_offset, payload.bytesize]
  end

  # Walks the central directory headers from +cdir+ up to +eocd+, yielding each record position
  # and its variable field lengths.
  def each_central_header(bytes, cdir, eocd)
    position = cdir
    while position < eocd && bytes[position, 4] == CENTRAL_HEADER_SIGNATURE
      name_len, extra_len, comment_len = bytes[position + 28, 6].unpack("vvv")
      yield(position, name_len, extra_len, comment_len)
      position += 46 + name_len + extra_len + comment_len
    end
  end

  def second_local_header_position(bytes)
    first = bytes.index(LOCAL_HEADER_SIGNATURE)
    bytes.index(LOCAL_HEADER_SIGNATURE, first + 1)
  end

  # Overwrites the second local file header so its CRC32 and sizes no longer match the central
  # directory, while leaving a valid signature in place (the header stays parseable).
  def corrupt_second_local_header!(bytes, position)
    bytes[position + 14, 4] = [0xDEADBEEF].pack("V") # CRC32
    bytes[position + 18, 4] = [123_456].pack("V") # compressed size
    bytes[position + 22, 4] = [123_456].pack("V") # uncompressed size
  end

  private_class_method :each_central_header, :second_local_header_position, :corrupt_second_local_header!
end

# An IO adapter that records every byte range it serves. Backed by any seekable IO (a StringIO
# or a sparse File), so it stands in for a range-request remote object while keeping the list of
# segments that were actually fetched.
class RangeRecordingIO
  attr_reader :ranges, :read_count

  def initialize(backing)
    @backing = backing
    @ranges = []
    @read_count = 0
  end

  def size
    @backing.size
  end

  def seek(offset, mode = IO::SEEK_SET)
    raise "Unsupported seek mode #{mode}" unless mode == IO::SEEK_SET
    @backing.seek(offset, mode)
    0
  end

  def tell
    @backing.tell
  end

  def read(n_bytes = nil)
    start = @backing.tell
    data = @backing.read(n_bytes)
    return data if data.nil? || data.empty?
    @read_count += 1
    record(start...(start + data.bytesize))
    data
  end

  def touched?(absolute_position)
    @ranges.any? { |range| range.include?(absolute_position) }
  end

  def touched_byte_count
    @ranges.sum { |range| range.end - range.begin }
  end

  private

  def record(new_range)
    @ranges << new_range
    @ranges.sort_by!(&:begin)
    merged = []
    @ranges.each do |range|
      if merged.empty? || range.begin > merged.last.end
        merged << range
      elsif range.end > merged.last.end
        merged[-1] = (merged.last.begin...range.end)
      end
    end
    @ranges = merged
  end
end
