# frozen_string_literal: true

module Creek
  class CacheAudit
    REASON_MESSAGES = {
      unsupported_formula: 'formula is outside the supported scope',
      missing_cache: 'no cached value is stored for the cell',
      missing_reference: 'the formula references a cell that does not exist',
      circular_reference: 'the formula takes part in a circular reference',
      layout_mismatch: 'the cell is missing from the revised workbook'
    }.freeze

    attr_reader :approved, :revised, :findings

    def self.audit(approved_book, revised_book)
      new(approved_book, revised_book)
    end

    def initialize(approved_book, revised_book)
      @approved = Snapshot.new(approved_book)
      @revised = Snapshot.new(revised_book)
      @results = {}
      @findings = build_findings
    end

    def valid_findings
      findings.select(&:valid?)
    end

    def stale_findings
      findings.select(&:stale?)
    end

    def error_findings
      findings.select(&:error?)
    end

    def verdict(sheet, ref)
      findings.find { |finding| finding.sheet == sheet && finding.ref == ref }
    end

    private

    def build_findings
      formula_cells = @approved.sheet_names.flat_map do |sheet|
        @approved.cells(sheet).values.select(&:formula?).map do |cell|
          [sheet, cell.ref]
        end
      end

      formula_cells.sort_by { |sheet, ref| [sheet, row_of(ref), column_index_of(ref)] }
                   .map { |sheet, ref| finding_for(sheet, ref) }
    end

    def finding_for(sheet, ref)
      result = evaluate(sheet, ref, [])
      approved_cell = @approved.cell(sheet, ref)
      revised_cell = @revised.cell(sheet, ref)

      Finding.new(
        sheet: sheet,
        ref: ref,
        status: result[:status],
        reason_codes: result[:reason_codes],
        reasons: result[:reason_codes].map { |code| REASON_MESSAGES[code] },
        evidence: result[:evidence],
        approved_cache: approved_cell&.value,
        revised_cache: revised_cell&.value
      )
    end

    # Depth-first walk over the dependency graph. +stack+ holds the keys
    # currently being evaluated, so a key seen twice is a cycle. The hash
    # returned for every node carries :status, :reason_codes and
    # :evidence (the chain that proves a stale cache).
    def evaluate(sheet, ref, stack)
      key = "#{sheet}!#{ref}"
      return @results[key] if @results.key?(key)
      return circular_result(key) if stack.include?(key)

      revised_cell = @revised.cell(sheet, ref)
      unless revised_cell
        return memoize(key, error_result(:layout_mismatch))
      end

      reason_codes = []
      references = parse_references(sheet, revised_cell, reason_codes)
      next_stack = stack + [key]

      check_dependencies(references, next_stack, reason_codes)
      reason_codes.concat(missing_cache_codes(sheet, ref))
      reason_codes.uniq!

      evidence = changed_evidence(sheet, ref, references, next_stack, reason_codes)

      status = reason_codes.any? ? :error : (evidence.any? ? :stale : :valid)
      memoize(key, status: status, reason_codes: reason_codes, evidence: evidence)
    end

    def parse_references(sheet, cell, reason_codes)
      return [] unless cell.formula?

      if %i[array data_table].include?(cell.formula_kind) || cell.formula.nil?
        reason_codes << :unsupported_formula
        return []
      end

      Creek::Formula::Parser.references(cell.formula).map do |target_sheet, reference|
        [target_sheet || sheet, reference]
      end
    rescue Creek::Formula::Parser::UnsupportedFormula
      reason_codes << :unsupported_formula
      []
    end

    def check_dependencies(references, stack, reason_codes)
      references.each do |target_sheet, reference|
        target_ref = cell_ref_of(reference)
        unless @revised.sheet_exists?(target_sheet) &&
               @revised.cell(target_sheet, target_ref)
          reason_codes << :missing_reference
          next
        end

        target = @revised.cell(target_sheet, target_ref)
        next unless target.formula?

        # A cache can only be certified when every cell on its evidence
        # chain is auditable, so error reasons propagate to dependents.
        reason_codes.concat(evaluate(target_sheet, target_ref, stack)[:reason_codes])
      end
    end

    def changed_evidence(sheet, ref, references, stack, reason_codes)
      return [] if reason_codes & %i[unsupported_formula missing_reference
                                     circular_reference] != []

      own_key = "#{sheet}!#{ref}"
      return [own_key] if formula_changed?(sheet, ref)

      references.each do |target_sheet, reference|
        target_ref = cell_ref_of(reference)
        target = @revised.cell(target_sheet, target_ref)
        if target&.formula?
          dependency = evaluate(target_sheet, target_ref, stack + [own_key])
          next unless dependency[:status] == :stale

          return [own_key] + dependency[:evidence]
        elsif value_changed?(target_sheet, target_ref)
          return [own_key, "#{target_sheet}!#{target_ref}"]
        end
      end
      []
    end

    def formula_changed?(sheet, ref)
      approved_formula = normalized_formula(@approved.cell(sheet, ref))
      revised_formula = normalized_formula(@revised.cell(sheet, ref))
      approved_formula != revised_formula
    end

    def normalized_formula(cell)
      return nil unless cell&.formula

      cell.formula.delete(' ').delete("\t").sub(/\A=/, '').upcase
    end

    def value_changed?(sheet, ref)
      approved_cell = @approved.cell(sheet, ref)
      revised_cell = @revised.cell(sheet, ref)
      return false if approved_cell.nil? && revised_cell.nil?
      return true if approved_cell.nil? || revised_cell.nil?

      !values_equal?(approved_cell.value, revised_cell.value)
    end

    def values_equal?(approved_value, revised_value)
      return approved_value == revised_value if approved_value.nil? || revised_value.nil?

      if numeric?(approved_value) && numeric?(revised_value)
        Rational(approved_value) == Rational(revised_value)
      else
        approved_value == revised_value
      end
    end

    def missing_cache_codes(sheet, ref)
      codes = []
      codes << :missing_cache if blank_value?(@approved.cell(sheet, ref))
      codes << :missing_cache if blank_value?(@revised.cell(sheet, ref))
      codes
    end

    def blank_value?(cell)
      cell&.value.nil? || cell.value.empty?
    end

    def numeric?(text)
      return false if text.nil?

      Float(text)
      true
    rescue ArgumentError, TypeError
      false
    end

    def cell_ref_of(reference)
      column, row = reference
      "#{column}#{row}"
    end

    def column_index_of(ref)
      Creek::Formula::Translator.column_index(ref[/[A-Za-z]+/].upcase)
    end

    def row_of(ref)
      ref[/[0-9]+/].to_i
    end

    def circular_result(key)
      { status: :error, reason_codes: [:circular_reference], evidence: [key] }
    end

    def error_result(code)
      { status: :error, reason_codes: [code], evidence: [] }
    end

    def memoize(key, result)
      @results[key] = result
      result
    end
  end
end
