# frozen_string_literal: true
# rubocop:todo all
# Copyright (C) 2009-2020 MongoDB Inc.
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

require "spec_helper"

describe "BSON::ObjectId query preflight" do
  let(:modulus) { 2**32 }

  def oid(low, tail)
    BSON::ObjectId.from_data([ low ].pack("N") + tail.b)
  end

  def volume(name, lows, range, delta = nil)
    {
      name: name,
      range: range,
      samples: lows.map { |occurrence, low| { occurrence: occurrence, low: low } },
      adjacent_delta: delta,
    }
  end

  describe "BSON::ObjectId.window_ranges" do
    it "returns one range for a window within one era" do
      ranges = BSON::ObjectId.window_ranges(5, 9)
      expect(ranges.length).to be(1)
      expect(ranges.first.first_second_low).to be(5)
      expect(ranges.first.last_second_low).to be(8)
    end

    it "splits a window that crosses the wrap into native byte order" do
      ranges = BSON::ObjectId.window_ranges(modulus - 2, modulus + 2)
      expect(ranges.map { |range| [ range.first_second_low, range.last_second_low ] })
        .to eq([ [ 0, 1 ], [ modulus - 2, modulus - 1 ] ])
      expect(ranges.map(&:min).map(&:to_s))
        .to eq([ "00000000" + "0" * 16, "fffffffe" + "0" * 16 ])
    end

    it "includes both boundaries of a half-open window and excludes the end" do
      ranges = BSON::ObjectId.window_ranges(modulus - 2, modulus + 2)
      expect(ranges[0].cover?(oid(0, "\x00" * 8))).to be(true)
      expect(ranges[0].cover?(oid(1, "\xff" * 8))).to be(true)
      expect(ranges[0].cover?(oid(2, "\x00" * 8))).to be(false)
      expect(ranges[1].cover?(oid(modulus - 2, "\x00" * 8))).to be(true)
      expect(ranges[1].cover?(oid(modulus - 1, "\xff" * 8))).to be(true)
      expect(ranges[1].cover?(oid(modulus - 3, "\x00" * 8))).to be(false)
    end

    it "uses the low-32 second of an ObjectId to test the trailing bytes" do
      ranges = BSON::ObjectId.window_ranges(modulus - 2, modulus + 2)
      expect(ranges[0].cover?(oid(1, "\x00" * 7 + "\xff"))).to be(true)
      expect(ranges[0].cover?(oid(2, "\x00" * 8))).to be(false)
      expect(ranges[1].cover?(oid(modulus - 1, "\xff" * 8))).to be(true)
    end

    it "uses an inclusive upper bound at the last possible prefix" do
      range = BSON::ObjectId.window_ranges(modulus - 2, modulus + 2).last
      expect(range.max_exclusive).to be(nil)
      expect(range.to_query).to eq("$gte" => range.min, "$lte" => range.max)
      expect(range.max.to_s).to eq("ff" * 12)
    end

    it "uses an exclusive upper bound otherwise" do
      range = BSON::ObjectId.window_ranges(5, 9).first
      expect(range.to_query).to eq("$gte" => range.min, "$lt" => oid(9, "\x00" * 8))
    end

    it "rejects an empty window" do
      expect {
        BSON::ObjectId.window_ranges(9, 9)
      }.to raise_error(BSON::Error::InvalidObjectIdQuery)
    end
  end

  describe "BSON::ObjectId.query_preflight" do
    it "signs both A records and resolves the linked second across the wrap" do
      result = BSON::ObjectId.query_preflight(
        window: [ modulus - 2, modulus + 2 ],
        volumes: [
          volume("A", [ [ "A1", modulus - 2 ], [ "A2", 1 ] ], [ -2, 2 * modulus + 1 ], [ 3, 3 ]),
          volume("B", [ [ "B1", 1 ] ], [ 0, 2 * modulus + 2 ]),
          volume("C", [ [ "C1", 1 ] ], [ 0, 2 * modulus ]),
        ],
        anchors: [ { volume: "B", occurrence: "B1", second: modulus + 1 } ],
        links: [
          {
            from: { volume: "A", occurrence: "A2" },
            to: { volume: "B", occurrence: "B1" },
            delta: [ 0, 0 ],
          },
        ],
      )

      expect(result.satisfiable?).to be(true)
      expect(result.signed.map { |record| record[:occurrence] }).to eq(%w[ A1 A2 B1 ])
      expect(result.signed.map { |record| record[:second] })
        .to eq([ modulus - 2, modulus + 1, modulus + 1 ])
      expect(result.pending.map { |record| record[:occurrence] }).to eq(%w[ C1 ])
      expect(result.pending.first[:in_seconds]).to eq([ [ modulus + 1, modulus + 1 ] ])
      expect(result.pending.first[:out_seconds]).to eq([ [ 1, 1 ] ])
    end

    it "does not link C merely because its low 32 bits match B" do
      result = BSON::ObjectId.query_preflight(
        window: [ modulus - 2, modulus + 2 ],
        volumes: [
          volume("A", [ [ "A1", modulus - 2 ], [ "A2", 1 ] ], [ -2, 2 * modulus + 1 ], [ 3, 3 ]),
          volume("B", [ [ "B1", 1 ] ], [ 0, 2 * modulus + 2 ]),
          volume("C", [ [ "C1", 1 ] ], [ 0, 2 * modulus ]),
        ],
        anchors: [ { volume: "B", occurrence: "B1", second: modulus + 1 } ],
        links: [
          {
            from: { volume: "A", occurrence: "A2" },
            to: { volume: "B", occurrence: "B1" },
            delta: [ 0, 0 ],
          },
        ],
      )

      expect(result.pending.map { |record| record[:occurrence] }).to eq(%w[ C1 ])
      expect(result.signed.map { |record| record[:occurrence] }).not_to include("C1")
    end

    it "reports old and new A interpretations when the link is withdrawn" do
      volumes = [
        volume("A", [ [ "A1", modulus - 2 ], [ "A2", 1 ] ], [ -2, modulus + 1 ], [ 3, 3 ]),
        volume("B", [ [ "B1", 1 ] ], [ 0, 2 * modulus + 2 ]),
      ]
      result = BSON::ObjectId.query_preflight(
        window: [ modulus - 2, modulus + 2 ],
        volumes: volumes,
        anchors: [ { volume: "B", occurrence: "B1", second: modulus + 1 } ],
      )

      expect(result.satisfiable?).to be(true)
      a_records = result.explanations.select { |entry| entry[:records].any? { |record| record[:volume] == "A" } }
      seconds = a_records.map do |entry|
        entry[:records].select { |record| record[:volume] == "A" }.map { |record| record[:second] }
      end
      expect(seconds).to eq([ [ -2, 1 ], [ modulus - 2, modulus + 1 ] ])

      expect(result.pending.map { |record| record[:occurrence] }).to eq(%w[ A1 A2 ])
      expect(result.signed.map { |record| record[:occurrence] }).to eq(%w[ B1 ])
    end

    it "is unsatisfiable when A1 is wrongly linked to B1 as the same second" do
      result = BSON::ObjectId.query_preflight(
        window: [ modulus - 2, modulus + 2 ],
        volumes: [
          volume("A", [ [ "A1", modulus - 2 ], [ "A2", 1 ] ], [ -2, modulus + 1 ], [ 3, 3 ]),
          volume("B", [ [ "B1", 1 ] ], [ 0, 2 * modulus + 2 ]),
        ],
        anchors: [ { volume: "B", occurrence: "B1", second: modulus + 1 } ],
        links: [
          {
            from: { volume: "A", occurrence: "A1" },
            to: { volume: "B", occurrence: "B1" },
            delta: [ 0, 0 ],
          },
        ],
      )

      expect(result.satisfiable?).to be(false)
      expect(result.signed).to eq([])
      expect(result.pending).to eq([])
    end

    it "is unsatisfiable when the link agrees on era but contradicts the volume range" do
      result = BSON::ObjectId.query_preflight(
        window: [ modulus - 2, modulus + 2 ],
        volumes: [
          {
            name: "A",
            range: [ modulus - 3, modulus ],
            samples: [ { occurrence: "A1", low: modulus - 2 }, { occurrence: "A2", low: 1 } ],
            adjacent_delta: [ -3, 3 ],
          },
          { name: "B", range: [ modulus + 1, modulus + 1 ], samples: [ { occurrence: "B1", low: 1 } ] },
        ],
        anchors: [ { volume: "B", occurrence: "B1", second: modulus + 1 } ],
        links: [
          {
            from: { volume: "A", occurrence: "A1" },
            to: { volume: "B", occurrence: "B1" },
            delta: [ 3, 3 ],
          },
        ],
      )

      expect(result.satisfiable?).to be(false)
      expect(result.reason).to include("no consistent era assignment")
    end

    it "lists the complete in and out era groups for a pending record" do
      result = BSON::ObjectId.query_preflight(
        window: [ modulus - 2, modulus + 2 ],
        volumes: [
          volume("A", [ [ "A1", modulus - 2 ], [ "A2", 1 ] ], [ -2, modulus + 1 ], [ 3, 3 ]),
          volume("B", [ [ "B1", 1 ] ], [ 0, 2 * modulus + 2 ]),
        ],
        anchors: [ { volume: "B", occurrence: "B1", second: modulus + 1 } ],
      )

      a1 = result.pending.find { |record| record[:occurrence] == "A1" }
      expect(a1[:in_eras]).to eq([ [ 0, 0 ] ])
      expect(a1[:out_eras]).to eq([ [ -1, -1 ] ])
      expect(a1[:in_seconds]).to eq([ [ modulus - 2, modulus - 2 ] ])
      expect(a1[:out_seconds]).to eq([ [ -2, -2 ] ])
    end

    it "honors a fixed permissible lag between two real occurrences" do
      result = BSON::ObjectId.query_preflight(
        window: [ modulus - 1, modulus + 3 ],
        volumes: [
          { name: "A", range: [ 0, modulus + 2 ], samples: [ { occurrence: "A1", low: 1 } ] },
          { name: "B", range: [ 0, modulus + 3 ], samples: [ { occurrence: "B1", low: 2 } ] },
        ],
        anchors: [ { volume: "B", occurrence: "B1", second: modulus + 2 } ],
        links: [
          {
            from: { volume: "A", occurrence: "A1" },
            to: { volume: "B", occurrence: "B1" },
            delta: [ 1, 1 ],
          },
        ],
      )

      expect(result.signed.map { |record| record[:occurrence] }).to eq(%w[ A1 B1 ])
      expect(result.signed.map { |record| record[:second] }).to eq([ modulus + 1, modulus + 2 ])
    end

    it "checks real ObjectIds with distinct trailing bytes against the index ranges" do
      a1 = oid(modulus - 2, "\x01\x02\x03\x04\x05\x06\x07\x08")
      a2 = oid(1, "\x11\x12\x13\x14\x15\x16\x17\x18")
      b1 = oid(1, "\xaa" * 8)
      result = BSON::ObjectId.query_preflight(
        window: [ modulus - 2, modulus + 2 ],
        volumes: [
          {
            name: "A",
            range: [ -2, modulus + 1 ],
            samples: [
              { occurrence: "A1", object_id: a1 },
              { occurrence: "A2", object_id: a2 },
            ],
            adjacent_delta: [ 3, 3 ],
          },
          { name: "B", range: [ 0, modulus + 2 ], samples: [ { occurrence: "B1", object_id: b1 } ] },
        ],
        anchors: [ { volume: "B", occurrence: "B1", second: modulus + 1 } ],
        links: [
          {
            from: { volume: "A", occurrence: "A2" },
            to: { volume: "B", occurrence: "B1" },
            delta: [ 0, 0 ],
          },
        ],
      )

      expect(result.signed.map { |record| record[:object_id] }).to eq([ a1, a2, b1 ])
      expect(result.signed.map { |record| record[:object_id_covered] }).to eq([ true, true, true ])
      ranges = result.index_ranges
      expect(ranges[0].cover?(a2)).to be(true)
      expect(ranges[1].cover?(a1)).to be(true)
      expect(ranges[0].cover?(b1)).to be(true)
    end

    it "rejects a cross-volume link to an unknown occurrence" do
      expect {
        BSON::ObjectId.query_preflight(
          window: [ 0, 10 ],
          volumes: [ volume("A", [ [ "A1", 1 ] ], [ 0, 2 * modulus ]) ],
          links: [
            {
              from: { volume: "A", occurrence: "A1" },
              to: { volume: "Z", occurrence: "Z1" },
              delta: [ 0, 0 ],
            },
          ],
        )
      }.to raise_error(BSON::Error::InvalidObjectIdQuery)
    end
  end
end
