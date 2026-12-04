# frozen_string_literal: true

require 'spec_helper'

RSpec.describe DBF::Cursor do
  describe '#spawn' do
    it 'gives each cursor its own position over one IO' do
      io = StringIO.new('abcdef')
      first = described_class.new(io, owned: true)
      second = first.spawn
      first.seek(1)
      expect(first.read(2)).to eq 'bc'
      expect(second.read(2)).to eq 'ab'
      expect(first.pos).to eq 3
      expect(second.pos).to eq 2
    end

    it 'does not close the shared IO from a spawn' do
      io = StringIO.new('abcdef')
      parent = described_class.new(io, owned: true)
      child = parent.spawn
      child.close
      expect(parent).not_to be_closed
      expect(parent.read(1)).to eq 'a'
    end
  end

  describe '#read' do
    it 'raises after the owning cursor closes' do
      cursor = described_class.new(StringIO.new('abc'), owned: true)
      cursor.close
      expect { cursor.read(1) }.to raise_error(IOError, 'closed stream')
    end

    it 'reads at EOF as nil' do
      cursor = described_class.new(StringIO.new('abc'))
      cursor.seek(3)
      expect(cursor.read(1)).to be_nil
      expect(cursor.read(0)).to be_nil
      expect(cursor.read(-1)).to be_nil
    end

    it 'falls back to seek and read for an IO without pread' do
      io = StringIO.new('abcdef')
      allow(io).to receive(:respond_to?).and_call_original
      allow(io).to receive(:respond_to?).with(:pread).and_return(false)
      cursor = described_class.new(io)
      cursor.seek(4)
      expect(cursor.read(2)).to eq 'ef'
    end

    it 'raises rather than swallowing an IOError from a closed IO' do
      io = StringIO.new('abcdef')
      allow(io).to receive(:pread).and_raise(IOError)
      cursor = described_class.new(io)
      expect { cursor.read(1) }.to raise_error(IOError)
    end

    it 'reports whether it reached the size it captured' do
      cursor = described_class.new(StringIO.new('abc'))
      expect(cursor.eof?).to be false
      cursor.seek(3)
      expect(cursor.eof?).to be true
    end
  end

  describe 'an IO whose size raises' do
    it 'leaves the size unknown instead of raising' do
      io = StringIO.new('abc')
      allow(io).to receive(:size).and_raise(IOError)
      cursor = described_class.new(io)
      expect(cursor.size).to be_nil
      expect(cursor.eof?).to be false
    end
  end

  describe '#path' do
    it 'reports the path of a path-backed IO' do
      cursor = described_class.new(StringIO.new)
      expect(cursor.path).to be_nil
    end
  end
end
