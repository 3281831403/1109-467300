# frozen_string_literal: true

# Copyright (C) 2026-present MongoDB Inc.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

require 'spec_helper'

describe BSON::KeyedCatalog do
  let(:columns) { %w[a b] }
  let(:catalog) { described_class.new(columns) }

  let(:v1_sources) do
    [
      { 'b' => BSON::MaxKey.new },
      { 'a' => BSON::MinKey.new, 'b' => 'z' },
      { 'a' => 'x', 'b' => nil },
      { 'a' => 'x', 'b' => 'm' },
      { 'a' => 'x', 'b' => 'm' },
      { 'a' => 'x' },
      { 'a' => 'x', 'b' => '$minKey' },
      { 'a' => 'é', 'b' => 'ä' },
      { 'a' => nil, 'b' => 'q' }
    ]
  end

  before { catalog.publish_version(1, v1_sources) }

  describe 'column ordering' do
    let(:ordered_rows) { catalog.read_page(1000).rows }

    it 'orders values as MinKey, missing, null, strings, MaxKey' do
      expect(ordered_rows.map(&:row_number)).to eq([2, 1, 9, 6, 3, 7, 4, 5, 8])
    end

    it 'sorts a missing column before an explicit null' do
      missing = ordered_rows.index { |row| row.row_number == 6 }
      null = ordered_rows.index { |row| row.row_number == 3 }
      expect(missing).to be < null
    end

    it 'compares strings by their UTF-8 bytes' do
      dollar = ordered_rows.index { |row| row.row_number == 7 }
      em = ordered_rows.index { |row| row.row_number == 4 }
      expect(dollar).to be < em
      expect('$'.b).to be < 'm'.b
    end

    it 'keeps original row number order for rows equal on every column' do
      first = ordered_rows.index { |row| row.row_number == 4 }
      second = ordered_rows.index { |row| row.row_number == 5 }
      expect(first).to be < second
    end

    it 'breaks ties on the second registered column' do
      sources = [
        { 'a' => 'k', 'b' => '2' },
        { 'a' => 'k', 'b' => '1' }
      ]
      local = described_class.new(columns)
      local.publish_version(1, sources)
      expect(local.read_page(10).rows.map(&:row_number)).to eq([2, 1])
    end
  end

  describe 'building from BSON key bytes' do
    it 'accepts raw sub-document bytes and retains them verbatim' do
      first = BSON::Document.new('a' => '2', 'b' => '2').to_bson.to_s
      second = BSON::Document.new('a' => '1', 'b' => '1').to_bson.to_s
      local = described_class.new(columns)
      local.publish_version(1, [first, second])

      page = local.read_page(10)
      expect(page.rows.map(&:row_number)).to eq([2, 1])
      expect(page.bson_keys).to eq([second, first])
    end
  end

  describe 'cell presence' do
    let(:row_missing) { catalog.read_page(1000).rows.find { |r| r.row_number == 6 } }
    let(:row_null) { catalog.read_page(1000).rows.find { |r| r.row_number == 3 } }

    it 'distinguishes a missing column from an explicit null' do
      expect(row_missing.cell(1)).to_not be_present
      expect(row_null.cell(1)).to be_present
      expect(row_null.cell(1)).to be_null
    end
  end

  describe 'the legacy BSON platform view' do
    let(:source) { BSON::Document.new('b' => BSON::MinKey.new, 'a' => 'x') }
    let(:row) do
      local = described_class.new(columns)
      local.publish_version(1, [source])
      local.read_page(1).rows.first
    end

    it 'returns the exact BSON bytes of the key sub-document' do
      page = described_class.new(columns).tap do |local|
        local.publish_version(1, [source])
      end.read_page(1)

      expect(page.bson_keys.first).to eq(source.to_bson.to_s)
      expect(page.bson_keys.first).to eq(row.credential)
    end

    it 'preserves the source field write order' do
      decoded = BSON::Document.from_bson(BSON::ByteBuffer.new(row.credential))
      expect(decoded.keys).to eq(%w[b a])
    end

    it 'exposes the key as a BSON byte buffer with identical bytes' do
      expect(row.bson_key).to be_a(BSON::ByteBuffer)
      expect(row.bson_key.to_s).to eq(row.credential)
    end

    it 'preserves missing columns in the credential bytes' do
      decoded = BSON::Document.from_bson(BSON::ByteBuffer.new(row.credential))
      expect(decoded.key?('b')).to be true
      expect(decoded.key?('c')).to be false
    end
  end

  describe 'the new extended JSON platform view' do
    let(:row) { catalog.read_page(1000).rows.find { |r| r.row_number == 1 } }

    it 'passes MinKey and MaxKey as extended JSON types' do
      expect(row.extended_json_key).to eq('b' => { '$maxKey' => 1 })
    end

    it 'passes ordinary strings through literally, even marker-looking ones' do
      literal = catalog.read_page(1000).rows.find { |r| r.row_number == 7 }
      expect(literal.extended_json_key['b']).to eq('$minKey')
    end

    it 'omits a missing column but emits an explicit null' do
      missing = catalog.read_page(1000).rows.find { |r| r.row_number == 6 }
      null = catalog.read_page(1000).rows.find { |r| r.row_number == 3 }
      expect(missing.extended_json_key.key?('b')).to be false
      expect(null.extended_json_key['b']).to be_nil
      expect(null.extended_json_key.key?('b')).to be true
    end

    it 'round-trips extended JSON back into BSON types' do
      parsed = BSON::ExtJSON.parse(row.extended_json_key.to_json)
      expect(parsed['b']).to be_a(BSON::MaxKey)
    end
  end

  describe 'paging' do
    it 'returns one shared ordering to both platforms' do
      page = catalog.read_page(3)
      expect(page.rows.map(&:row_number)).to eq([2, 1, 9])
      expect(page.bson_keys.length).to eq(3)
      expect(page.extended_json_keys.length).to eq(3)
    end

    it 'never duplicates or skips a row across a full sweep' do
      seen = sweep(catalog, 2)
      expect(seen.sort).to eq((1..v1_sources.length).to_a)
      expect(seen.uniq.length).to eq(seen.length)
    end

    it 'returns an empty page past the end with an unchanged marker' do
      marker = catalog.read_page(1000).next_marker
      tail = catalog.read_page(2, marker: marker)
      expect(tail).to be_empty
      expect(tail.next_marker).to eq(marker)
    end

    it 'records ordered positions, original rows and credentials in the marker' do
      page = catalog.read_page(2)
      entries = page.next_marker.entries
      expect(entries.map(&:position)).to eq([1, 2])
      expect(entries.map(&:row_number)).to eq([2, 1])
      expect(entries.map(&:credential)).to eq(page.rows.map(&:credential))
    end
  end

  describe 'resuming across versions' do
    let(:marker) { catalog.read_page(2).next_marker }

    # Force the marker to be built on v1 before a context publishes v2.
    # Without this the lazy marker would be built against the new version.
    before { marker }

    context 'when the read prefix is unchanged' do
      before do
        catalog.publish_version(2, v1_sources)
      end

      it 'continues seamlessly on the new version' do
        page = catalog.read_page(2, marker: marker)
        expect(page).to be_a(BSON::KeyedCatalog::Page)
        expect(page.version_id).to eq(2)
        expect(page.rows.map(&:row_number)).to eq([9, 6])
      end
    end

    context 'when a row moves across the page tail' do
      let(:v2) do
        [
          { 'a' => '0', 'b' => '1' },
          { 'a' => BSON::MinKey.new, 'b' => 'z' },
          { 'a' => 'x', 'b' => nil },
          { 'a' => 'x', 'b' => 'm' },
          { 'a' => 'x', 'b' => 'm' },
          { 'a' => 'x' },
          { 'a' => 'x', 'b' => '$minKey' },
          { 'a' => 'é', 'b' => 'ä' },
          { 'a' => nil, 'b' => 'q' },
          { 'b' => BSON::MaxKey.new }
        ]
      end

      before { catalog.publish_version(2, v2) }

      it 'returns the first divergent line and key' do
        result = catalog.read_page(2, marker: marker)
        expect(result).to be_a(BSON::KeyedCatalog::Divergence)
        expect(result.position).to eq(2)
        expect(result.marker_version).to eq(1)
        expect(result.current_version).to eq(2)
        expect(result.expected.row_number).to eq(1)
        expect(result.actual.row_number).to eq(10)
      end

      it 'still allows resuming against the old version' do
        catalog.read_page(2, marker: marker)
        old = catalog.read_page(2, marker: marker, version: 1)
        expect(old.rows.map(&:row_number)).to eq([9, 6])
      end
    end

    context 'when a missing value becomes a real null' do
      let(:local) { described_class.new(columns) }

      it 'reports a divergence on the changed line' do
        local.publish_version(1, [{ 'a' => '1' }, { 'a' => '2' }])
        short_marker = local.read_page(1).next_marker
        local.publish_version(2, [{ 'a' => '1', 'b' => nil }, { 'a' => '2' }])

        result = local.read_page(1, marker: short_marker)
        expect(result).to be_a(BSON::KeyedCatalog::Divergence)
        expect(result.position).to eq(1)
        expect(result.actual.cell(1)).to be_present
        expect(result.actual.cell(1)).to be_null
      end
    end

    context 'when the key field storage order is swapped' do
      let(:local) { described_class.new(columns) }

      it 'diverges on the credential even though values stay equal' do
        local.publish_version(
          1,
          [BSON::Document.new('a' => '1', 'b' => '1')]
        )
        short_marker = local.read_page(1).next_marker
        local.publish_version(
          2,
          [BSON::Document.new('b' => '1', 'a' => '1')]
        )

        result = local.read_page(1, marker: short_marker)
        expect(result).to be_a(BSON::KeyedCatalog::Divergence)
        expect(result.position).to eq(1)
        expect(result.actual.credential).to_not eq(result.expected.credential)
        expect(result.actual.row_number).to eq(result.expected.row_number)
      end

      it 'seamlessly continues when the swap is past the page tail' do
        local.publish_version(
          1,
          [
            BSON::Document.new('a' => '1', 'b' => '1'),
            BSON::Document.new('a' => '2', 'b' => '2'),
            BSON::Document.new('a' => '3', 'b' => '3')
          ]
        )
        tail_marker = local.read_page(2).next_marker
        local.publish_version(
          2,
          [
            BSON::Document.new('a' => '1', 'b' => '1'),
            BSON::Document.new('a' => '2', 'b' => '2'),
            BSON::Document.new('b' => '3', 'a' => '3')
          ]
        )

        page = local.read_page(2, marker: tail_marker)
        expect(page).to be_a(BSON::KeyedCatalog::Page)
        expect(page.rows.map(&:row_number)).to eq([3])
      end
    end

    context 'when the new version ends before the read prefix' do
      it 'reports a divergence with a nil actual row' do
        one_marker = catalog.read_page(1).next_marker
        catalog.publish_version(2, [])

        result = catalog.read_page(1, marker: one_marker)
        expect(result).to be_a(BSON::KeyedCatalog::Divergence)
        expect(result.position).to eq(1)
        expect(result.actual).to be_nil
      end
    end
  end

  describe 'both platforms reopening at a tail' do
    it 'serve identical, complete rows without re-reading or skipping' do
      v2 = v1_sources.map(&:dup)
      v2 << { 'a' => 'z', 'b' => 'z' }
      catalog.publish_version(2, v2)

      expect(sweep(catalog, 3, version: 1).sort).to eq((1..v1_sources.length).to_a)
      expect(sweep(catalog, 3, version: 2).sort).to eq((1..v2.length).to_a)
    end
  end

  describe 'atomic publication' do
    it 'keeps the previous full book when a correction is rejected' do
      expect do
        catalog.publish_version(2, [{ 'a' => 123, 'b' => 'x' }])
      end.to raise_error(ArgumentError)

      expect(catalog.current_version_id).to eq(1)
      expect(catalog.version_ids).to eq([1])
      expect(catalog.read_page(1000).rows.map(&:row_number).sort)
        .to eq((1..v1_sources.length).to_a)
    end
  end

  describe 'marker serialization' do
    it 'round-trips through JSON and stays usable' do
      marker = catalog.read_page(2).next_marker
      restored = BSON::KeyedCatalog::Marker.from_json(JSON.parse(marker.to_json))
      expect(restored).to eq(marker)

      page = catalog.read_page(2, marker: restored)
      expect(page.rows.map(&:row_number)).to eq([9, 6])
    end
  end

  describe 'validation' do
    it 'rejects an empty column list' do
      expect { described_class.new([]) }.to raise_error(BSON::KeyedCatalog::Error)
    end

    it 'rejects duplicate columns' do
      expect { described_class.new(%w[a a]) }.to raise_error(BSON::KeyedCatalog::Error)
    end

    it 'rejects a non-positive page size' do
      expect { catalog.read_page(0) }.to raise_error(BSON::KeyedCatalog::Error)
    end

    it 'rejects reading before any version is published' do
      expect { described_class.new(columns).read_page(2) }
        .to raise_error(BSON::KeyedCatalog::Error)
    end

    it 'rejects a marker paired with a different version' do
      marker = catalog.read_page(1).next_marker
      expect { catalog.read_page(1, marker: marker, version: 2) }
        .to raise_error(BSON::KeyedCatalog::Error)
    end

    it 'rejects publishing a duplicate version id' do
      expect { catalog.publish_version(1, []) }.to raise_error(BSON::KeyedCatalog::Error)
    end
  end

  def sweep(catalog, page_size, version: nil)
    rows = []
    marker = nil
    loop do
      page = catalog.read_page(page_size, marker: marker, version: version)
      break if page.empty?

      rows.concat(page.rows.map(&:row_number))
      marker = page.next_marker
    end
    rows
  end
end
