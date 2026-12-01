require 'minitest/autorun'
require 'fileutils'
require 'spreadsheet'

lib_dir = File.expand_path('../lib', __dir__)
$LOAD_PATH.unshift(lib_dir) unless $LOAD_PATH.include?(lib_dir)
require 'roo-xls'

module GsbArchiveFixture
  SOURCE_ID = 'YJ-GSB1109-41879'
  OTHER_SOURCE_ID = 'YJ-GSB1109-OTHER'

  TOKEN_PIAO = [0xE001].pack('U*')
  TOKEN_BIAO = [0xE002].pack('U*')
  TOKEN_WS_PAGE1 = [0xE011].pack('U*')
  TOKEN_WS_PAGE2 = [0xE012].pack('U*')

  FIXTURE_DIR = File.expand_path('../tmp/gsb-archive', __dir__)
  MAIN_PATH = File.join(FIXTURE_DIR, 'z_pages.xls')
  OTHER_PATH = File.join(FIXTURE_DIR, 'z_other_source.xls')

  module_function

  def build_main!
    FileUtils.mkdir_p(FIXTURE_DIR)
    book = Spreadsheet::Workbook.new
    ticket_page = book.create_worksheet(name: "Z#{TOKEN_PIAO}")
    table_page = book.create_worksheet(name: "Z#{TOKEN_BIAO}")

    ticket_page[1, 1] = 42
    table_page[1, 1] = 42
    ticket_page[2, 2] = TOKEN_WS_PAGE1
    table_page[2, 2] = TOKEN_WS_PAGE2

    book.write(MAIN_PATH)
    MAIN_PATH
  end

  def build_other!
    FileUtils.mkdir_p(FIXTURE_DIR)
    book = Spreadsheet::Workbook.new
    only_page = book.create_worksheet(name: "Z#{TOKEN_PIAO}")
    only_page[1, 1] = 7
    only_page[2, 2] = TOKEN_WS_PAGE2
    book.write(OTHER_PATH)
    OTHER_PATH
  end

  def old_table
    Roo::Xls::CharTable.new(
      'v1-old-drop',
      { 'Z' => 'Z', TOKEN_WS_PAGE2 => '乙工位' },
      drop_unmapped: true,
      label: '旧字表：舍掉不能显示的字符'
    )
  end

  def corrected_table
    Roo::Xls::CharTable.new(
      'v2-correct',
      {
        'Z' => 'Z',
        TOKEN_PIAO => '票',
        TOKEN_BIAO => '表',
        TOKEN_WS_PAGE1 => '票岗工位',
        TOKEN_WS_PAGE2 => '表岗工位'
      },
      drop_unmapped: true,
      label: '补正字表：正确字符解释'
    )
  end

  def revision_table
    Roo::Xls::CharTable.new(
      'v3-revision',
      {
        'Z' => 'Z',
        TOKEN_PIAO => '表',
        TOKEN_BIAO => '表',
        TOKEN_WS_PAGE1 => '票岗工位',
        TOKEN_WS_PAGE2 => '表岗工位'
      },
      drop_unmapped: true,
      label: '再换字表：第一页也显示 Z表'
    )
  end

  def build_intake(with_other: false)
    build_main!
    intake = Roo::Xls::Intake.new
    intake.register_source(SOURCE_ID, MAIN_PATH)
    intake.register_char_table(old_table)
    intake.register_char_table(corrected_table)
    intake.register_char_table(revision_table)
    intake.switch_table('v1-old-drop')

    if with_other
      build_other!
      intake.register_source(OTHER_SOURCE_ID, Roo::Excel.new(OTHER_PATH))
    end

    intake
  end
end

