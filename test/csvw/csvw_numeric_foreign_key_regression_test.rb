require 'minitest/autorun'
require_relative '../support/csvw_numeric_batch'

# Long-lived regression for CSVW imports where one batch is delivered across
# two tables that must obey the same supplier number convention. The monthly
# report does not name a format, so the two metadata candidates are tried in
# order and a candidate is only admitted when it satisfies every column format
# and the composite foreign key for the whole batch.
#
# These tests pin three regressions that single-table cases cannot tell apart:
#   1. input literals rewritten by an earlier validation (mutating parse),
#   2. an already-typed decimal being parsed a second time (double parse),
#   3. a large amount rounding onto the same value inside a composite key.
class CsvwNumericForeignKeyRegressionTest < Minitest::Test
  include CsvwNumericBatch

  BIG_LOW = BigDecimal("9007199254740992.00")
  BIG_HIGH = BigDecimal("9007199254740993.00")

  # --------------------------------------------------------------------------
  # Independent decimal and per-original-row expectations on the happy path
  # --------------------------------------------------------------------------

  def test_strict_batch_admits_exactly_one_candidate_for_each_port
    [:us, :eu].each do |port|
      batch = Builder.new(strict: true, parent_port: port, child_port: port).build
      results = CsvwNumericBatch.run_candidates(batch)

      passing = results.select { |_, r| r[:errors].empty? }.keys
      assert_equal [port], passing, "only the #{port} candidate must admit the batch"

      table_group = results[port][:table_group]
      assert_decimal_expectations(batch, results[port][:rows])
      assert_composite_key_points_at_exact_parent_row(table_group, port)
      assert_large_amounts_remain_distinct_keys(table_group)
    end
  end

  def test_non_strict_batch_uses_effective_separator_rules_per_source_table
    batch = Builder.new(strict: false, parent_port: :us, child_port: :us).build
    results = CsvwNumericBatch.run_candidates(batch)

    # Object formats do not gate at column level; the effective rule is proved
    # by the independently expected decimals and the exact composite parent key.
    assert_empty results[:us][:errors]
    assert_decimal_expectations(batch, results[:us][:rows])
    assert_composite_key_points_at_exact_parent_row(results[:us][:table_group], :us)
  end

  # --------------------------------------------------------------------------
  # Candidate order permutation: a failing candidate is always tried first
  # --------------------------------------------------------------------------

  def test_failing_candidate_is_validated_before_the_successful_one
    batch = Builder.new(strict: true, candidate_order: [:eu, :us]).build
    results = CsvwNumericBatch.run_candidates(batch)

    assert_equal [:eu, :us], results.keys
    refute_empty results[:eu][:errors], "the first candidate must fail"
    assert_empty results[:us][:errors], "the second candidate must still admit the batch"
    assert_equal :column_format, CsvwNumericBatch.classify(results[:eu][:errors].first)
  end

  def test_admission_does_not_depend_on_candidate_order
    orders = [[:us, :eu], [:eu, :us]]
    passing = orders.map do |order|
      batch = Builder.new(strict: true, candidate_order: order).build
      CsvwNumericBatch.run_candidates(batch).select { |_, r| r[:errors].empty? }.keys
    end
    assert_equal [[:us], [:us]], passing
  end

  # --------------------------------------------------------------------------
  # Physical row order permutation: failures name the real original row
  # --------------------------------------------------------------------------

  def test_failure_row_tracks_the_real_physical_row_under_reversed_order
    natural = Builder.new(strict: true, row_order: :natural,
                          parent_port: :us, child_port: :eu).build
    reversed = Builder.new(strict: true, row_order: :reversed,
                           parent_port: :us, child_port: :eu).build

    natural_error = small_amount_error(CsvwNumericBatch.run_candidates(natural)[:us], "1.234,50")
    reversed_error = small_amount_error(CsvwNumericBatch.run_candidates(reversed)[:us], "1.234,50")

    assert_equal :invalid_decimal, natural_error.type
    assert_equal physical_row_of(natural, INVOICES_URL, "1.234,50"), natural_error.row
    assert_equal 2, natural_error.row, "the EU invoice small amount is the first data row"

    assert_equal :invalid_decimal, reversed_error.type
    assert_equal physical_row_of(reversed, INVOICES_URL, "1.234,50"), reversed_error.row
    assert_equal 3, reversed_error.row, "after reversal the small amount lands on row 3"
  end

  # --------------------------------------------------------------------------
  # Shared vs distinct decimal-char string objects
  # --------------------------------------------------------------------------

  def test_shared_and_distinct_decimal_string_objects_both_admit
    [true, false].each do |shared|
      batch = Builder.new(strict: true, same_decimal_string_object: shared).build
      identity = CsvwNumericBatch.decimal_char_identity(batch.metadata[:us])

      if shared
        assert_equal identity.values.uniq.length, 1
      else
        assert_equal identity.values.uniq.length, 2
      end

      results = CsvwNumericBatch.run_candidates(batch)
      assert_empty results[:us][:errors]
      assert_includes results[:eu][:errors].map { |e| CsvwNumericBatch.classify(e) }, :column_format
    end
  end

  # --------------------------------------------------------------------------
  # Mixed conventions: each table has a passing candidate, never the same one
  # --------------------------------------------------------------------------

  def test_strict_mixed_conventions_fail_with_column_format_classification
    batch = Builder.new(strict: true, parent_port: :us, child_port: :eu).build
    results = CsvwNumericBatch.run_candidates(batch)

    assert_empty results.select { |_, r| r[:errors].empty? }.keys, "no candidate may admit the batch"

    tables_with_column_gate_errors = lambda do |result|
      result[:errors_by_table]
            .select { |_, errs| errs.any? { |e| e.type == :invalid_decimal } }
            .keys
    end
    assert_equal ["invoices.csv"], tables_with_column_gate_errors.call(results[:us]),
                 "the US candidate's column gate only rejects the EU child"
    assert_equal ["pricing.csv"], tables_with_column_gate_errors.call(results[:eu]),
                 "the EU candidate's column gate only rejects the US parent"

    results.each do |candidate, r|
      gate = r[:errors].select { |e| e.type == :invalid_decimal }
      refute_empty gate, "#{candidate} must fail the column format gate"
      gate.each { |e| assert_equal :column_format, CsvwNumericBatch.classify(e) }
    end
  end

  def test_non_strict_mixed_conventions_only_fail_on_the_composite_foreign_key
    batch = Builder.new(strict: false, parent_port: :us, child_port: :eu).build
    results = CsvwNumericBatch.run_candidates(batch)

    assert_empty results.select { |_, r| r[:errors].empty? }.keys
    results.each do |candidate, r|
      refute_includes r[:errors].map(&:type), :invalid_decimal,
                      "#{candidate}: each table parses on its own, so columns look valid"
      assert_includes r[:errors].map { |e| CsvwNumericBatch.classify(e) },
                      :composite_foreign_key
      error = r[:errors].find { |e| e.type == :unmatched_foreign_key_reference }
      assert_equal "invoices.csv", error.constraints.dig("from", "url")
      assert_equal "pricing.csv", error.constraints.dig("to", "url")
      assert_nil error.column, "a composite key failure cannot name a single column"
    end
  end

  # --------------------------------------------------------------------------
  # Regression 1: an earlier validation must not rewrite the input literals
  # --------------------------------------------------------------------------

  def test_validation_does_not_mutate_input_literals_and_can_be_replayed
    # A failing candidate is tried first; only the second one admits the batch.
    batch = Builder.new(strict: true, candidate_order: [:eu, :us]).build
    literal_snapshot = CsvwNumericBatch.deep_dup(batch.tables)
    metadata_snapshot = CsvwNumericBatch.deep_dup(batch.metadata)

    first = CsvwNumericBatch.run_candidates(batch)
    refute_empty first[:eu][:errors], "first candidate fails"
    assert_empty first[:us][:errors], "second candidate admits the batch"

    # Replay the exact same batch and metadata objects: the verdict must be
    # identical even though a failing run already touched these objects.
    second = CsvwNumericBatch.run_candidates(batch)
    assert_equal first.keys, second.keys
    second.each { |candidate, r| assert_equal first[candidate][:errors].map(&:type), r[:errors].map(&:type) }

    assert_equal literal_snapshot, batch.tables, "source literals stay byte-identical"
    assert_equal metadata_snapshot, batch.metadata, "source metadata stays literal hashes"
  end

  def test_frozen_literals_survive_a_full_validation
    batch = Builder.new(strict: true).build
    # Row arrays stay mutable because the validator writes typed values back
    # into them; the input string literals themselves are frozen, which is what
    # a mutating parser would have broken.
    frozen = batch.tables.transform_values do |csv_rows|
      csv_rows.map { |row| row.map { |cell| cell.is_a?(String) ? cell.dup.freeze : cell } }
    end
    literal_snapshot = CsvwNumericBatch.deep_dup(batch.tables)

    errors = nil
    assert_silent do
      table_group = Csvlint::Csvw::TableGroup.from_json(
        BASE_URL + "metadata.json", CsvwNumericBatch.deep_dup(batch.metadata[:us])
      )
      errors, = CsvwNumericBatch.validate(table_group, frozen)
    end
    assert_empty errors
    # the typed value now occupies the cell, but the original literals remain intact
    assert_kind_of BigDecimal, frozen[PRICING_URL][1][1]
    assert_equal literal_snapshot, batch.tables
    assert_equal "1,234.50", literal_snapshot[PRICING_URL][1][1]
  end

  # --------------------------------------------------------------------------
  # Regression 2: already typed decimals must not be parsed a second time
  # --------------------------------------------------------------------------

  def test_revalidating_typed_rows_does_not_reparse_decimals
    batch = Builder.new(strict: false).build
    first = CsvwNumericBatch.run_candidates(batch)[:us]
    typed_rows = first[:rows]

    assert_kind_of BigDecimal, typed_rows[PRICING_URL][1][1]

    table_group = Csvlint::Csvw::TableGroup.from_json(
      BASE_URL + "metadata.json", CsvwNumericBatch.deep_dup(batch.metadata[:us])
    )
    errors = nil
    assert_silent { errors, = CsvwNumericBatch.validate(table_group, typed_rows) }
    assert_empty errors
  end

  # --------------------------------------------------------------------------
  # Regression 3: large amounts must not collapse inside the composite key
  # --------------------------------------------------------------------------

  def test_large_amounts_one_apart_remain_two_real_keys
    batch = Builder.new(strict: false).build
    table_group = CsvwNumericBatch.run_candidates(batch)[:us][:table_group]
    pricing = table_group.tables[PRICING_URL]

    big_keys = pricing.primary_key_values.keys.select { |po, _| po == "PO-BIG" }
    assert_equal 2, big_keys.length, "the two large amounts must not round into one key"
    amounts = big_keys.map(&:last).sort
    assert_equal [BIG_LOW, BIG_HIGH], amounts
    refute_equal amounts.first.hash, amounts.last.hash

    assert_empty pricing.errors.select { |e| e.type == :duplicate_key }
    reference_map = pricing.foreign_key_reference_values.values.first
    high_key = reference_map.keys.find { |po, amount| po == "PO-BIG" && amount == BIG_HIGH }
    assert_equal [4], reference_map[high_key], "the invoice points at the high pricing row only"
  end

  # --------------------------------------------------------------------------
  # Column override pair: only the affected real key changes
  # --------------------------------------------------------------------------

  def test_column_level_override_only_changes_the_affected_key
    literal = "1.234,50"
    eu_format = { "base" => "decimal",
                  "format" => { "decimalChar" => ",", "groupChar" => ".", "pattern" => "#.##0,00" } }
    us_format = { "base" => "decimal",
                  "format" => { "decimalChar" => ".", "groupChar" => ",", "pattern" => "#,##0.00" } }

    eu_column = build_column(eu_format)
    us_column = build_column(us_format)

    assert_equal BigDecimal("1234.50"), eu_column.validate(literal.dup, 2)
    assert_equal({ invalid: literal }, us_column.validate(literal.dup, 2))
    assert_includes us_column.errors.map(&:type), :invalid_decimal
  end

  # --------------------------------------------------------------------------
  # Declaration levels: column, table and shared metadata all carry the rules
  # --------------------------------------------------------------------------

  def test_number_rules_can_be_declared_at_all_three_levels
    [:column, :table, :shared].each do |level|
      batch = Builder.new(declaration_level: level, strict: false).build
      results = CsvwNumericBatch.run_candidates(batch)
      assert_empty results[:us][:errors], "#{level} level declaration must admit the batch"
      formats = results[:us][:table_group].tables.values.map do |table|
        table.columns[1].datatype["format"]
      end
      assert(formats.all? { |f| f.decimal_separator == "." && f.grouping_separator == "," })
    end
  end

  def test_shared_metadata_reuses_one_format_object_across_tables
    batch = Builder.new(declaration_level: :shared, strict: false).build
    table_group = CsvwNumericBatch.run_candidates(batch)[:us][:table_group]
    formats = table_group.tables.values.map { |t| t.columns[1].datatype["format"] }
    assert_same formats.first, formats.last
  end

  private

  def assert_decimal_expectations(batch, validated_rows)
    batch.rows_by_url.each do |url, rows|
      rows.each do |row|
        array_index = row.physical_row - 1
        actual = validated_rows[url][array_index][1]
        assert_kind_of BigDecimal, actual, "#{File.basename(url)} row #{row.physical_row}"
        assert_equal row.expected_decimal, actual
        assert_equal row.literal, batch.tables[url][array_index][1],
                     "original literal is preserved separately from the typed value"
      end
    end
  end

  def assert_composite_key_points_at_exact_parent_row(table_group, port)
    pricing = table_group.tables[PRICING_URL]
    reference_map = pricing.foreign_key_reference_values.values.first
    small_key = reference_map.keys.find { |po, _| po == "PO-SMALL" }
    assert_equal [2], reference_map[small_key]

    high_key = reference_map.keys.find { |po, amount| po == "PO-BIG" && amount == BIG_HIGH }
    refute_nil high_key, "#{port} candidate must keep the high amount reachable as a real parent key"
    assert_equal [4], reference_map[high_key]
  end

  def assert_large_amounts_remain_distinct_keys(table_group)
    keys = table_group.tables[PRICING_URL].primary_key_values.keys
    big_amounts = keys.select { |po, _| po == "PO-BIG" }.map(&:last)
    assert_equal [BIG_LOW, BIG_HIGH], big_amounts.sort
  end

  def small_amount_error(result, literal)
    result[:errors].find do |error|
      error.type == :invalid_decimal && error.content == literal
    end
  end

  def physical_row_of(batch, url, literal)
    batch.tables[url].index { |po, amount| amount == literal } + 1
  end

  def build_column(datatype)
    Csvlint::Csvw::Column.from_json(
      2,
      { "name" => "amount", "titles" => "amount", "datatype" => datatype },
      BASE_URL, "und", {}
    )
  end
end
