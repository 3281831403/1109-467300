# frozen_string_literal: true

require "forwardable"

class CSV
  # A +LotAnnotation+ is one physical line of the fixed lot-annotation
  # dialect: a line that is outside any CSV record and whose entire content
  # (excluding its line ending) is exactly <tt># lot=<i>number</i></tt>.
  #
  # The annotation is a \String equal to its lot number, so it can be used
  # directly where the lot value is expected; its position in the original
  # source is available as byte offsets.
  class LotAnnotation < String
    attr_reader :value, :byte_start, :byte_end, :line, :raw, :index

    def initialize(value:, byte_start:, byte_end:, line:, raw:, index:)
      super(value)
      @value = value
      @byte_start = byte_start
      @byte_end = byte_end
      @line = line
      @raw = raw
      @index = index
      @records = []
    end

    # The half-open byte interval <tt>[byte_start, byte_end)</tt>
    # occupied by the annotation line in the original source, including
    # its line ending (for example a two-byte CRLF ending).
    def byte_range
      [@byte_start, @byte_end]
    end
    alias_method :span, :byte_range
    alias_method :start_byte, :byte_start
    alias_method :end_byte, :byte_end
    alias_method :start_offset, :byte_start
    alias_method :end_offset, :byte_end

    # The business records whose current lot was this annotation.
    # Consecutive annotations with no record between them leave the earlier
    # annotation with an empty list (it was superseded before any record).
    def records
      @records
    end

    # The single record carried by this lot, or +nil+ when the annotation
    # did not produce any business record.
    def record
      @records.first
    end

    # Returns +true+ if at least one business record is attributed to this
    # annotation.
    def produced_record?
      !@records.empty?
    end

    def to_h
      {
        index: @index,
        value: @value,
        line: @line,
        byte_start: @byte_start,
        byte_end: @byte_end,
      }
    end

    def inspect
      "#<CSV::LotAnnotation #{@value.inspect} " \
        "line=#{@line} byte_range=#{byte_range.inspect}>"
    end
  end

  # A +LotRecord+ pairs one parsed CSV record (the same row the field
  # converters saw) with the lot that was current when the record started.
  #
  # When the source segment began before any <tt># lot=</tt> annotation,
  # +lot+ is +nil+ and +labeled?+ returns +false+, making the not-yet-labeled
  # state explicit.
  class LotRecord
    extend Forwardable

    attr_reader :row, :lot, :byte_start, :byte_end, :line,
                :converter_line, :index, :raw

    def initialize(index:, row:, lot:, byte_start:, byte_end:, line:,
                   converter_line:, raw:)
      @index = index
      @row = row
      @lot = lot
      @byte_start = byte_start
      @byte_end = byte_end
      @line = line
      @converter_line = converter_line
      @raw = raw
    end

    # The half-open byte interval <tt>[byte_start, byte_end)</tt> covered by
    # the record in the original source. For a record with embedded line
    # breaks (such as a three-line quoted remark) the interval spans every
    # physical line of the record.
    def byte_range
      [@byte_start, @byte_end]
    end
    alias_method :span, :byte_range
    alias_method :start_byte, :byte_start
    alias_method :end_byte, :byte_end
    alias_method :start_offset, :byte_start
    alias_method :end_offset, :byte_end

    # Returns +true+ when a lot annotation preceded this record.
    def labeled?
      !@lot.nil?
    end

    # The lot number string, or +nil+ when the record was not yet labeled.
    def lot_value
      @lot&.value
    end

    # The parsed fields of the record (an \Array for ordinary parsing,
    # or the field array of a CSV::Row when headers are used).
    def fields
      case @row
      when Array then @row
      else @row.fields
      end
    end

    def_delegators :@row, :[], :each, :each_with_index, :length, :size, :to_a

    def to_h
      {
        index: @index,
        row: @row,
        lot: @lot&.value,
        labeled: labeled?,
        line: @line,
        converter_line: @converter_line,
        byte_start: @byte_start,
        byte_end: @byte_end,
      }
    end

    def inspect
      lot_description = @lot ? @lot.value.inspect : "unlabeled"
      "#<CSV::LotRecord #{@row.inspect} lot=#{lot_description} " \
        "line=#{@line} byte_range=#{byte_range.inspect}>"
    end
  end

  # A +LotLedger+ is the result of reading a CSV scroll that contains
  # <tt># lot=</tt> annotations. It keeps the annotations and the business
  # records in source order and supports looking either kind of entry up by
  # its original byte position.
  #
  # The ledger is populated while CSV parses; +CSV.parse_lots+ returns a
  # complete ledger after reading the whole source.
  class LotLedger
    include Enumerable

    # The fixed annotation marker and the exact whole-line grammar.
    LOT_LINE_PREFIX = "# lot="
    LOT_LINE_PATTERN = /\A# lot=(?<value>.*)\z/

    attr_reader :annotations, :records, :source

    def initialize(source = nil)
      @source = source
      @annotations = []
      @records = []
      @current_lot = nil
      @line_starts_cache = nil
      @line_starts_source = nil
    end

    # Reads +data+ (a \String or an \IO-like object that may deliver only a
    # few bytes per call) into one contiguous source \String. The caller
    # never has to prepare a copy with annotation lines removed.
    def self.read_source(data)
      return data.dup if data.is_a?(String)

      if data.respond_to?(:read)
        chunks = []
        while (chunk = data.read(4096))
          break if chunk.empty?
          chunks << chunk
        end
        return chunks.join
      end

      if data.respond_to?(:gets)
        chunks = []
        while (chunk = data.gets)
          break if chunk.nil? || chunk.empty?
          chunks << chunk
        end
        return chunks.join
      end

      raise ArgumentError,
            "Cannot read lot source from #{data.inspect}: " \
              "expected a String or an IO-like object"
    end

    # Parses +data+ with the fixed lot dialect and returns the complete
    # ledger. All standard CSV parsing options (notably +converters+,
    # +headers+, +row_sep+ and +encoding+) are forwarded.
    def self.parse(data, **options)
      CSV.parse_lots(data, **options)
    end

    # Attaches lot metadata accessors to a yielded row (an \Array or a
    # CSV::Row) so block readers can reach its lot and byte interval
    # directly; the ledger remains the authoritative index.
    def self.decorate_row(row, lot_record)
      singleton_class = class << row; self; end
      singleton_class.define_method(:lot_record) { lot_record }
      singleton_class.define_method(:lot) { lot_record.lot }
      singleton_class.define_method(:lot_labeled?) { lot_record.labeled? }
      singleton_class.define_method(:lot_byte_range) { lot_record.byte_range }
      row
    end

    # Returns the lot value when +line+ is a standalone annotation physical
    # line; otherwise +nil+. Line endings (CRLF, LF or CR) are removed before
    # the exact whole-line grammar is checked, so a <tt># lot=B</tt> line
    # embedded inside a quoted record never reaches this as an annotation.
    def lot_value_for_line(line)
      content = line.to_s
      content = content.delete_suffix("\r\n")
      content = content.delete_suffix("\n")
      content = content.delete_suffix("\r")
      match = LOT_LINE_PATTERN.match(content)
      match ? match[:value] : nil
    end

    def add_annotation(value:, byte_start:, byte_end:, raw:, source: nil)
      source ||= @source
      @source ||= source
      line = physical_line_number(source, byte_start)
      annotation = LotAnnotation.new(
        index: @annotations.size,
        value: value,
        byte_start: byte_start,
        byte_end: byte_end,
        line: line,
        raw: raw,
      )
      @annotations << annotation
      @current_lot = annotation
      annotation
    end

    def add_record(row:, converter_lineno:, byte_start:, byte_end:, source: nil)
      source ||= @source
      @source ||= source
      line = physical_line_number(source, byte_start)
      raw = source ? source.byteslice(byte_start, byte_end - byte_start) : nil
      record = LotRecord.new(
        index: @records.size,
        row: row,
        lot: @current_lot,
        byte_start: byte_start,
        byte_end: byte_end,
        line: line,
        converter_line: converter_lineno,
        raw: raw,
      )
      @records << record
      @current_lot.records << record if @current_lot
      record
    end

    # Yields each business LotRecord in source order.
    def each(&block)
      return enum_for(__method__) unless block_given?
      @records.each(&block)
    end

    # Yields each LotAnnotation in source order.
    def each_annotation(&block)
      return enum_for(__method__) unless block_given?
      @annotations.each(&block)
    end

    # The annotation objects in source order (each is also its lot string).
    def lots
      @annotations
    end

    # The plain lot-number strings in source order.
    def lot_values
      @annotations.map(&:value)
    end

    # Records read before the first annotation, whose lot is not yet labeled.
    def unlabeled_records
      @records.reject(&:labeled?)
    end

    # Returns the annotation whose byte interval contains +offset+, or +nil+.
    def annotation_at(offset)
      @annotations.find do |annotation|
        annotation.byte_start <= offset && offset < annotation.byte_end
      end
    end
    alias_method :lot_at, :annotation_at
    alias_method :lot_line_at, :annotation_at

    # Returns the record whose byte interval contains +offset+, or +nil+.
    def record_at(offset)
      @records.find do |record|
        record.byte_start <= offset && offset < record.byte_end
      end
    end

    # Returns the record or annotation covering the original byte +offset+.
    # Annotation lines and record spans are disjoint, so the kind of entry is
    # unambiguous.
    def entry_at(offset)
      record_at(offset) || annotation_at(offset)
    end
    alias_method :at_position, :entry_at
    alias_method :at, :entry_at

    # Returns the annotation that starts exactly at +offset+.
    def annotation_starting_at(offset)
      @annotations.find { |annotation| annotation.byte_start == offset }
    end

    # Returns the record that starts exactly at +offset+.
    def record_starting_at(offset)
      @records.find { |record| record.byte_start == offset }
    end

    # The original source bytes covered by a record or annotation, or by an
    # explicit half-open +range+.
    def source_slice(range)
      return nil unless @source
      @source.byteslice(range.first, range.last - range.first)
    end

    # All entries (records and annotations) interleaved in source order.
    def entries
      (@records + @annotations).sort_by(&:byte_start)
    end

    private

    def physical_line_number(source, offset)
      return 1 unless source
      starts = line_starts(source)
      low = 0
      high = starts.size
      while low < high
        middle = (low + high) / 2
        if starts[middle] <= offset
          low = middle + 1
        else
          high = middle
        end
      end
      low
    end

    # Byte offsets of the first byte of every physical line, splitting on
    # CRLF, LF and CR. Scanner positions are byte offsets, so the index is
    # built from raw bytes rather than character indices.
    def line_starts(source)
      if @line_starts_cache && @line_starts_source.equal?(source)
        return @line_starts_cache
      end

      bytes = source.bytes
      starts = [0]
      index = 0
      while index < bytes.size
        byte = bytes[index]
        if byte == 10 # "\n"
          starts << index + 1
          index += 1
        elsif byte == 13 # "\r"
          if index + 1 < bytes.size && bytes[index + 1] == 10
            starts << index + 2
            index += 2
          else
            starts << index + 1
            index += 1
          end
        else
          index += 1
        end
      end

      @line_starts_source = source
      @line_starts_cache = starts
    end
  end
end