class GsbArchiveIntakeAcceptanceTest < Minitest::Test
  include GsbArchiveFixture

  def test_scenario_old_claim_by_physical_page_then_swap_and_cross_check
    intake = build_intake
    source = intake.source(SOURCE_ID)

    old_candidates = intake.candidates('Z')
    assert_equal 2, old_candidates.size
    assert_equal [1, 2], old_candidates.map(&:page_no)
    assert_equal %w[Z Z], old_candidates.map(&:display_name)
    assert_equal [SOURCE_ID, SOURCE_ID], old_candidates.map(&:source_id)
    assert_equal %w[v1-old-drop v1-old-drop], old_candidates.map(&:table_version)

    ambiguity = assert_raises(Roo::Xls::AmbiguousPageName) { intake.claim('Z') }
    assert_equal 'Z', ambiguity.query
    assert_equal 'v1-old-drop', ambiguity.table_version
    assert_equal [1, 2], ambiguity.candidates.map(&:page_no)
    assert_includes ambiguity.message, '物理第 1 页'
    assert_includes ambiguity.message, '物理第 2 页'

    old_ref = intake.claim_physical(source_id: SOURCE_ID, page_no: 2)
    assert_equal 'REF-0001', old_ref.reference_id
    assert_equal(
      { source_id: SOURCE_ID, physical_page: 2, char_table_version: 'v1-old-drop' },
      old_ref.binding
    )
    assert_equal 'Z', old_ref.display_name
    assert_equal "Z#{TOKEN_BIAO}", old_ref.raw_name
    assert_equal 42, old_ref.cell('B2')
    assert_kind_of Numeric, old_ref.cell('B2')
    assert_equal 42, source.raw_cell(2, 2, 2)
    assert_equal source.raw_cell(1, 2, 2), source.raw_cell(2, 2, 2)

    intake.switch_table('v2-correct')
    assert_equal 'v2-correct', intake.current_table_version

    z_table_matches = intake.candidates('Z表')
    assert_equal 1, z_table_matches.size
    assert_equal 2, z_table_matches.first.page_no
    assert_equal "Z#{TOKEN_BIAO}", z_table_matches.first.raw_name

    new_ref = intake.claim('Z表')
    assert_equal 'REF-0002', new_ref.reference_id
    assert_equal(
      { source_id: SOURCE_ID, physical_page: 2, char_table_version: 'v2-correct' },
      new_ref.binding
    )
    assert_equal 'Z表', new_ref.display_name

    assert_equal 2, old_ref.physical_page
    assert_equal 2, new_ref.physical_page
    assert_equal TOKEN_WS_PAGE2, old_ref.raw_cell('C3')
    assert_equal TOKEN_WS_PAGE2, new_ref.raw_cell('C3')
    assert_equal '乙工位', old_ref.cell('C3')
    assert_equal '表岗工位', new_ref.cell('C3')
    assert_equal '乙工位', old_ref.cell(3, 3)
    assert_equal '表岗工位', new_ref.cell(3, 3)
    assert_equal 42, old_ref.cell('B2')
    assert_equal 42, new_ref.cell('B2')
    assert_equal 'v1-old-drop', old_ref.table_version
    assert_equal TOKEN_WS_PAGE1, source.raw_cell(1, 3, 3)

    intake.switch_table('v3-revision')
    collision = intake.candidates('Z表')
    assert_equal [1, 2], collision.map(&:page_no)
    assert_equal %w[Z表 Z表], collision.map(&:display_name)

    latest_ambiguity = assert_raises(Roo::Xls::AmbiguousPageName) { intake.claim('Z表') }
    assert_equal [1, 2], latest_ambiguity.candidates.map(&:page_no)

    assert_raises(Roo::Xls::PageNotFound) { intake.claim('Z票') }

    assert_equal 'Z', old_ref.display_name
    assert_equal 'Z表', new_ref.display_name
    assert_equal '乙工位', old_ref.cell('C3')
    assert_equal '表岗工位', new_ref.cell('C3')
    assert_equal 42, old_ref.cell('B2')
    assert_equal 42, new_ref.cell('B2')

    assert_equal 2, intake.references.size
    assert_equal [old_ref, new_ref], intake.references
  end

  def test_candidate_selection_then_claim_uses_chosen_physical_page
    intake = build_intake
    candidates = intake.candidates('Z')
    chosen = candidates.find { |candidate| candidate.page_no == 2 }

    reference = intake.claim_candidate(chosen)
    assert_equal SOURCE_ID, reference.source_id
    assert_equal 2, reference.physical_page
    assert_equal 'v1-old-drop', reference.table_version
    assert_equal '乙工位', reference.cell('C3')
  end

  def test_bare_integer_claim_is_one_based_physical_page
    intake = build_intake
    reference = intake.claim(1)
    assert_equal 1, reference.physical_page
    assert_equal "Z#{TOKEN_PIAO}", reference.raw_name
    assert_equal '', reference.cell('C3')
  end

  def test_zero_based_index_claim_maps_to_second_physical_page
    intake = build_intake
    reference = intake.claim_physical(source_id: SOURCE_ID, index: 1)
    assert_equal 2, reference.physical_page
    assert_equal '乙工位', reference.cell('C3')
  end

  def test_multiple_sources_keep_source_id_and_physical_page_distinct
    intake = build_intake(with_other: true)

    z_candidates = intake.candidates('Z')
    assert_equal 3, z_candidates.size
    tuples = z_candidates.map { |candidate| [candidate.source_id, candidate.page_no] }
    assert_includes tuples, [SOURCE_ID, 1]
    assert_includes tuples, [SOURCE_ID, 2]
    assert_includes tuples, [OTHER_SOURCE_ID, 1]

    other_ref = intake.claim_physical(source_id: OTHER_SOURCE_ID, page_no: 1)
    assert_equal OTHER_SOURCE_ID, other_ref.source_id
    assert_equal 1, other_ref.physical_page
    assert_equal 7, other_ref.cell('B2')
    assert_equal '乙工位', other_ref.cell('C3')
    assert_same intake.source(OTHER_SOURCE_ID).roo, intake.source(OTHER_SOURCE_ID).roo

    assert_raises(Roo::Xls::SourceNotFound) { intake.claim_physical(source_id: 'MISSING', page_no: 1) }
  end

  def test_ambiguous_name_scoped_to_source_still_requires_physical_choice
    intake = build_intake(with_other: true)
    error = assert_raises(Roo::Xls::AmbiguousPageName) do
      intake.claim_by_name('Z', source_id: SOURCE_ID)
    end
    assert_equal [1, 2], error.candidates.map(&:page_no)

    scoped = intake.claim_by_name('Z', source_id: OTHER_SOURCE_ID)
    assert_equal OTHER_SOURCE_ID, scoped.source_id
    assert_equal 1, scoped.physical_page
  end

  def test_ordinary_roo_excel_calls_remain_available
    build_main!
    roo = Roo::Excel.new(MAIN_PATH)
    begin
      assert_equal ["Z#{TOKEN_PIAO}", "Z#{TOKEN_BIAO}"], roo.sheets
      assert_equal 42.0, roo.cell(2, 2, roo.sheets[1])
      assert_equal 42.0, roo.cell('B', 2, roo.sheets[0])
      assert_equal TOKEN_WS_PAGE2, roo.cell(3, 3, roo.sheets[1])
      assert_equal TOKEN_WS_PAGE1, roo.cell(3, 3, roo.sheets[0])
    ensure
      roo.close
    end
  end

  def test_char_table_supports_callable_interpreter_and_hash_registration
    build_main!
    table = Roo::Xls::CharTable.new('custom-block', nil, interpreter: ->(raw) { raw.gsub('X', '票') })
    assert_equal 'Z票', table.interpret('ZX')

    intake = Roo::Xls::Intake.new
    intake.register_source(SOURCE_ID, MAIN_PATH)
    intake.register_char_table(
      {
        version: 'hash-table',
        mappings: { TOKEN_PIAO => '票', TOKEN_BIAO => '表', 'Z' => 'Z' },
        drop_unmapped: true
      }
    )
    intake.switch_table('hash-table')
    assert_equal 'Z票', intake.candidates('Z票').first.display_name
    assert_raises(Roo::Xls::DuplicateCharTable) do
      intake.register_char_table(Roo::Xls::CharTable.new('hash-table', {}))
    end
    assert_raises(Roo::Xls::UnknownCharTable) { intake.switch_table('nope') }
  end

  def test_intake_aliases_and_reference_aliases_exist
    assert_equal Roo::Xls::Intake, Roo::Xls::ArchiveIntake
    assert_equal Roo::Xls::Intake, Roo::Xls::SheetRegistry
    assert_equal Roo::Xls::SheetReference, Roo::Xls::PageReference
    assert_equal Roo::Xls::SheetReference, Roo::Xls::DataReference
  end

  def test_literal_chinese_names_with_dropping_old_table
    path = File.join(FIXTURE_DIR, 'literal_z.xls')
    FileUtils.mkdir_p(FIXTURE_DIR)
    book = Spreadsheet::Workbook.new
    ticket_page = book.create_worksheet(name: 'Z票')
    table_page = book.create_worksheet(name: 'Z表')
    ticket_page[1, 1] = 42
    table_page[1, 1] = 42
    ticket_page[2, 2] = '甲工位'
    table_page[2, 2] = '乙工位'
    book.write(path)

    intake = Roo::Xls::Intake.new
    intake.register_source('SRC-LITERAL', path)
    old_table = Roo::Xls::CharTable.new('old-literal', { 'Z' => 'Z' }, drop_unmapped: true)
    corrected = Roo::Xls::CharTable.new('new-literal', nil, interpreter: ->(raw) { raw })
    intake.register_char_table(old_table)
    intake.register_char_table(corrected)
    intake.switch_table('old-literal')

    assert_equal [1, 2], intake.candidates('Z').map(&:page_no)
    old_ref = intake.claim_physical(source_id: 'SRC-LITERAL', page_no: 2)
    assert_equal 'Z', old_ref.display_name
    assert_equal '', old_ref.cell('C3')
    assert_equal 42, old_ref.cell('B2')

    intake.switch_table('new-literal')
    assert_equal [2], intake.candidates('Z表').map(&:page_no)
    new_ref = intake.claim('Z表')
    assert_equal '乙工位', new_ref.cell('C3')
    assert_equal 'Z表', new_ref.display_name
    assert_equal '', old_ref.cell('C3')
    assert_equal 'old-literal', old_ref.table_version
    assert_equal 'new-literal', new_ref.table_version
  end
end
