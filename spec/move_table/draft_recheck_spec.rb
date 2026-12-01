# frozen_string_literal: true

require_relative '../spec_helper'
require_relative '../support/move_table_fixture_builder'
require 'tmpdir'
require 'json'

describe '同一份拟稿下的全格复核与解析失败处理' do
  def build_recheck_workbook(path)
    builder = MoveTableXlsxBuilder.new

    transfer = builder.sheet('移库表')
    transfer.set('D6', 'MenuA')
    transfer.set('E6', 'OptionA')
    transfer.validation('E6', 'INDIRECT(D6)')
    transfer.set('D8', 'MenuA')
    transfer.set('E8', 'OptionA')
    transfer.validation('E8', 'INDIRECT("MenuA")')
    transfer.set('D9', 'GhostName')
    transfer.set('E9', 'OptionA')
    transfer.validation('E9', 'INDIRECT(D9)')

    menus = builder.sheet('菜单')
    menus.set('A1', 'OptionA')
    menus.set('A2', 'OptionB')

    builder.defined_name('MenuA', '菜单!$A$1')
    builder.defined_name('MenuB', '菜单!$A$2')
    builder.write(path)
  end

  def write_draft(dir, overrides)
    draft_path = File.join(dir, 'draft.json')
    File.write(draft_path, JSON.generate({
      'title' => 'draft recheck',
      'sheet' => '移库表',
      'check' => 'all_validations',
      'variables' => {},
      'overrides' => overrides
    }))
    draft_path
  end

  it 're-checks an originally valid unchanged cell when the draft moves its selector to another name' do
    Dir.mktmpdir do |dir|
      xlsx = File.join(dir, 'recheck.xlsx')
      build_recheck_workbook(xlsx)
      draft = write_draft(dir, '移库表!D6' => 'MenuB')

      order = Creek::MoveTable.review(xlsx_path: xlsx, draft_path: draft)
      report = order.to_h
      expect(report['status']).to eq('no_legal_combination')

      e6 = report['checks'].find { |check| check['cell'] == '移库表!E6' }
      expect(e6['verdict']).to eq('fail')
      expect(e6['assigned_value']).to eq('OptionA')
      expect(e6['list_values']).to eq(['OptionB'])
      expect(e6['consulted_cells'].first).to include('cell' => '移库表!D6', 'value' => 'MenuB')
      expect(e6['consulted_names'].first['name']).to eq('MenuB')
    end
  end

  it 'passes the unchanged cell when the draft keeps the selector name' do
    Dir.mktmpdir do |dir|
      xlsx = File.join(dir, 'recheck.xlsx')
      build_recheck_workbook(xlsx)
      draft = write_draft(dir, '移库表!D6' => 'MenuA')

      order = Creek::MoveTable.review(xlsx_path: xlsx, draft_path: draft)
      e6 = order.to_h['checks'].find { |check| check['cell'] == '移库表!E6' }
      expect(e6['verdict']).to eq('pass')
      expect(e6['list_values']).to eq(['OptionA'])
    end
  end

  it 'uses the original stored values when the draft has no override' do
    Dir.mktmpdir do |dir|
      xlsx = File.join(dir, 'recheck.xlsx')
      build_recheck_workbook(xlsx)
      draft = write_draft(dir, {})

      order = Creek::MoveTable.review(xlsx_path: xlsx, draft_path: draft)
      report = order.to_h
      e6 = report['checks'].find { |check| check['cell'] == '移库表!E6' }
      expect(e6['verdict']).to eq('pass')
      expect(e6['consulted_cells'].first['value']).to eq('MenuA')
      e8 = report['checks'].find { |check| check['cell'] == '移库表!E8' }
      expect(e8['verdict']).to eq('pass')
      e9 = report['checks'].find { |check| check['cell'] == '移库表!E9' }
      expect(e9['verdict']).to eq('fail')
      expect(e9['error']['message']).to include('GhostName')
      expect(report['status']).to eq('no_legal_combination')
      expect(report['blocked']['stuck_cells']).to eq(['移库表!E9'])
    end
  end

  it 'supports an INDIRECT argument that is a literal name text' do
    Dir.mktmpdir do |dir|
      xlsx = File.join(dir, 'recheck.xlsx')
      build_recheck_workbook(xlsx)
      draft = write_draft(dir, {})

      order = Creek::MoveTable.review(xlsx_path: xlsx, draft_path: draft)
      e8 = order.to_h['checks'].find { |check| check['cell'] == '移库表!E8' }
      expect(e8['verdict']).to eq('pass')
      expect(e8['list_values']).to eq(['OptionA'])
    end
  end

  it 'captures an unresolvable name as a per-cell error instead of crashing the review' do
    Dir.mktmpdir do |dir|
      xlsx = File.join(dir, 'recheck.xlsx')
      build_recheck_workbook(xlsx)
      draft = write_draft(dir, {})

      order = Creek::MoveTable.review(xlsx_path: xlsx, draft_path: draft)
      report = order.to_h
      e9 = report['checks'].find { |check| check['cell'] == '移库表!E9' }
      expect(e9['verdict']).to eq('fail')
      expect(e9['error']['kind']).to eq('resolution')
      expect(e9['error']['message']).to include('GhostName')
      expect(report['status']).to eq('no_legal_combination')
      blocked_cells = report['blocked']['stuck_cells']
      expect(blocked_cells).to include('移库表!E9')
    end
  end
end
