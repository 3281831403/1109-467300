# frozen_string_literal: true

require "test_helper"

class PrefixedZipReaderTest < TestCase
  PREFIX = "OUTER-REGISTRATION-ENVELOPE".b
  PAYLOAD_ONE = "first-attachment-payload".b
  PAYLOAD_TWO = "second-attachment-payload-body".b
  # Larger than the 4 KiB upfront local-header read, so a range-recording IO can prove the bulk of
  # the payload is never fetched.
  PAYLOAD_BIG = ("x" * (64 * 1024)).b

  def reader
    @reader ||= ZipKit::PrefixedZipReader.new
  end

  # The genuine package with two attachments.
  def real_zip
    @real_zip ||= IntakeBag.build_zip([["a.txt", PAYLOAD_ONE], ["b.txt", PAYLOAD_TWO]])
  end

  def real_entries
    @real_entries ||= ZipKit::FileReader.read_zip_structure(io: StringIO.new(real_zip))
  end

  def prefix_size
    PREFIX.bytesize
  end

  def relative_candidates_for(origin)
    [
      ZipKit::PrefixedZipReader::CandidateOrigin.relative(0, basis: :bag_start),
      ZipKit::PrefixedZipReader::CandidateOrigin.relative(origin, basis: :after_registration),
      ZipKit::PrefixedZipReader::CandidateOrigin.absolute(basis: :old_absolute_batch)
    ]
  end

  # A plain, non-prefixed ZIP must keep producing the original FileReader results when read the
  # normal way; the new code must not change that path.
  test "leaves the standard from-the-tail read untouched for a normal ZIP" do
    entries = ZipKit::FileReader.read_zip_structure(io: StringIO.new(real_zip))
    assert_equal ["a.txt", "b.txt"], entries.map(&:filename)
    assert_equal [0, real_entries.last.local_file_header_offset], entries.map(&:local_file_header_offset)
    assert entries.all?(&:known_offset?)

    extracted = entries.map do |entry|
      io = StringIO.new(real_zip)
      io.seek(entry.compressed_data_offset)
      io.read(entry.compressed_size)
    end
    assert_equal [PAYLOAD_ONE, PAYLOAD_TWO], extracted
  end

  context "with a registration prefix prepended to the original package" do
    def bag
      @bag ||= IntakeBag.prefix(PREFIX, real_zip)
    end

    test "identifies the right candidate and reports every offset in both coordinate systems" do
      interpretation = reader.locate!(io: StringIO.new(bag),
        candidates: relative_candidates_for(prefix_size))

      assert_equal 1, interpretation.viable_evaluations.length
      assert_equal prefix_size, interpretation.unique_candidate.origin

      first, second = interpretation.located_entries
      assert_equal "a.txt", first.entry.filename
      assert_equal "b.txt", second.entry.filename

      first_lh = real_entries.first.local_file_header_offset
      second_lh = real_entries.last.local_file_header_offset
      # Local header inner offsets are the original package coordinates (starting at 0)...
      assert_equal first_lh, first.local_file_header_inner_offset
      assert_equal second_lh, second.local_file_header_inner_offset
      # ...outer offsets count from the start of the whole bag.
      assert_equal prefix_size + first_lh, first.local_file_header_outer_offset
      assert_equal prefix_size + second_lh, second.local_file_header_outer_offset

      # Compressed-data offsets are dual-coordinate too and point at the real payloads.
      assert_equal real_entries.first.compressed_data_offset, first.compressed_data_inner_offset
      assert_equal prefix_size + real_entries.first.compressed_data_offset, first.compressed_data_outer_offset
      assert_equal prefix_size + real_entries.last.compressed_data_offset, second.compressed_data_outer_offset

      io = StringIO.new(bag)
      io.seek(first.compressed_data_outer_offset)
      assert_equal PAYLOAD_ONE, io.read(first.entry.compressed_size)
      io.seek(second.compressed_data_outer_offset)
      assert_equal PAYLOAD_TWO, io.read(second.entry.compressed_size)

      # The located entries stay compatible with the ordinary extractor, since their compressed
      # data offsets are valid absolute positions in the whole bag.
      bag_io = StringIO.new(bag)
      extracted = interpretation.located_entries.map { |located| located.entry.extractor_from(bag_io).extract }
      assert_equal [PAYLOAD_ONE, PAYLOAD_TWO], extracted
    end

    test "explains the central directory and EOCD with the same single candidate" do
      interpretation = reader.locate!(io: StringIO.new(bag),
        candidates: relative_candidates_for(prefix_size))

      cdir_inner = real_zip.index([0x02014b50].pack("V"))
      eocd_inner = real_zip.rindex([0x06054b50].pack("V"))

      refute_predicate interpretation, :zip64
      assert_nil interpretation.zip64_locator_inner_offset
      assert_equal cdir_inner, interpretation.central_directory_inner_offset
      assert_equal prefix_size + cdir_inner, interpretation.central_directory_outer_offset
      assert_equal eocd_inner, interpretation.eocd_inner_offset
      assert_equal prefix_size + eocd_inner, interpretation.eocd_outer_offset
    end

    test "rejects a lookalike whose first header matches but whose second header contradicts the directory" do
      lookalike_bag, genuine_origin = IntakeBag.build_lookalike_bag(real_zip)
      lookalike = ZipKit::PrefixedZipReader::CandidateOrigin.relative(0, basis: :lookalike)
      genuine = ZipKit::PrefixedZipReader::CandidateOrigin.relative(genuine_origin, basis: :genuine)

      interpretation = reader.locate(io: StringIO.new(lookalike_bag),
        candidates: [lookalike, genuine])

      assert_equal 1, interpretation.viable_evaluations.length
      assert_equal genuine_origin, interpretation.unique_candidate.origin

      rejected = interpretation.rejected_evaluations.find { |evaluation| evaluation.candidate.origin.zero? }
      refute_nil rejected
      first_check, second_check = rejected.verified_entries
      assert_predicate first_check, :verified?
      assert_equal first_check.directory_entry.filename, first_check.local_header_entry.filename
      assert_equal first_check.directory_entry.crc32, first_check.local_header_entry.crc32
      assert_equal first_check.directory_entry.compressed_size, first_check.local_header_entry.compressed_size
      assert_equal first_check.directory_entry.uncompressed_size, first_check.local_header_entry.uncompressed_size
      refute_predicate second_check, :verified?
      assert_match(/does not match/, second_check.mismatch)
    end

    test "raises when no candidate explains the directory" do
      bogus = ZipKit::PrefixedZipReader::CandidateOrigin.relative(7, basis: :bogus)
      error = assert_raises(ZipKit::PrefixedZipReader::NoMatchingOrigin) do
        reader.locate!(io: StringIO.new(bag), candidates: [bogus])
      end
      assert_match(/None of the supplied origins/, error.message)
    end

    test "honors the supplied sealed-bag end position even when trailing bytes follow" do
      sealed_end = bag.bytesize
      expected_eocd_outer = bag.rindex([0x06054b50].pack("V"))
      with_trailing_garbage = bag + "bytes-that-arrived-after-the-seal".b

      # Without the explicit end position the extra tail defeats the EOCD signature check.
      assert_raises(ZipKit::FileReader::MissingEOCD) do
        reader.locate!(io: StringIO.new(with_trailing_garbage),
          candidates: relative_candidates_for(prefix_size))
      end

      interpretation = reader.locate!(io: StringIO.new(with_trailing_garbage),
        candidates: relative_candidates_for(prefix_size), end_position: sealed_end)
      assert_equal prefix_size, interpretation.unique_candidate.origin
      assert_equal expected_eocd_outer, interpretation.eocd_outer_offset
      assert_operator interpretation.eocd_outer_offset, :<, sealed_end
    end
  end

  context "with an old batch whose offsets were rewritten to absolute bag addresses" do
    def bag
      rewritten = IntakeBag.rewrite_offsets_to_absolute(real_zip, prefix_size)
      @bag ||= IntakeBag.prefix(PREFIX, rewritten)
    end

    test "accepts the absolute convention and keeps the relative convention as a rejected candidate" do
      absolute = ZipKit::PrefixedZipReader::CandidateOrigin.absolute(basis: :old_absolute_batch)
      relative = ZipKit::PrefixedZipReader::CandidateOrigin.relative(prefix_size, basis: :relative)

      interpretation = reader.locate!(io: StringIO.new(bag), candidates: [relative, absolute])

      assert_equal 1, interpretation.viable_evaluations.length
      assert_predicate interpretation.unique_candidate, :absolute

      first, = interpretation.located_entries
      # Recorded (inner) offsets are already absolute within the bag for this convention.
      assert_equal prefix_size, first.local_file_header_inner_offset
      assert_equal prefix_size, first.local_file_header_outer_offset
    end
  end

  context "with a single-entry package where two positions both explain the directory" do
    def single_zip
      @single_zip ||= IntakeBag.build_zip([["only.txt", PAYLOAD_ONE]])
    end

    def single_bag
      # Two copies of the same single-entry package: either start is a self-consistent origin.
      @single_bag ||= single_zip + single_zip
    end

    test "reports two readable original positions instead of preferring the nearest one" do
      first_origin = ZipKit::PrefixedZipReader::CandidateOrigin.relative(0, basis: :first_copy)
      second_origin = ZipKit::PrefixedZipReader::CandidateOrigin.relative(single_zip.bytesize, basis: :second_copy)

      interpretation = reader.locate(io: StringIO.new(single_bag),
        candidates: [first_origin, second_origin])

      assert_equal 2, interpretation.viable_evaluations.length
      refute_predicate interpretation, :unique?
      assert_equal [0, single_zip.bytesize],
        interpretation.viable_evaluations.map { |evaluation| evaluation.candidate.origin }
      assert(interpretation.viable_evaluations.all? { |evaluation|
        evaluation.verified_entries.one? && evaluation.verified_entries.all?(&:verified?)
      })

      error = assert_raises(ZipKit::PrefixedZipReader::AmbiguousStructure) { interpretation.unique_candidate }
      assert_match(/2 origins explain/, error.message)
    end

    test "resolves uniquely when only one of the two positions is offered" do
      second_origin = ZipKit::PrefixedZipReader::CandidateOrigin.relative(single_zip.bytesize, basis: :second_copy)
      interpretation = reader.locate!(io: StringIO.new(single_bag), candidates: [second_origin])
      assert_predicate interpretation, :unique?
      assert_equal single_zip.bytesize, interpretation.unique_candidate.origin
    end
  end

  context "reading only bounded ranges through a range-recording IO" do
    def sparse_bag(central_start)
      IntakeBag.build_sparse_stored_bag(PREFIX, central_start, PAYLOAD_BIG, filename: "a.txt")
    end

    test "confirms the structure from a few metadata segments without downloading the payload" do
      file, origin, central_start, payload_inner, payload_size = sparse_bag(5_000_000)
      begin
        io = RangeRecordingIO.new(file)
        interpretation = reader.locate!(io: io, candidates: relative_candidates_for(origin))

        assert_equal origin, interpretation.unique_candidate.origin
        payload_outer = origin + payload_inner
        gap_point = origin + (central_start / 2)

        # Metadata regions were consulted...
        assert io.touched?(interpretation.central_directory_outer_offset)
        assert io.touched?(interpretation.located_entries.first.local_file_header_outer_offset)
        # ...but the payload interior and the empty gap were not fetched. (The 4 KiB local-header
        # read may over-fetch the first payload bytes; the bulk of a 64 KiB payload stays untouched.)
        refute io.touched?(payload_outer + 8_192)
        refute io.touched?(gap_point)
        assert_operator io.touched_byte_count, :<, 100_000
        assert_operator io.read_count, :<=, 20
        assert_operator io.touched_byte_count, :<, file.size / 10

        # Sanity: the skipped payload is still exactly where the dual offsets say it is.
        file.seek(payload_outer)
        assert_equal PAYLOAD_BIG, file.read(payload_size)
      ensure
        file.close
        file.unlink
      end
    end
  end

  context "with a Zip64 package behind a prefix" do
    test "interprets the Zip64 directory offset and EOCD locator with one shared candidate" do
      central_start = 0x1_0000_1000 # beyond the 32-bit ZIP limit, forcing Zip64
      file, origin, _central_start, payload_inner, _payload_size =
        IntakeBag.build_sparse_stored_bag(PREFIX, central_start, PAYLOAD_BIG, filename: "big.txt")
      begin
        io = RangeRecordingIO.new(file)
        wrong = ZipKit::PrefixedZipReader::CandidateOrigin.relative(0, basis: :bag_start)
        correct = ZipKit::PrefixedZipReader::CandidateOrigin.relative(origin, basis: :after_registration)

        interpretation = reader.locate!(io: io, candidates: [wrong, correct])

        assert_predicate interpretation, :zip64
        assert_equal 1, interpretation.viable_evaluations.length
        assert_equal origin, interpretation.unique_candidate.origin

        # Directory, Zip64 record and locator all obey the same origin (outer = inner + origin).
        assert_equal central_start, interpretation.central_directory_inner_offset
        assert_equal origin + central_start, interpretation.central_directory_outer_offset
        assert_equal interpretation.zip64_record_outer_offset,
          origin + interpretation.zip64_record_inner_offset
        assert_equal interpretation.eocd_outer_offset - 20, interpretation.zip64_locator_outer_offset
        assert_equal interpretation.zip64_locator_outer_offset - origin,
          interpretation.zip64_locator_inner_offset

        located = interpretation.located_entries.first
        assert_equal "big.txt", located.entry.filename
        assert_equal 0, located.local_file_header_inner_offset
        assert_equal origin, located.local_file_header_outer_offset

        # The 4 GiB gap and the payload interior are never downloaded.
        refute io.touched?(origin + payload_inner + 8_192)
        refute io.touched?(origin + (central_start / 2))
        assert_operator io.touched_byte_count, :<, 100_000
      ensure
        file.close
        file.unlink
      end
    end
  end
end
