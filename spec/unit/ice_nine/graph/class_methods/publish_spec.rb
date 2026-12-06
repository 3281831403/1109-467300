# encoding: utf-8

require 'spec_helper'
require 'ice_nine'

describe IceNine::Graph, '.publish' do
  subject { described_class.publish(*roots) }

  context 'with a single writable root' do
    let(:roots) { [root] }
    let(:root)  { { 'a' => ['b'] } }

    it 'returns a deeply frozen publication' do
      published = subject.first
      expect(published).to be_frozen
      expect(published.keys.first).to be_frozen
      expect(published.values.first).to be_frozen
      expect(published.values.first.first).to be_frozen
    end

    it 'keeps the original root and every reachable object writable' do
      subject
      expect(root).to_not be_frozen
      expect(root.values.first).to_not be_frozen
    end

    it 'does not redirect any reference of the original graph' do
      original_array = root.values.first
      subject
      expect(root.values.first).to be(original_array)
    end

    it 'uses distinct copies for the writable instances' do
      published = subject.first
      expect(published).to_not be(root)
      expect(published.values.first).to_not be(root.values.first)
    end
  end

  context 'with an identity hash, equal keys and shared defaults' do
    let(:node_class) { Struct.new(:arr, :back) }

    let(:writer_key) { 'dup'.dup }
    let(:other_key)  { 'dup'.dup }
    let(:array)      { [] }
    let(:node)       { node_class.new(array, hash) }
    let(:hash)       { ::Hash.new.compare_by_identity }

    before do
      array << node
      hash.default = array
      hash[writer_key] = array
      hash[other_key]  = 'solo'
    end

    context 'when the writer keeps a key and the shared array as roots' do
      let(:roots) { [writer_key, array] }

      let(:published_array) { subject[1] }
      let(:published_hash)  { published_array.first.back }
      let(:published_writer_key) do
        published_hash.keys.detect do |key|
          published_hash[key].equal?(published_array)
        end
      end
      let(:published_other_key) do
        published_hash.keys.detect { |key| published_hash[key] == 'solo' }
      end

      it 'leaves every original instance writable' do
        subject
        expect(array).to_not be_frozen
        expect(hash).to_not be_frozen
        expect(node).to_not be_frozen
        expect(writer_key).to_not be_frozen
        expect(other_key).to_not be_frozen
      end

      it 'preserves the original reference relationships' do
        subject
        expect(hash.default).to be(array)
        expect(hash[writer_key]).to be(array)
        expect(node.back).to be(hash)
        expect(node.arr).to be(array)
        expect(array.first).to be(node)
      end

      it 'keeps two published keys with distinct identities' do
        expect(published_hash.size).to be(2)
        expect(published_hash.keys.uniq(&:__id__).size).to be(2)
        expect(published_hash).to be_compare_by_identity
      end

      it 'looks up each value with the matching published key' do
        expect(published_hash[published_writer_key]).to be(published_array)
        expect(published_hash[published_other_key]).to eql('solo')
      end

      it 'keeps the default and the shared value at one identity' do
        expect(published_hash.default).to be(published_array)
        expect(published_hash[published_writer_key]).to(
          be(published_hash.default)
        )
      end

      it 'returns to the published hash through the struct cycle' do
        expect(published_array.first.back).to be(published_hash)
        expect(published_array.first.arr).to be(published_array)
      end
    end
  end

  context 'with two configs sharing an instance' do
    let(:shared)  { { leaf: 1 } }
    let(:config_a) { { refs: [shared] } }
    let(:config_b) { { same: shared } }
    let(:roots)    { [config_a, config_b] }

    it 'publishes both roots as frozen graphs' do
      published_a, published_b = subject
      expect(published_a).to be_frozen
      expect(published_b).to be_frozen
    end

    it 'preserves the cross-config alias at one published identity' do
      published_a, published_b = subject
      expect(published_a[:refs].first).to be(published_b[:same])
    end

    it 'keeps both originals and the shared instance writable' do
      subject
      expect(config_a).to_not be_frozen
      expect(config_b).to_not be_frozen
      expect(shared).to_not be_frozen
    end
  end

  context 'with cycles' do
    it 'preserves a self-referential array cycle' do
      loop_array = []
      loop_array << loop_array
      published = described_class.publish(loop_array).first
      expect(published.first).to be(published)
      expect(loop_array).to_not be_frozen
    end

    it 'preserves a self-referential hash key and value cycle' do
      loop_hash = {}
      loop_hash[loop_hash] = loop_hash
      published = described_class.publish(loop_hash).first
      expect(published.keys.first).to be(published)
      expect(published[published]).to be(published)
    end

    it 'preserves two hashes that use each other as keys' do
      first  = {}
      second = {}
      first[second] = 1
      second[first] = 2
      published_first, published_second =
        described_class.publish(first, second)
      expect(published_first[published_second]).to eql(1)
      expect(published_second[published_first]).to eql(2)
    end

    it 'copies every node of a writable ring' do
      ring = Array.new(4) { { next: nil } }
      ring.each_with_index do |node, index|
        node[:next] = ring[(index + 1) % 4]
      end
      published = described_class.publish(ring[0]).first
      current = published
      4.times { current = current[:next] }
      expect(current).to be(published)
      expect(ring.none?(&:frozen?)).to be(true)
    end
  end

  context 'with an already frozen island' do
    it 'reuses a fully frozen graph by its original identity' do
      frozen_config = IceNine.deep_freeze('keep' => ['me'])
      published = described_class.publish(frozen_config).first
      expect(published).to be(frozen_config)
    end

    it 'reuses a frozen island nested in a writable graph by identity' do
      island = ['frozen'.freeze].freeze
      root = { island: island }
      published = described_class.publish(root).first
      expect(published[:island]).to be(island)
      expect(published).to_not be(root)
    end

    it 'copies a frozen object that references a writable instance' do
      mutable = ['write-me']
      holder = Object.new
      holder.instance_variable_set(:@target, mutable)
      holder.freeze
      published = described_class.publish(holder).first
      expect(published).to_not be(holder)
      expect(published).to be_frozen
      expect(mutable).to_not be_frozen
    end
  end

  context 'with a range carrying instance variables' do
    it 'reconstructs and freezes the range and its endpoints' do
      range = Range.new('a'.dup, 'z'.dup).dup
      range.instance_variable_set(:@note, 'writable')
      published = described_class.publish(range).first
      expect(published).to be_frozen
      expect(published.begin).to be_frozen
      expect(published.instance_variable_get(:@note)).to eql('writable')
      expect(range).to_not be_frozen
    end
  end

  if defined?(Data)
    context 'with a Data value object holding mutable members' do
      let(:point_class) { Data.define(:value) }

      it 'publishes the hidden members while keeping the original writable' do
        mutable = ['write-me']
        data = point_class.new(mutable)
        published = described_class.publish(data).first
        expect(published).to be_frozen
        expect(published.value).to be_frozen
        expect(published.value).to_not be(mutable)
        expect(mutable).to_not be_frozen
      end

      it 'preserves a cycle that leads back through a member' do
        container = []
        data = point_class.new(container)
        container << data
        published = described_class.publish(data).first
        expect(published.value.first).to be(published)
        expect(published).to be_frozen
      end
    end
  end

  context 'with a hash that generates dynamic defaults' do
    let(:good_config) { { a: ['mutable'] } }
    let(:bad_config)  { ::Hash.new { |hash, key| hash[key] = key } }

    before { bad_config[:present] = ['value'] }

    it 'raises a GraphError naming the offending hash' do
      expect { described_class.publish(good_config, bad_config) }.to(
        raise_error(IceNine::GraphError) { |error|
          expect(error.object).to be(bad_config)
        }
      )
    end

    it 'exposes the reference path to the offending hash' do
      begin
        described_class.publish(good_config, bad_config)
      rescue IceNine::GraphError => error
        expect(error.path.last).to be(bad_config)
      else
        raise 'expected IceNine::GraphError'
      end
    end

    it 'freezes neither configuration when the handoff fails' do
      begin
        described_class.publish(good_config, bad_config)
      rescue IceNine::GraphError
        # expected
      end
      expect(good_config).to_not be_frozen
      expect(good_config[:a]).to_not be_frozen
      expect(bad_config).to_not be_frozen
    end
  end
end
