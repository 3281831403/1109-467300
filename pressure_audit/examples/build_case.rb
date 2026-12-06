# frozen_string_literal: true

# Builds the small, fully real XLSX case used to exercise the Creek audit
# toolkit.  Every workbook is a valid OOXML package (shared strings, real
# <f> formulas with cached results, global + sheet-local defined names).
#
# The numbers are a *constructed miniature* of the GSB1109-PERSONAL-62782
# scenario so the two historical interpretations can be recomputed end-to-end.
# The same audit library runs against the real task package via
# `bin/audit.rb <directory>`.

require "rubygems"
require "zip"
require "fileutils"

CASE_DIR = File.expand_path("../case/pressure_case", __dir__)
FileUtils.mkdir_p(CASE_DIR)

module MiniXlsx
  class Workbook
    attr_reader :sheets, :shared

    def initialize
      @sheets = []
      @shared = []
      @shared_index = {}
      @shared_ref_count = 0
      @defined_names = [] # [name, target, local_sheet_index_or_nil]
    end

    def add_sheet(name)
      sheet = Sheet.new(name, self)
      @sheets << sheet
      sheet
    end

    def define_name(name, target, local_sheet: nil)
      idx = local_sheet ? @sheets.index { |s| s.name == local_sheet } : nil
      @defined_names << [name, target, idx]
    end

    def shared_string(text)
      text = text.to_s
      @shared_ref_count += 1
      return @shared_index[text] if @shared_index.key?(text)

      idx = @shared.size
      @shared << text
      @shared_index[text] = idx
      idx
    end

    def write(path)
      FileUtils.mkdir_p(File.dirname(path))
      # Serialize sheet XML first: emitting string cells registers entries in
      # the shared-string table, which must exist before sharedStrings.xml is
      # written.
      sheet_xml_cache = @sheets.map { |sheet| sheet_xml(sheet) }
      Zip::File.open(path, create: true) do |zip|
        zip.get_output_stream("[Content_Types].xml") do |io|
          io.write(content_types)
        end
        zip.get_output_stream("_rels/.rels") do |io|
          io.write(<<~XML)
            <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
            <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
              <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
            </Relationships>
          XML
        end
        zip.get_output_stream("xl/workbook.xml") { |io| io.write(workbook_xml) }
        zip.get_output_stream("xl/_rels/workbook.xml.rels") { |io| io.write(workbook_rels) }
        zip.get_output_stream("xl/sharedStrings.xml") { |io| io.write(shared_strings_xml) }
        zip.get_output_stream("xl/styles.xml") { |io| io.write(styles_xml) }
        @sheets.each_with_index do |sheet, i|
          zip.get_output_stream("xl/worksheets/sheet#{i + 1}.xml") do |io|
            io.write(sheet_xml_cache[i])
          end
        end
      end
      path
    end

    private

    def esc(text)
      text.to_s.gsub("&", "&amp;").gsub("<", "&lt;").gsub(">", "&gt;").gsub('"', "&quot;")
    end

    def content_types
      overrides = @sheets.each_with_index.map do |_, i|
        %(<Override PartName="/xl/worksheets/sheet#{i + 1}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>)
      end
      <<~XML
        <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
        <Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
          <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
          <Default Extension="xml" ContentType="application/xml"/>
          <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
          <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
          <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
          #{overrides.join("\n  ")}
        </Types>
      XML
    end

    def workbook_xml
      sheet_tags = @sheets.each_with_index.map do |sheet, i|
        %(<sheet name="#{esc(sheet.name)}" sheetId="#{i + 1}" r:id="rId#{i + 1}"/>)
      end
      name_tags = @defined_names.map do |name, target, local_idx|
        if local_idx.nil?
          %(<definedName name="#{esc(name)}">#{esc(target)}</definedName>)
        else
          %(<definedName name="#{esc(name)}" localSheetId="#{local_idx}">#{esc(target)}</definedName>)
        end
      end
      <<~XML
        <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
        <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
                  xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
          <sheets>
            #{sheet_tags.join("\n    ")}
          </sheets>
          <definedNames>
            #{name_tags.join("\n    ")}
          </definedNames>
        </workbook>
      XML
    end

    def workbook_rels
      sheet_rels = @sheets.each_with_index.map do |_, i|
        %(<Relationship Id="rId#{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet#{i + 1}.xml"/>)
      end
      shared_rid = @sheets.size + 1
      styles_rid = @sheets.size + 2
      <<~XML
        <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
        <Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          #{sheet_rels.join("\n  ")}
          <Relationship Id="rId#{shared_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>
          <Relationship Id="rId#{styles_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
        </Relationships>
      XML
    end

    def styles_xml
      <<~XML
        <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
        <styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>
          <fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>
          <borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
          <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
          <cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs>
          <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
        </styleSheet>
      XML
    end

    def shared_strings_xml
      body = @shared.map { |text| "<si><t xml:space=\"preserve\">#{esc(text)}</t></si>" }.join
      <<~XML
        <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
        <sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="#{@shared_ref_count}" uniqueCount="#{@shared.size}">#{body}</sst>
      XML
    end

    def sheet_xml(sheet)
      rows = sheet.rows.keys.sort_by { |r| r.to_i }.map do |row_num|
        cells = sheet.rows[row_num].values.sort_by { |cell| cell[:coord] }.map { |cell| cell_xml(cell) }.join
        %(<row r="#{row_num}">#{cells}</row>)
      end
      <<~XML
        <?xml version="1.0" encoding="UTF-8" standalone="yes"?>
        <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <sheetData>
            #{rows.join("\n    ")}
          </sheetData>
        </worksheet>
      XML
    end

    def cell_xml(cell)
      coord = cell[:coord]
      if cell[:formula]
        cached = cell[:cached].is_a?(Numeric) ? "<v>#{cell[:cached]}</v>" : ""
        %(<c r="#{coord}"><f>#{esc(cell[:formula])}</f>#{cached}</c>)
      elsif cell[:value].is_a?(Numeric)
        %(<c r="#{coord}"><v>#{cell[:value]}</v></c>)
      elsif cell[:value].nil?
        ""
      else
        idx = shared_string(cell[:value].to_s)
        %(<c r="#{coord}" t="s"><v>#{idx}</v></c>)
      end
    end
  end

  class Sheet
    attr_reader :name, :workbook, :rows

    def initialize(name, workbook)
      @name = name
      @workbook = workbook
      @rows = {}
    end

    def set(coord, value, formula: nil, cached: nil)
      row_num = coord[/\d+/].to_i
      @rows[row_num] ||= {}
      @rows[row_num][coord] = { coord: coord, value: value, formula: formula, cached: cached }
    end

    def set_many(hash)
      hash.each { |coord, value| set(coord, value) }
    end
  end
end

# ---------------------------------------------------------------------------
# Case construction
# ---------------------------------------------------------------------------

def build_old_signed_book
  wb = MiniXlsx::Workbook.new

  raw = wb.add_sheet("值班抄表")
  raw.set("A1", "月份")
  raw.set("B1", "班次")
  raw.set("C1", "测点")
  raw.set("D1", "实际")
  raw.set("E1", "实际")
  raw.set("F1", "备注")
  raw.set("A2", "列编号")
  raw.set("B2", "原列编号")
  raw.set("D2", "JC-01")
  raw.set("E2", "JC-02")
  raw.set("F2", "旧签单编号行：两个“实际”列的原编号绑定")

  data = [
    [3,  "1月", "白班1", "压力甲线", 10, 100, ""],
    [4,  "1月", "夜班1", "压力甲线", 20, 200, ""],
    [5,  "1月", "白班2", "压力乙线", 30, 300, ""],
    [6,  "1月", "夜班2", "压力乙线", nil, 400, "JC-01 该格按旧签单允许缺值"],
    [7,  "2月", "白班1", "压力甲线", 11, 110, ""],
    [8,  "2月", "夜班1", "压力甲线", 22, 220, ""],
    [9,  "2月", "白班2", "压力乙线", 33, 330, ""],
    [10, "2月", "夜班2", "压力乙线", 44, 440, ""]
  ]
  data.each do |r, month, shift, point, d, e, note|
    raw.set("A#{r}", month)
    raw.set("B#{r}", shift)
    raw.set("C#{r}", point)
    raw.set("D#{r}", d)
    raw.set("E#{r}", e)
    raw.set("F#{r}", note)
  end

  anchors = wb.add_sheet("两月签收锚点")
  anchors.set("A1", "月份")
  anchors.set("B1", "原列编号")
  anchors.set("C1", "签收合计")
  anchors.set("D1", "签收方式")
  [
    [2, "1月", "JC-01", 60, "值班长签字：周"],
    [3, "1月", "JC-02", 1000, "值班长签字：周"],
    [4, "2月", "JC-01", 110, "值班长签字：吴"],
    [5, "2月", "JC-02", 1100, "值班长签字：吴"]
  ].each { |r, m, code, total, sign|
    anchors.set("A#{r}", m)
    anchors.set("B#{r}", code)
    anchors.set("C#{r}", total)
    anchors.set("D#{r}", sign)
  }

  rules = wb.add_sheet("旧签单规则")
  rules.set("A1", "规则项")
  rules.set("B1", "内容")
  rule_rows = [
    ["缺值允许位置", "值班抄表!D6（JC-01 二月? 不，1月夜班2）允许空；其余读数不得缺"],
    ["读数允许范围", "所有压力读数 0 <= v <= 999"],
    ["停用行约定", "入仓前状态=停用 的行不计入任何合计"],
    ["命名区原登记", "压力实际区 原登记目标 = 压力盘点!$D$4:$D$13"],
    ["合法更正两格", "压力盘点!D11 手抄 50 -> 真公式 57；压力盘点!F11 手抄 100 -> 真公式 114（旧签单更正栏授权）"],
    ["分派判定原则", "不得按显示名“实际”或碰巧相等的结果分派；以原编号绑定+两月签收+合法更正后复算为准"]
  ]
  rule_rows.each_with_index { |(k, v), i| rules.set("A#{i + 2}", k); rules.set("B#{i + 2}", v) }

  wb.write(File.join(CASE_DIR, "01_旧签单_值班抄表.xlsx"))
end

def build_genuine_book
  wb = MiniXlsx::Workbook.new

  main = wb.add_sheet("压力盘点")
  main.set("A1", "2026年压力盘点（今年真正工作簿）")
  headers = { "A2" => "序号", "B2" => "月份", "C2" => "班次", "D2" => "实际",
              "E2" => "测点", "F2" => "实际", "G2" => "状态", "H2" => "备注",
              "J2" => "实际(旧列 JC-OLD-9)" }
  headers.each { |coord, value| main.set(coord, value) }
  main.set("D3", "新编号 P-7")
  main.set("F3", "新编号 P-9")
  main.set("J3", "旧版遗留列，已无报表引用")

  rows = [
    # r, 序号, 月, 班次, D(JC-01 lineage), E测点, F(JC-02 lineage), G状态, H备注, J旧列
    [4,  1, "1月", "白班1",  30, "压力甲线",  60,  "正常", "", 9],
    [5,  2, "1月", "夜班1",  40, "压力甲线",  80,  "正常", "", 8],
    [6,  3, "1月", "白班2",  50, "压力乙线", 100,  "正常", "", 7],
    [7,  4, "1月", "夜班2",  nil, "压力乙线",   0,  "正常", "D7 按旧签单允许缺值", 6],
    [8,  5, "1月", "夜班3", 999, "压力丙线", 999,  "停用", "入仓前明确停用，不计合计", 5],
    [9,  6, "2月", "白班1",  31, "压力甲线",  62,  "正常", "", 4],
    [10, 7, "2月", "夜班1",  42, "压力甲线",  84,  "正常", "", 3],
    [11, 8, "2月", "白班2",  50, "压力乙线", 100,  "正常", "D11/F11 为手抄结果（应为 57/114）", 2],
    [12, 9, "2月", "夜班2",  nil, "压力乙线",   0,  "正常", "D12 按旧签单允许缺值", 1],
    [13, 10, "2月", "白班3", 0,  "压力丙线",   0,  "正常", "零读数", 0]
  ]
  rows.each do |r, seq, month, shift, d, point, f, status, note, old|
    main.set("A#{r}", seq)
    main.set("B#{r}", month)
    main.set("C#{r}", shift)
    main.set("D#{r}", d)
    main.set("E#{r}", point)
    main.set("F#{r}", f)
    main.set("G#{r}", status)
    main.set("H#{r}", note)
    main.set("J#{r}", old)
  end

  # Real SUM total formulas.  Cached values match the raw formula over the
  # full range (which still includes the row later marked 停用); the audit
  # policy layer recomputes the warehousing-correct totals excluding it.
  main.set("C14", "原始SUM合计（含停用行）")
  main.set("D14", nil, formula: "SUM(D4:D13)", cached: 1242)
  main.set("F14", nil, formula: "SUM(F4:F13)", cached: 1485)
  main.set("I14", "旧列合计")
  main.set("J14", nil, formula: "SUM(J4:J13)", cached: 45)

  # Two monthly report VIEWS inside the genuine book; they reference the
  # in-book columns with SUM formulas (the mandated formula surface).
  jan = wb.add_sheet("一月视图")
  jan.set("A1", "一月签收视图（两张视图之一）")
  jan.set("A2", "原列编号"); jan.set("B2", "复算合计"); jan.set("C2", "签收锚点")
  jan.set("A3", "JC-01"); jan.set("C3", 120)
  jan.set("B3", nil, formula: "SUM(压力盘点!D4:D7)", cached: 120)
  jan.set("A4", "JC-02"); jan.set("C4", 240)
  jan.set("B4", nil, formula: "SUM(压力盘点!F4:F7)", cached: 240)
  jan.set("A6", "按命名区(全局=新位置F列)")
  jan.set("B6", nil, formula: "SUM(压力实际区)", cached: 1485)
  jan.set("A7", "按原登记区(月报允许沿用)")
  jan.set("B7", nil, formula: "SUM(压力盘点!$D$4:$D$13)", cached: 1242)
  jan.set("A9", "签收"); jan.set("B9", "一月报表已由值班长签收")

  feb = wb.add_sheet("二月视图")
  feb.set("A1", "二月签收视图（两张视图之二）")
  feb.set("A2", "原列编号"); feb.set("B2", "复算合计"); feb.set("C2", "签收锚点")
  feb.set("A3", "JC-01"); feb.set("C3", 130)
  feb.set("B3", nil, formula: "SUM(压力盘点!D9:D13)", cached: 123)
  feb.set("A4", "JC-02"); feb.set("C4", 260)
  feb.set("B4", nil, formula: "SUM(压力盘点!F9:F13)", cached: 246)
  feb.set("A6", "按命名区(全局=新位置F列)")
  feb.set("B6", nil, formula: "SUM(压力实际区)", cached: 1485)
  feb.set("A8", "签收"); feb.set("B8", "二月报表已由值班长签收；两格更正后复核")

  # The same registered name exists once as a sheet-local definition on
  # 压力盘点 (still pointing at the ORIGINAL D range) and once globally, but
  # the global definition was relocated to the F column after the layout move.
  wb.define_name("压力实际区", "压力盘点!$D$4:$D$13", local_sheet: "压力盘点")
  wb.define_name("压力实际区", "压力盘点!$F$4:$F$13")

  wb.write(File.join(CASE_DIR, "02_今年_真正工作簿.xlsx"))
end

def build_copied_book
  wb = MiniXlsx::Workbook.new

  copy = wb.add_sheet("公式册盘点")
  copy.set("A1", "后来手抄的公式册（据真正工作簿抄录）")
  headers = { "A2" => "序号", "B2" => "月份", "C2" => "班次", "D2" => "实际",
              "E2" => "测点", "F2" => "实际", "G2" => "状态" }
  headers.each { |coord, value| copy.set(coord, value) }
  copy.set("D3", "抄录编号 P-7")
  copy.set("F3", "抄录编号 P-9")

  rows = [
    [4,  1, "1月", "白班1",  30, "压力甲线",  60, "正常"],
    [5,  2, "1月", "夜班1",  40, "压力甲线",  80, "正常"],
    [6,  3, "1月", "白班2",  50, "压力乙线", 100, "正常"],
    [7,  4, "1月", "夜班2",  nil, "压力乙线",   0, "正常"],
    [8,  5, "1月", "夜班3", 999, "压力丙线", 999, "停用"],
    [9,  6, "2月", "白班1",  31, "压力甲线",  62, "正常"],
    [10, 7, "2月", "夜班1",  42, "压力甲线",  84, "正常"],
    [11, 8, "2月", "白班2",  50, "压力乙线", 100, "正常"],
    [12, 9, "2月", "夜班2",  nil, "压力乙线",   0, "正常"],
    [13, 10, "2月", "白班3", 0,  "压力丙线",   0, "正常"]
  ]
  rows.each do |r, seq, month, shift, d, point, f, status|
    copy.set("A#{r}", seq)
    copy.set("B#{r}", month)
    copy.set("C#{r}", shift)
    copy.set("D#{r}", d)
    copy.set("E#{r}", point)
    copy.set("F#{r}", f)
    copy.set("G#{r}", status)
  end

  # Some totals were copied as REAL formulas...
  copy.set("C14", "原始SUM合计（含停用行）")
  copy.set("D14", nil, formula: "SUM(D4:D13)", cached: 1242)
  copy.set("F14", nil, formula: "SUM(F4:F13)", cached: 1485)
  # ...and some results were hand-copied as literal cells (no <f>), including
  # stale monthly view totals that coincidentally read the same across views.
  copy.set("A16", "二月手抄合计"); copy.set("D16", 123); copy.set("F16", 246)
  copy.set("A17", "一月手抄合计"); copy.set("D17", 120); copy.set("F17", 240)
  copy.set("A19", "说明：D16/F16 为手抄结果，未随 D11/F11 更正更新")

  view = wb.add_sheet("抄录视图")
  view.set("A1", "公式册中的两张旧值视图（部分结果手抄）")
  view.set("A2", "视图"); view.set("B2", "D列旧值"); view.set("C2", "F列旧值")
  view.set("A3", "一月合计(手抄)"); view.set("B3", 120); view.set("C3", 240)
  view.set("A4", "二月合计(手抄)"); view.set("B4", 123); view.set("C4", 246)
  view.set("A6", "同名命名区抄录")
  view.set("B6", nil, formula: "SUM(压力实际区)", cached: 1242)

  wb.define_name("压力实际区", "公式册盘点!$D$4:$D$13")
  wb.write(File.join(CASE_DIR, "03_后来抄的公式册.xlsx"))
end

build_old_signed_book
build_genuine_book
build_copied_book

puts "case written to #{CASE_DIR}"
Dir[File.join(CASE_DIR, "*.xlsx")].each { |p| puts "  #{File.basename(p)} #{File.size(p)} bytes" }
