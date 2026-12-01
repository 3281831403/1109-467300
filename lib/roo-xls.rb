lib_dir = File.expand_path(__dir__)
$LOAD_PATH.unshift(lib_dir) unless $LOAD_PATH.any? { |path| File.expand_path(path) == lib_dir }

require 'roo'

require 'roo/xls/archive_errors'
require 'roo/xls/coordinates'
require 'roo/xls/char_table'
require 'roo/xls/page'
require 'roo/xls/source'
require 'roo/xls/sheet_reference'
require 'roo/xls/intake'

module Roo
  autoload :Excel, 'roo/xls/excel'
  autoload :Excel2003XML, 'roo/xls/excel_2003_xml'

  Intake = Xls::Intake
  CharTable = Xls::CharTable
  CharacterTable = Xls::CharacterTable
  SheetReference = Xls::SheetReference
  AmbiguousPageName = Xls::AmbiguousPageName

  CLASS_FOR_EXTENSION.merge!(
    xls: Roo::Excel,
    xml: Roo::Excel2003XML
  )
end
