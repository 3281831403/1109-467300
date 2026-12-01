# frozen_string_literal: true

require_relative '../spec_helper'
require_relative '../../lib/creek/move_table/cli'
require 'tmpdir'
require 'json'
require 'stringio'

MT_FIXTURE_DIR = File.expand_path('../fixtures/move_table', __dir__)
MT_XLSX_PATH = File.join(MT_FIXTURE_DIR, 'transfer_batch.xlsx')
MT_BLOCKED_DRAFT = File.join(MT_FIXTURE_DIR, 'draft_blocked.json')

describe '找不到合法组合时的卡住诊断与 CLI 更正单' do
  describe 'blocked scenario' do
    let(:order) { Creek::MoveTable.review(xlsx_path: MT_XLSX_PATH, draft_path: MT_BLOCKED_DRAFT) }
    let(:report) { order.to_h }

    it 'reports no_legal_combination and names the stuck cells' do
      expect(report['status']).to eq('no_legal_combination')
      expect(report['chosen']).to be_nil
      blocked = report['blocked']
      expect(blocked['reason']).to eq('no_jointly_legal_combination')
      expect(blocked['stuck_cells']).to contain_exactly('移库表!F6', '移库表!G6')
    end

    it 'points out the two conditional lists with their provenance' do
      lists = report['blocked']['lists']
      by_cell = lists.each_with_object({}) { |entry, hash| hash[entry['cell']] = entry }

      f6_list = by_cell['移库表!F6']
      expect(f6_list['assigned_value']).to eq('PlantAlpha')
      expect(f6_list['effective_formula']).to eq('INDIRECT($G6)')
      expect(f6_list['list_values']).to eq(['PlantBeta'])
      expect(f6_list['consulted_cells'].first).to include('cell' => '移库表!G6', 'value' => 'LineBlue')
      expect(f6_list['consulted_names'].first['name']).to eq('LineBlue')

      g6_list = by_cell['移库表!G6']
      expect(g6_list['assigned_value']).to eq('LineBlue')
      expect(g6_list['effective_formula']).to eq('INDIRECT(F6)')
      expect(g6_list['list_values']).to eq(['LineRed'])
      expect(g6_list['consulted_cells'].first).to include('cell' => '移库表!F6', 'value' => 'PlantAlpha')
      expect(g6_list['consulted_names'].first).to include('name' => 'PlantAlpha', 'scope_sheet' => '移库表')
      expect(g6_list['consulted_ranges'].first['locations']).to eq(['名单副本!A1'])
    end

    it 'still records the cyclic cheap candidate chain in the combination table' do
      cycle_combo = report['combinations'].find { |combo| combo['assignment']['移库表!F6'] == 'PlantCyc' && combo['assignment']['移库表!G6'] == 'LineBlue' }
      cycle_failure = cycle_combo['failures'].find { |failure| failure['cycle_chain'] }
      expect(cycle_failure['cycle_chain']).to eq(%w[PlantCyc CycA CycB PlantCyc])
    end

    it 'renders the blocked Markdown with the two lists' do
      markdown = Creek::MoveTable::Report.render_markdown(order)
      expect(markdown).to include('没有同批可收更正')
      expect(markdown).to include('卡住的格：`移库表!F6`、`移库表!G6`')
      expect(markdown).to include('名单一：`移库表!F6`')
      expect(markdown).to include('名单二：`移库表!G6`')
      expect(markdown).to include('`PlantBeta`')
      expect(markdown).to include('`LineRed`')
    end
  end

  describe Creek::MoveTable::CLI do
    def run_cli_silently(argv)
      original_stdout = $stdout
      original_stderr = $stderr
      $stdout = StringIO.new
      $stderr = StringIO.new
      Creek::MoveTable::CLI.run(argv)
    ensure
      $stdout = original_stdout
      $stderr = original_stderr
    end

    it 'writes JSON and Markdown correction orders for the accepted scenario' do
      Dir.mktmpdir do |tmp|
        json_path = File.join(tmp, 'order.json')
        md_path = File.join(tmp, 'order.md')
        exit_code = run_cli_silently([
          '--xlsx', MT_XLSX_PATH,
          '--draft', File.join(MT_FIXTURE_DIR, 'draft_batch.json'),
          '--json', json_path,
          '--markdown', md_path
        ])
        expect(exit_code).to eq(0)
        expect(File.exist?(json_path)).to be(true)
        expect(File.exist?(md_path)).to be(true)
        parsed = JSON.parse(File.read(json_path))
        expect(parsed['status']).to eq('accepted')
        expect(File.read(md_path)).to include('最优更正')
      end
    end

    it 'exits 2 with --strict when no legal combination exists' do
      Dir.mktmpdir do |tmp|
        exit_code = run_cli_silently([
          '--xlsx', MT_XLSX_PATH,
          '--draft', MT_BLOCKED_DRAFT,
          '--json', File.join(tmp, 'blocked.json'),
          '--strict'
        ])
        expect(exit_code).to eq(2)
      end
    end

    it 'returns a usage error when no draft is given' do
      expect(run_cli_silently([])).to eq(1)
    end
  end
end
