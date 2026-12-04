# frozen_string_literal: true

require_relative "file_reader"

# Some intake platforms do not hand over the original ZIP archive byte-for-byte: they prepend an
# outer "registration" envelope to the package. The central directory location and the local file
# header offsets inside the package were computed against the first byte of the *original* archive,
# so once the envelope is in front of it those offsets no longer line up with the absolute positions
# inside the whole intake bag. A subset of the older batches was "repaired" instead - the offsets got
# rewritten to absolute addresses counted from the start of the whole bag.
#
# This reader figures out which convention applies and, more importantly, *which* original package
# the central directory actually describes. The intake tells us where the sealed bag ends and which
# starting positions (and offset conventions) are plausible. Every candidate is checked against the
# directory physically: the central directory location, every local file header offset and - for
# Zip64 - the EOCD locator reference must all be explainable by the very same candidate. A candidate
# that only happens to reproduce the first local header but diverges on a later entry gets rejected.
#
# All offsets are reported in two coordinate systems:
#
# * the *inner* offset - the value as recorded in the ZIP, counted from the first byte of the
#   original package
# * the *outer* offset - the same position counted from the first byte of the whole intake bag
#
# The reader reuses {ZipKit::FileReader} for the actual signature parsing and only adds the
# candidate bookkeeping on top. It performs bounded, seekable reads only, so it works against a
# range-request IO (see {ZipKit::RemoteIO}) without downloading the attachment payloads.
class ZipKit::PrefixedZipReader < ZipKit::FileReader
  # Raised when none of the supplied candidates can explain the central directory.
  NoMatchingOrigin = Class.new(ReadError)

  # Raised when more than one candidate explains every directory entry. The caller has to decide
  # which of the readable original positions is the intended one - the reader deliberately does not
  # pick one (for example it does not prefer the candidate closest to the current read position).
  AmbiguousStructure = Class.new(ReadError)

  # A hypothesis about where the original package starts and how the offsets recorded in the ZIP
  # have to be translated to absolute positions within the intake bag.
  class CandidateOrigin
    # @return [Integer] the outer position of the original package's first byte (0 for absolute)
    attr_reader :origin

    # @return [Symbol] a free-form label describing the offset convention this candidate represents
    attr_reader :basis

    # @return [Boolean] whether the recorded offsets are already absolute within the bag
    attr_reader :absolute

    def initialize(origin, basis:, absolute: false)
      @origin = origin.to_i
      @basis = basis
      @absolute = absolute
      freeze
    end

    # Builds a candidate for packages whose recorded offsets are counted from the package's own
    # first byte. The given +origin+ is where that first byte sits within the intake bag.
    def self.relative(origin, basis: :original_relative)
      new(origin, basis: basis, absolute: false)
    end

    # Builds a candidate for the older batches whose offsets were already rewritten to absolute
    # addresses within the whole bag. Recorded values are used verbatim.
    def self.absolute(basis: :absolute_within_bag)
      new(0, basis: basis, absolute: true)
    end

    # Translates an offset as recorded in the ZIP into an absolute position within the bag.
    def outer_offset(inner_offset)
      @absolute ? inner_offset.to_i : @origin + inner_offset.to_i
    end

    # Inverse of {#outer_offset}: recovers the offset as recorded in the ZIP.
    def inner_offset(outer)
      @absolute ? outer.to_i : outer.to_i - @origin
    end

    def inspect
      "#<#{self.class.name} origin=#{@origin} basis=#{@basis.inspect} absolute=#{@absolute}>"
    end
  end

  # The result of cross-checking one directory entry against a local file header under one
  # candidate. When +mismatch+ is nil the local header agrees with the directory on name, sizes
  # and CRC32.
  class VerifiedEntry
    attr_reader :directory_entry, :local_header_entry, :mismatch

    def initialize(directory_entry:, local_header_entry:, mismatch:)
      @directory_entry = directory_entry
      @local_header_entry = local_header_entry
      @mismatch = mismatch
      freeze
    end

    def verified?
      @mismatch.nil?
    end
  end

  # Everything that was found out about one candidate.
  class CandidateEvaluation
    attr_reader :candidate, :verified_entries, :failure

    def initialize(candidate:, verified_entries: [], failure: nil)
      @candidate = candidate
      @verified_entries = verified_entries
      @failure = failure
      freeze
    end

    def viable?
      @failure.nil? && !@verified_entries.empty? && @verified_entries.all?(&:verified?)
    end
  end

  # A located entry together with both offset coordinate systems.
  class LocatedEntry
    attr_reader :entry, :local_file_header_inner_offset, :local_file_header_outer_offset,
      :compressed_data_inner_offset, :compressed_data_outer_offset

    def initialize(entry:, candidate:)
      @entry = entry
      @local_file_header_inner_offset = entry.local_file_header_offset
      @local_file_header_outer_offset = candidate.outer_offset(entry.local_file_header_offset)
      outer_compressed = entry.compressed_data_offset
      @compressed_data_outer_offset = outer_compressed
      @compressed_data_inner_offset = candidate.inner_offset(outer_compressed)
      freeze
    end
  end

  # The full interpretation of the bag. Holds every candidate that was tried (viable and rejected
  # alike, in the order they were supplied) and the dual-coordinate offsets of the directory.
  class Interpretation
    attr_reader :evaluations, :located_entries, :zip64, :candidate,
      :central_directory_inner_offset, :central_directory_outer_offset,
      :eocd_inner_offset, :eocd_outer_offset,
      :zip64_locator_inner_offset, :zip64_locator_outer_offset,
      :zip64_record_inner_offset, :zip64_record_outer_offset

    def initialize(evaluations:, located_entries:, zip64:, candidate:, eocd_outer_offset:,
      cdir_inner_offset:, locator_outer_offset: nil, record_inner_offset: nil)
      @evaluations = evaluations
      @located_entries = located_entries
      @zip64 = zip64
      @candidate = candidate

      @eocd_outer_offset = eocd_outer_offset
      @eocd_inner_offset = candidate.inner_offset(eocd_outer_offset)

      @central_directory_inner_offset = cdir_inner_offset
      @central_directory_outer_offset = candidate.outer_offset(cdir_inner_offset)

      if zip64
        @zip64_locator_outer_offset = locator_outer_offset
        @zip64_locator_inner_offset = candidate.inner_offset(locator_outer_offset)
        @zip64_record_inner_offset = record_inner_offset
        @zip64_record_outer_offset = candidate.outer_offset(record_inner_offset)
      end
      freeze
    end

    def viable_evaluations
      @evaluations.select(&:viable?)
    end

    def rejected_evaluations
      @evaluations.reject(&:viable?)
    end

    # @return [Boolean] whether exactly one candidate explains the directory
    def unique?
      viable_evaluations.length == 1
    end

    # @return [CandidateOrigin] the single candidate that explains the whole directory
    # @raise [NoMatchingOrigin] if no candidate explains the directory
    # @raise [AmbiguousStructure] if more than one candidate explains the directory
    def unique_candidate
      viable = viable_evaluations.map(&:candidate)
      raise NoMatchingOrigin, "None of the supplied origins explains the central directory" if viable.empty?
      if viable.length > 1
        origins = viable.map(&:origin).inspect
        raise AmbiguousStructure,
          "#{viable.length} origins explain every entry (#{origins}); not choosing one automatically"
      end
      viable.first
    end
  end

  # Locates the original package within a possibly-prefixed intake bag.
  #
  # @param io[#tell, #seek, #read, #size] the whole intake bag
  # @param candidates[Array<CandidateOrigin>] the plausible package starts / offset conventions,
  #   in the order the intake provided them
  # @param end_position[Integer] where the sealed bag ends (defaults to the full IO size). The
  #   end-of-central-directory record is searched in the bounded tail ending there.
  # @return [Interpretation] all candidate evaluations and the dual-coordinate offsets. When more
  #   than one candidate is viable the method never selects one by proximity or order; every viable
  #   origin stays available through {Interpretation#viable_evaluations}, and the convenience offsets
  #   on the returned object are merely computed from the first viable origin. Call {Interpretation#unique_candidate}
  #   (or use {#locate!}) to enforce a single, unambiguous origin.
  def locate(io:, candidates:, end_position: nil)
    end_position = (end_position || io.size).to_i
    eocd_outer_offset = locate_eocd(io, end_position)

    record_inner_offset = get_zip64_eocd_location(io, eocd_outer_offset)
    zip64 = !record_inner_offset.nil?
    locator_outer_offset = zip64 ? eocd_outer_offset - 20 : nil

    # The ordinary EOCD sits at a fixed bag-absolute position, so its recorded triple can be read
    # once and reused for every candidate (only its translation into an outer offset differs).
    standard_triple =
      num_files_and_central_directory_offset(io, eocd_outer_offset) unless zip64

    evaluations = candidates.map { |candidate|
      evaluate_candidate(io, candidate,
        eocd_outer_offset: eocd_outer_offset,
        record_inner_offset: record_inner_offset,
        zip64: zip64,
        standard_triple: standard_triple)
    }

    viable = evaluations.select(&:viable?)
    raise NoMatchingOrigin, rejection_summary(evaluations) if viable.empty?

    chosen_evaluation = viable.first
    chosen = chosen_evaluation.candidate

    cdir_inner_offset =
      if zip64
        parse_zip64_directory_offsets(io, chosen, record_inner_offset).fetch(1)
      else
        standard_triple.fetch(1)
      end

    # The local headers were already read during verification; reuse the outer compressed-data
    # offsets they produced instead of issuing another round of reads.
    chosen_evaluation.verified_entries.each do |verified|
      verified.directory_entry.compressed_data_offset = verified.local_header_entry.compressed_data_offset
    end
    located_entries = chosen_evaluation.verified_entries.map { |verified|
      LocatedEntry.new(entry: verified.directory_entry, candidate: chosen)
    }

    Interpretation.new(evaluations: evaluations, located_entries: located_entries, zip64: zip64,
      candidate: chosen, eocd_outer_offset: eocd_outer_offset,
      cdir_inner_offset: cdir_inner_offset, locator_outer_offset: locator_outer_offset,
      record_inner_offset: record_inner_offset)
  end

  # Convenience wrapper that raises unless exactly one candidate explains the directory.
  #
  # @return [Interpretation]
  def locate!(**kwargs)
    interpretation = locate(**kwargs)
    interpretation.unique_candidate
    interpretation
  end

  # Verifies directory entries against the local file headers reachable through +candidate+,
  # without raising on mismatch. Useful to inspect *why* a plausible-looking origin fails.
  #
  # @param entries[Array<ZipEntry>] directory entries (with their recorded, inner offsets)
  # @return [Array<VerifiedEntry>]
  def verify_local_headers(io:, entries:, candidate:)
    entries.map { |directory_entry| verify_entry(io, directory_entry, candidate) }
  end

  private

  def rejection_summary(evaluations)
    details = evaluations.map { |evaluation|
      "#{evaluation.candidate.inspect} -> #{evaluation.failure || "an entry did not match"}"
    }.join("; ")
    "None of the supplied origins explains the central directory: #{details}"
  end

  def evaluate_candidate(io, candidate, eocd_outer_offset:, record_inner_offset:, zip64:, standard_triple:)
    entries =
      begin
        entries_for(io, candidate,
          eocd_outer_offset: eocd_outer_offset,
          record_inner_offset: record_inner_offset,
          zip64: zip64,
          standard_triple: standard_triple)
      rescue ReadError, RangeError => e
        return CandidateEvaluation.new(candidate: candidate, failure: e.message)
      end

    verified = verify_local_headers(io: io, entries: entries, candidate: candidate)
    failure = verified.find { |result| !result.verified? }&.mismatch
    CandidateEvaluation.new(candidate: candidate, verified_entries: verified, failure: failure)
  end

  def entries_for(io, candidate, eocd_outer_offset:, record_inner_offset:, zip64:, standard_triple:)
    num_files, cdir_inner, cdir_size =
      if zip64
        parse_zip64_directory_offsets(io, candidate, record_inner_offset)
      else
        standard_triple
      end

    cdir_outer = candidate.outer_offset(cdir_inner)
    if cdir_outer < candidate.outer_offset(0) || cdir_outer > eocd_outer_offset
      raise InvalidStructure,
        "Central directory at #{cdir_outer} does not fit between the package origin and the EOCD"
    end

    seek(io, cdir_outer)
    read_limit = [cdir_size + MAX_CENTRAL_DIRECTORY_SIZE_ERROR, eocd_outer_offset - cdir_outer].min
    central_directory_str = read_n(io, read_limit)
    central_directory_io = StringIO.new(central_directory_str)

    (0...num_files).map { read_cdir_entry(central_directory_io) }
  end

  def verify_entry(io, directory_entry, candidate)
    header_outer = candidate.outer_offset(directory_entry.local_file_header_offset)
    seek(io, header_outer)
    local_entry = read_local_file_header(io: io)

    mismatch = detect_mismatch(local_entry, directory_entry)
    VerifiedEntry.new(directory_entry: directory_entry, local_header_entry: local_entry, mismatch: mismatch)
  rescue ReadError, RangeError => e
    VerifiedEntry.new(directory_entry: directory_entry, local_header_entry: nil, mismatch: e.message)
  end

  def detect_mismatch(local_entry, directory_entry)
    checks = [
      [:filename, local_entry.filename, directory_entry.filename],
      [:compressed_size, local_entry.compressed_size, directory_entry.compressed_size],
      [:uncompressed_size, local_entry.uncompressed_size, directory_entry.uncompressed_size],
      [:crc32, local_entry.crc32, directory_entry.crc32]
    ]
    field, actual, expected = checks.find { |_, readback, recorded| readback != recorded }
    return unless field
    "local header #{field} #{actual.inspect} does not match directory #{expected.inspect}"
  end

  def parse_zip64_directory_offsets(io, candidate, record_inner_offset)
    record_outer = candidate.outer_offset(record_inner_offset)
    seek(io, record_outer)
    assert_signature(io, 0x06064b50)
    record_size = read_8b(io)
    record_io = StringIO.new(read_n(io, record_size))
    skip_ahead_2(record_io) # version made by
    skip_ahead_2(record_io) # version needed to extract
    skip_ahead_4(record_io) # number of this disk
    skip_ahead_4(record_io) # disk with the EOCDR
    num_files_this_disk = read_8b(record_io)
    num_files_total = read_8b(record_io)
    raise UnsupportedFeature, "The archive spans multiple disks" if num_files_this_disk != num_files_total
    cdir_size = read_8b(record_io)
    cdir_inner = read_8b(record_io)
    [num_files_total, cdir_inner, cdir_size]
  end

  def locate_eocd(io, end_position)
    window_start = [end_position - MAX_END_OF_CENTRAL_DIRECTORY_RECORD_SIZE, 0].max
    seek(io, window_start)
    tail = read_n(io, end_position - window_start)
    eocd_index = locate_eocd_signature(tail)
    raise MissingEOCD unless eocd_index
    window_start + eocd_index
  end
end
