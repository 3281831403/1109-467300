require 'set'

module TablePrint
  # A LedgerLine is one printed data line, keeping the identity of the source
  # item (and its parent) so endorsements can follow it across re-layouts.
  #
  # +cells+ holds the raw values keyed by column name. +parent_columns+ names
  # the columns owned by the parent row: those cells are only printed on the
  # first line of each page segment of the parent's group, mirroring the
  # TablePrint collapse behaviour.
  class LedgerLine
    attr_reader :item_id, :parent_id, :cells, :parent_columns
    attr_accessor :page_number, :line_number, :shows_parent_label, :master_segment, :cell_spans, :rendered_cells

    def initialize(item_id:, cells:, parent_id: nil, parent_columns: [])
      @item_id = item_id
      @parent_id = parent_id
      @cells = cells
      @parent_columns = parent_columns.dup
      @cell_spans = {}
      @rendered_cells = {}
      reset_pagination_state
    end

    def initialize_copy(source)
      super
      @parent_columns = source.parent_columns.dup
      @cells = source.cells.dup
      @cell_spans = {}
      @rendered_cells = {}
      reset_pagination_state
    end

    private

    def reset_pagination_state
      @page_number = nil
      @line_number = nil
      @shows_parent_label = false
      @master_segment = false
    end

    public

    def root?
      parent_id.nil?
    end

    def owns_column?(column_name)
      !@parent_columns.include?(column_name.to_s)
    end
  end

  # A Page is a frozen sheet: header, separator and the data lines printed on
  # it. Data lines are numbered from 1, independently of the header.
  class LedgerPage
    attr_reader :number, :lines, :rendered

    def initialize(number, lines, rendered)
      @number = number
      @lines = lines
      @rendered = rendered.freeze
    end

    def to_s
      @rendered
    end
  end

  # A Layout is the result of paginating one ordered set of lines with one
  # concrete set of column widths. It answers the three endorsement questions:
  # where an item now sits, what a cell now shows, and at which UTF-8 byte a
  # column starts inside an item's line.
  class LedgerLayout
    attr_reader :pages, :columns, :line_by_item, :spans_by_item

    def initialize(pages, columns)
      @pages = pages
      @columns = columns
      @line_by_item = {}
      @spans_by_item = {}
      pages.each do |page|
        page.lines.each do |line|
          @line_by_item[line.item_id] = [page.number, line.line_number]
          @spans_by_item[line.item_id] = line.cell_spans
        end
      end
    end

    def page_count
      @pages.length
    end

    def position_of(item_id)
      @line_by_item[item_id]
    end

    def line_for(item_id)
      @pages.collect(&:lines).flatten.detect { |l| l.item_id == item_id }
    end

    def line_at(page_number, line_number)
      page = @pages.detect { |p| p.number == page_number }
      page && page.lines.detect { |l| l.line_number == line_number }
    end

    def label_positions(parent_id)
      @pages.collect(&:lines).flatten.select do |line|
        line.parent_id == parent_id && line.shows_parent_label
      end.collect { |line| [line.page_number, line.line_number] }
    end

    def column_width(column_name)
      column = @columns.detect { |c| c.name == column_name.to_s }
      column && column.width
    end

    def widths
      @columns.each_with_object({}) { |column, out| out[column.name] = column.width }
    end

    def byte_start_of(item_id, column_name)
      spans = @spans_by_item[item_id]
      return nil unless spans
      span = spans[column_name.to_s]
      span && span.first
    end

    def rendered_page(number)
      page = @pages.detect { |p| p.number == number }
      page && page.rendered
    end
  end

  class Ledger
    DEFAULT_MARKER = lambda { |label, original_page| "#{label}->p#{original_page}" }

    attr_reader :lines, :columns, :parent_columns

    # Build a ledger from explicit, already-ordered line descriptors.
    #
    # descriptors:: ordered Array of Hashes with keys :item_id, :parent_id,
    #               :cells and (optionally) :parent_columns
    # column_options:: ordered Array of Column option Hashes, e.g.
    #                  [{:name => "code", :fixed_width => 4}]
    def self.from_descriptors(descriptors, column_options)
      lines = descriptors.collect do |d|
        LedgerLine.new(
          :item_id => d[:item_id],
          :parent_id => d[:parent_id],
          :cells => stringify_keys(d[:cells]),
          :parent_columns => d[:parent_columns] || []
        )
      end
      new(lines, column_options)
    end

    # Build a ledger from data TablePrint would otherwise print, reusing the
    # Fingerprinter and collapse pipeline so the paper is the real TablePrint
    # paper. +identity_column+ names the cell used as the stable item id.
    def self.from_data(data, options, identity_column)
      printer = TablePrint::Printer.new(data, options)
      group = TablePrint::RowGroup.new
      columns = printer.send(:columns)
      columns.each { |c| group.set_column(c) }

      wrapped = (Array(data).first.is_a?(Hash) || Array(data).first.is_a?(Struct)) ? [Array(data)] : Array(data)
      wrapped.each do |chunk|
        group.add_children(TablePrint::Fingerprinter.new.lift(columns, chunk))
      end
      group.collapse!

      # Force the same data-backed width resolution the Printer relies on,
      # otherwise columns only see their header names and come out too narrow.
      columns.each { |column| column.data ||= group.raw_column_data(column.name) }

      lines = []
      walk(group, nil, {}, lines, identity_column.to_s)
      mark_parent_columns(lines)
      new(lines, columns)
    end

    def self.walk(node, parent_id, inherited_cells, lines, identity_column)
      node.children.each do |child|
        if child.is_a?(TablePrint::Row)
          own = stringify_keys(child.cells)
          cells = stringify_keys(inherited_cells).merge(own)
          item_id = cells[identity_column] || "row-#{lines.length + 1}"
          lines << LedgerLine.new(
            :item_id => item_id,
            :parent_id => parent_id,
            :cells => cells,
            :parent_columns => []
          )
          walk(child, item_id, inherited_cells.merge(own), lines, identity_column)
        else
          walk(child, parent_id, inherited_cells, lines, identity_column)
        end
      end
    end

    # After collapsing, a parent line also carries the absorbed first child's
    # cells. A column is genuinely parent-owned when its value is unchanged all
    # the way up the parent chain, which excludes those absorbed sibling values.
    def self.mark_parent_columns(lines)
      by_id = {}
      lines.each { |line| by_id[line.item_id] = line }

      lines.each do |line|
        inherited = Set.new
        ancestor = line.parent_id && by_id[line.parent_id]
        while ancestor
          ancestor.cells.each do |key, value|
            inherited << key if line.cells[key] == value
          end
          ancestor = ancestor.parent_id && by_id[ancestor.parent_id]
        end
        line.instance_variable_set(:@parent_columns, inherited.to_a)
      end
    end

    def initialize(lines, column_input)
      @lines = lines
      @parent_columns = lines.collect(&:parent_columns).flatten.uniq
      @columns = build_columns(column_input)
    end

    # Apply a candidate width map (column name => fixed display width) and
    # return a duplicate ledger whose columns use those widths.
    def with_widths(width_map)
      options = @columns.collect do |column|
        {
          :name => column.name,
          :fixed_width => width_map[column.name] || width_map[column.name.to_sym] || column.fixed_width || column.width,
          :display_method => column.display_method,
          :formatters => column.formatters.dup,
          :time_format => column.time_format
        }
      end
      Ledger.new(@lines.collect(&:dup), options)
    end

    # Paginate at +breaks+ (cut indices into the line array). +start_page+ is
    # the absolute book page number on which the first ledger line lands; the
    # first page keeps +initial_fill+ slots for content already printed there.
    # Parent labels are repeated on the first line of each page segment of a
    # group. +master_pages+ optionally pins the master (unannotated) label of a
    # parent to a page; every other repetition points back at it. Without a pin
    # the first occurrence wins.
    def paginate(breaks, capacity:, initial_fill: 0, start_page: 1, master_pages: nil)
      raise ArgumentError, "capacity must be positive" unless capacity && capacity > 0
      raise ArgumentError, "initial_fill exceeds capacity" if initial_fill >= capacity

      cuts = [0] + breaks.sort.select { |b| b > 0 && b < @lines.length } + [@lines.length]
      segments = cuts.each_cons(2).collect { |start, cut| @lines[start...cut] }

      page_slices = []
      segments.each_with_index do |segment, segment_index|
        remaining = segment_index.zero? ? capacity - initial_fill : capacity
        page_slices << [] if segment_index > 0 || page_slices.empty?
        segment.each do |line|
          if remaining <= 0
            page_slices << []
            remaining = capacity
          end
          page_slices.last << line
          remaining -= 1
        end
      end

      first_pages = {}
      segment_pages = Hash.new { |h, k| h[k] = Set.new }
      page_slices.each_with_index do |slice, index|
        absolute_page = start_page + index
        slice.each do |line|
          next unless line.parent_id
          first_pages[line.parent_id] ||= absolute_page
          segment_pages[line.parent_id] << absolute_page
        end
      end

      master_page_by_parent = {}
      first_pages.each_key do |parent_id|
        pinned = master_pages && master_pages[parent_id]
        master_page_by_parent[parent_id] =
          if pinned && segment_pages[parent_id].include?(pinned)
            pinned
          else
            first_pages[parent_id]
          end
      end
      @master_pages = master_page_by_parent

      pages = page_slices.each_with_index.collect do |slice, index|
        build_page(start_page + index, slice, master_page_by_parent)
      end
      LedgerLayout.new(pages, @columns)
    end

    # Render a single line and report the 1-based UTF-8 byte span of each cell.
    def render_with_spans(line)
      offset = 0
      spans = {}
      pieces = []
      @columns.each_with_index do |column, index|
        pieces << " #{TablePrint::Config.separator} " if index > 0
        offset += 3 if index > 0

        value = visible_value(line, column.name)
        rendered = format_cell(column, value)
        spans[column.name] = [offset + 1, rendered.bytesize]
        line.rendered_cells[column.name] = rendered
        offset += rendered.bytesize
        pieces << rendered
      end
      string = pieces.join
      line.cell_spans = spans
      [string, spans]
    end

    def format_cell(column, value)
      formatters = []
      formatters.concat(Array(column.formatters))
      formatters << TablePrint::TimeFormatter.new(column.time_format)
      formatters << TablePrint::NoNewlineFormatter.new
      formatters << TablePrint::FixedWidthFormatter.new(column.width)
      formatters.inject(value) { |inner, formatter| formatter.format(inner) }
    end

    def header
      @columns.collect do |column|
        TablePrint::FixedWidthFormatter.new(column.width).format(column.name)
      end.join(" #{TablePrint::Config.separator} ").tap do |h|
        h.upcase! if TablePrint::Config.capitalize_headers
      end
    end

    def horizontal_separator
      @columns.collect { |c| '-' * c.width }.join("-#{TablePrint::Config.separator}-")
    end

    def self.stringify_keys(hash)
      hash.each_with_object({}) { |(k, v), out| out[k.to_s] = v }
    end

    private

    def build_page(page_number, slice, master_page_by_parent)
      seen_parents = Set.new
      slice.each_with_index do |line, index|
        line.page_number = page_number
        line.line_number = index + 1
        next unless line.parent_id
        first_for_parent = !seen_parents.include?(line.parent_id)
        seen_parents << line.parent_id
        line.shows_parent_label = first_for_parent
        master_page = master_page_by_parent[line.parent_id]
        line.master_segment = master_page == page_number
      end

      body = slice.collect { |line| render_with_spans(line).first }
      rendered = [header, horizontal_separator, body].flatten.join("\n")
      LedgerPage.new(page_number, slice, rendered)
    end

    def visible_value(line, column_name)
      return line.cells[column_name] unless line.parent_columns.include?(column_name)
      return nil unless line.shows_parent_label

      raw = line.cells[column_name]
      return raw if line.master_segment
      return nil if raw.nil?
      marker = TablePrint::Config.parent_label_marker || DEFAULT_MARKER
      marker.call(raw, @master_pages && @master_pages[line.parent_id])
    end

    def build_columns(column_input)
      column_input.collect do |entry|
        if entry.is_a?(TablePrint::Column)
          entry.dup
        else
          TablePrint::Column.new(entry)
        end
      end
    end
  end
end
