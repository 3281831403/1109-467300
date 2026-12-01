# frozen_string_literal: true

require './spec/spec_helper'

describe Creek::Formula::Parser do
  def references(formula)
    described_class.references(formula)
  end

  it 'reads numeric constants and arithmetic without references' do
    expect(references('1+2')).to eq([])
    expect(references('=(1+2)*3-4/5^2')).to eq([])
    expect(references('-.5+1.2e3')).to eq([])
  end

  it 'reads relative single-cell references' do
    expect(references('A2')).to eq([[nil, ['A', 2, false, false]]])
    expect(references('a2+b3')).to eq([
      [nil, ['A', 2, false, false]],
      [nil, ['B', 3, false, false]]
    ])
  end

  it 'keeps absolute and mixed coordinate markers' do
    expect(references('$A$2')).to eq([[nil, ['A', 2, true, true]]])
    expect(references('A$2')).to eq([[nil, ['A', 2, false, true]]])
    expect(references('$A2')).to eq([[nil, ['A', 2, true, false]]])
  end

  it 'reads cross-sheet references with bare and quoted sheet names' do
    expect(references('Summary!B3')).to eq([['Summary', ['B', 3, false, false]]])
    expect(references("='My Sheet'!A1+1")).to eq([['My Sheet', ['A', 1, false, false]]])
  end

  it 'rejects ranges, functions, comparisons and strings' do
    expect { references('SUM(A1:A3)') }.to raise_error(described_class::UnsupportedFormula)
    expect { references('A1:A3') }.to raise_error(described_class::UnsupportedFormula)
    expect { references('IF(A1,1,2)') }.to raise_error(described_class::UnsupportedFormula)
    expect { references('LOG10(100)') }.to raise_error(described_class::UnsupportedFormula)
    expect { references('A1=1') }.to raise_error(described_class::UnsupportedFormula)
    expect { references('"total"') }.to raise_error(described_class::UnsupportedFormula)
    expect { references('A1&A2') }.to raise_error(described_class::UnsupportedFormula)
  end
end

describe Creek::Formula::Translator do
  it 'shifts relative coordinates by the shared formula offset' do
    expect(described_class.translate('A2*2+1', 0, 1)).to eq('A3*2+1')
    expect(described_class.translate('A1', 1, 1)).to eq('B2')
  end

  it 'keeps absolute coordinates fixed and shifts mixed coordinates partly' do
    expect(described_class.translate('$A$2', 0, 1)).to eq('$A$2')
    expect(described_class.translate('A$2', 0, 1)).to eq('A$2')
    expect(described_class.translate('$A2', 0, 1)).to eq('$A3')
  end

  it 'translates references on other sheets' do
    expect(described_class.translate('Summary!A2+1', 0, 1)).to eq('Summary!A3+1')
  end

  it 'rejects function calls that look like cell references' do
    expect { described_class.translate('LOG10(100)', 0, 1) }
      .to raise_error(Creek::Formula::Parser::UnsupportedFormula)
  end

  it 'converts between column letters and one-based indices' do
    expect(described_class.column_index('A')).to eq(1)
    expect(described_class.column_index('Z')).to eq(26)
    expect(described_class.column_index('AA')).to eq(27)
    expect(described_class.column_letters(1)).to eq('A')
    expect(described_class.column_letters(26)).to eq('Z')
    expect(described_class.column_letters(27)).to eq('AA')
  end
end
