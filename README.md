# Roo::Xls

[![Build Status](https://img.shields.io/travis/roo-rb/roo-xls.svg?style=flat-square)](https://travis-ci.org/roo-rb/roo-xls) [![Code Climate](https://codeclimate.com/github/roo-rb/roo-xls/badges/gpa.svg)](https://codeclimate.com/github/roo-rb/roo-xls) [![Coverage Status](https://img.shields.io/coveralls/roo-rb/roo-xls.svg?style=flat-square)](https://coveralls.io/r/roo-rb/roo-xls) [![Gem Version](https://badge.fury.io/rb/roo-xls.svg)](https://rubygems.org/gems/roo-xls)

This library extends Roo to add support for handling class Excel files, including:

* .xls files
* .xml files in the SpreadsheetML format (circa 2003)

There is no support for formulas in Roo for .xls files - you can get the result
of a formula but not the formula itself.

## Limitations

Roo::Xls currently doesn't provide support for the following features in Roo:
* [Option `:expand_merged_ranged => true`](https://github.com/roo-rb/roo#expand_merged_ranges)

## License

While Roo and Roo::Xls are licensed under the MIT / Expat license, please note that the `spreadsheet` gem [is released under](https://github.com/zdavatz/spreadsheet/blob/master/LICENSE.txt) the GPLv3 license. Please be aware that the author of the `spreadsheet` gem [claims you need a commercial license](http://spreadsheet.ch/2014/10/24/using-ruby-spreadsheet-on-heroku-with-dynos/) to use it as part of a public-facing, closed-source service, an interpretation [at odds with the FSF's intent and interpretation of the license](http://www.fsf.org/licensing/licenses/gpl.html). 

## Installation

Add this line to your application's Gemfile:

```ruby
gem 'roo-xls'
```

And then execute:

    $ bundle

Or install it yourself as:

    $ gem install roo-xls

## Usage

`Roo::Excel` keeps working exactly as before:

```ruby
require 'roo-xls'

excel = Roo::Excel.new('file.xls')
excel.sheets            # raw worksheet names in physical order
excel.cell('B', 2)      # or excel.cell(2, 2, excel.sheets[1])
```

### Archive intake with versioned character tables

When old equipment delivers an `.xls` together with an incomplete character
table (字表) that drops characters it cannot display, two physically distinct
sheets can share one display name (for example both render as `Z`). The
`Roo::Xls::Intake` (入仓口) layers versioned character interpretation on top of
the raw Roo parse: each source workbook is parsed once, and every claimed
reference pins the triple `(source original number 源原件号, 1-based physical
page 物理页, char-table version 字表版)`.

```ruby
require 'roo-xls'

piao_token = [0xE001].pack('U*') # raw code for the formal character 票
biao_token = [0xE002].pack('U*') # raw code for the formal character 表

intake = Roo::Xls::Intake.new
intake.register_source('YJ-001', 'old-device.xls')

old_table = Roo::Xls::CharTable.new(
  'v1-old',
  { 'Z' => 'Z', piao_token => nil, biao_token => nil }, # unknown codes dropped
  drop_unmapped: true
)
correct_table = Roo::Xls::CharTable.new(
  'v2-correct',
  { 'Z' => 'Z', piao_token => '票', biao_token => '表' },
  drop_unmapped: true
)
intake.register_char_table(old_table)
intake.register_char_table(correct_table) # the first table stays current

intake.candidates('Z')
# => PageCandidate entries with page_no 1 and 2 (the real physical pages)

old_ref = intake.claim_physical(source_id: 'YJ-001', page_no: 2)
old_ref.cell('B2') # numeric values and original coordinates are untouched
old_ref.cell('C3') # interpreted with the pinned v1-old table

intake.switch_table('v2-correct') # the late corrected table arrives
new_ref = intake.claim('Z表')     # resolves uniquely to physical page 2
new_ref.cell('C3')                # same raw cell, interpreted with v2-correct
old_ref.cell('C3')                # still v1-old, even for cells never read before

intake.switch_table('v3-revision') # another swap makes page 1 also display Z表
intake.candidates('Z表')           # => candidates with page_no [1, 2]
intake.claim('Z表')                # raises Roo::Xls::AmbiguousPageName;
                                   # its #candidates carry the actual page numbers
```

When a display name has several candidates, `Roo::Xls::AmbiguousPageName#candidates`
lists each candidate's `source_id`, `page_no` (the physical sequence registered
by the original workbook), raw name and current display name. Choose one and
claim it with `intake.claim_physical(source_id:, page_no:)` or
`intake.claim(candidate)`.

A runnable end-to-end acceptance scenario that builds a small local `.xls` with
the `spreadsheet` gem and uses fully controllable table mappings lives at
`examples/gsb_archive_scenario.rb`; matching minitest coverage is in
`test/test_gsb_archive_intake.rb`.

```sh
ruby examples/gsb_archive_scenario.rb
bundle exec ruby test/test_gsb_archive_intake.rb
```

## Contributing

1. Fork it ( https://github.com/roo-rb/roo-xls/fork )
2. Create your feature branch (`git checkout -b my-new-feature`)
3. Commit your changes (`git commit -am 'Add some feature'`)
4. Push to the branch (`git push origin my-new-feature`)
5. Create a new Pull Request
