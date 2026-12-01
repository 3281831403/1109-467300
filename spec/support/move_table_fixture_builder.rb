# frozen_string_literal: true

require 'zip'
require 'fileutils'
require_relative '../../lib/creek/move_table/cell_ref'

# Minimal, deterministic XLSX writer for MoveTable specs and the checked-in
# scenario fixture. Produces real OOXML parts (shared strings, workbook
# defined names including sheet-local names, and list data validations)
# that Creek and the MoveTable engine parse.
class MoveTableXlsxBuilder
  Sheet = Struct.new(:name, :cells, :validations, keyword_init: true) do
    def set(cell_ref, value)
      cells[cell_ref.to_s] = value.to_s
      self
    end

    def validation(sqref, formula1)
      validations << [sqref.to_s, formula1.to_s]
      self
    end
  end

  def initialize
    @sheets = []
    @names = []
    @string_index = {}
    @strings = []
  end

  def sheet(name)
    created = Sheet.new(name: name, cells: {}, validations: [])
    @sheets << created
    created
  end

  def defined_name(name, formula, local_sheet_index: nil)
    @names << { name: name.to_s, formula: formula.to_s, local_sheet_index: local_sheet_index }
  end

  def write(path)
    FileUtils.mkdir_p(File.dirname(path))
    intern_strings
    Zip::File.open(path, create: true) do |zip|
      write_entry(zip, '[Content_Types].xml', content_types_xml)
      write_entry(zip, '_rels/.rels', root_rels_xml)
      write_entry(zip, 'xl/workbook.xml', workbook_xml)
      write_entry(zip, 'xl/_rels/workbook.xml.rels', workbook_rels_xml)
      write_entry(zip, 'xl/styles.xml', styles_xml)
      @sheets.each_with_index do |sheet, index|
        write_entry(zip, "xl/worksheets/sheet#{index + 1}.xml", worksheet_xml(sheet))
      end
      write_entry(zip, 'xl/sharedStrings.xml', shared_strings_xml)
    end
    path
  end

  private

  def write_entry(zip, name, content)
    zip.get_output_stream(name) { |stream| stream.write(content) }
  end

  def escape_xml(text)
    text.to_s.gsub('&', '&amp;').gsub('<', '&lt;').gsub('>', '&gt;').gsub('"', '&quot;')
  end

  def intern(value)
    return @string_index[value] if @string_index.key?(value)
    index = @strings.size
    @strings << value
    @string_index[value] = index
    index
  end

  def intern_strings
    @sheets.each { |sheet| sheet.cells.each_value { |value| intern(value) } }
  end

  def content_types_xml
    overrides = @sheets.each_with_index.map do |_sheet, index|
      %(<Override PartName="/xl/worksheets/sheet#{index + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>)
    end.join
    <<~XML
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
        <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
        <Default Extension="xml" ContentType="application/xml"/>
        <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
        <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
        <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
        #{overrides}
      </Types>
    XML
  end

  def styles_xml
    <<~XML
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
        <fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>
        <fills count="1"><fill><patternFill patternType="none"/></fill></fills>
        <borders count="1"><border/></borders>
        <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
        <cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>
        <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
      </styleSheet>
    XML
  end

  def root_rels_xml
    <<~XML
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
        <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
      </Relationships>
    XML
  end

  def workbook_rels_xml
    relationships = @sheets.each_with_index.map do |_sheet, index|
      %(<Relationship Id="rId#{index + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet#{index + 1}.xml"/>)
    end
    shared_rid = @sheets.size + 1
    relationships << %(<Relationship Id="rId#{shared_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>)
    styles_rid = @sheets.size + 2
    relationships << %(<Relationship Id="rId#{styles_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>)
    <<~XML
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
        #{relationships.join}
      </Relationships>
    XML
  end

  def workbook_xml
    sheet_nodes = @sheets.each_with_index.map do |sheet, index|
      %(<sheet name="#{escape_xml(sheet.name)}" sheetId="#{index + 1}" r:id="rId#{index + 1}"/>)
    end.join
    name_nodes = @names.map do |name|
      local = name[:local_sheet_index].nil? ? '' : %{ localSheetId="#{name[:local_sheet_index]}"}
      %(<definedName name="#{escape_xml(name[:name])}"#{local}>#{escape_xml(name[:formula])}</definedName>)
    end.join
    defined_names = name_nodes.empty? ? '' : "<definedNames>#{name_nodes}</definedNames>"
    <<~XML
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
        <sheets>#{sheet_nodes}</sheets>
        #{defined_names}
      </workbook>
    XML
  end

  def shared_strings_xml
    items = @strings.map { |value| "<si><t xml:space=\"preserve\">#{escape_xml(value)}</t></si>" }.join
    <<~XML
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="#{@strings.size}" uniqueCount="#{@strings.size}">#{items}</sst>
    XML
  end

  def worksheet_xml(sheet)
    rows = sheet.cells.group_by { |ref, _value| row_number(ref) }
    row_nodes = rows.sort.map do |row_number, cells|
      cell_nodes = cells.sort_by { |ref, _| column_index(ref) }.map do |ref, value|
        %(<c r="#{ref}" t="s"><v>#{intern(value)}</v></c>)
      end.join
      %(<row r="#{row_number}">#{cell_nodes}</row>)
    end.join

    validation_nodes = sheet.validations.map do |sqref, formula|
      %(<dataValidation type="list" allowBlank="1" showErrorMessage="1" sqref="#{escape_xml(sqref)}"><formula1>#{escape_xml(formula)}</formula1></dataValidation>)
    end.join
    validations = validation_nodes.empty? ? '' : %(<dataValidations count="#{sheet.validations.size}">#{validation_nodes}</dataValidations>)

    <<~XML
      <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
      <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
        <dimension ref="A1:Z#{max_row(sheet)}"/>
        <sheetViews><sheetView workbookViewId="0"/></sheetViews>
        <sheetFormatPr defaultRowHeight="15"/>
        <sheetData>#{row_nodes}</sheetData>
        #{validations}
      </worksheet>
    XML
  end

  def row_number(ref)
    ref.to_s[/\d+/].to_i
  end

  def column_index(ref)
    letters = ref.to_s[/[A-Za-z]+/]
    Creek::MoveTable::CellRef.column_letters_to_index(letters)
  end

  def max_row(sheet)
    sheet.cells.keys.map { |ref| row_number(ref) }.max || 1
  end
end

# Builds the exact GSB1109-PERSONAL-41889 scenario workbook:
#  * 移库表!F6=PlantAlpha, G6=LineRed with the two mutual INDIRECT rules
#  * the G rule copied to row 20 via a multi-fragment sqref (G6 G20)
#  * sheet-local PlantAlpha/PlantBeta names shadowing workbook globals and
#    pointing at the actually associated 名单副本 ranges
#  * a cheap PlantCyc candidate whose name chain loops only on resolution
#  * a 规则样例 sheet covering direct list / static range / global name /
#    name-to-name indirection / same-sheet range sources
module MoveTableCanonicalFixture
  module_function

  def build(path)
    builder = MoveTableXlsxBuilder.new

    transfer = builder.sheet('移库表')
    transfer.set('A1', '移库表（下拉联动核稿样例）')
    transfer.set('E5', '班别')
    transfer.set('F5', '班别')
    transfer.set('G5', '线路')
    transfer.set('F6', 'PlantAlpha')
    transfer.set('G6', 'LineRed')
    transfer.set('A19', '第二条规则副本（多片段适用范围，按原起点平移）')
    transfer.set('F19', '班别')
    transfer.set('G19', '线路')
    transfer.set('F20', 'PlantAlpha')
    transfer.set('G20', 'LineRed')
    transfer.validation('F6', 'INDIRECT($G6)')
    transfer.validation('G6 G20', 'INDIRECT(F6)')

    lists = builder.sheet('Lists')
    lists.set('A1', '全局 PlantAlpha 名单（含过期多余项）')
    lists.set('A2', 'LineRed')
    lists.set('A3', 'LineBlue')
    lists.set('A4', 'LineStale')
    lists.set('B1', '全局 LineRed/LineBlue 名单')
    lists.set('B2', 'PlantAlpha')
    lists.set('B3', 'PlantBeta')
    lists.set('D1', '静态范围样例')
    lists.set('D2', 'OptionX')
    lists.set('D3', 'OptionY')

    copy_lists = builder.sheet('名单副本')
    copy_lists.set('A1', 'LineRed')
    copy_lists.set('A2', 'LineBlue')

    samples = builder.sheet('规则样例')
    samples.set('A1', '名单来源类型覆盖')
    samples.set('A3', '直接名单')
    samples.set('B3', '是')
    samples.validation('B3', '"是,否"')
    samples.set('A4', '跨表静态范围')
    samples.set('B4', 'OptionX')
    samples.validation('B4', 'Lists!$D$2:$D$3')
    samples.set('A5', '全局表内名字')
    samples.set('B5', 'LineRed')
    samples.validation('B5', 'PlantAlpha')
    samples.set('A6', '名字间接指名单')
    samples.set('C6', 'RedAlias')
    samples.set('B6', 'PlantAlpha')
    samples.validation('B6', 'INDIRECT(C6)')
    samples.set('A7', '本表静态范围')
    samples.set('B7', 'LocalOne')
    samples.set('D7', 'LocalOne')
    samples.set('D8', 'LocalTwo')
    samples.validation('B7', '$D$7:$D$8')

    builder.defined_name('LineRed', 'Lists!$B$2')
    builder.defined_name('LineBlue', 'Lists!$B$3')
    builder.defined_name('PlantAlpha', 'Lists!$A$2:$A$4')
    builder.defined_name('PlantBeta', 'Lists!$A$3')
    builder.defined_name('RedAlias', 'LineRed')
    builder.defined_name('PlantCyc', 'CycA')
    builder.defined_name('CycA', 'CycB')
    builder.defined_name('CycB', 'PlantCyc')
    builder.defined_name('PlantAlpha', '名单副本!$A$1', local_sheet_index: 0)
    builder.defined_name('PlantBeta', '名单副本!$A$2', local_sheet_index: 0)

    builder.write(path)
  end
end
