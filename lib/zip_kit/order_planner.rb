# frozen_string_literal: true

require "json"
require_relative "streamer"

module ZipKit
  # Plans the order of the members of a ZIP volume _before_ the archive is
  # written.
  #
  # The situation this solves: an old archive terminal recognizes the ZIP64
  # end-of-central-directory tail, but when it opens the attachments it is
  # responsible for it can only read central directory entries which still use
  # the ordinary (ZIP32) 32-bit fields. A member whose own sizes exceed the
  # 32-bit range, or whose local file header lands past offset `0xFFFFFFFF`,
  # makes ZipKit emit a ZIP64 central directory entry (with a 32-byte `0x0001`
  # extra field and `version needed to extract = 45`). Ordering decides the
  # offset case: a very small report placed after a multi-gigabyte image is
  # pushed over the limit even though its own data is tiny.
  #
  # For every constraint-valid permutation the planner performs the exact same
  # fake writing procedure as {ZipKit::SizeEstimator} (real `ZipKit::Streamer`
  # + `ZipKit::ZipWriter` calls, bodies advanced with `simulate_write` so that
  # multi-gigabyte members can be represented by numbers alone). It then parses
  # the bytes that actually land for the local headers, data descriptors,
  # central directory records and the EOCD tail. The order with the smallest
  # final archive size is selected; ties are broken by the lexicographically
  # smallest sequence of original work-order positions (the order that stays
  # closest to the work order).
  #
  # @example
  #   result = ZipKit::OrderPlanner.plan(
  #     members: [
  #       { name: "report-a.txt", uncompressed_size: 12, compressed_size: 12 },
  #       { name: "image.img", uncompressed_size: 4 * 1024**3 + 1,
  #                          compressed_size: 4 * 1024**3 + 1 },
  #       { name: "report-b.txt", uncompressed_size: 14, compressed_size: 20,
  #         use_data_descriptor: true, method: :deflated }
  #     ],
  #     constraints: [{ before: "image.img", after: "report-b.txt" }],
  #     must_open: ["report-a.txt", "report-b.txt"]
  #   )
  #   result.feasible? #=> false
  #   puts result.render
  class OrderPlanner
    # Largest value that fits an ordinary ZIP 32-bit field. ZipKit switches to
    # ZIP64 when a value is strictly _greater_ than this constant, so the
    # boundary value itself is still encoded in the classic fields.
    UINT32_MAX = 0xFFFFFFFF
    UINT16_MAX = 0xFFFF

    ZIP64_EXTRA_TAG = 0x0001

    CLASSIC_FORMAT = :zip32
    ZIP64_FORMAT = :zip64
    NO_DESCRIPTOR = :none

    SIGNATURE_LOCAL_FILE_HEADER = "PK\x03\x04".b
    SIGNATURE_CENTRAL_DIRECTORY = "PK\x01\x02".b
    SIGNATURE_DATA_DESCRIPTOR = "PK\x07\x08".b
    SIGNATURE_EOCD = "PK\x05\x06".b
    SIGNATURE_ZIP64_EOCD = "PK\x06\x06".b
    SIGNATURE_ZIP64_LOCATOR = "PK\x06\x07".b

    # A single archive member as given on the work order. The array position
    # of the member in the input is its original work-order index and is used
    # for tie-breaking.
    class Member
      attr_accessor :original_index
      attr_reader :name,
        :uncompressed_size,
        :compressed_size,
        :use_data_descriptor,
        :method,
        :must_open

      # @param name [String] archive entry name (the compression convention is
      #   fixed by the caller via `method`)
      # @param uncompressed_size [Integer] known raw size in bytes
      # @param compressed_size [Integer, nil] known packed size; defaults to the
      #   uncompressed size (stored convention)
      # @param use_data_descriptor [Boolean] whether the entry is followed by a
      #   data descriptor after its body
      # @param method [Symbol, Integer, String, nil] `:stored`/`0` or
      #   `:deflated`/`8`; when omitted the convention is inferred from the
      #   sizes (equal sizes => stored)
      # @param must_open [Boolean] whether the legacy terminal must be able to
      #   read this member's classic central directory entry
      # @param original_index [Integer, nil] position in the original work order
      def initialize(name:, uncompressed_size:, compressed_size: nil,
        use_data_descriptor: false, method: nil, must_open: false, original_index: nil)
        @name = name.to_s
        if @name.empty?
          raise ArgumentError, "OrderPlanner::Member name must not be empty"
        end
        if @name.bytesize > UINT16_MAX
          raise ArgumentError, "Member name #{@name.inspect} is longer than 65535 bytes"
        end

        @uncompressed_size = to_nonneg_integer(uncompressed_size, "uncompressed_size")
        @compressed_size = compressed_size.nil? ? @uncompressed_size : to_nonneg_integer(compressed_size, "compressed_size")
        @use_data_descriptor = use_data_descriptor == true
        @must_open = must_open == true
        @original_index = original_index

        @method = normalize_method(method, @compressed_size, @uncompressed_size)
        if stored? && @compressed_size != @uncompressed_size
          raise ArgumentError,
            "Stored member #{@name.inspect} must have compressed_size equal to uncompressed_size " \
            "(got #{@compressed_size} vs #{@uncompressed_size})"
        end
      end

      def stored?
        @method == :stored
      end

      def deflated?
        @method == :deflated
      end

      def self.from(input, original_index = nil)
        return input if input.is_a?(Member)

        unless input.is_a?(Hash)
          raise ArgumentError, "OrderPlanner members must be OrderPlanner::Member or Hash, got #{input.class}"
        end

        new(
          name: fetch_key(input, :name, :filename),
          uncompressed_size: fetch_key(input, :uncompressed_size, :size, :raw_size),
          compressed_size: fetch_key(input, :compressed_size, :compressed, :packed_size),
          use_data_descriptor: fetch_key(input, :use_data_descriptor, :data_descriptor, :descriptor),
          method: fetch_key(input, :method, :compression, :compression_method, :storage_mode),
          must_open: fetch_key(input, :must_open, :legacy_required, :required_by_legacy_terminal, :restricted),
          original_index: original_index
        )
      end

      def self.fetch_key(hash, *keys)
        keys.each do |key|
          return hash[key] if hash.key?(key)
          string_key = key.to_s
          return hash[string_key] if hash.key?(string_key)
        end
        nil
      end

      private

      def to_nonneg_integer(value, label)
        integer = Integer(value)
        raise ArgumentError, "#{label} must be a non-negative integer, got #{value.inspect}" if integer.negative?
        integer
      end

      def normalize_method(value, compressed_size, uncompressed_size)
        return infer_method(compressed_size, uncompressed_size) if value.nil?

        case value
        when :stored, "stored", "store", 0
          :stored
        when :deflated, "deflated", "deflate", 8
          :deflated
        else
          raise ArgumentError, "Unknown compression method #{value.inspect} for member #{@name.inspect}"
        end
      end

      def infer_method(compressed_size, uncompressed_size)
        compressed_size == uncompressed_size ? :stored : :deflated
      end
    end

    # Parsed fields of one member as they actually land in the ZIP bytes for a
    # particular candidate order.
    EntryReport = Struct.new(
      :member,
      :position,
      :local_header_offset,
      :central_version_needed,
      :gp_flags,
      :compression_method,
      :crc32,
      :compressed_size,
      :uncompressed_size,
      :disk_start,
      :central_zip64,
      :zip64_extra,
      :central_header_bytes,
      :local_version_needed,
      :local_zip64,
      :local_header_bytes,
      :descriptor_used,
      :descriptor_zip64,
      :descriptor_bytes,
      :local_section_bytes
    ) do
      def name
        member.name
      end

      def original_index
        member.original_index
      end

      # True exactly when the central directory record uses the ordinary
      # fields (no ZIP64 extra, version needed 20). This is what the old
      # terminal requires for the attachments it is responsible for.
      def classic_central?
        !central_zip64
      end

      def central_format
        central_zip64 ? OrderPlanner::ZIP64_FORMAT : OrderPlanner::CLASSIC_FORMAT
      end

      def local_format
        local_zip64 ? OrderPlanner::ZIP64_FORMAT : OrderPlanner::CLASSIC_FORMAT
      end

      def descriptor_format
        return OrderPlanner::NO_DESCRIPTOR unless descriptor_used

        descriptor_zip64 ? OrderPlanner::ZIP64_FORMAT : OrderPlanner::CLASSIC_FORMAT
      end

      def to_h
        {
          name: name,
          original_index: original_index,
          position: position,
          order: central_format,
          central_directory: {
            format: central_format,
            version_needed: central_version_needed,
            gp_flags: gp_flags,
            compression_method: compression_method,
            crc32: crc32,
            compressed_size: compressed_size,
            uncompressed_size: uncompressed_size,
            local_header_offset: local_header_offset,
            disk_start: disk_start,
            zip64_extra: zip64_extra,
            header_bytes: central_header_bytes,
            classic_fields: classic_central?
          },
          local_header: {
            format: local_format,
            version_needed: local_version_needed,
            header_bytes: local_header_bytes
          },
          data_descriptor: {
            format: descriptor_format,
            bytes: descriptor_bytes
          },
          local_section_bytes: local_section_bytes
        }
      end
    end

    # Parsed end-of-central-directory tail as it actually lands.
    TailReport = Struct.new(
      :format,
      :central_directory_offset,
      :central_directory_size,
      :entry_count,
      :zip64_eocd_offset,
      :comment_bytesize,
      :tail_bytes
    ) do
      def zip64?
        format == OrderPlanner::ZIP64_FORMAT
      end

      def label
        zip64? ? "ZIP64 EOCD record + locator + classic EOCD" : "classic EOCD"
      end

      def to_h
        {
          format: format,
          label: label,
          central_directory_offset: central_directory_offset,
          central_directory_size: central_directory_size,
          entry_count: entry_count,
          zip64_eocd_offset: zip64_eocd_offset,
          comment_bytes: comment_bytesize,
          tail_bytes: tail_bytes
        }
      end
    end

    # The full evaluation of one concrete member order: total byte size and the
    # real per-member / tail fields produced through the ZipKit writing path.
    class Evaluation
      attr_reader :order, :total_bytes, :entry_reports, :tail_report, :chunks

      # @param order [Array<Member>] the members in the candidate sequence
      def initialize(order)
        @order = order
        @chunks = []
        streamer = ZipKit::Streamer.new(@chunks)

        @order.each { |member| write_member_like_size_estimator(streamer, member) }

        # Entry objects hold the exact per-entry byte accounting before close
        # clears the streamer's file list. Dup the array: close calls
        # Array#clear on the very same @files instance.
        streamer_entries = streamer.instance_variable_get(:@files).dup

        @total_bytes = streamer.close

        local_chunks = chunks_starting_with(SIGNATURE_LOCAL_FILE_HEADER)
        central_chunks = chunks_starting_with(SIGNATURE_CENTRAL_DIRECTORY)
        descriptor_chunks = chunks_starting_with(SIGNATURE_DATA_DESCRIPTOR)
        @tail_chunk = @chunks.last

        descriptor_cursor = 0
        @entry_reports = @order.each_with_index.map do |member, index|
          build_entry_report(member, index, streamer_entries[index],
            local_chunks[index], central_chunks[index],
            member.use_data_descriptor ? descriptor_chunks[descriptor_cursor].tap { descriptor_cursor += 1 } : nil)
        end
        @tail_report = OrderPlanner.parse_tail_chunk(@tail_chunk)
      end

      def order_names
        @order.map(&:name)
      end

      # Lexicographic sequence of original work-order indices; smaller means
      # closer to the work order and wins ties.
      def rank_key
        @order.map { |member| member.original_index || 0 }
      end

      def report_for(name)
        @entry_reports.fetch(@order.index { |member| member.name == name })
      rescue IndexError
        raise ArgumentError, "Evaluation does not contain member #{name.inspect}"
      end

      def to_h
        {
          order: order_names,
          total_bytes: @total_bytes,
          tail: @tail_report.to_h,
          entries: @entry_reports.map(&:to_h)
        }
      end

      private

      # Mirrors ZipKit::SizeEstimator#add_stored_entry /
      # #add_deflated_entry exactly: write the header, simulate the body bytes
      # (so multi-gigabyte bodies need no real data), and optionally write the
      # data descriptor with the known sizes.
      def write_member_like_size_estimator(streamer, member)
        if member.stored?
          streamer.add_stored_entry(
            filename: member.name,
            crc32: 0,
            size: member.uncompressed_size,
            use_data_descriptor: member.use_data_descriptor
          )
          streamer.simulate_write(member.compressed_size)
          if member.use_data_descriptor
            streamer.update_last_entry_and_write_data_descriptor(
              crc32: 0,
              compressed_size: member.compressed_size,
              uncompressed_size: member.uncompressed_size
            )
          end
        else
          streamer.add_deflated_entry(
            filename: member.name,
            crc32: 0,
            compressed_size: member.compressed_size,
            uncompressed_size: member.uncompressed_size,
            use_data_descriptor: member.use_data_descriptor
          )
          streamer.simulate_write(member.compressed_size)
          if member.use_data_descriptor
            streamer.update_last_entry_and_write_data_descriptor(
              crc32: 0,
              compressed_size: member.compressed_size,
              uncompressed_size: member.uncompressed_size
            )
          end
        end
      end

      def chunks_starting_with(signature)
        @chunks.select { |chunk| chunk.start_with?(signature) }
      end

      def build_entry_report(member, position, streamer_entry, local_chunk, central_chunk, descriptor_chunk)
        central = OrderPlanner.parse_central_record(central_chunk)
        local = OrderPlanner.parse_local_record(local_chunk)
        descriptor = descriptor_chunk ? OrderPlanner.parse_descriptor_record(descriptor_chunk) : nil
        zip64_extra = central[:zip64_extra]

        EntryReport.new(
          member,
          position + 1,
          zip64_extra ? zip64_extra[:local_header_offset] : central[:local_offset_raw],
          central[:version_needed],
          central[:gp_flags],
          central[:method],
          central[:crc32],
          zip64_extra ? zip64_extra[:compressed_size] : central[:compressed_size_raw],
          zip64_extra ? zip64_extra[:uncompressed_size] : central[:uncompressed_size_raw],
          zip64_extra ? zip64_extra[:disk_start] : central[:disk_start_raw],
          !zip64_extra.nil?,
          zip64_extra,
          central_chunk.bytesize,
          local[:version_needed],
          !local[:zip64_extra].nil?,
          local_chunk.bytesize,
          !descriptor.nil?,
          descriptor ? descriptor[:zip64] : false,
          descriptor ? descriptor_chunk.bytesize : 0,
          streamer_entry ? streamer_entry.total_bytes_used : nil
        )
      end
    end

    # Outcome of {OrderPlanner.plan}. When `feasible?` is false `best_effort`
    # still points at the smallest constraint-valid candidate so the caller can
    # inspect the fields the legacy terminal would choke on.
    class Result
      attr_reader :feasible,
        :selected,
        :evaluations,
        :members,
        :constraints,
        :must_open_names,
        :diagnosis

      def initialize(feasible:, selected:, evaluations:, members:, constraints:, must_open_names:, diagnosis:)
        @feasible = feasible
        @selected = selected
        @evaluations = evaluations
        @members = members
        @constraints = constraints
        @must_open_names = must_open_names
        @diagnosis = diagnosis
      end

      def feasible?
        @feasible
      end

      # The recommended evaluation (the winning order), or the best
      # constraint-valid effort when no feasible order exists.
      def recommendation
        @selected || best_effort
      end

      def best_effort
        @evaluations.min_by { |evaluation| [evaluation.total_bytes, evaluation.rank_key] }
      end

      def recommended_order
        recommendation&.order_names
      end

      def total_bytes
        @selected&.total_bytes
      end

      def tail_report
        @selected&.tail_report
      end

      def to_h
        {
          feasible: @feasible,
          recommended_order: recommended_order,
          total_bytes: total_bytes,
          tail: @selected ? @selected.tail_report.to_h : (best_effort&.tail_report&.to_h),
          must_open: @must_open_names,
          constraints: @constraints.map { |before_name, after_name| { before: before_name, after: after_name } },
          diagnosis: @diagnosis ? @diagnosis.to_h : nil,
          candidates: @evaluations.map { |evaluation| evaluation.to_h }
        }
      end

      def to_json(*args)
        JSON.generate(to_h, *args)
      end

      # Human-readable report showing the decision, the recommended (or best
      # effort) order with every member's real central-directory format and
      # key fields, the volume tail format and the rejection diagnosis.
      def render
        out = +""
        out << "ZipKit::OrderPlanner report\n"
        out << "===========================\n"

        if @feasible
          out << "Decision: FEASIBLE\n"
          out << "#{@evaluations.length} ordering(s) satisfy the before/after constraints; " \
                 "#{@must_open_names.length} legacy-required member(s) keep classic central directory fields.\n"
          out << "Selected order is the smallest archive by bytes; ties follow the original work order.\n\n"
          append_evaluation(out, @selected, heading: "Recommended member order")
        else
          out << "Decision: REJECTED\n"
          out << "No constraint-valid order keeps every legacy-required member on ordinary central directory fields.\n\n"
          if @diagnosis
            out << "Diagnosis: #{@diagnosis.summary}\n"
            append_diagnosis_details(out, @diagnosis)
            out << "\n"
          end
          if best_effort
            append_evaluation(out, best_effort, heading: "Best-effort constraint-valid order (legacy members marked ZIP64 are not openable)")
          end
        end

        out << "\nAll constraint-valid candidates, smallest first:\n"
        @evaluations.each_with_index do |evaluation, index|
          marker = if @selected && evaluation.equal?(@selected)
            " *WINNER"
          elsif !@feasible && evaluation.equal?(best_effort)
            " *BEST-EFFORT"
          else
            ""
          end
          legacy = @must_open_names.map do |name|
            report = evaluation.report_for(name)
            "#{name}=#{report.central_format}"
          end.join(", ")
          out << format("  %2d. %-40s total=%s B  tail=%s  legacy[%s]%s\n",
            index + 1,
            evaluation.order_names.join(" < "),
            human_bytes(evaluation.total_bytes),
            evaluation.tail_report.format,
            legacy.empty? ? "-" : legacy,
            marker)
        end

        out
      end

      private

      def append_evaluation(out, evaluation, heading:)
        out << "#{heading}:\n"
        out << "  Archive total (ZipKit byte accounting): #{human_bytes(evaluation.total_bytes)} bytes\n"
        out << "  Volume tail: #{evaluation.tail_report.label} " \
               "(format=#{evaluation.tail_report.format}, central directory offset=#{evaluation.tail_report.central_directory_offset}, " \
               "size=#{evaluation.tail_report.central_directory_size} B, entries=#{evaluation.tail_report.entry_count}, " \
               "tail bytes=#{evaluation.tail_report.tail_bytes})\n"
        out << "  Pos  Work#  Name                                      Method   Raw bytes        Packed bytes     Descriptor  Local offset      Central CD      CD bytes\n"
        evaluation.entry_reports.each do |report|
          out << format("  %3d  %5s  %-40s  %-8s %15s %15s  %-10s %15s  %-14s %5d\n",
            report.position,
            report.original_index.to_s,
            report.name.tr("\n", " ")[0, 40],
            report.member.method,
            human_bytes(report.uncompressed_size),
            human_bytes(report.compressed_size),
            report.descriptor_format,
            report.local_header_offset,
            report.central_format.to_s.upcase,
            report.central_header_bytes)
          if report.central_zip64
            extra = report.zip64_extra
            out << "           └─ central ZIP64 extra (tag 0x0001): version_needed=#{report.central_version_needed}, " \
                   "classic size/offset fields carry 0xFFFFFFFF sentinels and disk-start=0xFFFF; " \
                   "real offset=#{extra[:local_header_offset]}, packed=#{extra[:compressed_size]}, " \
                   "raw=#{extra[:uncompressed_size]}, zip64 disk=#{extra[:disk_start]}\n"
          end
        end
        out << "\n"
      end

      def append_diagnosis_details(out, diagnosis)
        details = diagnosis.details || {}
        case diagnosis.kind
        when :member_self_out_of_range
          (details[:self_overflow] || []).each do |item|
            out << "  - #{item[:name]} is itself out of ZIP32 range: uncompressed=#{human_bytes(item[:uncompressed_size])}, " \
                   "compressed=#{human_bytes(item[:compressed_size])} (limit #{human_bytes(OrderPlanner::UINT32_MAX)}); " \
                   "no ordering can make its central directory entry classic.\n"
          end
        when :predecessor_offset_overflow
          (details[:pushed] || []).each do |item|
            out << "  - #{item[:name]} is itself small (raw=#{human_bytes(item[:uncompressed_size])}, " \
                   "packed=#{human_bytes(item[:compressed_size])}), but its earliest possible local header offset is " \
                   "#{human_bytes(item[:earliest_offset])} B (limit #{human_bytes(item[:offset_limit])}, " \
                   "over by #{human_bytes(item[:excess_over_limit])} B).\n"
            out << "    Mandatory predecessors that must precede it:\n"
            (item[:mandatory_predecessors] || []).each do |pred|
              out << "      · #{pred[:name]}: footprint=#{human_bytes(pred[:footprint_bytes])} B" \
                     "#{pred[:own_zip64_sizes] ? ' (member itself requires ZIP64 sizes)' : ''}\n"
            end
          end
        when :constraint_cycle
          out << "  - Constraint cycle: #{(details[:cycle] || []).join(" -> ")}\n"
        end
      end

      def human_bytes(number)
        integer = number.to_i
        negative = integer.negative?
        digits = integer.abs.to_s.reverse.chars.each_slice(3).map(&:join).join(",").reverse
        "#{"-" if negative}#{digits}"
      end
    end

    # Runs the search with the given work-order members and constraints.
    #
    # @param members [Array<Hash, Member>] every member of the volume, in work
    #   order (the array order is the original work order used for tie-breaks)
    # @param constraints [Array<Hash, Array>] before/after ordering constraints.
    #   Hashes use `before:`/`after:` (or string keys); arrays are either
    #   `[earlier, later]` or `[earlier, relation, later]` with relation
    #   `:before`/`"before"`/`"<"`/`:<`/`"precedes"`.
    # @param must_open [Array<String, Member>] names of members the old
    #   terminal must be able to read with classic central directory fields.
    #   Members may also carry `must_open: true` in their definition.
    # @return [Result]
    def self.plan(members:, constraints: [], must_open: [])
      Planner.new(members, constraints, must_open).plan
    end

    # Evaluates one explicit order without searching. Useful for comparing two
    # placements (for example a small member before vs after a boundary-sized
    # image).
    #
    # @param order [Array<Hash, Member>] the candidate sequence
    # @return [Evaluation]
    def self.evaluate(order)
      members = order.each_with_index.map do |input, index|
        member = Member.from(input, index)
        member.original_index = index if member.original_index.nil?
        member
      end
      Evaluation.new(members)
    end

    # Parses the central directory and tail of a complete ZIP blob (real file
    # bytes, bodies included). Used to cross-check a small archive that was
    # actually written.
    #
    # @param blob [String] binary ZIP contents
    # @return [Hash] `{ tail: TailReport-like hash, entries: [central record hashes] }`
    def self.inspect_archive_blob(blob)
      data = blob.b
      tail_start = if data.byteslice(0, 4) == SIGNATURE_ZIP64_EOCD && data.index(SIGNATURE_ZIP64_EOCD) == 0
        0
      else
        data.index(SIGNATURE_ZIP64_EOCD) || data.rindex(SIGNATURE_EOCD)
      end
      tail_report = parse_tail_chunk(data.byteslice(tail_start..-1))

      cd_offset = tail_report.central_directory_offset
      reader = ByteReader.new(data, cd_offset)
      entries = tail_report.entry_count.times.map do
        record = parse_central_record_from_reader(reader)
        record
      end

      { tail: tail_report, entries: entries }
    end

    # @param path [String] path to a ZIP file on disk
    # @return [Hash] see {.inspect_archive_blob}
    def self.inspect_archive_file(path)
      inspect_archive_blob(File.binread(path))
    end

    # Parses one central directory record that is exactly the chunk written by
    # `ZipKit::ZipWriter#write_central_directory_file_header`.
    def self.parse_central_record(chunk)
      parse_central_record_from_reader(ByteReader.new(chunk))
    end

    # Parses one local file header chunk.
    def self.parse_local_record(chunk)
      reader = ByteReader.new(chunk)
      signature = reader.u32
      raise ArgumentError, "Not a local file header (signature=0x#{signature.to_s(16)})" unless signature == 0x04034b50

      version_needed = reader.u16
      gp_flags = reader.u16
      method = reader.u16
      dos_time = reader.u16
      dos_date = reader.u16
      crc32 = reader.u32
      compressed_size_raw = reader.u32
      uncompressed_size_raw = reader.u32
      name_len = reader.u16
      extra_len = reader.u16
      name = reader.take(name_len)
      extra = reader.take(extra_len)
      blocks = parse_extra_blocks(extra)
      zip64_block = blocks.find { |block| block[:tag] == ZIP64_EXTRA_TAG }
      zip64_extra = zip64_block ? parse_local_zip64_extra(zip64_block[:data]) : nil

      {
        signature: signature,
        version_needed: version_needed,
        gp_flags: gp_flags,
        method: method,
        dos_time: dos_time,
        dos_date: dos_date,
        crc32: crc32,
        compressed_size_raw: compressed_size_raw,
        uncompressed_size_raw: uncompressed_size_raw,
        name: name,
        extra: extra,
        extra_blocks: blocks,
        zip64_extra: zip64_extra
      }
    end

    # Parses one data descriptor chunk (with the common `0x08074b50` signature).
    def self.parse_descriptor_record(chunk)
      reader = ByteReader.new(chunk)
      signature = reader.u32
      raise ArgumentError, "Not a data descriptor (signature=0x#{signature.to_s(16)})" unless signature == 0x08074b50

      crc32 = reader.u32
      if chunk.bytesize == 16
        { signature: signature, crc32: crc32, compressed_size: reader.u32, uncompressed_size: reader.u32, zip64: false }
      elsif chunk.bytesize == 24
        { signature: signature, crc32: crc32, compressed_size: reader.u64, uncompressed_size: reader.u64, zip64: true }
      else
        raise ArgumentError, "Unrecognized data descriptor length #{chunk.bytesize}"
      end
    end

    # Parses the tail chunk written by
    # `ZipKit::ZipWriter#write_end_of_central_directory` (ZIP64 records followed
    # by the classic EOCD and comment).
    def self.parse_tail_chunk(chunk)
      reader = ByteReader.new(chunk)

      if chunk.start_with?(SIGNATURE_ZIP64_EOCD)
        signature = reader.u32
        raise ArgumentError, "Bad ZIP64 EOCD signature" unless signature == 0x06064b50

        reader.u64 # size of the ZIP64 EOCD record (44)
        version_made_by = reader.u16
        version_needed = reader.u16
        reader.u32 # number of this disk
        reader.u32 # disk with the central directory
        entries_on_disk = reader.u64
        entries_total = reader.u64
        central_directory_size = reader.u64
        central_directory_offset = reader.u64

        locator_signature = reader.u32
        raise ArgumentError, "Bad ZIP64 locator signature" unless locator_signature == 0x07064b50

        reader.u32 # disk with the ZIP64 EOCD
        zip64_eocd_offset = reader.u64
        reader.u32 # total number of disks

        eocd = read_classic_eocd(reader)
        TailReport.new(
          ZIP64_FORMAT,
          central_directory_offset,
          central_directory_size,
          entries_total,
          zip64_eocd_offset,
          eocd[:comment_len],
          chunk.bytesize
        )
      else
        eocd = read_classic_eocd(reader)
        TailReport.new(
          CLASSIC_FORMAT,
          eocd[:central_directory_offset_raw],
          eocd[:central_directory_size_raw],
          eocd[:entries_total],
          nil,
          eocd[:comment_len],
          chunk.bytesize
        )
      end
    end

    private

    def self.parse_central_record_from_reader(reader)
      signature = reader.u32
      raise ArgumentError, "Not a central directory record (signature=0x#{signature.to_s(16)})" unless signature == 0x02014b50

      version_made_by = reader.u16
      version_needed = reader.u16
      gp_flags = reader.u16
      method = reader.u16
      dos_time = reader.u16
      dos_date = reader.u16
      crc32 = reader.u32
      compressed_size_raw = reader.u32
      uncompressed_size_raw = reader.u32
      name_len = reader.u16
      extra_len = reader.u16
      comment_len = reader.u16
      disk_start_raw = reader.u16
      internal_attrs = reader.u16
      external_attrs = reader.u32
      local_offset_raw = reader.u32

      name = reader.take(name_len)
      extra = reader.take(extra_len)
      comment = reader.take(comment_len)

      blocks = parse_extra_blocks(extra)
      zip64_block = blocks.find { |block| block[:tag] == ZIP64_EXTRA_TAG }
      zip64_extra = zip64_block ? parse_central_zip64_extra(zip64_block[:data]) : nil

      {
        signature: signature,
        version_made_by: version_made_by,
        version_needed: version_needed,
        gp_flags: gp_flags,
        method: method,
        dos_time: dos_time,
        dos_date: dos_date,
        crc32: crc32,
        compressed_size_raw: compressed_size_raw,
        uncompressed_size_raw: uncompressed_size_raw,
        name_len: name_len,
        extra_len: extra_len,
        comment_len: comment_len,
        disk_start_raw: disk_start_raw,
        internal_attrs: internal_attrs,
        external_attrs: external_attrs,
        local_offset_raw: local_offset_raw,
        name: name,
        extra: extra,
        comment: comment,
        extra_blocks: blocks,
        zip64_extra: zip64_extra
      }
    end

    def self.read_classic_eocd(reader)
      signature = reader.u32
      raise ArgumentError, "Not an EOCD record (signature=0x#{signature.to_s(16)})" unless signature == 0x06054b50

      disk = reader.u16
      central_directory_disk = reader.u16
      entries_on_disk = reader.u16
      entries_total = reader.u16
      central_directory_size_raw = reader.u32
      central_directory_offset_raw = reader.u32
      comment_len = reader.u16
      comment = reader.take(comment_len)

      {
        disk: disk,
        central_directory_disk: central_directory_disk,
        entries_on_disk: entries_on_disk,
        entries_total: entries_total,
        central_directory_size_raw: central_directory_size_raw,
        central_directory_offset_raw: central_directory_offset_raw,
        comment_len: comment_len,
        comment: comment
      }
    end

    def self.parse_extra_blocks(extra)
      blocks = []
      reader = ByteReader.new(extra)
      while reader.pos < extra.bytesize
        tag = reader.u16
        size = reader.u16
        data = reader.take(size)
        blocks << { tag: tag, size: size, data: data }
      end
      blocks
    end

    def self.parse_central_zip64_extra(data)
      reader = ByteReader.new(data)
      uncompressed_size = reader.u64
      compressed_size = reader.u64
      local_header_offset = reader.u64
      disk_start = data.bytesize >= 28 ? reader.u32 : 0
      {
        uncompressed_size: uncompressed_size,
        compressed_size: compressed_size,
        local_header_offset: local_header_offset,
        disk_start: disk_start
      }
    end

    def self.parse_local_zip64_extra(data)
      reader = ByteReader.new(data)
      { uncompressed_size: reader.u64, compressed_size: reader.u64 }
    end

    # Minimal little-endian binary reader used by the record parsers.
    class ByteReader
      def initialize(data, position = 0)
        @data = data.b
        @position = position
      end

      attr_reader :position
      alias_method :pos, :position

      def u16
        read(2).unpack1("v")
      end

      def u32
        read(4).unpack1("V")
      end

      def u64
        read(8).unpack1("Q<")
      end

      def take(length)
        read(length)
      end

      private

      def read(length)
        slice = @data.byteslice(@position, length)
        if slice.nil? || slice.bytesize != length
          raise ArgumentError, "Truncated ZIP record at byte #{@position} (wanted #{length}, got #{slice&.bytesize || 0})"
        end
        @position += length
        slice
      end
    end

    # The search/diagnosis engine.
    class Planner
      def initialize(members, constraints, must_open)
        @members = members.each_with_index.map do |input, index|
          member = Member.from(input, index)
          member.original_index = index if member.original_index.nil?
          member
        end
        validate_unique_names!
        @constraints = normalize_constraints(constraints)
        @must_open_names = normalize_must_open(must_open)
        validate_referenced_names!
      end

      def plan
        valid_orders = @members.permutation.to_a.select { |order| satisfies_constraints?(order) }
        evaluations = valid_orders.map { |order| Evaluation.new(order) }
        ranked = evaluations.sort_by { |evaluation| [evaluation.total_bytes, evaluation.rank_key] }

        eligible = ranked.select do |evaluation|
          @must_open_names.all? { |name| evaluation.report_for(name).classic_central? }
        end

        if eligible.any?
          selected = eligible.first
          return Result.new(
            feasible: true,
            selected: selected,
            evaluations: ranked,
            members: @members,
            constraints: @constraints,
            must_open_names: @must_open_names,
            diagnosis: nil
          )
        end

        diagnosis = build_diagnosis(ranked)
        Result.new(
          feasible: false,
          selected: nil,
          evaluations: ranked,
          members: @members,
          constraints: @constraints,
          must_open_names: @must_open_names,
          diagnosis: diagnosis
        )
      end

      private

      def validate_unique_names!
        names = @members.map(&:name)
        duplicates = names.group_by { |name| name }.select { |_name, list| list.length > 1 }
        return if duplicates.empty?

        raise ArgumentError, "Duplicate member names are not allowed in one plan: #{duplicates.keys.join(", ")}"
      end

      def validate_referenced_names!
        known = @members.map(&:name).to_set
        (@constraints.flatten + @must_open_names).each do |name|
          next if known.include?(name)

          raise ArgumentError, "Constraint/must_open references unknown member #{name.inspect}"
        end
      end

      def normalize_constraints(constraints)
        constraints.map do |constraint|
          before_name, after_name = normalize_one_constraint(constraint)
          if before_name == after_name
            raise ArgumentError, "A before/after constraint cannot reference the same member twice: #{before_name.inspect}"
          end

          [before_name, after_name]
        end
      end

      def normalize_one_constraint(constraint)
        case constraint
        when Hash
          before = Member.fetch_key(constraint, :before, :earlier, :predecessor, :first)
          after = Member.fetch_key(constraint, :after, :later, :successor, :second)
          raise ArgumentError, "Constraint hash must have :before and :after: #{constraint.inspect}" if before.nil? || after.nil?

          [before.to_s, after.to_s]
        when Array
          if constraint.length == 2
            [constraint[0].to_s, constraint[1].to_s]
          elsif constraint.length == 3
            parse_three_part_constraint(constraint)
          else
            raise ArgumentError, "Constraint must be a [before, after] pair or a three-part ordering: #{constraint.inspect}"
          end
        else
          raise ArgumentError, "Unrecognized constraint #{constraint.inspect}"
        end
      end

      # Accepts both `[earlier, relation, later]` and `[earlier, later,
      # relation]` spellings, with `before`/`<`/`precedes` (and the inverse
      # `after`/`>`/`follows`) relations.
      def parse_three_part_constraint(parts)
        first, second, third = parts
        if relation_token?(second)
          direction = relation_direction(second)
          earlier, later = first, third
        elsif relation_token?(third)
          direction = relation_direction(third)
          earlier, later = first, second
        else
          raise ArgumentError, "Three-part constraint needs a before/after relation token: #{parts.inspect}"
        end

        if direction == :reverse
          [later.to_s, earlier.to_s]
        else
          [earlier.to_s, later.to_s]
        end
      end

      def relation_token?(value)
        %i[before after precedes follows < >].include?(value) ||
          %w[before after precedes follows < >].include?(value.to_s)
      end

      def relation_direction(value)
        token = value.is_a?(Symbol) ? value.to_s : value.to_s
        %w[after > follows].include?(token) ? :reverse : :forward
      end

      def normalize_must_open(must_open)
        flagged = @members.select(&:must_open).map(&:name)
        listed = Array(must_open).map do |entry|
          entry.is_a?(Member) ? entry.name : entry.to_s
        end
        (flagged + listed).uniq
      end

      def satisfies_constraints?(order)
        positions = {}
        order.each_with_index { |member, index| positions[member.name] = index }
        @constraints.all? { |before_name, after_name| positions[before_name] < positions[after_name] }
      end

      def member_by_name(name)
        @members.find { |member| member.name == name }
      end

      def must_open_members
        @must_open_names.map { |name| member_by_name(name) }
      end

      # All members which must (transitively) appear before `name` in every
      # constraint-valid order.
      def transitive_predecessors(name)
        predecessors = {}
        queue = @constraints.select { |_before, after| after == name }.map(&:first)
        until queue.empty?
          current = queue.shift
          next if predecessors[current]

          predecessors[current] = true
          @constraints.each do |before_name, after_name|
            queue << before_name if after_name == current && !predecessors[before_name]
          end
        end
        predecessors.keys
      end

      def find_constraint_cycle
        graph = Hash.new { |hash, key| hash[key] = [] }
        @constraints.each { |before_name, after_name| graph[before_name] << after_name }

        visited = {}
        stack = []
        dfs = lambda do |node|
          visited[node] = :active
          stack << node
          graph[node].each do |neighbor|
            if visited[neighbor] == :active
              cycle_start = stack.index(neighbor)
              return stack[cycle_start..] + [neighbor]
            end
            return dfs.call(neighbor) if visited[neighbor].nil?
          end
          stack.pop
          visited[node] = :done
          nil
        end

        @members.each do |member|
          next unless visited[member.name].nil?

          cycle = dfs.call(member.name)
          return cycle if cycle
        end
        nil
      end

      def build_diagnosis(ranked)
        if ranked.empty?
          cycle = find_constraint_cycle || []
          return Diagnosis.new(
            kind: :constraint_cycle,
            summary: "The before/after constraints are cyclic (or otherwise admit no order), so no volume can be packed.",
            details: { cycle: cycle }
          )
        end

        footprints = ranked.first.entry_reports.each_with_object({}) do |report, hash|
          hash[report.name] = report.local_section_bytes
        end

        self_overflow = must_open_members.select do |member|
          member.uncompressed_size > UINT32_MAX || member.compressed_size > UINT32_MAX
        end

        pushed = must_open_members.reject { |member| self_overflow.include?(member) }.filter_map do |member|
          ancestors = transitive_predecessors(member.name)
          earliest_offset = ancestors.sum { |name| footprints[name] || 0 }
          next nil unless earliest_offset > UINT32_MAX

          {
            name: member.name,
            uncompressed_size: member.uncompressed_size,
            compressed_size: member.compressed_size,
            earliest_offset: earliest_offset,
            offset_limit: UINT32_MAX,
            excess_over_limit: earliest_offset - UINT32_MAX,
            mandatory_predecessors: ancestors.map do |name|
              predecessor = member_by_name(name)
              {
                name: name,
                footprint_bytes: footprints[name] || 0,
                own_zip64_sizes: predecessor &&
                  (predecessor.uncompressed_size > UINT32_MAX || predecessor.compressed_size > UINT32_MAX)
              }
            end
          }
        end

        if self_overflow.any?
          return Diagnosis.new(
            kind: :member_self_out_of_range,
            summary: "A legacy-required member itself exceeds the ZIP32 size range, so its central directory " \
                     "entry must use ZIP64 in every order.",
            details: {
              self_overflow: self_overflow.map do |member|
                {
                  name: member.name,
                  uncompressed_size: member.uncompressed_size,
                  compressed_size: member.compressed_size
                }
              end,
              pushed: pushed
            }
          )
        end

        if pushed.any?
          names = pushed.map { |item| item[:name] }.join(", ")
          return Diagnosis.new(
            kind: :predecessor_offset_overflow,
            summary: "Legacy-required member(s) #{names} are small themselves, but members that must precede " \
                     "them push their local header offset past 0xFFFFFFFF, forcing ZIP64 central directory entries.",
            details: { pushed: pushed }
          )
        end

        best = ranked.first
        failing = @must_open_names.map do |name|
          report = best.report_for(name)
          { name: name, central_format: report.central_format, local_header_offset: report.local_header_offset }
        end
        Diagnosis.new(
          kind: :legacy_entry_requires_zip64,
          summary: "Every constraint-valid order leaves at least one legacy-required member with a ZIP64 central directory entry.",
          details: { failing: failing }
        )
      end
    end

    # Carries a rejection explanation produced by {Planner}.
    Diagnosis = Struct.new(:kind, :summary, :details) do
      def to_h
        { kind: kind, summary: summary, details: details }
      end
    end

    private_constant :Planner, :ByteReader
  end
end
