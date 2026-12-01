# frozen_string_literal: true

# CSV::Ledger models the continuous UTF-16LE CSV volume used by the
# debt-collection workflow:
#
# * The volume file starts with exactly one UTF-16LE BOM (FF FE) followed by
#   the single header row; every appended fragment is BOM-less data rows.
# * Converter fills the running 流水 (sequence number) from the sealed
#   volume's actual data-row count. It is a pure mapping of original fields
#   plus the write number to one CSV row, and rejects strings that cannot be
#   encoded (BadStringError) before any body is produced.
# * A Correction is one whole document identified by its original number
#   (原件号). Its rows are encoded together; only a fully prepared correction
#   can be staged and published.
# * Store is the local double of the publishing service. stage stores a
#   mergeable continuous body (with injectable half-write failures); publish
#   attaches it only when the base sealed version is still current
#   (compare-and-swap, VersionConflict), then writes an immutable sealed
#   snapshot under seals/ and returns the actually appended serial range.
#   Re-sending the same original number replays the stored receipt without
#   appending again; a reply can be dropped after commit (ResponseLost).
# * Console reads only sealed snapshots, so staging fragments and unfinished
#   writes can never appear as business rows or as an older/newer reader
#   version. Writer drives prepare/stage/publish and the accept-latest rebase.
#
# The historical single-writer row-by-row CSV API (CSV.open + CSV#<<) is
# untouched and still works; see test/csv/ledger/test_ledger.rb and the
# executable end-to-end script bin/gsb_ledger_acceptance.rb.

require "digest"
require "fileutils"

