# frozen_string_literal: true

require 'stringio'

# Builds minimal in-memory DBF files so reconciliation specs can exercise the
# ordinary DBF::Table read port without shipping extra binary fixtures.
module DbfForge
  module_function

  def column(name, type, length, decimal = 0)
    bytes = (+"\x00").b * 32
    encoded = name.to_s.b[0, 11]
    bytes[0, encoded.bytesize] = encoded
    bytes.setbyte(11, type.ord)
    bytes.setbyte(16, length & 0xFF)
    bytes.setbyte(17, decimal & 0xFF)
    bytes
  end

  # Each record is a delete flag followed by the column bytes concatenated.
  def record(cells, deleted: false)
    flag = deleted ? "\x2A".b : ' '.b
    flag + cells.map { |cell| cell.to_s.b }.join
  end

  def table(version:, columns:, records:, name: nil)
    descriptors = columns.join
    body = records.join
    header_length = 32 + descriptors.bytesize + 1
    record_length = 1 + columns.sum { |descriptor| descriptor.getbyte(16) }
    header = (+"\x00").b * 32
    header.setbyte(0, version)
    header[4, 4] = [records.size].pack('V')
    header[8, 2] = [header_length].pack('v')
    header[10, 2] = [record_length].pack('v')
    DBF::Table.new(StringIO.new(header + descriptors + "\x0D".b + body), nil, nil, name:)
  end

  def currency_cell(integer)
    [integer].pack('q<')
  end

  def number_cell(text, width)
    text.to_s.rjust(width)
  end

  def blank_cell(width)
    ' ' * width
  end
end
