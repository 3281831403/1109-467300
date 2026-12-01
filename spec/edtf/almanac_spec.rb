require 'open3'
require 'json'
require 'rbconfig'

describe EDTF::Almanac do
  def settle(records, windows, expected = nil)
    EDTF::Almanac::Settlement.new(
      records: records, windows: windows
    ).settle(expected)
  end

  let(:records) do
    [
      { order: 'A-17', edtf: '{2026-04-02,2026-04-03}', source: 'book 1' },
      { order: 'B-04', edtf: '[2026-04-01,2026-04-04,2026-04-05]', source: 'book 1' },
      { order: 'B-04', edtf: '[2026-04-01,2026-04-04]', source: 'book 2' }
    ]
  end

  let(:first) { { name: 'first', edtf: '2026-04-01/2026-04-03' } }
  let(:second) { { name: 'second', edtf: '2026-04-03/2026-04-05' } }

  it 'reads bracketed records as one choice and braced records as fixed' do
    settlement = EDTF::Almanac::Settlement.new(
      records: records, windows: [first]
    )

    expect(settlement.records.map(&:kind)).to eq(%i[fixed choice choice])
    expect(settlement.records[1].days.intervals).to eq(
      [[2461132, 2461132], [2461135, 2461136]]
    )
    expect(settlement.records[2].days.intervals).to eq(
      [[2461132, 2461132], [2461135, 2461135]]
    )
  end

  it 'takes one copy of an order as the intersection of its bracketed records' do
    solver = EDTF::Almanac::Solver.new(
      EDTF::Almanac::Settlement.new(records: records, windows: [first]).records,
      [EDTF::Almanac::Reader.window('first', '2026-04-01/2026-04-03', expected: 1)]
    )

    expect(solver.choices.length).to eq(1)
    expect(solver.choices.first.days.intervals).to eq(
      [[2461132, 2461132], [2461135, 2461135]]
    )
  end

  it 'counts only distinct active days in a window' do
    result = settle(
      records,
      [first.merge(expected: 2)]
    )

    expect(result).to be_consistent
    expect(result.to_h['windows'].first['count']).to eq(2)
  end

  it 'lets different orders share a day without double counting' do
    result = settle(
      [
        { order: 'X', edtf: '[2026-04-02,2026-04-10]' },
        { order: 'Y', edtf: '[2026-04-02,2026-04-10]' }
      ],
      [{ name: 'w', edtf: '2026-04-02/2026-04-02', expected: 1 }]
    )

    expect(result).to be_consistent
    expect(result.solution.selected.length).to eq(2)
    expect(result.to_h['windows'].first['count']).to eq(1)
  end

  it 'does not force a choice into a window' do
    result = settle(
      [{ order: 'B', edtf: '[2026-04-10]' }],
      [{ name: 'w', edtf: '2026-04-01/2026-04-05', expected: 0 }]
    )

    expect(result).to be_consistent
    expect(result.solution.selected.length).to eq(1)
  end

  context 'with the almanac example' do
    it 'satisfies the first window alone' do
      result = settle(records, [first.merge(expected: 3)])
      expect(result).to be_consistent
      expect(result.solution.selected.values).to eq([EDTF.parse('2026-04-01').jd])
    end

    it 'satisfies the second window alone' do
      result = settle(records, [second.merge(expected: 2)])
      expect(result).to be_consistent
      expect(result.solution.selected.values).to eq([EDTF.parse('2026-04-04').jd])
    end

    it 'rejects the pair 3 and 2' do
      result = settle(records, [first.merge(expected: 3), second.merge(expected: 2)])

      expect(result).to be_inconsistent
      expect(result.explanation.kind).to eq(:counts_inconsistent)
      expect(result.explanation.conflict).to eq(%w[first second])
      expect(result.explanation.details.join("\n")).to include(
        'its one day can instead be 2026-04-04 in second'
      )
    end

    it 'accepts the pair 3 and 1 and chooses 1 April' do
      result = settle(records, [first.merge(expected: 3), second.merge(expected: 1)])

      expect(result).to be_consistent
      expect(result.solution.selected.values).to eq([EDTF.parse('2026-04-01').jd])
      expect(result.to_h['windows'].map { |w| w['count'] }).to eq([3, 1])
    end
  end

  it 'accepts counts supplied separately' do
    result = EDTF::Almanac.settle(
      records: records,
      windows: [first, second],
      expected: [3, 1]
    )

    expect(result).to be_consistent
  end

  it 'reports the orders found on a repeated day' do
    result = settle(
      [
        { order: 'A', edtf: '{2026-04-02}' },
        { order: 'B', edtf: '[2026-04-02,2026-04-09]' }
      ],
      [{ name: 'w', edtf: '2026-04-01/2026-04-05', expected: 1 }]
    )

    expect(result).to be_consistent
    fact = result.to_h['windows'].first['choices'].first
    expect(fact['day']).to eq('2026-04-02')
    expect(fact['orders']).to eq(%w[A B])
  end

  it 'reads a real EDTF interval as one choice over its range' do
    result = settle(
      [{ order: 'B', edtf: '2026-04-01/2026-04-05' }],
      [{ name: 'w', edtf: '2026-04-01/2026-04-03', expected: 1 }]
    )

    expect(result).to be_consistent
    expect(result.solution.selected.values).to eq([EDTF.parse('2026-04-01').jd])
    expect(result.to_h['windows'].first['count']).to eq(1)
  end

  it 'keeps a real interval to one day when it replaces a small list' do
    replaced = settle(
      [
        { order: 'A', edtf: '{2026-04-02,2026-04-03}' },
        { order: 'B', edtf: '[2026-04-01,2026-04-04,2026-04-05]' },
        { order: 'B', edtf: '[2026-04-01,2026-04-04]' }
      ],
      [first.merge(expected: 3), second.merge(expected: 2)]
    )
    interval = settle(
      [
        { order: 'A', edtf: '{2026-04-02,2026-04-03}' },
        { order: 'B', edtf: '2026-04-01/2026-04-05' }
      ],
      [first.merge(expected: 3), second.merge(expected: 2)]
    )

    expect(replaced).to be_inconsistent
    expect(interval).to be_inconsistent
    expect(interval.explanation.conflict).to eq(%w[first second])
  end

  it 'still reads braces as every day of a range' do
    result = settle(
      [{ order: 'F', edtf: '{2026-04-01..2026-04-05}' }],
      [{ name: 'w', edtf: '2026-04-01/2026-04-03', expected: 3 }]
    )

    expect(result).to be_consistent
    expect(result.to_h['windows'].first['count']).to eq(3)
  end

  it 'reads a bracketed range member as one choice' do
    result = settle(
      [
        { order: 'A', edtf: '{2026-04-02,2026-04-03}' },
        { order: 'B', edtf: '[2026-04-01..2026-04-05]' }
      ],
      [first.merge(expected: 3), second.merge(expected: 1)]
    )

    expect(result).to be_consistent
    expect(result.solution.selected.values).to eq([EDTF.parse('2026-04-01').jd])
  end

  it 'keeps a long closed range compact' do
    elapsed = Process.clock_gettime(Process::CLOCK_MONOTONIC)
    result = settle(
      [
        { order: 'F', edtf: '{1000-01-01..9999-12-30}' },
        { order: 'B', edtf: '[1000-01-01..9999-12-31]' }
      ],
      [{ name: 'all', edtf: '1000-01-01/9999-12-31', expected: 3_287_182 }]
    )
    elapsed = Process.clock_gettime(Process::CLOCK_MONOTONIC) - elapsed

    expect(result).to be_consistent
    expect(result.to_h['windows'].first['ranges']).to eq(['1000-01-01..9999-12-31'])
    expect(elapsed).to be < 1
  end

  it 'rejects non-day precision in this first version' do
    expect {
      EDTF::Almanac::Settlement.new(
        records: [{ edtf: '2026-04' }],
        windows: [{ edtf: '2026-04-01/2026-04-30', expected: 1 }]
      )
    }.to raise_error(EDTF::Almanac::Reader::InvalidRecord, /day precision/)
  end

  it 'rejects open sets and mixed-precision members' do
    expect {
      EDTF::Almanac::Settlement.new(
        records: [{ edtf: '[..2026-04-02]' }],
        windows: [{ edtf: '2026-04-01/2026-04-05', expected: 1 }]
      )
    }.to raise_error(EDTF::Almanac::Reader::InvalidRecord, /open/)

    expect {
      EDTF::Almanac::Settlement.new(
        records: [{ edtf: '[2026-04,2026-05-02]' }],
        windows: [{ edtf: '2026-04-01/2026-05-31', expected: 1 }]
      )
    }.to raise_error(EDTF::Almanac::Reader::InvalidRecord, /day precision/)
  end

  it 'warns when one order has both bracketed and braced records' do
    result = settle(
      [
        { order: 'A', edtf: '{2026-04-02}' },
        { order: 'A', edtf: '[2026-04-02,2026-04-03]' }
      ],
      [{ name: 'w', edtf: '2026-04-01/2026-04-05', expected: 2 }]
    )

    expect(result).to be_consistent
    expect(result.warnings.first).to include('both bracketed and braced')
  end

  it 'rejects negative expected counts' do
    expect {
      EDTF::Almanac::Settlement.new(
        records: [{ edtf: '{2026-04-02}' }],
        windows: [{ edtf: '2026-04-01/2026-04-03', expected: -1 }]
      )
    }.to raise_error(ArgumentError, /negative/)
  end

  it 'raises from settle! when the counts do not fit' do
    expect {
      EDTF::Almanac::Settlement.new(
        records: records, windows: [first.merge(expected: 3), second.merge(expected: 2)]
      ).settle!
    }.to raise_error(EDTF::Almanac::Inconsistent)
  end

  it 'round-trips through JSON input' do
    document = {
      records: records,
      windows: [
        { name: 'first', edtf: '2026-04-01/2026-04-03', expected: 3 },
        { name: 'second', edtf: '2026-04-03/2026-04-05', expected: 1 }
      ]
    }.to_json

    result = EDTF::Almanac.from_json(document).settle
    expect(result).to be_consistent
    expect(result.to_json).to include('"status":"consistent"')
  end
