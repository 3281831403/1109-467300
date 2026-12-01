# frozen_string_literal: true

require_relative '../spec_helper'
require_relative '../support/move_table_fixture_builder'
require 'tmpdir'
require 'json'

describe Creek::MoveTable::Review do
  it 'selects the cheapest jointly legal combo when several satisfy the mandatory change' do
    Dir.mktmpdir do |dir|
      xlsx = File.join(dir, 'cost.xlsx')
      builder = MoveTableXlsxBuilder.new
      transfer = builder.sheet('移库表')
      transfer.set('F6', 'P1')
      transfer.set('G6', 'L1')
      transfer.validation('F6', 'INDIRECT($G6)')
      transfer.validation('G6', 'INDIRECT(F6)')

      menus = builder.sheet('菜单')
      menus.set('A1', 'P1')
      menus.set('A2', 'P2')
      menus.set('A3', 'P3')
      menus.set('B1', 'L1')
      menus.set('B2', 'L2')
      menus.set('B3', 'L2')

      builder.defined_name('L1', '菜单!$A$1')
      builder.defined_name('L2', '菜单!$A$2:$A$3')
      builder.defined_name('P1', '菜单!$B$1')
      builder.defined_name('P2', '菜单!$B$2')
      builder.defined_name('P3', '菜单!$B$3')
      builder.write(xlsx)

      draft_path = File.join(dir, 'draft.json')
      File.write(draft_path, JSON.generate({
        'title' => 'cost choice',
        'sheet' => '移库表',
        'check' => 'all_validations',
        'variables' => {
          'F6' => {
            'original' => 'P1',
            'candidates' => [
              { 'value' => 'P1', 'cost' => 0 },
              { 'value' => 'P2', 'cost' => 4 },
              { 'value' => 'P3', 'cost' => 1 }
            ]
          },
          'G6' => {
            'original' => 'L1',
            'candidates' => [
              { 'value' => 'L1', 'cost' => 0 },
              { 'value' => 'L2', 'cost' => 3 }
            ]
          }
        },
        'must' => [{ 'cell' => 'G6', 'value' => 'L2' }]
      }))

      order = Creek::MoveTable.review(xlsx_path: xlsx, draft_path: draft_path)
      report = order.to_h

      expect(report['status']).to eq('accepted')
      expect(report['summary']['total_cost']).to eq(4)
      chosen = report['chosen'].to_h { |choice| [choice['cell'], choice['proposed']] }
      expect(chosen).to eq('移库表!F6' => 'P3', '移库表!G6' => 'L2')

      acceptable = report['combinations'].select { |combo| combo['acceptable'] }
      expect(acceptable.map { |combo| combo['cost'] }.sort).to eq([4, 7])
      cheapest = acceptable.min_by { |combo| combo['cost'] }
      expect(cheapest['assignment']).to eq('移库表!F6' => 'P3', '移库表!G6' => 'L2')

      f6_check = report['checks'].find { |check| check['cell'] == '移库表!F6' }
      expect(f6_check['list_values']).to eq(%w[P2 P3])
      g6_check = report['checks'].find { |check| check['cell'] == '移库表!G6' }
      expect(g6_check['list_values']).to eq(['L2'])
    end
  end

  it 'reports no solution when the mandatory value has no coordinated partner candidate' do
    Dir.mktmpdir do |dir|
      xlsx = File.join(dir, 'unsolvable.xlsx')
      builder = MoveTableXlsxBuilder.new
      transfer = builder.sheet('移库表')
      transfer.set('F6', 'P1')
      transfer.set('G6', 'L1')
      transfer.validation('F6', 'INDIRECT($G6)')
      transfer.validation('G6', 'INDIRECT(F6)')

      menus = builder.sheet('菜单')
      menus.set('A1', 'P1')
      menus.set('A2', 'P2')
      menus.set('B1', 'L1')
      menus.set('B2', 'L2')
      builder.defined_name('L1', '菜单!$A$1')
      builder.defined_name('L2', '菜单!$A$2')
      builder.defined_name('P1', '菜单!$B$1')
      builder.defined_name('P2', '菜单!$B$2')
      builder.write(xlsx)

      draft_path = File.join(dir, 'draft.json')
      File.write(draft_path, JSON.generate({
        'sheet' => '移库表',
        'variables' => {
          'F6' => { 'original' => 'P1', 'candidates' => [{ 'value' => 'P1', 'cost' => 0 }] },
          'G6' => { 'original' => 'L1', 'candidates' => [{ 'value' => 'L1', 'cost' => 0 }, { 'value' => 'L2', 'cost' => 3 }] }
        },
        'must' => [{ 'cell' => 'G6', 'value' => 'L2' }]
      }))

      report = Creek::MoveTable.review(xlsx_path: xlsx, draft_path: draft_path).to_h
      expect(report['status']).to eq('no_legal_combination')
      expect(report['blocked']['stuck_cells']).to contain_exactly('移库表!F6', '移库表!G6')
      lists = report['blocked']['lists'].to_h { |entry| [entry['cell'], entry['list_values']] }
      expect(lists['移库表!F6']).to eq(['P2'])
      expect(lists['移库表!G6']).to eq(['L1'])
    end
  end
end
