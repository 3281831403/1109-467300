# frozen_string_literal: true

require_relative '../spec_helper'
require 'digest'

FIXTURE_DIR = File.expand_path('../fixtures/move_table', __dir__)
XLSX_PATH = File.join(FIXTURE_DIR, 'transfer_batch.xlsx')
DRAFT_PATH = File.join(FIXTURE_DIR, 'draft_batch.json')

describe 'GSB1109-PERSONAL-41889 移库表联动同批更正主场景' do
  let(:order) { Creek::MoveTable.review(xlsx_path: XLSX_PATH, draft_path: DRAFT_PATH) }
  let(:report) { order.to_h }
  let(:checks_by_cell) { report['checks'].each_with_object({}) { |check, hash| hash[check['cell']] = check } }
  let(:combos_by_assignment) do
    report['combinations'].each_with_object({}) do |combo, hash|
      key = combo['assignment'].sort.map { |cell, value| "#{cell}=#{value}" }.join(';')
      hash[key] = combo
    end
  end

  it 'parses the workbook without eagerly failing on the cyclic name chain' do
    model = Creek::MoveTable::WorkbookModel.open(XLSX_PATH)
    expect(model.defined_names.map(&:name)).to include('PlantCyc', 'CycA', 'CycB')
    expect(model.rules_for('移库表').size).to eq(2)
    model.close
  end

  it 'keeps the original XLSX untouched (read-only verification)' do
    digest_before = Digest::SHA256.file(XLSX_PATH).hexdigest
    Creek::MoveTable.review(xlsx_path: XLSX_PATH, draft_path: DRAFT_PATH)
    digest_after = Digest::SHA256.file(XLSX_PATH).hexdigest
    expect(digest_after).to eq(digest_before)
  end

  it 'returns the jointly legal minimum-cost plan F6=PlantBeta + G6=LineBlue' do
    expect(report['status']).to eq('accepted')
    expect(report['summary']['total_cost']).to eq(8)
    expect(report['summary']['acceptable_combinations']).to eq(1)

    chosen = report['chosen'].map { |choice| [choice['cell'], choice['proposed'], choice['candidate_cost']] }
    expect(chosen).to include(['移库表!F6', 'PlantBeta', 5])
    expect(chosen).to include(['移库表!G6', 'LineBlue', 3])

    mandatory = report['mandatory'].first
    expect(mandatory['cell']).to eq('移库表!G6')
    expect(mandatory['required']).to eq('LineBlue')
    expect(mandatory['satisfied']).to be(true)
  end

  it 'rejects either single change with the exact conditional lists' do
    only_g6 = combos_by_assignment['移库表!F6=PlantAlpha;移库表!G6=LineBlue']
    expect(only_g6['acceptable']).to be(false)
    expect(only_g6['mandatory_satisfied']).to be(true)
    expect(only_g6['feasible']).to be(false)
    failures = only_g6['failures'].map { |failure| [failure['cell'], failure['list_values']] }
    expect(failures).to include(['移库表!F6', ['PlantBeta']])
    expect(failures).to include(['移库表!G6', ['LineRed']])

    only_f6 = combos_by_assignment['移库表!F6=PlantBeta;移库表!G6=LineRed']
    expect(only_f6['feasible']).to be(false)
    failures = only_f6['failures'].map { |failure| [failure['cell'], failure['list_values']] }
    expect(failures).to include(['移库表!F6', ['PlantAlpha']])
    expect(failures).to include(['移库表!G6', ['LineBlue']])
  end

  it 'treats the original mutual current values as simultaneously legal' do
    original = combos_by_assignment['移库表!F6=PlantAlpha;移库表!G6=LineRed']
    expect(original['feasible']).to be(true)
    expect(original['acceptable']).to be(false) # mandatory G6=LineBlue is not met
  end

  it 'records for F6 which cell and name were consulted under the draft' do
    check = checks_by_cell['移库表!F6']
    expect(check['verdict']).to eq('pass')
    expect(check['assigned_value']).to eq('PlantBeta')
    expect(check['effective_formula']).to eq('INDIRECT($G6)')
    expect(check['consulted_cells']).to eq([
      { 'cell' => '移库表!G6', 'value' => 'LineBlue', 'via' => 'INDIRECT($G6)' }
    ])
    expect(check['consulted_names']).to eq([
      { 'name' => 'LineBlue', 'scope' => '全局', 'scope_sheet' => nil, 'refers_to' => 'Lists!$B$3' }
    ])
    expect(check['consulted_ranges'].first['locations']).to eq(['Lists!B3'])
    expect(check['list_values']).to eq(['PlantBeta'])
  end

  it 'resolves G6 through the sheet-local PlantBeta name to its actual worksheet and location' do
    check = checks_by_cell['移库表!G6']
    expect(check['verdict']).to eq('pass')
    expect(check['effective_formula']).to eq('INDIRECT(F6)')
    expect(check['consulted_cells']).to eq([
      { 'cell' => '移库表!F6', 'value' => 'PlantBeta', 'via' => 'INDIRECT(F6)' }
    ])
    name_step = check['consulted_names'].first
    expect(name_step['name']).to eq('PlantBeta')
    expect(name_step['scope']).to eq('表内(移库表)')
    expect(name_step['scope_sheet']).to eq('移库表')
    expect(name_step['refers_to']).to eq('名单副本!$A$2')
    range_step = check['consulted_ranges'].first
    expect(range_step['sheet']).to eq('名单副本')
    expect(range_step['locations']).to eq(['名单副本!A2'])
    expect(check['list_values']).to eq(['LineBlue'])
  end

  it 'shifts the copied second rule to row 20 from the same anchor and rechecks it' do
    check = checks_by_cell['移库表!G20']
    expect(check).not_to be_nil
    expect(check['rule_sqref']).to eq('G6 G20')
    expect(check['anchor']).to eq('移库表!G6')
    expect(check['effective_formula']).to eq('INDIRECT(F20)')
    expect(check['assigned_value']).to eq('LineRed')
    expect(check['verdict']).to eq('pass')
    expect(check['consulted_cells'].first['cell']).to eq('移库表!F20')
    expect(check['consulted_cells'].first['value']).to eq('PlantAlpha')
    expect(check['consulted_names'].first['name']).to eq('PlantAlpha')
    expect(check['consulted_names'].first['scope_sheet']).to eq('移库表')
    expect(check['consulted_ranges'].first['locations']).to eq(['名单副本!A1'])
    expect(check['list_values']).to eq(['LineRed'])
  end

  it 'prefers sheet-local names over workbook-global names with the same name' do
    transfer_g6 = checks_by_cell['移库表!G6']
    expect(transfer_g6['consulted_names'].first['refers_to']).to eq('名单副本!$A$2')

    sample_b5 = checks_by_cell['规则样例!B5']
    expect(sample_b5['verdict']).to eq('pass')
    expect(sample_b5['consulted_names'].first['scope']).to eq('全局')
    expect(sample_b5['consulted_names'].first['refers_to']).to eq('Lists!$A$2:$A$4')
    expect(sample_b5['list_values']).to eq(%w[LineRed LineBlue LineStale])
  end

  it 'supports direct lists, static ranges and name-to-name indirection' do
    expect(checks_by_cell['规则样例!B3']['list_values']).to eq(%w[是 否])
    expect(checks_by_cell['规则样例!B4']['list_values']).to eq(%w[OptionX OptionY])
    expect(checks_by_cell['规则样例!B7']['list_values']).to eq(%w[LocalOne LocalTwo])

    alias_check = checks_by_cell['规则样例!B6']
    expect(alias_check['verdict']).to eq('pass')
    expect(alias_check['consulted_names'].map { |step| step['name'] }).to eq(%w[RedAlias LineRed])
    expect(alias_check['list_values']).to eq(['PlantAlpha'])
  end

  it 'treats the cheap cyclic candidate as a per-combo resolution failure without blocking the legal plan' do
    cheap = combos_by_assignment['移库表!F6=PlantCyc;移库表!G6=LineBlue']
    expect(cheap['cost']).to eq(4)
    expect(cheap['acceptable']).to be(false)
    cycle_failure = cheap['failures'].find { |failure| failure['cycle_chain'] }
    expect(cycle_failure).not_to be_nil
    expect(cycle_failure['cycle_chain']).to eq(%w[PlantCyc CycA CycB PlantCyc])

    legal = combos_by_assignment['移库表!F6=PlantBeta;移库表!G6=LineBlue']
    expect(legal['acceptable']).to be(true)
    expect(report['status']).to eq('accepted')
  end

  it 're-validates every list cell from the same shared draft assignment' do
    cell_names = report['checks'].map { |check| check['cell'] }
    expect(cell_names).to include('移库表!F6', '移库表!G6', '移库表!G20',
                                  '规则样例!B3', '规则样例!B4', '规则样例!B5', '规则样例!B6', '规则样例!B7')
    expect(report['summary']['checked_cell_count']).to eq(8)
  end

  it 'renders a Markdown correction order with the consulted cells and names' do
    markdown = Creek::MoveTable::Report.render_markdown(order)
    expect(markdown).to include('移库表同批更正单')
    expect(markdown).to include('PlantBeta')
    expect(markdown).to include('LineBlue')
    expect(markdown).to include('`移库表!G6` = `LineBlue`')
    expect(markdown).to include('`PlantBeta`（表内(移库表)')
    expect(markdown).to include('名单副本!$A$2')
    expect(markdown).to include('PlantCyc→CycA→CycB→PlantCyc')
  end
end
