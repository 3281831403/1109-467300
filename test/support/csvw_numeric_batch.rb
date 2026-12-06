require 'csvlint'
require 'bigdecimal'

# Offline builder for the CSVW numeric composite-key regression batch.
#
# The batch models one monthly drop split across two source tables:
#   * pricing.csv  - the pricing sheet (parent), composite primary key [po, amount]
#   * invoices.csv - invoices (child), composite foreign key [po, amount] -> pricing
#
# Amount conventions come from two supplier "ports":
#   * :us - decimal ".", grouping "," (e.g. 1,234.50)
#   * :eu - decimal ",", grouping "." (e.g. 1.234,50)
#
# The same purchase code can appear in both source tables with a different
# literal spelling for the same amount, so the effective number rule decides
# the real numeric key.
module CsvwNumericBatch
  BASE_URL = "http://example.test/regression/"
  PRICING_URL = BASE_URL + "pricing.csv"
  INVOICES_URL = BASE_URL + "invoices.csv"

  # Literal seeds and the decimal value they are supposed to represent,
  # declared independently of any parser behaviour.
  LITERALS = {
    us_small:       ["1,234.50", BigDecimal("1234.50")],
    eu_small:       ["1.234,50", BigDecimal("1234.50")],
    plain_big_low:  ["9007199254740992.00", BigDecimal("9007199254740992.00")],
    plain_big_high: ["9007199254740993.00", BigDecimal("9007199254740993.00")],
    us_big_low:     ["9,007,199,254,740,992.00", BigDecimal("9007199254740992.00")],
    us_big_high:    ["9,007,199,254,740,993.00", BigDecimal("9007199254740993.00")],
    eu_big_low:     ["9.007.199.254.740.992,00", BigDecimal("9007199254740992.00")],
    eu_big_high:    ["9.007.199.254.740.993,00", BigDecimal("9007199254740993.00")]
  }.freeze

  CONVENTIONS = {
    us: { decimal: ".", grouping: ",", pattern: "#,##0.00" },
    eu: { decimal: ",", grouping: ".", pattern: "#.##0,00" }
  }.freeze

  # One logical row. physical_row is bound once the table order is fixed.
  Row = Struct.new(:po, :literal, :expected_decimal, :port, :table, :physical_row,
                   keyword_init: true) do
    def to_a
      [po, literal]
    end
  end

  Batch = Struct.new(:metadata, :tables, :rows_by_url, :candidate_order,
                     :declaration_level, keyword_init: true)

  class Builder
    # declaration_level: :column | :table | :shared
    # strict: true uses pattern formats (candidate also gated on column format),
    #         false uses object formats (grouping/decimal chars only)
    # same_decimal_string_object: both tables reference one decimal-char String
    # row_order: :natural | :reversed
    # candidate_order: [:us, :eu] or [:eu, :us]
    def initialize(declaration_level: :column, strict: true,
                   same_decimal_string_object: true,
                   row_order: :natural, candidate_order: [:us, :eu],
                   parent_port: :us, child_port: :us)
      @declaration_level = declaration_level
      @strict = strict
      @same_decimal_string_object = same_decimal_string_object
      @row_order = row_order
      @candidate_order = candidate_order
      @parent_port = parent_port
      @child_port = child_port
    end

    def build
      pricing_rows = seed_rows(@parent_port, PRICING_URL)
      big_high_key = @strict ? "#{@child_port}_big_high" : "plain_big_high"
      invoice_rows = [
        build_row("PO-SMALL", "#{@child_port}_small", @child_port, INVOICES_URL),
        build_row("PO-BIG", big_high_key, @child_port, INVOICES_URL)
      ]
      order(pricing_rows)
      order(invoice_rows)
      bind_physical_rows(pricing_rows)
      bind_physical_rows(invoice_rows)

      rows_by_url = { PRICING_URL => pricing_rows, INVOICES_URL => invoice_rows }
      tables = {
        PRICING_URL => [["po", "amount"]] + pricing_rows.map(&:to_a),
        INVOICES_URL => [["po", "amount"]] + invoice_rows.map(&:to_a)
      }
      metadata = @candidate_order.each_with_object({}) do |candidate, hash|
        hash[candidate] = build_metadata(candidate)
      end
      Batch.new(
        metadata: metadata,
        tables: tables,
        rows_by_url: rows_by_url,
        candidate_order: @candidate_order,
        declaration_level: @declaration_level
      )
    end

    private

    def seed_rows(port, table)
      if @strict
        [
          build_row("PO-SMALL", "#{port}_small", port, table),
          build_row("PO-BIG", "#{port}_big_low", port, table),
          build_row("PO-BIG", "#{port}_big_high", port, table)
        ]
      else
        [
          build_row("PO-SMALL", "#{port}_small", port, table),
          build_row("PO-BIG", "plain_big_low", port, table),
          build_row("PO-BIG", "plain_big_high", port, table)
        ]
      end
    end

    def build_row(po, literal_key, port, table)
      literal, decimal = LITERALS[literal_key.to_sym]
      Row.new(po: po, literal: literal, expected_decimal: decimal,
              port: port, table: table)
    end

    def order(rows)
      rows.reverse! if @row_order == :reversed
    end

    def bind_physical_rows(rows)
      rows.each_with_index { |row, index| row.physical_row = index + 2 }
    end

    def build_metadata(candidate)
      convention = CONVENTIONS[candidate]
      parent_spec = format_spec(convention)
      child_spec = @same_decimal_string_object ? parent_spec : format_spec(convention)
      {
        "@context" => "http://www.w3.org/ns/csvw",
        "tables" => [
          table_description("pricing.csv", parent_spec),
          table_description("invoices.csv", child_spec, foreign_key: true)
        ]
      }.tap { |metadata| apply_declaration_level(metadata, parent_spec, child_spec) }
    end

    def format_spec(convention)
      spec = {
        "decimalChar" => convention[:decimal].dup,
        "groupChar" => convention[:grouping].dup
      }
      spec["pattern"] = convention[:pattern] if @strict
      { "base" => "decimal", "format" => spec }
    end

    def table_description(filename, datatype, foreign_key: false)
      description = {
        "url" => filename,
        "tableSchema" => {
          "columns" => [
            { "name" => "po", "titles" => "po", "datatype" => "string" },
            { "name" => "amount", "titles" => "amount" }
          ],
          "primaryKey" => ["po", "amount"]
        }
      }
      description["tableSchema"]["columns"][1]["datatype"] = datatype if @declaration_level == :column
      if foreign_key
        description["tableSchema"]["foreignKeys"] = [{
          "columnReference" => ["po", "amount"],
          "reference" => {
            "resource" => "pricing.csv",
            "columnReference" => ["po", "amount"]
          }
        }]
      end
      description
    end

    def apply_declaration_level(metadata, parent_spec, child_spec)
      case @declaration_level
      when :table
        metadata["tables"][0]["tableSchema"]["datatype"] = parent_spec
        metadata["tables"][1]["tableSchema"]["datatype"] = child_spec
      when :shared
        metadata["datatype"] = parent_spec
      end
    end
  end

  # Runs every candidate in turn against a fresh deep copy of the CSV rows and
  # returns, per candidate, the collected errors and the loaded table group.
  def self.run_candidates(batch)
    batch.candidate_order.each_with_object({}) do |candidate, results|
      metadata = deep_dup(batch.metadata[candidate])
      table_group = Csvlint::Csvw::TableGroup.from_json(BASE_URL + "metadata.json", metadata)
      rows = deep_dup(batch.tables)
      errors, errors_by_table = validate(table_group, rows)
      results[candidate] = {
        errors: errors,
        errors_by_table: errors_by_table,
        table_group: table_group,
        rows: rows,
        metadata: metadata
      }
    end
  end

  # Returns the flat error list plus a map of table filename to the errors
  # raised while validating that table.
  def self.validate(table_group, rows)
    errors = []
    errors_by_table = Hash.new { |hash, key| hash[key] = [] }
    rows.each do |url, csv_rows|
      table_group.validate_header(csv_rows[0], url, true)
      table_errors = table_group.errors.dup
      csv_rows[1..-1].each_with_index do |values, index|
        table_group.validate_row(values, index + 2, [], url, true)
        table_errors += table_group.errors
      end
      errors_by_table[File.basename(url)] += table_errors
      errors += table_errors
    end
    table_group.validate_foreign_keys
    foreign_key_errors = table_group.errors
    foreign_key_errors.each do |error|
      source = error.constraints.dig("from", "url")
      errors_by_table[File.basename(source.to_s)] << error if source
    end
    [errors + foreign_key_errors, errors_by_table]
  end

  def self.deep_dup(object)
    Marshal.load(Marshal.dump(object))
  end

  # Returns, per table filename, the object id of the decimalChar String used
  # at column level, so tests can assert shared vs distinct string objects.
  def self.decimal_char_identity(metadata)
    metadata["tables"].each_with_object({}) do |table, identity|
      schema = table["tableSchema"]
      datatype = schema["columns"][1]["datatype"] || schema["datatype"] || metadata["datatype"]
      identity[table["url"]] = datatype["format"]["decimalChar"].object_id
    end
  end

  # Classifies a failure so a single-table test cannot mistake one regression
  # for another.
  def self.classify(error)
    case error.type
    when :invalid_decimal then :column_format
    when :unmatched_foreign_key_reference then :composite_foreign_key
    when :multiple_matched_rows then :ambiguous_parent_row
    when :duplicate_key then :rounded_key_collision
    else error.type
    end
  end
end