end

describe 'edtf-settle CLI' do
  def run_cli(args, input = nil)
    root = File.expand_path('../..', __dir__)
    root = Dir.pwd unless File.exist?(File.join(root, 'exe/edtf-settle'))
    exe = File.join(root, 'exe/edtf-settle')
    cmd = [RbConfig.ruby, '-I', File.join(root, 'lib'), exe, *args]
    Open3.capture3(*cmd, stdin_data: input.to_s)
  end

  it 'prints a consistent settlement and exits 0' do
    out, _err, status = run_cli(['-'], JSON.generate(
      records: [{ order: 'B', edtf: '[2026-04-01,2026-04-04]' }],
      windows: [{ name: 'w', edtf: '2026-04-01/2026-04-03', expected: 1 }]
    ))
    expect(status.exitstatus).to eq(0)
    expect(out).to include('Chosen days')
  end

  it 'exits 1 for an inconsistent settlement' do
    _out, _err, status = run_cli(['-'], JSON.generate(
      records: [
        { order: 'A', edtf: '{2026-04-02,2026-04-03}' },
        { order: 'B', edtf: '[2026-04-01,2026-04-04,2026-04-05]' },
        { order: 'B', edtf: '[2026-04-01,2026-04-04]' }
      ],
      windows: [
        { name: 'first', edtf: '2026-04-01/2026-04-03', expected: 3 },
        { name: 'second', edtf: '2026-04-03/2026-04-05', expected: 2 }
      ]
    ))
    expect(status.exitstatus).to eq(1)
  end

  it 'exits 2 for invalid JSON' do
    _out, err, status = run_cli(['-'], 'nope')
    expect(status.exitstatus).to eq(2)
    expect(err).to include('edtf-settle')
  end

  it 'writes JSON with --json' do
    out, _err, status = run_cli(['-', '--json'], JSON.generate(
      records: [{ order: 'B', edtf: '[2026-04-01,2026-04-04]' }],
      windows: [{ name: 'w', edtf: '2026-04-01/2026-04-03', expected: 1 }]
    ))
    expect(status.exitstatus).to eq(0)
    expect(JSON.parse(out)['status']).to eq('consistent')
  end
end
