# frozen_string_literal: true

module CombinePDF
  # A single PDF PageLabels start record.
  #
  # PDF page labels are stored in the document catalog as a number tree mapping
  # zero-based physical page indices to label dictionaries. A {PageLabelSegment}
  # registered at +start_index+ gives the label rule that applies to that
  # physical page and every following physical page until the next segment.
  #
  # Two rule styles are supported by the handover format used for inspection
  # scrolls:
  #
  # * numeric style: +style+ is +:D+ (PDF decimal labels), +prefix+ is
  #   concatenated before the counter, and the counter starts at the positive
  #   integer +start_number+ and increases by one per physical page:
  #     segment = PageLabelSegment.new(start_index: 0, style: :D, prefix: 'C-', start_number: 9)
  #     segment.label_at(0) # => 'C-9'
  #     segment.label_at(1) # => 'C-10'
  #
  # * prefix-only (constant) style: +style+ is +nil+ and +prefix+ holds the
  #   literal label that applies verbatim to every physical page in the segment:
  #     segment = PageLabelSegment.new(start_index: 4, style: nil, prefix: 'C-X')
  #     segment.label_at(0) # => 'C-X'
  #     segment.label_at(2) # => 'C-X'
  class PageLabelSegment
    NUMERIC_STYLES = {
      D: :D, decimal: :D,
      R: :R, roman_upper: :R,
      r: :r, roman_lower: :r,
      A: :A, alpha_upper: :A,
      a: :a, alpha_lower: :a
    }.freeze

    # @return [Integer] zero-based physical page index where this start is registered
    attr_reader :start_index
    # @return [Symbol, nil] PDF numbering style (:D, :R, :r, :A, :a) or nil for prefix-only labels
    attr_reader :style
    # @return [String] label prefix (the whole literal label when {#style} is nil)
    attr_reader :prefix
    # @return [Integer, nil] declared positive starting counter for numeric styles
    attr_reader :start_number

    def initialize(start_index:, style: :D, prefix: '', start_number: 1)
      @start_index = Integer(start_index)
      raise ArgumentError, 'PageLabelSegment#start_index must be a non-negative integer' if @start_index.negative?
      @style = style.nil? ? nil : NUMERIC_STYLES.fetch(style.to_sym, style)
      @prefix = prefix.to_s
      if @style
        @start_number = Integer(start_number)
        raise ArgumentError, 'PageLabelSegment#start_number must be a positive integer' unless @start_number.positive?
      else
        @start_number = nil
      end
    end

    # Build a segment from a plain Hash (symbol or string keys), as used by
    # planners, JSON reports and callers assigning {PDF#page_labels=}.
    def self.from_hash(hash)
      hash = hash.each_with_object({}) { |(key, value), out| out[key.to_sym] = value }
      new(
        start_index: hash[:start_index] || hash[:start] || hash[:entry_index],
        style: hash.key?(:style) ? hash[:style] : (hash.key?(:kind) && hash[:kind].to_s == 'constant' ? nil : :D),
        prefix: hash[:prefix] || hash[:text] || '',
        start_number: hash[:start_number] || hash[:start] || 1
      )
    end

    # Build a segment from a parsed PDF label dictionary (the value half of a
    # PageLabels number-tree pair).
    def self.from_pdf_entry(start_index, dictionary)
      dictionary ||= {}
      style = dictionary[:S]
      style = style.to_sym if style.is_a?(String)
      prefix = PageLabels.decode_pdf_text(dictionary[:P]).to_s
      start_number = dictionary[:St].is_a?(Numeric) ? dictionary[:St].to_i : 1
      new(start_index: start_index, style: style, prefix: prefix, start_number: start_number)
    end

    # Resolve the literal label for a page at +offset+ physical pages after the
    # segment start (offset 0 is the start page itself).
    def label_at(offset)
      offset = Integer(offset)
      raise ArgumentError, 'offset must be non-negative' if offset.negative?
      return @prefix.dup if @style.nil?

      counter = @start_number + offset
      number_part =
        case @style
        when :D then counter.to_s
        when :R then PageLabels.to_roman(counter)
        when :r then PageLabels.to_roman(counter).downcase
        when :A then PageLabels.to_alpha(counter)
        when :a then PageLabels.to_alpha(counter).downcase
        else counter.to_s
        end
      "#{@prefix}#{number_part}"
    end

    # Resolve the label for a zero-based absolute physical page index.
    def label_for_page(page_index)
      label_at(Integer(page_index) - @start_index)
    end

    # The label dictionary Hash rendered by {Renderer} into the PDF file.
    def to_pdf_dictionary
      dictionary = {}
      dictionary[:S] = @style if @style
      dictionary[:P] = @prefix unless @prefix.empty?
      dictionary[:St] = @start_number if @style
      dictionary
    end

    # Plain-data representation used in JSON reports.
    def to_h
      {
        start_index: @start_index,
        start_page: @start_index + 1,
        style: @style,
        kind: @style ? 'numeric' : 'constant',
        prefix: @prefix,
        start_number: @start_number
      }
    end
  end

  # Reads and writes the PDF /PageLabels number tree used by the receiving end
  # to locate each physical page's shift label (班标).
  #
  # Writing is performed by assigning segments to a {PDF} via
  # {PDF#page_labels=}; the catalog hook in {PDF} serializes the tree when the
  # file is saved. Reading is available for any PDF data:
  #
  #   resolution = CombinePDF::PageLabels.read(File.binread('scroll.pdf'))
  #   resolution.labels # => ['C-9', 'C-10', 'C-11', 'C-1', 'C-X', 'C-X']
  module PageLabels
    module_function

    # Normalize an Array of segments or segment Hashes into {PageLabelSegment}s.
    def normalize_segments(segments)
      Array(segments).map do |segment|
        segment.is_a?(PageLabelSegment) ? segment : PageLabelSegment.from_hash(segment)
      end
    end

    # Build the inline /PageLabels number-tree dictionary Hash for a catalog.
    # The tree is emitted flat as /Nums [ index dict ... ] because every start
    # is a direct page-index entry.
    def number_tree(segments)
      nums = []
      normalize_segments(segments).sort_by(&:start_index).each do |segment|
        nums << segment.start_index
        nums << segment.to_pdf_dictionary
      end
      { Nums: nums }
    end

    # Read PageLabels from raw PDF data and resolve every physical page.
    #
    # @param data [String] binary PDF content
    # @param page_count [Integer, nil] override the physical page count derived
    #   from the catalog /Pages tree
    # @return [PageLabels::Resolution]
    def read(data, page_count: nil)
      parser = PDFParser.new(data.to_s.dup.force_encoding(Encoding::ASCII_8BIT))
      parser.parse
      catalog = resolve_reference(parser.root_object[:Root])
      tree = resolve_reference(catalog && catalog[:PageLabels])
      entries = []
      collect_number_tree(tree, entries, {}.compare_by_identity)
      entries.sort_by! { |index, _dictionary| index }
      segments = entries.map { |index, dictionary| PageLabelSegment.from_pdf_entry(index, resolve_reference(dictionary)) }
      resolved_count = page_count || page_count_from_catalog(catalog)
      Resolution.new(segments, resolved_count)
    end

    # Read PageLabels from a PDF file path.
    def read_file(file_name, page_count: nil)
      read(File.binread(file_name), page_count: page_count)
    end

    # Follow CombinePDF reference wrappers / indirect-without-dictionary boxes.
    def resolve_reference(object, depth = 0)
      return object if depth > 10 || !object.is_a?(Hash)
      if object[:is_reference_only]
        referenced = object[:referenced_object]
        return referenced ? resolve_reference(referenced, depth + 1) : object
      end
      return resolve_reference(object[:indirect_without_dictionary], depth + 1) if object[:indirect_without_dictionary]

      object
    end

    # Walk a PageLabels number tree (flat /Nums or intermediate /Kids nodes)
    # and collect [page_index, label_dictionary] pairs.
    def collect_number_tree(node, entries, seen)
      node = resolve_reference(node)
      return unless node.is_a?(Hash)
      return if seen[node]
      seen[node] = true

      if node[:Nums].is_a?(Array)
        nums = node[:Nums]
        (nums.length / 2).times do |pair_index|
          index = nums[pair_index * 2]
          dictionary = nums[(pair_index * 2) + 1]
          entries << [Integer(index), dictionary] if index.is_a?(Numeric)
        end
      end

      kids = node[:Kids]
      if kids.is_a?(Array)
        kids.each { |kid| collect_number_tree(kid, entries, seen) }
      end
    end

    def page_count_from_catalog(catalog)
      pages = resolve_reference(catalog && catalog[:Pages])
      return nil unless pages.is_a?(Hash)
      return pages[:Count].to_i if pages[:Count].is_a?(Numeric)
      pages[:Kids].length if pages[:Kids].is_a?(Array)
    end

    # Decode a PDF text string parsed by {PDFParser} (ASCII-8BIT bytes).
    # Handles UTF-16BE BOM strings; inspection labels are ASCII.
    def decode_pdf_text(value)
      return value.to_s unless value.is_a?(String)

      bytes = value.dup.force_encoding(Encoding::ASCII_8BIT)
      if bytes.start_with?("\xFE\xFF".b)
        bytes[2..].force_encoding(Encoding::UTF_16BE).encode(Encoding::UTF_8)
      elsif bytes.start_with?("\xFF\xFE".b)
        bytes[2..].force_encoding(Encoding::UTF_16LE).encode(Encoding::UTF_8)
      else
        bytes.force_encoding(Encoding::UTF_8)
      end
    rescue Encoding::UndefinedConversionError
      value.to_s
    end

    # Standard PDF uppercase Roman numeral conversion (supports positive integers).
    def to_roman(number)
      table = { 1000 => 'M', 900 => 'CM', 500 => 'D', 400 => 'CD', 100 => 'C', 90 => 'XC',
               50 => 'L', 40 => 'XL', 10 => 'X', 9 => 'IX', 5 => 'V', 4 => 'IV', 1 => 'I' }
      remainder = Integer(number)
      result = +''
      table.each do |value, glyph|
        while remainder >= value
          result << glyph
          remainder -= value
        end
      end
      result
    end

    # Standard PDF alphabetic counter (1 => A, 26 => Z, 27 => AA).
    def to_alpha(number)
      value = Integer(number)
      result = +''
      while value.positive?
        value, remainder = (value - 1).divmod(26)
        result = (65 + remainder).chr + result
      end
      result
    end

    # Resolved PageLabels for a whole document: segments plus per-physical-page
    # literal labels and start ranges.
    class Resolution
      attr_reader :segments, :page_count

      def initialize(segments, page_count = nil)
        @segments = segments.sort_by(&:start_index)
        @page_count = page_count
      end

      # The segment that governs a zero-based physical page index (the greatest
      # start index not exceeding the page).
      def segment_for_page(page_index)
        @segments.reverse.find { |segment| segment.start_index <= page_index }
      end

      # Literal label for every physical page, in locked physical order.
      def labels
        count = @page_count || (@segments.map(&:start_index).max || -1) + 1
        (0...count).map do |page_index|
          segment = segment_for_page(page_index)
          segment ? segment.label_for_page(page_index) : nil
        end
      end

      # Start ranges with the labels emitted on each covered physical page.
      def ranges
        count = @page_count || (@segments.map(&:start_index).max || -1) + 1
        @segments.each_with_index.map do |segment, index|
          end_index = if index + 1 < @segments.length
                       @segments[index + 1].start_index - 1
                     else
                       count - 1
                     end
          end_index = [end_index, count - 1].min
          page_labels = (segment.start_index..end_index).map { |page_index| segment.label_for_page(page_index) }
          segment.to_h.merge(
            end_index: end_index,
            end_page: end_index + 1,
            page_indices: (segment.start_index..end_index).to_a,
            labels: page_labels
          )
        end
      end

      def to_h
        { page_count: @page_count, labels: labels, segments: @segments.map(&:to_h), ranges: ranges }
      end
    end
  end
end
