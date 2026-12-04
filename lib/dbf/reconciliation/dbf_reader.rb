# frozen_string_literal: true

module DBF
  module Reconciliation
    # Builds reconciliation entries from an ordinary DBF::Table while keeping
    # amounts exact. Currency (Y) cells keep their signed ten-thousandths;
    # Number (N) cells are interpreted with the column's fixed-point decimal
    # definition. Both are returned as Rational. Everything else goes through
    # the normal DBF read port, so the table is still opened and read with
    # DBF::Table.new as usual.
    class DbfReader
      # @param table [DBF::Table]
      # @param name [String, nil] volume name used in Source locations
      def initialize(table, name: nil)
        @table = table
        @name = name || table.name
        @indexes = table.columns.each_with_index.to_h { |column, index| [column.name, index] }
      end

      attr_reader :name

      # @return [Array<DBF::Reconciliation::Entry>]
      def entries(currency:, product:, amount:)
        (0...@table.record_count).map do |row_index|
          entry_at(row_index, currency:, product:, amount:)
        end.compact
      end

      # @param row_index [Integer] zero-based DBF row number
      # @return [DBF::Reconciliation::Entry, nil] nil for a deleted row
      def entry_at(row_index, currency:, product:, amount:)
        record = @table.record(row_index)
        return nil unless record

        amount_index = column_index(amount)
        column = @table.columns[amount_index]
        exact, reported = extract_amount(record, amount_index, column)
        Entry.build(
          currency: record[currency].to_s,
          product: record[product].to_s,
          amount: exact,
          reported:,
          source: Source.new(@name, row_index, column.name, column.type)
        )
      end

      private

      def column_index(name)
        @indexes.fetch(name) { raise ArgumentError, "unknown column: #{name}" }
      end

      def extract_amount(record, index, column)
        raw = record.raw_value(index)
        if column.type == 'Y'
          amount = currency_amount(raw)
          amount.nil? ? [nil, false] : [amount, true]
        else
          number_amount(raw, column)
        end
      end

      # FoxPro Currency is a signed 64-bit count of ten-thousandths. An
      # all-space cell is a blank (missing report); an all-null cell is a
      # reported zero instead. A cell shorter than its 8-byte width is also
      # missing.
      def currency_amount(raw)
        return nil if raw.nil? || raw.bytesize < 8 || blank_cell?(raw)

        Rational(raw.unpack1('q<'), 10_000)
      end

      # Number cells are ASCII fixed point. All-space cells are missing
      # reports; otherwise the column's decimal count places the point when
      # the stored text omits it.
      def number_amount(raw, column)
        return [nil, false] if raw.nil? || blank_cell?(raw)

        [parse_fixed_point(raw.strip, column.decimal), true]
      end

      # A blank DBF cell is filled with 0x20 spaces. Null bytes are stored
      # data (a zero Currency value), so String#strip alone cannot decide.
      def blank_cell?(raw)
        raw.bytesize.zero? || raw.count(' ') == raw.bytesize
      end

      def parse_fixed_point(text, decimals)
        sign = text.start_with?('-') ? '-' : ''
        digits = text.delete('+-')
        raise ArgumentError, "not a fixed-point number: #{text.inspect}" unless digits.match?(/\A\d+(\.\d+)?\z/)

        return Rational(text) if digits.include?('.') || decimals.zero?

        padded = digits.rjust(decimals + 1, '0')
        fractional = padded[-decimals..]
        whole = padded[0...-decimals]
        Rational("#{sign}#{whole}.#{fractional}")
      end
    end
  end
end
