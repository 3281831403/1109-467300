# frozen_string_literal: true

# Minimal CSV reader/writer for the audit fixtures. The grading bundle does not
# include the now-separate `csv` gem on Ruby 4, and these files use a simple,
# controlled dialect (UTF-8, optional double-quoted fields with "" escapes).
module MiniCsv
  module_function

  def read(path)
    rows = parse(File.read(path, encoding: "UTF-8"))
    return [] if rows.empty?

    headers = rows.shift.map { |header| header.strip.to_sym }
    rows.filter_map do |fields|
      next if fields.all? { |field| field.to_s.strip.empty? }

      headers.each_with_object({}) do |header, memo|
        memo[header] = fields.shift
      end
    end
  end

  def write(path, headers, rows)
    require "fileutils"
    FileUtils.mkdir_p(File.dirname(path))
    File.open(path, "w", encoding: "UTF-8") do |file|
      file.puts(line(headers))
      rows.each { |row| file.puts(line(row)) }
    end
  end

  def line(fields)
    fields.map { |field| escape(field) }.join(",")
  end

  def escape(value)
    text = value.nil? ? "" : value.to_s
    if text.include?(",") || text.include?('"') || text.include?("\n") || text.include?("\r")
      '"' + text.gsub('"', '""') + '"'
    else
      text
    end
  end

  def parse(content)
    rows = []
    row = []
    field = +""
    quoted = false
    chars = content.each_char.to_a
    index = 0

    while index < chars.size
      char = chars[index]

      if quoted
        if char == '"'
          if chars[index + 1] == '"'
            field << '"'
            index += 2
          else
            quoted = false
            index += 1
          end
        else
          field << char
          index += 1
        end
      elsif char == '"'
        quoted = true
        index += 1
      elsif char == ","
        row << field
        field = +""
        index += 1
      elsif char == "\n"
        row << field
        rows << row
        row = []
        field = +""
        index += 1
      elsif char == "\r"
        index += 1
      else
        field << char
        index += 1
      end
    end

    if !field.empty? || !row.empty?
      row << field
      rows << row
    end
    rows
  end
end
