# frozen_string_literal: true

require 'zip'

# Builds minimal xlsx packages from plain cell descriptors so the audit
# specs can craft exact formula and cache states without a spreadsheet
# application.
#
# A cell descriptor is a hash:
#   { ref: 'B2', type: 'n', value: '20',
#     formula: { text: 'A2*2', type: 'shared', si: '0', ref: 'B2:B3' } }
# A shared member omits :text and only carries type/si. Omitting :value
# writes a formula cell without a cached <v>.
class WorkbookBuilder
  SPREADSHEETML_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
  RELATIONSHIPS_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'

  def initialize(sheets)
    @sheets = sheets
  end

  def write_to(path)
    File.binwrite(path, zip_bytes)
    path
  end

  def zip_bytes
    stream = Zip::OutputStream.write_buffer do |zip|
      write_content_types(zip)
      write_root_rels(zip)
      write_workbook(zip)
      write_workbook_rels(zip)
      write_styles(zip)
      @sheets.each_with_index do |(_name, cells), index|
        write_worksheet(zip, "xl/worksheets/sheet#{index + 1}.xml", cells)
      end
    end
    stream.string
  end

  private

  def write_content_types(zip)
    overrides = @sheets.each_with_index.map do |(_name, _cells), index|
      %(<Override PartName="/xl/worksheets/sheet#{index + 1}.xml" ) +
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    end
    zip.put_next_entry('[Content_Types].xml')
    zip.write(<<~XML)
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
        <Default Extension="xml" ContentType="application/xml"/>
        <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
        <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
        <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
        #{overrides.join("\n")}
      </Types>
    XML
  end

  def write_root_rels(zip)
    zip.put_next_entry('_rels/.rels')
    zip.write(<<~XML)
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
        <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
      </Relationships>
    XML
  end

  def write_workbook(zip)
    entries = @sheets.each_with_index.map do |(name, _cells), index|
      %(<sheet name="#{escape(name)}" sheetId="#{index + 1}" r:id="rId#{index + 1}"/>)
    end
    zip.put_next_entry('xl/workbook.xml')
    zip.write(<<~XML)
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <workbook xmlns="#{SPREADSHEETML_NS}" xmlns:r="#{RELATIONSHIPS_NS}">
        <sheets>
          #{entries.join("\n")}
        </sheets>
      </workbook>
    XML
  end

  def write_workbook_rels(zip)
    entries = @sheets.each_with_index.map do |(_name, _cells), index|
      %(<Relationship Id="rId#{index + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet#{index + 1}.xml"/>)
    end
    entries << %(<Relationship Id="rId#{@sheets.length + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>)
    zip.put_next_entry('xl/_rels/workbook.xml.rels')
    zip.write(<<~XML)
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
        #{entries.join("\n")}
      </Relationships>
    XML
  end

  def write_styles(zip)
    zip.put_next_entry('xl/styles.xml')
    zip.write(<<~XML)
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <styleSheet xmlns="#{SPREADSHEETML_NS}">
        <cellXfs count="1">
          <xf numFmtId="2"/>
        </cellXfs>
      </styleSheet>
    XML
  end

  def write_worksheet(zip, entry, cells)
    zip.put_next_entry(entry)
    zip.write(<<~XML)
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <worksheet xmlns="#{SPREADSHEETML_NS}" xmlns:r="#{RELATIONSHIPS_NS}">
        <sheetData>
          #{rows_xml(cells)}
        </sheetData>
      </worksheet>
    XML
  end

  def rows_xml(cells)
    cells.group_by { |cell| cell[:ref][/\d+/].to_i }.sort.map do |row_number, row_cells|
      <<~XML
        <row r="#{row_number}">
          #{row_cells.map { |cell| cell_xml(cell) }.join("\n")}
        </row>
      XML
    end.join("\n")
  end

  def cell_xml(cell)
    attributes = ["r=\"#{cell[:ref]}\""]
    attributes << "t=\"#{cell[:type]}\"" if cell[:type]
    inner = +''
    inner << formula_xml(cell[:formula]) if cell[:formula]
    inner << "<v>#{cell[:value]}</v>" unless cell[:value].nil?
    "<c #{attributes.join(' ')}>#{inner}</c>"
  end

  def formula_xml(formula)
    attributes = []
    attributes << "t=\"#{formula[:type]}\"" if formula[:type]
    attributes << "si=\"#{formula[:si]}\"" if formula[:si]
    attributes << "ref=\"#{formula[:ref]}\"" if formula[:ref]
    return "<f #{attributes.join(' ')}/>" if formula[:text].nil?

    "<f #{attributes.join(' ')}>#{formula[:text]}</f>"
  end

  def escape(text)
    text.gsub('&', '&amp;').gsub('<', '&lt;').gsub('>', '&gt;').gsub('"', '&quot;')
  end
end
