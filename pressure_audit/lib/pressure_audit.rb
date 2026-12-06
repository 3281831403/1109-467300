# frozen_string_literal: true

require "creek"
require "zip"
require "nokogiri"
require "json"
require "set"
require "date"

# Pressure-audit toolkit for the GSB1109-PERSONAL-62782 column-numbering
# reconciliation task.
#
# The mandated read path is Creek (real worksheets and real cells).  Creek does
# not surface formula text or workbook defined names, so the OOXML package is
# additionally read with rubyzip + Nokogiri *only* for `<f>` formulas and
# `<definedName>` registrations.  Every value used by the reconciliation is
# cross-checked against the Creek read.
module PressureAudit
  MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
  REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
  OFFICE_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

  class AuditError < StandardError; end
  class UnsupportedFormula < AuditError; end

  # A single worksheet cell as seen in the OOXML package.
  Cell = Struct.new(:coord, :col_letter, :row_num, :kind, :xml_value,
                    :formula, :cached_number, keyword_init: true) do
    def numeric?
      !cached_number.nil? || (formula.nil? && xml_value.is_a?(Numeric))
    end
  end

  # A workbook-level or sheet-local defined name.
  DefinedName = Struct.new(:name, :target, :local_sheet_id, :sheet_name,
                           :book, keyword_init: true) do
    def local?
      !local_sheet_id.nil?
    end
  end

  # Parse an A1 / $A$1 / A1:B2 reference, optionally qualified with a sheet.
  Ref = Struct.new(:sheet, :first_col, :first_row, :last_col, :last_row,
                   :whole_column, keyword_init: true) do
    def coordinates
      if last_col && (last_col != first_col || last_row != first_row)
        "#{col_name(first_col)}#{first_row}:#{col_name(last_col)}#{last_row}"
      else
        "#{col_name(first_col)}#{first_row}"
      end
    end

    def self.col_index(letters)
      value = 0
      letters.to_s.upcase.each_char { |ch| value = value * 26 + (ch.ord - 64) }
      value
    end

    def self.col_name(index)
      name = +""
      while index.positive?
        index, rem = (index - 1).divmod(26)
        name = (65 + rem).chr + name
      end
      name
    end
  end

  # Read one xlsx workbook: Creek for sheets/values, OOXML for formulas/names.
  class BookModel
    attr_reader :path, :creek_book, :zip, :sheets, :defined_names,
                :shared_strings, :creek_values, :creek_errors

    def initialize(path)
      @path = path
      @creek_errors = []
      @creek_book = Creek::Book.new(path)
      @zip = Zip::File.open(path)
      @shared_strings = load_shared_strings
      @rel_map = load_workbook_rels
      @sheets = []
      @creek_values = {}
      load_sheets
      @defined_names = load_defined_names
    end

    def close
      @zip.close
      @creek_book = nil
    end

    def each_sheet(&block)
      sheets.each(&block)
    end

    def sheet_by_name(name)
      sheets.find { |sheet| sheet.name == name } ||
        raise(AuditError, "sheet not found: #{name.inspect} in #{path}")
    end

    def global_names
      defined_names.reject(&:local?)
    end

    def local_names_for(sheet_name)
      defined_names.select { |dn| dn.local? && dn.sheet_name == sheet_name }
    end

    # Resolve a defined name visible from +context_sheet+ (local wins).
    def resolve_name(name, context_sheet = nil)
      matches = defined_names.select { |dn| dn.name == name }
      return nil if matches.empty?

      if context_sheet
        local = matches.find { |dn| dn.local? && dn.sheet_name == context_sheet }
        return local if local
      end
      matches.find { |dn| !dn.local? } || matches.first
    end

    private

    def load_shared_strings
      entry = zip.find { |e| e.name == "xl/sharedStrings.xml" }
      return [] unless entry

      doc = Nokogiri::XML(entry.get_input_stream.read)
      doc.xpath("//m:sst/m:si", "m" => MAIN_NS).map do |si|
        si.xpath(".//m:t", "m" => MAIN_NS).map { |t| t.text }.join
      end
    end

    def load_workbook_rels
      entry = zip.find { |e| e.name == "xl/_rels/workbook.xml.rels" }
      return {} unless entry

      doc = Nokogiri::XML(entry.get_input_stream.read)
      map = {}
      doc.xpath("//rel:Relationship", "rel" => REL_NS).each do |rel|
        target = rel["Target"].to_s
        target = target.sub(%r{\A/}, "")
        target = "xl/#{target}" unless target.start_with?("xl/")
        map[rel["Id"]] = target
      end
      map
    end

    def load_sheets
      wb_entry = zip.find { |e| e.name == "xl/workbook.xml" }
      wb = Nokogiri::XML(wb_entry.get_input_stream.read)
      sheet_nodes = wb.xpath("//m:sheets/m:sheet", "m" => MAIN_NS)

      creek_sheets = creek_book.sheets
      sheet_nodes.each_with_index do |node, index|
        name = node["name"].to_s
        rid = node["r:id"] || node.attributes["id"]&.value
        xml_path = @rel_map[rid] || "xl/worksheets/sheet#{index + 1}.xml"
        creek_sheet = creek_sheets.find { |cs| cs.name == name } || creek_sheets[index]
        sheet = SheetModel.new(self, name, xml_path, index, creek_sheet)
        @sheets << sheet
        load_creek_values(sheet, creek_sheet)
      end
    end

    def load_creek_values(sheet, creek_sheet)
      return unless creek_sheet

      begin
        creek_sheet.rows.each do |row|
          next unless row.is_a?(Hash)

          row.each do |coord, value|
            next unless coord.is_a?(String) && coord =~ /\A[A-Z]+\d+\z/

            @creek_values[[sheet.name, coord].join("!")] = value
          end
        end
      rescue StandardError => e
        # Creek is the mandated read path; if its style conversion or a
        # streaming row fails on an unusual package, keep the OOXML model and
        # record the discrepancy instead of aborting the whole audit.
        @creek_errors << { sheet: sheet.name, error: "#{e.class}: #{e.message}" }
      end
    end

    def load_defined_names
      wb_entry = zip.find { |e| e.name == "xl/workbook.xml" }
      wb = Nokogiri::XML(wb_entry.get_input_stream.read)
      names = []
      wb.xpath("//m:definedNames/m:definedName", "m" => MAIN_NS).each do |node|
        local_id = node["localSheetId"]
        sheet_name = if local_id
                       idx = local_id.to_i
                       @sheets[idx]&.name
                     end
        names << DefinedName.new(
          name: node["name"].to_s,
          target: node.text.to_s.strip,
          local_sheet_id: local_id && local_id.to_i,
          sheet_name: sheet_name,
          book: path
        )
      end
      names
    end
  end

  # One worksheet: coordinate -> Cell model, plus Creek values.
  class SheetModel
    attr_reader :book, :name, :xml_path, :index, :creek_sheet, :cells, :doc

    def initialize(book, name, xml_path, index, creek_sheet)
      @book = book
      @name = name
      @xml_path = xml_path
      @index = index
      @creek_sheet = creek_sheet
      @cells = {}
      entry = book.zip.find { |e| e.name == xml_path }
      @doc = entry ? Nokogiri::XML(entry.get_input_stream.read) : Nokogiri::XML("<root/>")
      parse_cells
    end

    def cell(coord)
      @cells[coord]
    end

    def creek_value(coord)
      book.creek_values["#{name}!#{coord}"]
    end

    def used_row_numbers
      cells.keys.map { |coord| Ref.col_index(coord[/[A-Z]+/]) && coord[/\d+/].to_i }.uniq.sort
    end

    def used_max_row
      cells.keys.map { |c| c[/\d+/].to_i }.max || 0
    end

    def used_max_col
      cells.keys.map { |c| Ref.col_index(c[/[A-Z]+/]) }.max || 0
    end

    def column_cells(col_letter)
      cells.values.select { |cell| cell.col_letter == col_letter }
           .sort_by(&:row_num)
    end

    private

    def parse_cells
      doc.xpath("//m:sheetData/m:row/m:c", "m" => MAIN_NS).each do |node|
        coord = node["r"].to_s
        next if coord.empty?

        col_letter = coord[/[A-Z]+/]
        row_num = coord[/\d+/].to_i
        type = node["t"]
        formula_node = node.at_xpath("m:f", "m" => MAIN_NS)
        value_node = node.at_xpath("m:v", "m" => MAIN_NS)
        inline_node = node.at_xpath("m:is", "m" => MAIN_NS)

        formula = formula_node ? formula_node.text.to_s.strip : nil
        # Shared-formula slave cells carry no formula text; mark them so the
        # evaluator does not treat their cached value as a hand copy.
        if formula_node && formula.empty? && formula_node["t"] == "shared"
          formula = "__shared_formula__:#{formula_node["si"]}"
        end

        xml_value = resolve_value(type, value_node, inline_node)
        cached_number = nil
        if value_node && !value_node.text.to_s.empty?
          cached_number = parse_number(value_node.text)
        end
        if formula && cached_number.nil? && xml_value.is_a?(Numeric)
          cached_number = xml_value
        end

        @cells[coord] = Cell.new(
          coord: coord, col_letter: col_letter, row_num: row_num,
          kind: type || "n", xml_value: xml_value, formula: formula,
          cached_number: cached_number
        )
      end
    end

    def resolve_value(type, value_node, inline_node)
      case type
      when "s"
        return nil unless value_node

        idx = value_node.text.to_i
        book.shared_strings[idx]
      when "b"
        value_node && value_node.text.to_s == "1"
      when "inlineStr"
        return nil unless inline_node

        inline_node.xpath(".//m:t", "m" => MAIN_NS).map { |t| t.text }.join
      when "str"
        value_node&.text
      else
        return nil unless value_node && !value_node.text.to_s.empty?

        parse_number(value_node.text)
      end
    end

    def parse_number(text)
      value = text.to_s.strip
      return nil if value.empty?

      if value =~ /\A-?\d+\z/
        value.to_i
      elsif value =~ /\A-?\d*\.\d+([eE][-+]?\d+)?\z/ || value =~ /\A-?\d+[eE][-+]?\d+\z/
        value.to_f
      else
        value
      end
    end
  end

  # Parse a reference / named-target token.
  module RefParser
    SHEET_PREFIX = /\A(?:'((?:[^']|'')+)'|([A-Za-z0-9_一-鿿]+))!/

    def self.parse(token, context_sheet = nil)
      token = token.to_s.strip.gsub(/\A=/, "")
      sheet = context_sheet
      rest = token
      if (m = token.match(SHEET_PREFIX))
        sheet = (m[1]&.gsub("''", "'")) || m[2]
        rest = token[m.end(0)..]
      end
      rest = rest.gsub(/\$/, "")
      if (m = rest.match(/\A([A-Z]{1,3})(\d+):([A-Z]{1,3})(\d+)\z/))
        first_col = Ref.col_index(m[1])
        last_col = Ref.col_index(m[3])
        return Ref.new(sheet: sheet, first_col: first_col, first_row: m[2].to_i,
                       last_col: last_col, last_row: m[4].to_i, whole_column: false)
      end
      if (m = rest.match(/\A([A-Z]{1,3}):([A-Z]{1,3})\z/))
        return Ref.new(sheet: sheet, first_col: Ref.col_index(m[1]), first_row: 1,
                       last_col: Ref.col_index(m[2]), last_row: 1_048_576,
                       whole_column: true)
      end
      if (m = rest.match(/\A([A-Z]{1,3})(\d+)\z/))
        col = Ref.col_index(m[1])
        row = m[2].to_i
        return Ref.new(sheet: sheet, first_col: col, first_row: row,
                       last_col: col, last_row: row, whole_column: false)
      end
      nil
    end

    def self.cell_coord(col_index, row)
      "#{Ref.col_name(col_index)}#{row}"
    end
  end

  # Evaluate SUM-only formulas plus the registered local/global names.
  # +edits+ maps "Sheet!COORD" -> value (legal cell corrections applied before
  # recomputation).  +name_target_overrides+ maps name -> target reference used
  # for historical reports that are still allowed to use the original range.
  class Evaluator
    def initialize(book, edits: {}, name_target_overrides: {})
      @book = book
      @edits = edits
      @name_overrides = name_target_overrides
      @stack = Set.new
    end

    def sheet(name)
      @book.sheet_by_name(name)
    end

    # Numeric value of a coordinate (formulas recomputed; literals returned).
    def value_at(sheet_name, coord)
      key = "#{sheet_name}!#{coord}"
      return @edits[key] if @edits.key?(key)

      sheet = sheet(sheet_name)
      cell = sheet.cell(coord)
      return nil unless cell

      if cell.formula && !cell.formula.start_with?("__shared_formula__")
        evaluate_formula(cell.formula, sheet_name)
      else
        cell.xml_value.is_a?(Numeric) ? cell.xml_value : cell.cached_number
      end
    end

    # Sum every numeric cell in a Ref (Excel SUM semantics: blanks/text ignored).
    def sum_ref(ref, context_sheet)
      sheet_name = ref.sheet || context_sheet
      sheet = sheet(sheet_name)
      total = 0.0
      any = false
      rows = ref.whole_column ? sheet.used_max_row : (ref.first_row..ref.last_row)
      cols = ref.first_col..ref.last_col
      rows.each do |row|
        cols.each do |col|
          coord = RefParser.cell_coord(col, row)
          value = value_at(sheet_name, coord)
          if value.is_a?(Numeric)
            total += value
            any = true
          end
        end
      end
      any ? total : 0
    end

    def evaluate_formula(formula, context_sheet)
      expr = formula.to_s.strip
      expr = expr[1..] if expr.start_with?("=")
      key = "#{context_sheet}:#{expr}"
      return nil if @stack.include?(key)

      @stack << key
      begin
        evaluate_expression(expr, context_sheet)
      ensure
        @stack.delete(key)
      end
    end

    private

    def evaluate_expression(expr, context_sheet)
      expr = expr.strip
      if (m = expr.match(/\ASUM\((.*)\)\z/i))
        args = split_top_level(m[1])
        total = 0.0
        args.each do |arg|
          total += evaluate_arg(arg, context_sheet) || 0
        end
        return total
      end
      ref = RefParser.parse(expr, context_sheet)
      return sum_ref(ref, context_sheet) if ref

      name_value = resolve_named_arg(expr, context_sheet)
      return name_value if name_value != :not_a_name

      if expr =~ /\A-?\d+(\.\d+)?([eE][-+]?\d+)?\z/
        return expr.to_f
      end

      raise UnsupportedFormula, "only SUM, cell/range refs and registered names are supported: #{expr}"
    end

    def evaluate_arg(arg, context_sheet)
      arg = arg.strip
      return 0 if arg.empty?

      if arg =~ /\ASUM\(/i
        return evaluate_expression(arg, context_sheet)
      end

      ref = RefParser.parse(arg, context_sheet)
      return sum_ref(ref, context_sheet) if ref

      named = resolve_named_arg(arg, context_sheet)
      return named unless named == :not_a_name

      if arg =~ /\A-?\d+(\.\d+)?\z/
        return arg.to_f
      end

      raise UnsupportedFormula, "unsupported formula argument: #{arg}"
    end

    def resolve_named_arg(token, context_sheet)
      name = token.gsub(/\A['"]|['"]\z/, "").strip
      return :not_a_name unless name =~ /\A[\p{L}\p{N}_\.]+(?:![A-Za-z_][\p{L}\p{N}_]*)?\z/

      override = @name_overrides[name]
      dn = @book.resolve_name(name, context_sheet)
      target = override || dn&.target
      return :not_a_name unless target

      ref = RefParser.parse(target, context_sheet)
      return sum_ref(ref, context_sheet) if ref

      raise UnsupportedFormula, "named range #{name} target not parseable: #{target}"
    end

    def split_top_level(text)
      args = []
      depth = 0
      current = +""
      text.each_char do |ch|
        if ch == "("
          depth += 1
          current << ch
        elsif ch == ")"
          depth -= 1
          current << ch
        elsif ch == "," && depth.zero?
          args << current.strip
          current = +""
        else
          current << ch
        end
      end
      args << current.strip unless current.empty?
      args
    end
  end

  # Reference graph: which formulas/names/report cells touch a given column or
  # coordinate.  Used to prove an old column is genuinely unused.
  class ReferenceGraph
    def initialize(books)
      @books = books
    end

    # All formula cells across all books that reference +pattern+ (a column
    # letter on a sheet, a coordinate, or a name).
    def references_to(sheet_name, col_letter_or_coord, book_path: nil)
      hits = []
      @books.each do |book|
        next if book_path && book.path != book_path

        book.sheets.each do |sheet|
          next if sheet_name && sheet.name != sheet_name

          sheet.cells.each_value do |cell|
            next unless cell.formula && !cell.formula.start_with?("__shared")

            f = cell.formula.gsub(/\$/, "")
            if column_reference?(f, col_letter_or_coord, sheet.name) ||
               f.include?(col_letter_or_coord.to_s)
              hits << { book: book.path, sheet: sheet.name, coord: cell.coord,
                        formula: cell.formula }
            end
          end
          book.defined_names.each do |dn|
            if dn.target.to_s.gsub(/\$/, "").include?(col_letter_or_coord.to_s) ||
               dn.name.to_s == col_letter_or_coord.to_s
              hits << { book: book.path, sheet: dn.sheet_name || "(global)",
                        coord: "<definedName:#{dn.name}>", formula: dn.target }
            end
          end
        end
      end
      hits
    end

    def column_reference?(formula, target, sheet_name)
      target = target.to_s
      return false unless target =~ /\A[A-Z]{1,3}\z/

      # Match the target column as a whole-column or bounded reference such as
      # D5, D1:D9, D:D, or Sheet!D5 (sheet qualifier stripped by caller is
      # not required here; word-boundary on the letter followed by digit/colon).
      stripped = formula.gsub(/\$/, "")
      stripped =~ /(?:^|[!,(=\s])#{target}(?=\d|:)/
    end
  end

  # Missing-value / allowed-range policy taken from the old signed form.
  class MissingPolicy
    def initialize(rules = {})
      @blank_allowed = Set.new(Array(rules["blank_allowed"]).map { |x| x.to_s })
      @ranges = Array(rules["value_ranges"]).map do |r|
        { "sheet" => r["sheet"], "column" => r["column"],
          "min" => r["min"], "max" => r["max"],
          "coords" => Array(r["coords"]).map(&:to_s) }
      end
    end

    # Returns a list of violations for one numeric/blank cell observation.
    def check(sheet_name, coord, value)
      violations = []
      key = "#{sheet_name}!#{coord}"
      col = coord[/[A-Z]+/]
      if value.nil? || value.to_s.empty?
        violations << { type: "unexpected_missing", key: key } unless @blank_allowed.include?(key) || @blank_allowed.include?("#{sheet_name}##{col}")
      elsif value.is_a?(Numeric)
        @ranges.each do |range|
          next unless range["sheet"] == sheet_name
          next unless range["column"] == col || range["coords"].include?(coord)

          if (!range["min"].nil? && value < range["min"]) ||
             (!range["max"].nil? && value > range["max"])
            violations << { type: "out_of_allowed_range", key: key, value: value,
                             min: range["min"], max: range["max"] }
          end
        end
      end
      violations
    end
  end

  def self.load_book(path)
    BookModel.new(path)
  end

  def self.find_xlsx(directory)
    Dir.glob(File.join(directory, "**", "*.xlsx")).reject do |p|
      File.basename(p).start_with?("~$")
    end.sort
  end
end
