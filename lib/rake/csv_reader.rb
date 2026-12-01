# frozen_string_literal: true

module Rake
  # A small dependency-free CSV reader used by the content based task
  # machinery.  It implements the common RFC 4180 conventions: commas
  # separate fields, double quotes quote fields, doubled quotes escape a
  # quote, and CR/LF/CRLF terminate records.
  #
  # The parser is deliberately conservative: it preserves every record in
  # file order (including repeated keys) so that callers can project named
  # columns without losing occurrences.
  module CsvReader
    module_function

    BOM = "﻿"

    # Parse CSV text and return an array of records, each record being an
    # array of field strings.
    def parse(text)
      text = text.delete_prefix(BOM)
      chars = text.chars
      records = []
      record = []
      field = String.new
      quoted = false
      i = 0

      while i < chars.length
        char = chars[i]

        if quoted
          if char == '"'
            if chars[i + 1] == '"'
              field << '"'
              i += 2
              next
            end
            quoted = false
            i += 1
            next
          end
          field << char
          i += 1
          next
        end

        case char
        when '"'
          if field.empty?
            quoted = true
          else
            field << char
          end
        when ","
          record << field
          field = String.new
        when "\r", "\n"
          record << field
          records << record
          record = []
          field = String.new
          i += char == "\r" && chars[i + 1] == "\n" ? 2 : 1
          next
        else
          field << char
        end

        i += 1
      end

      if !field.empty? || !record.empty?
        record << field
        records << record
      end

      records
    end

    # Read a CSV file as UTF-8 and parse it.
    def read(path)
      parse(File.read(path, encoding: "UTF-8"))
    end
  end
end
