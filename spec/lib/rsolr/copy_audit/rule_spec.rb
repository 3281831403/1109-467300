require 'spec_helper'

RSpec.describe RSolr::CopyAudit::Rule do
  describe '#source_match?' do
    it 'matches a full field name only exactly' do
      rule = described_class.new(number: 1, source: 'title_en', dest: 'search_en')
      expect(rule.source_match?('title_en')).to be true
      expect(rule.source_match?('title_en_us')).to be false
    end

    it 'matches a single prefix wildcard and captures the tail' do
      rule = described_class.new(number: 1, source: 'title_*', dest: 'search_*')
      expect(rule.source_match?('title_en')).to be true
      expect(rule.source_match?('title_')).to be false
      expect(rule.source_match?('other_en')).to be false
    end

    it 'matches a single suffix wildcard and captures the head' do
      rule = described_class.new(number: 2, source: '*_en', dest: '*_trace')
      expect(rule.source_match?('title_en')).to be true
      expect(rule.source_match?('_en')).to be false
    end

    it 'rejects patterns with more than one wildcard' do
      expect do
        described_class.new(number: 1, source: 'a*_*', dest: 'z_*')
      end.to raise_error(ArgumentError)
    end

    it 'requires wildcard source and dest to agree' do
      expect do
        described_class.new(number: 1, source: 'title_*', dest: 'search_en')
      end.to raise_error(ArgumentError)
      expect do
        described_class.new(number: 1, source: 'title_en', dest: 'search_*')
      end.to raise_error(ArgumentError)
    end
  end

  describe '#target_for' do
    it 'substitutes the captured segment into the destination' do
      prefix = described_class.new(number: 1, source: 'title_*', dest: 'search_*')
      expect(prefix.target_for('title_en')).to eq 'search_en'

      suffix = described_class.new(number: 2, source: '*_en', dest: 'trace_*_en')
      expect(suffix.target_for('title_en')).to eq 'trace_title_en'
    end

    it 'returns nil when the source field does not match' do
      rule = described_class.new(number: 1, source: 'title_*', dest: 'search_*')
      expect(rule.target_for('name_en')).to be_nil
    end
  end

  describe '#apply_value' do
    it 'copies the full value without a character limit' do
      rule = described_class.new(number: 1, source: 'search_*', dest: 'trace_*')
      expect(rule.apply_value('AB-one')).to eq 'AB-one'
    end

    it 'keeps only the first N ASCII characters with a limit' do
      rule = described_class.new(number: 1, source: 'title_*', dest: 'search_*', max_chars: 2)
      expect(rule.apply_value('AB-one')).to eq 'AB'
      expect(rule.apply_value('A')).to eq 'A'
    end
  end
end
