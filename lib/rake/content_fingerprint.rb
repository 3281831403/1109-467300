# frozen_string_literal: true

require "digest"
require_relative "csv_reader"

module Rake
  # Content fingerprints for named-column projections of CSV source
  # tables.
  #
  # A work order declares the exact named columns it reads (for example
  # +%w[票号 箱数]+).  The fingerprint is computed over the projected
  # cells in the original row order, with every repeated occurrence kept.
  # Changes to columns the work order does not read, reordering that does
  # not touch the projection, and bare file mtime changes never affect the
  # fingerprint.
  module ContentFingerprint
    # Result of a column projection.
    Result = Struct.new(:digest, :columns, :row_count, :rows, keyword_init: true)

    module_function

    # Project +columns+ (named headers) from CSV at +path+ and return a
    # {Result}.  Raises ArgumentError when a declared column is absent from
    # the header row.
    def for_columns(path, columns)
      columns = Array(columns).map(&:to_s)
      records = CsvReader.read(path)
      headers = records.first || []
      data_rows = records[1..] || []

      missing = columns - headers
      unless missing.empty?
        raise ArgumentError,
              "CSV source #{path} is missing declared column(s) #{missing.inspect}; " \
              "actual headers: #{headers.inspect}"
      end

      indexes = columns.map { |column| headers.index(column) }
      rows = data_rows.map { |record| indexes.map { |index| record[index].to_s } }

      Result.new(
        digest: digest_projection(columns, rows),
        columns: columns,
        row_count: rows.size,
        rows: rows
      )
    end

    # SHA-256 digest of a file's current bytes, prefixed with +sha256:+.
    def digest_file(path)
      "sha256:#{Digest::SHA256.file(path).hexdigest}"
    end

    # Deterministic, length-framed digest of the ordered projection.
    # Length framing keeps the encoding unambiguous even when cells contain
    # separators, and the row/column counts make every occurrence count.
    def digest_projection(columns, rows)
      buffer = +"RCV1"
      append_uint32(buffer, columns.size)
      columns.each { |column| append_bytes(buffer, column) }
      append_uint32(buffer, rows.size)
      rows.each do |row|
        append_uint32(buffer, row.size)
        row.each { |cell| append_bytes(buffer, cell) }
      end
      "sha256:#{Digest::SHA256.hexdigest(buffer.b)}"
    end

    def append_uint32(buffer, value)
      buffer << [value].pack("N")
    end

    def append_bytes(buffer, value)
      binary = value.to_s.b
      append_uint32(buffer, binary.bytesize)
      buffer << binary
    end
    private_class_method :append_uint32, :append_bytes
  end
end
