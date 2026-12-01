require "spec_helper"
require "msgpack/packet_collection"
require_relative "packet_scenario"

PC = MessagePack::PacketCollection
S = PacketScenario

describe MessagePack::PacketCollection do
  describe "Wire exact header encodings" do
    it "encodes array headers with the fixarray/array16 width jump" do
      expect(PC::Wire.array_header(0)).to eq("\x90".b)
      expect(PC::Wire.array_header(15)).to eq("\x9F".b)
      expect(PC::Wire.array_header(16)).to eq("\xDC\x00\x10".b)
      expect(PC::Wire.array_header(65_535)).to eq("\xDC\xFF\xFF".b)
      expect(PC::Wire.array_header(65_536)).to eq("\xDD\x00\x01\x00\x00".b)
      expect(PC::Wire.array_header(16).bytesize - PC::Wire.array_header(15).bytesize).to eq(2)
    end

    it "encodes map headers with the fixmap/map16 width jump" do
      expect(PC::Wire.map_header(15)).to eq("\x8F".b)
      expect(PC::Wire.map_header(16)).to eq("\xDE\x00\x10".b)
    end

    it "encodes vocabulary indices with the minimal MessagePack integer width" do
      expect(PC::Wire.positive_integer(0)).to eq("\x00".b)
      expect(PC::Wire.positive_integer(127)).to eq("\x7F".b)
      expect(PC::Wire.positive_integer(128)).to eq("\xCC\x80".b)
      expect(PC::Wire.positive_integer(255)).to eq("\xCC\xFF".b)
      expect(PC::Wire.positive_integer(256)).to eq("\xCD\x01\x00".b)
      expect(PC::Wire.positive_integer_width(127)).to eq(1)
      expect(PC::Wire.positive_integer_width(128)).to eq(2)
      expect(PC::Wire.positive_integer_width(256)).to eq(3)
    end
  end

  describe "the two wire formats" do
    it "named packets are byte-identical to ordinary MessagePack.pack of the row array" do
      records = S.short_sixteen
      stager = PC::Stager.new
      rows = stager.stage(records)

      [1, 15, 16].each do |count|
        layout = PC::PacketLayout.new(rows[0...count], PC::FORMAT_NAMED)
        expect(layout.assemble).to eq(MessagePack.pack(records[0...count]))
        expect(layout.size).to eq(MessagePack.pack(records[0...count]).bytesize)
      end
    end

    it "vocab order follows first actual occurrence and rows use integer indices" do
      records = [
        { "b" => 1, "a" => 2 },
        { "a" => 3, "c" => 4 },
        { "b" => 5 }
      ]
      rows = PC::Stager.new.stage(records)
      layout = PC::PacketLayout.new(rows, PC::FORMAT_VOCAB)

      expect(layout.vocab).to eq(%w[b a c])
      expect(layout.index_by_name).to eq("b" => 0, "a" => 1, "c" => 2)

      raw = MessagePack.unpack(layout.assemble)
      expect(raw).to eq([
        %w[b a c],
        { 0 => 1, 1 => 2 },
        { 1 => 3, 2 => 4 },
        { 0 => 5 }
      ])

      decoded = PC::Receiver.new.decode(layout.assemble)
      expect(decoded).to eq(records)
    end

    it "round-trips nested values, nil and booleans through both formats" do
      records = [
        { "n" => nil, "t" => true, "f" => false, "i" => -7, "fl" => 1.25 },
        { "s" => "héllo", "arr" => [1, "two", false], "obj" => { "x" => [3, 4] } }
      ]
      rows = PC::Stager.new.stage(records)

      [PC::FORMAT_NAMED, PC::FORMAT_VOCAB].each do |format|
        data = PC::PacketLayout.new(rows, format).assemble
        expect(PC::Receiver.new.decode(data)).to eq(records)
      end
    end

    it "detects the envelope format structurally" do
      records = [{ "a" => 1 }, { "b" => 2 }]
      rows = PC::Stager.new.stage(records)
      named = PC::PacketLayout.new(rows, PC::FORMAT_NAMED).assemble
      vocab = PC::PacketLayout.new(rows, PC::FORMAT_VOCAB).assemble
      receiver = PC::Receiver.new

      expect(receiver.vocab_envelope?(MessagePack.unpack(named))).to be false
      expect(receiver.vocab_envelope?(MessagePack.unpack(vocab))).to be true
      expect(receiver.decode(named)).to eq(records)
      expect(receiver.decode_vocab(vocab)).to eq(records)
      expect(receiver.decode_named(named)).to eq(records)
    end
  end

  describe PC::Policy do
    it "validates the cap and fees" do
      expect do
        PC::Policy.new(limit_bytes: 0, fixed_fee: { named: 1, vocab: 2 })
      end.to raise_error(ArgumentError)
      expect do
        PC::Policy.new(limit_bytes: 10, fixed_fee: { named: 1 })
      end.to raise_error(ArgumentError)
      expect do
        PC::Policy.new(limit_bytes: 10, fixed_fee: { named: -1, vocab: 2 })
      end.to raise_error(ArgumentError)
    end

    it "prices a packet as fixed fee plus per-byte charge" do
      policy = PC::Policy.new(limit_bytes: 1320, fixed_fee: { named: 10, vocab: 190 }, byte_fee: 1)
      expect(policy.packet_cost(:named, 435)).to eq(445)
      expect(policy.packet_cost(:vocab, 1213)).to eq(1403)
      tight = PC::Policy.new(limit_bytes: 100, fixed_fee: { named: 10, vocab: 190 })
      expect(tight.within_limit?(1320)).to be false
      expect(policy.within_limit?(1315)).to be true
    end
  end

  describe "PC::Planner optimization correctness" do
    # Exhaustive oracle over every consecutive partition for a small dataset;
    # for a fixed partition each block independently takes its cheapest
    # feasible format. Independent of the DP implementation.
    def exhaustive_min_cost(records, policy)
      rows = PC::Stager.new.stage(records)

      block_cost = lambda do |block|
        best = nil
        PC::FORMATS.each do |format|
          layout = PC::PacketLayout.new(block, format)
          next unless policy.within_limit?(layout.size)

          cost = policy.packet_cost(format, layout.size)
          best = cost if best.nil? || cost < best
        end
        best
      end

      best = nil
      search = nil
      search = lambda do |start, blocks|
        if start == rows.size
          costs = blocks.map { |block| block_cost.call(block) }
          return if costs.any?(&:nil?)

          total = costs.sum
          best = total if best.nil? || total < best
          return
        end

        (start + 1..rows.size).each do |finish|
          search.call(finish, blocks + [rows[start...finish]])
        end
      end
      search.call(0, [])
      best
    end

    it "finds the global minimum over all consecutive splits and mixed formats" do
      records = (0...7).map do |i|
        { "id" => i, "name" => "row-#{i}", "group" => i % 3, "note" => "short" }
      end
      policy = PC::Policy.new(
        limit_bytes: 120,
        fixed_fee: { named: 6, vocab: 4 },
        byte_fee: 1
      )

      plan = PC::Planner.new(policy).plan(records, segment: "tiny")
      expect(plan.overflow).to be_empty
      expect(plan.total_cost).to eq(exhaustive_min_cost(records, policy))
      plan.packets.each do |packet|
        expect(packet.data.bytesize).to eq(packet.layout.size)
        expect(policy.within_limit?(packet.data.bytesize)).to be true
      end
    end

    it "routes every record to the large lane when none fits the cap" do
      policy = PC::Policy.new(limit_bytes: 3, fixed_fee: { named: 1, vocab: 1 }, byte_fee: 0)
      plan = PC::Planner.new(policy).plan([{ "a" => "x" }], segment: "all-big")
      expect(plan.packets).to be_empty
      expect(plan.total_cost).to eq(0)
      expect(plan.overflow.size).to eq(1)
      expect(plan.overflow.first.named_size).to be > 3
      expect(plan.overflow.first.vocab_size).to be > 3
    end
  end

  describe "the arranged two-segment scenario" do
    let(:policy) { S.policy }
    let(:factory) { S.factory }
    let(:planner) { S.build_planner(factory: factory) }
    let(:receiver) { S.build_receiver(factory: factory) }
    let(:plans) { planner.plan_segments(S.segments) }
    let(:plan_a) { plans.find { |plan| plan.segment == "short-sixteen" } }
    let(:plan_b) { plans.find { |plan| plan.segment == "long-field-groups" } }

    it "uses one shared policy for both segments and minimizes combined cost" do
      expect(policy.limit_bytes).to eq(1320)
      expect(plans.size).to eq(2)
      expect(plan_a.total_cost).to eq(445)
      expect(plan_b.total_cost).to eq(2908)
      expect(planner.combined_cost(plans)).to eq(3353)
      expect(plan_a.total_wire_bytes).to eq(435)
      expect(plan_b.total_wire_bytes).to eq(2528)
    end

    it "packs the sixteen short records as one real named array with the array16 header" do
      expect(plan_a.packets.size).to eq(1)
      packet = plan_a.packets.first
      expect(packet.format).to eq(PC::FORMAT_NAMED)
      expect(packet.sequence).to eq(0)
      expect(packet.rows.map(&:position)).to eq((0...16).to_a)

      # The REAL assembled blob is measured, not a per-row estimate.
      expect(packet.data.bytesize).to eq(435)
      expect(packet.bytesize).to eq(435)
      expect(packet.layout.size).to eq(435)
      expect(policy.within_limit?(packet.data.bytesize)).to be true
      expect(packet.data.bytes.first(3)).to eq([0xDC, 0x00, 0x10])
      expect(packet.data).to eq(MessagePack.pack(S.short_sixteen))

      # 15 records use the 1-byte fixarray header; the 16th step adds the row
      # (27 bytes) AND the 2-byte header width upgrade.
      staged = plan_a.staged_rows
      size_15 = PC::PacketLayout.new(staged[0...15], PC::FORMAT_NAMED).size
      size_16 = PC::PacketLayout.new(staged[0...16], PC::FORMAT_NAMED).size
      row_16 = PC::Wire.row_contribution(staged[15])
      header_gain = PC::Wire.array_header(16).bytesize - PC::Wire.array_header(15).bytesize
      expect(size_15).to eq(406)
      expect(size_16).to eq(435)
      expect(MessagePack.pack(S.short_sixteen[0...15]).bytes[0]).to eq(0x9F)
      expect(row_16).to eq(27)
      expect(header_gain).to eq(2)
      expect(size_16 - size_15).to eq(row_16 + header_gain)
    end

    it "splits the long-name segment into two vocab packets with duplicate registration" do
      expect(plan_b.packets.map(&:sequence)).to eq([0, 1])
      expect(plan_b.packets.map(&:format)).to eq([PC::FORMAT_VOCAB, PC::FORMAT_VOCAB])

      first, second = plan_b.packets
      expect(first.rows.map(&:position)).to eq((0..41).to_a)
      expect(second.rows.map(&:position)).to eq((42..50).to_a)

      # Actual wire lengths (must be read from the assembled packets).
      expect(first.data.bytesize).to eq(1213)
      expect(first.bytesize).to eq(1213)
      expect(first.cost(policy)).to eq(1403)
      expect(second.data.bytesize).to eq(1315)
      expect(second.bytesize).to eq(1315)
      expect(second.cost(policy)).to eq(1505)
      [first, second].each do |packet|
        expect(policy.within_limit?(packet.data.bytesize)).to be true
        expect(packet.layout.assemble).to eq(packet.data)
      end

      long_names = [S::LONG_ALPHA, S::LONG_BETA, S::LONG_GAMMA]
      expect(first.vocab.size).to eq(6)
      expect(first.vocab).to eq([
        S::LONG_ALPHA, S::LONG_BETA, "seq", "ok", "receipt", S::LONG_GAMMA
      ])

      # The boundary cuts through G2 (positions 24..47): its reused long names
      # are registered again in the second packet's independent vocabulary.
      long_names.each do |name|
        key_bytes = MessagePack.pack(name)
        expect(first.data.include?(key_bytes)).to be true
        expect(second.data.include?(key_bytes)).to be true
        expect(first.vocab).to include(name)
        expect(second.vocab).to include(name)
      end

      # The second vocabulary has 131 entries; indices 128..130 widen from
      # one fixint byte to the two-byte uint8 form (CC xx).
      expect(second.vocab.size).to eq(131)
      expect(second.layout.index_by_name.values.max).to eq(130)
      wide = second.layout.index_by_name.values.select { |index| index >= 128 }.sort
      expect(wide).to eq([128, 129, 130])
      expect(second.data).to include(PC::Wire.positive_integer(128))
      expect(second.data).to include(PC::Wire.positive_integer(129))
      expect(second.data).to include(PC::Wire.positive_integer(130))
      # Last row ends with index 130 (CC 82) followed by value 125 (7D).
      expect(second.data.bytes.last(3)).to eq([0xCC, 0x82, 0x7D])
    end

    it "decodes every packet back to the original rows in occurrence order" do
      decoded_a = plan_a.packets.flat_map { |packet| receiver.decode(packet.data) }
      expect(decoded_a).to eq(S.short_sixteen)

      decoded_b = plan_b.packets.flat_map { |packet| receiver.decode(packet.data) }
      expected_b = S.long_field_groups[0...51]
      expect(decoded_b.size).to eq(51)
      expect(decoded_b).to eq(expected_b)

      # The counted extension values survive the staged packet round trip.
      receipts = decoded_b.map { |row| row["receipt"] }.compact
      expect(receipts.map(&:payload)).to eq(["RCPT-G1-0001", "RCPT-G2-0002"])
      expect(receipts.all? { |value| value.is_a?(S::CountedExtension) }).to be true
    end

    it "reports the one record that exceeds the cap in both formats with both sizes" do
      expect(plan_b.overflow.size).to eq(1)
      overflow = plan_b.overflow.first

      expect(overflow.segment).to eq("long-field-groups")
      expect(overflow.original_position).to eq(51)
      expect(overflow.record).to eq(S.oversized_record)
      expect(overflow.named_size).to eq(5085)
      expect(overflow.vocab_size).to eq(5089)
      expect(overflow.occupied_sizes).to eq(named: 5085, vocab: 5089)
      expect(overflow.both_exceed?(policy.limit_bytes)).to be true
      expect(overflow.named_size).to be > policy.limit_bytes
      expect(overflow.vocab_size).to be > policy.limit_bytes

      # The short segment has no overflow.
      expect(plan_a.overflow).to be_empty
    end

    it "hands the oversized record to an independent large-item channel" do
      channel = PC::LargeItemChannel.new(factory: factory)
      items = plan_b.overflow.map { |overflow| channel.submit(overflow) }

      expect(channel.items.size).to eq(1)
      item = items.first
      expect(item.overflow).to eq(plan_b.overflow.first)
      expect(item.bytesize).to eq(5084)
      expect(factory.load(item.data)).to eq(S.oversized_record)
    end

    it "invokes one-shot extension callbacks exactly once despite all boundary trials" do
      S::CountedExtension.reset_counters!

      ext_factory = S.factory
      ext_planner = S.build_planner(factory: ext_factory)
      ext_receiver = S.build_receiver(factory: ext_factory)
      ext_plans = ext_planner.plan_segments(S.segments)

      # Staging serializes the two extension-bearing field values once; the
      # DP evaluates hundreds of candidate intervals/formats from staged bytes.
      expect(S::CountedExtension.pack_calls).to eq(2)

      # Decode each delivered packet exactly once.
      ext_plans.each do |plan|
        plan.packets.each { |packet| ext_receiver.decode(packet.data) }
      end
      expect(S::CountedExtension.pack_calls).to eq(2)
      expect(S::CountedExtension.unpack_calls).to eq(2)

      # The separate large lane packs the overflow record (no extension value).
      channel = PC::LargeItemChannel.new(factory: ext_factory)
      ext_plans.each { |plan| plan.overflow.each { |overflow| channel.submit(overflow) } }
      expect(S::CountedExtension.pack_calls).to eq(2)
    end

    it "matches an independently re-implemented DP cost oracle for both segments" do
      oracle = lambda do |rows, pol|
        dp = Array.new(rows.size + 1)
        dp[0] = 0
        (1..rows.size).each do |end_index|
          (0...end_index).each do |start_index|
            slice = rows[start_index...end_index]
            PC::FORMATS.each do |format|
              layout = PC::PacketLayout.new(slice, format)
              next unless pol.within_limit?(layout.size)
              next if dp[start_index].nil?

              candidate = dp[start_index] + pol.packet_cost(format, layout.size)
              dp[end_index] = candidate if dp[end_index].nil? || candidate < dp[end_index]
            end
          end
        end
        dp[rows.size]
      end

      [plan_a, plan_b].each do |plan|
        positions = plan.overflow.map(&:original_position)
        eligible = plan.staged_rows.reject { |row| positions.include?(row.position) }
        expect(plan.total_cost).to eq(oracle.call(eligible, plan.policy))
      end
    end
  end

  describe "existing Factory behavior is untouched" do
    it "does not register the scenario extension on the default factory" do
      expect(MessagePack::DefaultFactory.type_registered?(S::EXT_TYPE)).to be false
      expect(S.factory.type_registered?(S::EXT_TYPE)).to be true

      expect(MessagePack.pack({ "a" => 1 })).to eq("\x81\xA1a\x01".b)
      expect(MessagePack.unpack("\x81\xA1a\x01".b)).to eq("a" => 1)
      expect(MessagePack::DefaultFactory.dump({ "ok" => true })).to eq("\x81\xA2ok\xC3".b)
    end

    it "keeps the original Factory dump/unpack contract for registered types" do
      factory = MessagePack::Factory.new
      factory.register_type(0x20, S::CountedExtension)
      ext = S::CountedExtension.new("factory-check")
      data = factory.dump(ext)
      expect(factory.load(data)).to eq(S::CountedExtension.new("factory-check"))
    end
  end
end
