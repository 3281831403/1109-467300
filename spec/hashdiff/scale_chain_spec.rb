# frozen_string_literal: true

require 'spec_helper'

describe Hashdiff::ScaleChain do
  def weighing(scale, occurrence, interval, product = 'X', extra = {})
    {
      scale: scale,
      occurrence: occurrence,
      product: product,
      interval: interval
    }.merge(extra)
  end

  def refs(chain)
    chain.refs
  end

  describe 'interval intersection' do
    it 'treats bounds as inclusive and collapses touching intervals' do
      expect(described_class.intersect_intervals([[0, 2], [2, 4]])).to eq([2, 2])
      expect(described_class.intersect_intervals([[2, 4], [4, 6]])).to eq([4, 4])
    end

    it 'returns nil when three intervals have no common true value' do
      expect(described_class.intersect_intervals([[0, 2], [2, 4], [4, 6]])).to be_nil
    end

    it 'finds the common weight 2 after the [1, 3] record is added' do
      intersection = described_class.intersect_intervals([[0, 2], [2, 4], [1, 3]])
      expect(intersection).to eq([2, 2])
    end
  end

  describe 'the impossible three-scale report' do
    let(:reports) do
      [
        [weighing(1, 1, [0, 2])],
        [weighing(2, 1, [2, 4])],
        [weighing(3, 1, [4, 6])]
      ]
    end

    it 'confirms no three-scale workpiece' do
      result = described_class.reconcile(reports)

      expect(result.confirmed_chains).to be_empty
      expect(result.maximum_chain_count).to eq(0)
      expect(result.ambiguities).to be_empty
    end

    it 'records the pairwise-compatible but triple-impossible rows as a warning' do
      result = described_class.reconcile(reports)

      expect(result.warnings.size).to eq(1)
      warning = result.warnings.first
      expect(warning.kind).to eq(:empty_common_interval)
      expect(warning.rows.map(&:ref)).to eq(%w[1#1 2#1 3#1])
      expect(warning.pair_intervals.map { |link| link[:interval] }).to eq([[2, 2], [4, 4]])
      expect(warning.message).to include('没有共同真值')
    end

    it 'keeps the legacy Hashdiff tolerance pair diffs saying no change' do
      expect(Hashdiff.diff([1], [3], numeric_tolerance: 2)).to eq([])
      expect(Hashdiff.diff({ x: 5 }, { x: 6 }, numeric_tolerance: 0.1))
        .to eq([['~', 'x', 5, 6]])

      result = described_class.reconcile(reports, pair_tolerance: 2)
      expect(result.pair_diffs.map { |pair| pair[:diff] }).to eq([[], []])
      expect(result.pair_diffs.map { |pair| [pair[:from], pair[:to]] }).to eq([[1, 2], [2, 3]])
    end

    it 'renders a reviewer report naming source scale, occurrence and common interval' do
      report = described_class.reconcile(reports).report

      expect(report).to include('跨台称量复核报告')
      expect(report).to include('源秤=1 发生号=1')
      expect(report).to include('源秤=2 发生号=1')
      expect(report).to include('源秤=3 发生号=1')
      expect(report).to include('[2, 2]')
      expect(report).to include('[4, 4]')
      expect(report).to include('Hashdiff')
    end
  end

  describe 'the rescued chain after adding [1, 3] to the third scale' do
    let(:reports) do
      [
        [weighing(1, 1, [0, 2])],
        [weighing(2, 1, [2, 4])],
        [weighing(3, 1, [4, 6]), weighing(3, 2, [1, 3])]
      ]
    end

    it 'confirms the chain that uses the new third-scale occurrence' do
      result = described_class.reconcile(reports)

      expect(result.confirmed_count).to eq(1)
      chain = result.confirmed_chains.first
      expect(refs(chain)).to eq(%w[1#1 2#1 3#2])
      expect(chain.common_interval).to eq([2, 2])
      expect(chain.common_weight).to eq(2)
      expect(chain.product).to eq('X')
    end

    it 'still flags the original [4, 6] triple as contradictory' do
      result = described_class.reconcile(reports)

      contradictory = result.warnings.find { |warning| warning.rows.map(&:ref) == %w[1#1 2#1 3#1] }
      expect(contradictory).not_to be_nil
    end

    it 'leaves the unusable original third-scale row among unconfirmed records' do
      result = described_class.reconcile(reports)

      expect(result.unconfirmed_records.map(&:ref)).to eq(['3#1'])
    end
  end

  describe 'two possible chains sharing one valid scale-two weighing' do
    let(:reports) do
      [
        [weighing(1, 1, [0, 2]), weighing(1, 2, [4, 6])],
        [weighing(2, 1, [2, 4])],
        [weighing(3, 1, [1, 3]), weighing(3, 2, [3, 5])]
      ]
    end

    it 'confirms nothing because the shared scale-two row makes both choices optimal' do
      result = described_class.reconcile(reports)

      expect(result.confirmed_chains).to be_empty
      expect(result.maximum_chain_count).to eq(1)
    end

    it 'keeps one ambiguity group with both correspondences and all original rows' do
      result = described_class.reconcile(reports)

      expect(result.ambiguities.size).to eq(1)
      group = result.ambiguities.first

      expect(group.alternatives.map(&:refs)).to eq([
        %w[1#1 2#1 3#1],
        %w[1#2 2#1 3#2]
      ])
      expect(group.alternatives.map(&:common_interval)).to eq([[2, 2], [4, 4]])
      expect(group.alternatives.map(&:common_weight)).to eq([2, 4])
      expect(group.shared_records.map(&:ref)).to eq(['2#1'])
      expect(group.rows.map(&:ref).sort).to eq(%w[1#1 1#2 2#1 3#1 3#2])
      expect(group.reason).to include('2#1')
    end

    it 'presents both correspondences in the reviewer report' do
      report = described_class.reconcile(reports).report

      expect(report).to include('未定论')
      expect(report).to include('可能链 A')
      expect(report).to include('可能链 B')
      expect(report).to include('共同区间 [2, 2]')
      expect(report).to include('共同区间 [4, 4]')
      expect(report).to include('涉及原行')
    end

    it 'is reachable through the Hashdiff module convenience entry' do
      result = Hashdiff.cross_scale_chains(reports)

      expect(result).to be_a(Hashdiff::ScaleChain::Result)
      expect(result.ambiguities.size).to eq(1)
      expect(Hashdiff::ScaleReconciler).to eq(Hashdiff::ScaleChain)
    end
  end

  describe 'global order and one-use rule decide the chains' do
    let(:crossing_trap) do
      [
        [weighing(1, 1, [0, 6]), weighing(1, 2, [4, 10])],
        [weighing(2, 1, [0, 5]), weighing(2, 2, [5, 10])],
        [weighing(3, 1, [0, 5]), weighing(3, 2, [5, 10])]
      ]
    end

    it 'returns the unique non-crossing maximum set instead of local tightest pairs' do
      result = described_class.reconcile(crossing_trap)

      expect(result.ambiguities).to be_empty
      expect(result.confirmed_chains.map(&:refs)).to eq([
        %w[1#1 2#1 3#1],
        %w[1#2 2#2 3#2]
      ])
      expect(result.confirmed_chains.map(&:common_interval)).to eq([[0, 5], [5, 10]])
      expect(result.confirmed_count).to eq(2)
    end

    it 'never reuses a weighing and keeps strict appearance order' do
      result = described_class.reconcile(crossing_trap)
      all_refs = result.confirmed_chains.flat_map(&:refs)

      expect(all_refs.uniq.size).to eq(all_refs.size)
      result.confirmed_chains.each_cons(2) do |first, second|
        expect(first.members[0].position).to be < second.members[0].position
        expect(first.members[1].position).to be < second.members[1].position
        expect(first.members[2].position).to be < second.members[2].position
      end
    end
  end

  describe 'missed weighings and product isolation' do
    it 'only confirms chains complete on all three scales' do
      reports = [
        [weighing(1, 1, [0, 2], 'X'), weighing(1, 2, [10, 12], 'Y')],
        [weighing(2, 1, [2, 4], 'X')],
        [weighing(3, 1, [1, 3], 'X'), weighing(3, 2, [11, 13], 'Y')]
      ]

      result = described_class.reconcile(reports)

      expect(result.confirmed_chains.map { |chain| [chain.product, chain.refs] }).to eq([
        ['X', %w[1#1 2#1 3#1]]
      ])
      expect(result.unconfirmed_records.map(&:ref).sort).to eq(%w[1#2 3#2])
    end

    it 'keeps different product codes in separate chains' do
      reports = [
        [weighing(1, 1, [0, 2], 'X'), weighing(1, 2, [10, 12], 'Y')],
        [weighing(2, 1, [2, 4], 'X'), weighing(2, 2, [10, 12], 'Y')],
        [weighing(3, 1, [1, 3], 'X'), weighing(3, 2, [11, 13], 'Y')]
      ]

      result = described_class.reconcile(reports)

      expect(result.confirmed_chains.map(&:product)).to eq(%w[X Y])
      y_chain = result.confirmed_chains.last
      expect(y_chain.common_interval).to eq([11, 12])
    end

    it 'matches symbol and string product codes together' do
      reports = [
        [{ scale: 1, occurrence: 1, product: :X, interval: [0, 2] }],
        [{ scale: 2, occurrence: 1, product: 'X', interval: [2, 4] }],
        [{ scale: 3, occurrence: 1, product: :X, interval: [1, 3] }]
      ]

      result = described_class.reconcile(reports)
      expect(result.confirmed_count).to eq(1)
      expect(result.confirmed_chains.first.common_weight).to eq(2)
    end
  end

  describe 'input forms' do
    it 'accepts bare interval arrays with a default product' do
      reports = [[[0, 2]], [[2, 4]], [[4, 6], [1, 3]]]
      result = described_class.reconcile(reports, product: 'X')

      expect(result.confirmed_chains.map(&:refs)).to eq([%w[1#1 2#1 3#2]])
      expect(result.confirmed_chains.first.common_interval).to eq([2, 2])
    end

    it 'accepts a hash keyed by source scale' do
      reports = {
        1 => [{ occurrence: 1, interval: [0, 2] }],
        2 => [{ occurrence: 1, interval: [2, 4] }],
        3 => [{ occurrence: 1, interval: [1, 3] }]
      }
      result = described_class.reconcile(reports, default_product: 'X')

      expect(result.scale_ids).to eq([1, 2, 3])
      expect(result.confirmed_chains.first.refs).to eq(%w[1#1 2#1 3#1])
    end

    it 'derives intervals from readings and tolerances' do
      reports = [
        [{ reading: 1, tolerance: 1 }],
        [{ reading: 3, tolerance: 1 }],
        [{ reading: 5, tolerance: 1 }, { reading: 2, tolerance: 1 }]
      ]
      result = described_class.reconcile(reports, product: 'X')

      expect(result.confirmed_chains.map(&:refs)).to eq([%w[1#1 2#1 3#2]])
      expect(result.confirmed_chains.first.common_interval).to eq([2, 2])
    end

    it 'accepts Chinese key names for scale, occurrence, product and interval' do
      reports = [
        [{ '源秤' => 1, '发生号' => 1, '品号' => 'X', '区间' => [0, 2] }],
        [{ '源秤' => 2, '发生号' => 1, '品号' => 'X', '区间' => [2, 4] }],
        [{ '源秤' => 3, '发生号' => 1, '品号' => 'X', '区间' => [1, 3] }]
      ]
      result = described_class.reconcile(reports)

      expect(result.confirmed_count).to eq(1)
      chain = result.confirmed_chains.first
      expect(chain.refs).to eq(%w[1#1 2#1 3#1])
      expect(chain.common_weight).to eq(2)
    end

    it 'accepts the three scale reports as separate positional arguments' do
      first = [weighing(1, 1, [0, 2])]
      second = [weighing(2, 1, [2, 4])]
      third = [weighing(3, 1, [1, 3])]

      result = described_class.reconcile(first, second, third)
      expect(result.confirmed_count).to eq(1)

      result_with_options = described_class.reconcile(first, second, third, pair_diffs: false)
      expect(result_with_options.pair_diffs).to eq([])
    end

    it 'supports instance construction and the reconcile alias' do
      reports = [[[0, 2]], [[2, 4]], [[1, 3]]]
      result = described_class.new(reports, product: 'X').reconcile

      expect(result).to be_a(described_class::Result)
      expect(result.confirmed_count).to eq(1)
    end

    it 'exposes a hash representation and Enumerable confirmed chains' do
      reports = [[[0, 2]], [[2, 4]], [[1, 3]]]
      result = described_class.reconcile(reports, product: 'X')

      hash = result.to_h
      expect(hash[:confirmed_count]).to eq(1)
      expect(hash[:confirmed_chains].first[:common_interval]).to eq([2, 2])
      expect(result.map(&:common_weight)).to eq([2])
      expect(result[:confirmed_count]).to eq(1)
      expect(result[:chains].first[:refs]).to eq(result.confirmed_chains.first.refs)
      expect(result[:ambiguous]).to eq([])
      expect(result[:diffs]).to eq(result.pair_diffs)
    end

    it 'exposes alternate entry points and reconciler constants' do
      reports = [[[0, 2]], [[2, 4]], [[1, 3]]]

      expect(Hashdiff.reconcile(reports, product: 'X').confirmed_count).to eq(1)
      expect(Hashdiff.scale_chain(reports, product: 'X').confirmed_count).to eq(1)
      expect(described_class.match(reports, product: 'X').confirmed_count).to eq(1)
      expect(Hashdiff::ChainReconciler).to eq(Hashdiff::ScaleChain)
      expect(Hashdiff::CrossScaleReconciler).to eq(Hashdiff::ScaleChain)
    end

    it 'raises when the number of scale reports is not three' do
      expect { described_class.reconcile([[[0, 2]], [[2, 4]]]) }
        .to raise_error(ArgumentError, /exactly 3/)
    end
  end

  describe 'backward compatibility' do
    it 'still diffs hashes and arrays with the original API' do
      expect(Hashdiff.diff({ a: 3, b: 2 }, {})).to eq([['-', 'a', 3], ['-', 'b', 2]])
      expect(Hashdiff.diff([0, 1, 2], [0, 2, 2, 3], use_lcs: false))
        .to eq([['~', '[1]', 1, 2], ['+', '[3]', 3]])
    end

    it 'does not change the default suite entry point' do
      expect(Hashdiff).to respond_to(:diff)
      expect(Hashdiff).to respond_to(:patch!)
      expect(Hashdiff).to respond_to(:reconcile_scale_chains)
      expect(Hashdiff).to respond_to(:cross_scale_reconcile)
    end
  end
end
