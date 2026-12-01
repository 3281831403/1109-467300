require "msgpack"
require "msgpack/packet_collection"

# Verification fixtures for the GSB1109 packet-collection task.
#
# The scenario deliberately arranges one receiver Policy (real byte cap plus
# per-format fixed fees and a per-byte fee) and two record segments that must
# be planned under that same policy:
#   * "short-sixteen"  - exactly 16 short records; a 16-row array uses the
#     3-byte array16 header instead of the 1-byte fixarray header.
#   * "long-field-groups" - long field names reused across groups; a boundary
#     through a group re-registers the shared names in two vocabularies, and a
#     131-entry vocabulary encodes indices >= 128 as wider integers. One
#     record is too large for either format and is handed to the large lane.
module PacketScenario
  EXT_TYPE = 0x7D

  # A value fetched through a one-shot extension callback. The pack callback
  # counts every invocation so the verification can prove boundary trials do
  # not re-run it after the single staging serialization.
  class CountedExtension
    @@pack_calls = 0
    @@unpack_calls = 0

    attr_reader :payload

    def initialize(payload)
      @payload = payload.to_s
    end

    def to_msgpack_ext
      @@pack_calls += 1
      @payload.b
    end

    def self.from_msgpack_ext(data)
      @@unpack_calls += 1
      new(data)
    end

    def self.pack_calls
      @@pack_calls
    end

    def self.unpack_calls
      @@unpack_calls
    end

    def self.reset_counters!
      @@pack_calls = 0
      @@unpack_calls = 0
    end

    def ==(other)
      other.is_a?(CountedExtension) && other.payload == @payload
    end
    alias eql? ==

    def hash
      @payload.hash
    end

    def inspect
      "#<PacketScenario::CountedExtension #{@payload.inspect}>"
    end
  end

  LONG_ALPHA = "gsb_cross_group_reused_long_field_name_alpha"
  LONG_BETA = "gsb_cross_group_reused_long_field_name_beta_field"
  LONG_GAMMA = "gsb_cross_group_reused_long_field_name_gamma_terminal"

  LIMIT_BYTES = 1320
  FIXED_FEE = {
    MessagePack::PacketCollection::FORMAT_NAMED => 10,
    MessagePack::PacketCollection::FORMAT_VOCAB => 190
  }.freeze
  BYTE_FEE = 1

  def self.policy
    MessagePack::PacketCollection::Policy.new(
      limit_bytes: LIMIT_BYTES,
      fixed_fee: FIXED_FEE,
      byte_fee: BYTE_FEE
    )
  end

  def self.factory
    factory = MessagePack::Factory.new
    factory.register_type(EXT_TYPE, CountedExtension)
    factory
  end

  def self.short_sixteen
    (0...16).map do |index|
      {
        "id" => index,
        "kind" => "order",
        "qty" => (index % 5) + 1,
        "tag" => "a"
      }
    end
  end

  def self.long_group(prefix, count, long_names)
    (0...count).map do |index|
      row = {}
      long_names.each_with_index do |name, field_index|
        row[name] = "v#{prefix}_#{field_index}_#{index}"
      end
      row["seq"] = index
      row["ok"] = true
      row
    end
  end

  def self.wide_vocab_rows
    rows = []
    3.times do |row_index|
      row = {
        LONG_ALPHA => "shared-a-#{row_index}",
        LONG_BETA => "shared-b-#{row_index}",
        LONG_GAMMA => "shared-c-#{row_index}"
      }
      42.times do |field_index|
        wide_index = row_index * 42 + field_index
        row["w%03d" % wide_index] = wide_index
      end
      rows << row
    end
    rows
  end

  def self.oversized_record
    {
      "record_id" => "OVERFLOW-59325",
      "payload_blob" => "Z" * 5000,
      "note" => "too large for the small packet lane"
    }
  end

  # Segment B in occurrence order: G1 (24 rows, LONG_ALPHA+LONG_BETA),
  # G2 (24 rows, LONG_ALPHA+LONG_GAMMA), W (3 wide-vocab rows), then the
  # oversized record. Two rows carry one counted extension value each.
  def self.long_field_groups
    g1 = long_group("g1", 24, [LONG_ALPHA, LONG_BETA])
    g2 = long_group("g2", 24, [LONG_ALPHA, LONG_GAMMA])
    wide = wide_vocab_rows
    big = oversized_record

    g1[0]["receipt"] = CountedExtension.new("RCPT-G1-0001")
    g2[0]["receipt"] = CountedExtension.new("RCPT-G2-0002")

    g1 + g2 + wide + [big]
  end

  def self.segments
    {
      "short-sixteen" => short_sixteen,
      "long-field-groups" => long_field_groups
    }
  end

  def self.build_planner(factory: nil)
    MessagePack::PacketCollection::Planner.new(policy, factory: factory || self.factory)
  end

  def self.build_receiver(factory: nil)
    MessagePack::PacketCollection::Receiver.new(factory: factory || self.factory)
  end
end
