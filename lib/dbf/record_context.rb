# frozen_string_literal: true

module DBF
  # Immutable per-table state shared by every record during decoding
  RecordContext = Data.define(:columns, :version, :memo, :column_offsets) do
    # @param index [Integer] column position
    # @return [DBF::Column, nil]
    def column_at(index)
      columns[index]
    end

    # Byte offset of a column within a record body.
    #
    # @param index [Integer] column position
    # @return [Integer]
    def column_offset(index)
      offsets = column_offsets
      if offsets
        offsets[index]
      else
        columns[0, index].sum { |column| column.length }
      end
    end
  end
end