class CSV
  module Ledger
    BOM_BYTES = [0xFF, 0xFE].pack("C2").freeze
    ENCODING = "UTF-16LE"
    ROW_SEPARATOR = "\r\n"
    SEAL_PREFIX = "v"

    class Error < StandardError; end

    class BadStringError < Error
      attr_reader :row_index

      def initialize(message, row_index: nil)
        super(message)
        @row_index = row_index
      end
    end

    class VersionConflict < Error
      attr_reader :expected_version, :actual_version

      def initialize(expected:, actual:)
        @expected_version = expected
        @actual_version = actual
        super("sealed version conflict: expected #{expected}, current is #{actual}")
      end
    end

    class MissingVersion < Error
      def initialize(version)
        super("no sealed version #{version}")
      end
    end

    class StageWriteError < Error
      attr_reader :token, :partial_path, :bytes_written, :total_bytes

      def initialize(message, token:, partial_path:, bytes_written:, total_bytes:)
        super(message)
        @token = token
        @partial_path = partial_path
        @bytes_written = bytes_written
        @total_bytes = total_bytes
      end
    end

    class ResponseLost < Error
      attr_reader :receipt

      def initialize(receipt)
        @receipt = receipt
        super("publish reply lost for original document #{receipt.original_no}")
      end
    end

    def self.binary(string)
      string.dup.force_encoding(Encoding::ASCII_8BIT)
    end

    def self.encode_text(text)
      text.encode(ENCODING)
    rescue EncodingError => error
      raise BadStringError,
            "string cannot be encoded as #{ENCODING}: #{error.message}"
    end

    def self.encode_csv_row(row, row_sep: ROW_SEPARATOR)
      line = CSV.generate_line(row, row_sep: row_sep)
      binary(encode_text(line))
    end

    def self.parse_volume_bytes(bytes)
      raw = binary(bytes)
      if raw.start_with?(BOM_BYTES)
        raw = raw.byteslice(2..)
      end
      text = raw.force_encoding(ENCODING).encode(Encoding::UTF_8)
      CSV.parse(text, row_sep: :auto)
    rescue EncodingError => error
      raise Error, "volume is not complete #{ENCODING} CSV: #{error.message}"
    end

    def self.read_volume_bytes(bytes)
      parsed = parse_volume_bytes(bytes)
      header = parsed.first || []
      data_rows = parsed[1..] || []
      [header, data_rows]
    end

    def self.read_volume_file(path)
      read_volume_bytes(File.binread(path))
    end

    def self.bom_marker_count(bytes)
      binary(bytes).bytes.each_cons(2).count { |first, second| first == 0xFF && second == 0xFE }
    end

    Correction = Struct.new(:original_no, :records, keyword_init: true)

    PreparedCorrection = Struct.new(
      :original_no, :base_version, :base_data_count, :first_serial,
      :last_serial, :row_count, :body_bytes, keyword_init: true
    )

    Seal = Struct.new(
      :version, :original_no, :data_row_count, :snapshot_path,
      :digest, :sealed_at, keyword_init: true
    )

    Receipt = Struct.new(
      :original_no, :version, :base_version, :first_serial, :last_serial,
      :row_count, :appended_bytes, :digest, keyword_init: true
    ) do
      def range
        first_serial..last_serial
      end

      def range_label
        "#{first_serial}-#{last_serial}"
      end
    end

    Snapshot = Struct.new(:version, :path, :header, :rows, keyword_init: true)

    class Converter
      attr_reader :serial_column, :row_sep

      def initialize(serial_column: 0, row_sep: Ledger::ROW_SEPARATOR, &row_hook)
        @serial_column = serial_column
        @row_sep = row_sep
        @row_hook = row_hook
      end

      def build_row(original_fields, serial)
        row = original_fields.dup
        row.insert(@serial_column, serial)
        row
      end

      def encode_row(row, row_index: nil)
        encoded = Ledger.encode_csv_row(row, row_sep: @row_sep)
        @row_hook&.call(row_index, row, encoded)
        encoded
      rescue BadStringError => error
        raise BadStringError.new(error.message, row_index: row_index) if row_index
        raise
      end

      def prepare(original_no, records, base_data_count)
        first_serial = base_data_count + 1
        chunks = []
        records.each_with_index do |original_fields, index|
          serial = first_serial + index
          row = build_row(original_fields, serial)
          chunks << encode_row(row, row_index: index)
        end
        body_bytes = Ledger.binary(chunks.join)
        PreparedCorrection.new(
          original_no: original_no,
          base_version: nil,
          base_data_count: base_data_count,
          first_serial: first_serial,
          last_serial: first_serial + records.size - 1,
          row_count: records.size,
          body_bytes: body_bytes
        )
      end
    end

    class StageFault
      attr_reader :fraction, :original_no

      def initialize(fraction: 0.5, original_no: nil)
        @fraction = fraction
        @original_no = original_no
      end

      def applies?(candidate_original_no)
        @original_no.nil? || @original_no == candidate_original_no
      end
    end

    class Store
      attr_reader :root, :volume_path, :seals_dir, :staging_dir

      def initialize(root = nil, stage_fault: nil)
        @root = root || Dir.mktmpdir("gsb-ledger-")
        FileUtils.mkdir_p(@root)
        @volume_path = File.join(@root, "volume.csv")
        @seals_dir = File.join(@root, "seals")
        @staging_dir = File.join(@root, "staging")
        FileUtils.mkdir_p(@seals_dir)
        FileUtils.mkdir_p(@staging_dir)
        @stage_fault = stage_fault
        @mutex = Mutex.new
        @version = 0
        @stage_counter = 0
        @seals = {}
        @receipts = {}
        @stages = {}
        @dropped_replies = []
      end

      def current_version
        @mutex.synchronize { @version }
      end

      def current_seal
        @mutex.synchronize { @seals[@version] }
      end

      def seal(version)
        @mutex.synchronize { @seals[version] || raise(MissingVersion.new(version)) }
      end

      def sealed_versions
        @mutex.synchronize { @seals.values.sort_by(&:version) }
      end

      def receipt_for(original_no)
        @mutex.synchronize { @receipts[original_no] }
      end

      def committed?(original_no)
        @mutex.synchronize { @receipts.key?(original_no) }
      end

      def drop_reply_once(original_no)
        @mutex.synchronize { @dropped_replies << original_no unless @dropped_replies.include?(original_no) }
      end

      def partial_fragments
        Dir.glob(File.join(@staging_dir, "*.partial")).sort
      end

      def staged_bodies
        Dir.glob(File.join(@staging_dir, "*.body")).sort
      end

      def volume_bytes
        File.binread(@volume_path)
      rescue Errno::ENOENT
        ""
      end

      def bootstrap!(header, initial_records, original_no: "ORIG-INIT", converter: Converter.new)
        prepared = converter.prepare(original_no, initial_records, 0)
        header_bytes = Ledger.encode_csv_row(header)
        volume_bytes = Ledger::BOM_BYTES + header_bytes + prepared.body_bytes
        File.binwrite(@volume_path, volume_bytes)
        seal = write_seal_locked(version: 1, original_no: original_no, data_row_count: prepared.row_count)
        @version = 1
        receipt = Receipt.new(
          original_no: original_no,
          version: 1,
          base_version: 0,
          first_serial: prepared.first_serial,
          last_serial: prepared.last_serial,
          row_count: prepared.row_count,
          appended_bytes: prepared.body_bytes.bytesize,
          digest: seal.digest
        )
        @receipts[original_no] = receipt
        receipt
      end

      def stage(original_no, body_bytes)
        token = next_stage_token
        safe_name = original_no.to_s.gsub(/[^A-Za-z0-9._-]/, "_")
        body_path = File.join(@staging_dir, "#{token}-#{safe_name}.body")

        if @stage_fault&.applies?(original_no)
          total = body_bytes.bytesize
          prefix_length = (total * @stage_fault.fraction).floor.clamp(1, total - 1)
          partial_path = File.join(@staging_dir, "#{token}-#{safe_name}.partial")
          File.binwrite(partial_path, Ledger.binary(body_bytes).byteslice(0, prefix_length))
          raise StageWriteError.new(
            "staging write stopped halfway for #{original_no}",
            token: token,
            partial_path: partial_path,
            bytes_written: prefix_length,
            total_bytes: total
          )
        end

        File.binwrite(body_path, Ledger.binary(body_bytes))
        @stages[token] = { path: body_path, original_no: original_no }
        token
      end

      def publish(original_no:, base_version:, body_bytes: nil, stage_token: nil)
        body = resolve_body(body_bytes, stage_token)
        @mutex.synchronize do
          if (existing = @receipts[original_no])
            return existing
          end

          if base_version != @version
            raise VersionConflict.new(expected: base_version, actual: @version)
          end

          before_count = @seals[@version]&.data_row_count || 0
          File.open(@volume_path, "ab") do |io|
            io.write(body)
          end

          volume_bytes = File.binread(@volume_path)
          _header, data_rows = Ledger.read_volume_bytes(volume_bytes)
          after_count = data_rows.size
          new_version = @version + 1

          seal = write_seal_locked(
            version: new_version,
            original_no: original_no,
            data_row_count: after_count,
            volume_bytes: volume_bytes
          )
          @version = new_version

          receipt = Receipt.new(
            original_no: original_no,
            version: new_version,
            base_version: base_version,
            first_serial: before_count + 1,
            last_serial: after_count,
            row_count: after_count - before_count,
            appended_bytes: body.bytesize,
            digest: seal.digest
          )
          @receipts[original_no] = receipt

          if @dropped_replies.delete(original_no)
            raise ResponseLost.new(receipt)
          end

          receipt
        end
      end

      private

      def next_stage_token
        @stage_counter += 1
        format("stage-%04d", @stage_counter)
      end

      def resolve_body(body_bytes, stage_token)
        if stage_token
          staged = @stages[stage_token] or raise Error, "unknown staging token #{stage_token}"
          Ledger.binary(File.binread(staged[:path]))
        elsif body_bytes
          Ledger.binary(body_bytes)
        else
          raise Error, "publish requires body_bytes or stage_token"
        end
      end

      def seal_path(version)
        File.join(@seals_dir, format("#{SEAL_PREFIX}%04d.csv", version))
      end

      def write_seal_locked(version:, original_no:, data_row_count:, volume_bytes: nil)
        volume_bytes ||= File.binread(@volume_path)
        path = seal_path(version)
        File.binwrite(path, volume_bytes)
        seal = Seal.new(
          version: version,
          original_no: original_no,
          data_row_count: data_row_count,
          snapshot_path: path,
          digest: Digest::SHA256.hexdigest(volume_bytes),
          sealed_at: Time.now.utc
        )
        @seals[version] = seal
        seal
      end
    end

    class Console
      def initialize(root)
        @root = File.expand_path(root)
        @seals_dir = File.join(@root, "seals")
      end

      def versions
        return [] unless Dir.exist?(@seals_dir)

        Dir.glob(File.join(@seals_dir, "#{SEAL_PREFIX}*.csv")).filter_map do |path|
          match = /\A#{SEAL_PREFIX}(\d+)\.csv\z/.match(File.basename(path))
          match[1].to_i if match
        end.sort
      end

      def open(version: nil)
        chosen = version || versions.max
        raise MissingVersion.new(version) if chosen.nil?

        path = File.join(@seals_dir, format("#{SEAL_PREFIX}%04d.csv", chosen))
        raise MissingVersion.new(chosen) unless File.file?(path)

        header, rows = Ledger.read_volume_file(path)
        Snapshot.new(version: chosen, path: path, header: header, rows: rows)
      end

      def latest
        open(version: versions.max)
      end
    end

    class Writer
      attr_reader :name, :store, :converter

      def initialize(name, store, converter: Converter.new)
        @name = name
        @store = store
        @converter = converter
      end

      def prepare(correction, base: nil)
        seal = base || @store.current_seal
        prepared = @converter.prepare(
          correction.original_no,
          correction.records,
          seal.data_row_count
        )
        prepared.base_version = seal.version
        prepared
      end

      def stage_and_publish(prepared)
        token = @store.stage(prepared.original_no, prepared.body_bytes)
        @store.publish(
          original_no: prepared.original_no,
          base_version: prepared.base_version,
          stage_token: token
        )
      end

      def publish_prepared(prepared)
        @store.publish(
          original_no: prepared.original_no,
          base_version: prepared.base_version,
          body_bytes: prepared.body_bytes
        )
      end

      def accept_latest(correction, stale_prepared)
        begin
          receipt = stage_and_publish(stale_prepared)
          [receipt, false, stale_prepared]
        rescue VersionConflict
          rebased = prepare(correction)
          receipt = stage_and_publish(rebased)
          [receipt, true, rebased]
        end
      end

      def resend(prepared)
        publish_prepared(prepared)
      end
    end
  end
end
