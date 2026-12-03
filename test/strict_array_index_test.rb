# frozen_string_literal: true
# rubocop:todo all

# Self-contained verification for the strict BSON array-index ingestion gate.
# Runs with the GSB bundle used by this workspace:
#
#   bundle exec ruby test/strict_array_index_test.rb
#
# It exercises both the existing native reader (the compiled C extension) and
# the pure-Ruby decoder fallback (via RubyFallbackBuffer, which hides the
# native get_array/get_hash entry points) and checks the exact three-frame
# sample described in the task.

require "minitest/autorun"
require "json"

ROOT = File.expand_path("..", __dir__)
LIB = File.join(ROOT, "lib")
$LOAD_PATH.unshift(LIB) unless $LOAD_PATH.include?(LIB)

require "bson"

SAMPLE_DIR = File.join(ROOT, "examples", "strict_ingest")

# Forwards every primitive read to a native BSON::ByteBuffer while hiding
# the native recursive get_array/get_hash methods, so Array/Hash.from_bson
# take the pure-Ruby parse_*_from_buffer fallback for the whole tree.
class RubyFallbackBuffer
  def initialize(native_buffer)
    @native = native_buffer
  end

  def respond_to?(name, include_private = false)
    return false if name == :get_hash || name == :get_array

    super(name, include_private) || @native.respond_to?(name, include_private)
  end

  def respond_to_missing?(name, include_private = false)
    name != :get_hash && name != :get_array &&
      @native.respond_to?(name, include_private)
  end

  def method_missing(name, *args, &block)
    @native.public_send(name, *args, &block)
  end
end

class StrictArrayIndexTest < Minitest::Test
  TYPE_INT32    = 0x10.chr(Encoding::BINARY)
  TYPE_DOCUMENT = 0x03.chr(Encoding::BINARY)
  TYPE_ARRAY    = 0x04.chr(Encoding::BINARY)
  TYPE_STRING   = 0x02.chr(Encoding::BINARY)

  def build_array_frame(elements)
    build_array_frame_with_positions(elements).first
  end

  # Returns [bytes, key_positions] where key_positions[i] is the frame offset
  # of the first byte of element i's literal key cstring.
  def build_array_frame_with_positions(elements)
    buffer = BSON::ByteBuffer.new
    start = buffer.write_position
    buffer.put_int32(0)
    key_positions = []
    elements.each do |key, value|
      buffer.put_byte(TYPE_INT32)
      key_positions << buffer.write_position
      buffer.put_cstring(key)
      buffer.put_int32(value)
    end
    buffer.put_byte(BSON::NULL_BYTE)
    buffer.replace_int32(start, buffer.write_position - start)
    [buffer.to_s, key_positions]
  end

  def build_document_frame(elements)
    buffer = BSON::ByteBuffer.new
    start = buffer.write_position
    buffer.put_int32(0)
    elements.each do |type, key, value_bytes|
      buffer.put_byte(type)
      buffer.put_cstring(key)
      buffer.put_bytes(value_bytes)
    end
    buffer.put_byte(BSON::NULL_BYTE)
    buffer.replace_int32(start, buffer.write_position - start)
    buffer.to_s
  end

  def int32_value(value)
    BSON::ByteBuffer.new.tap { |b| b.put_int32(value) }.to_s
  end

  def string_value(value)
    bytes = value.encode(Encoding::UTF_8)
    out = BSON::ByteBuffer.new
    out.put_int32(bytes.bytesize + 1)
    out.put_bytes(bytes)
    out.put_byte(BSON::NULL_BYTE)
    out.to_s
  end

  def decode(bytes, fallback: false, kind: :array, **options)
    native = BSON::ByteBuffer.new(bytes)
    buffer = fallback ? RubyFallbackBuffer.new(native) : native
    merged = { strict_array_indexes: true }.merge(options)
    case kind
    when :array
      ::Array.from_bson(buffer, **merged)
    when :document
      BSON::Document.from_bson(buffer, **merged)
    else
      raise ArgumentError, "unknown kind #{kind}"
    end
  end

  def strict_error(bytes, fallback: false, kind: :array, **options)
    decode(bytes, fallback: fallback, kind: kind, **options)
    nil
  rescue BSON::Error::ArrayIndexError => error
    error
  end

  def error_tuple(error)
    [error.array_path, error.seen_index, error.expected_index,
     error.position, error.element_position]
  end

  def ensure_sample
    manifest_path = File.join(SAMPLE_DIR, "manifest.json")
    load(File.join(SAMPLE_DIR, "build_sample.rb")) unless File.exist?(manifest_path)
  end

  def sample_manifest
    ensure_sample
    JSON.parse(File.read(File.join(SAMPLE_DIR, "manifest.json")))
  end

  def sample_roll
    File.binread(File.join(SAMPLE_DIR, "roll.bson"))
  end

  def test_error_is_a_decode_error
    assert(BSON::Error::ArrayIndexError < BSON::Error::BSONDecodeError)
  end

  def test_canonical_array_decodes_under_both_readers
    bytes = build_array_frame([["0", 1], ["1", 2], ["2", 3], ["3", 4]])

    assert_equal [1, 2, 3, 4], decode(bytes)
    assert_equal [1, 2, 3, 4], decode(bytes, fallback: true)
  end

  def test_zero_padded_02_is_rejected_with_exact_report
    bytes = build_array_frame([["0", 10], ["02", 20], ["2", 30]])
    key_position = bytes.index("02\0".b)

    [false, true].each do |fallback|
      error = strict_error(bytes, fallback: fallback)
      refute_nil(error, "expected ArrayIndexError (fallback=#{fallback})")
      assert_equal "$", error.array_path
      assert_equal "02", error.seen_index
      assert_equal "1", error.expected_index
      assert_equal key_position, error.position
      assert_equal key_position - 1, error.element_position
      assert_equal 0x10, bytes.getbyte(error.element_position)
      assert_includes error.message, "02"
      assert_includes error.message, "1"
      assert_includes error.message, key_position.to_s
    end

    native_error = strict_error(bytes)
    ruby_error = strict_error(bytes, fallback: true)
    assert_equal error_tuple(native_error), error_tuple(ruby_error)
  end

  def test_index_violation_matrix
    cases = [
      { elements: [["0", 1], ["2", 2]], bad_ordinal: 1, seen: "2", expected: "1" },       # skip
      { elements: [["0", 1], ["0", 2]], bad_ordinal: 1, seen: "0", expected: "1" },        # duplicate
      { elements: [["1", 1]], bad_ordinal: 0, seen: "1", expected: "0" },                  # does not start at 0
      { elements: [["0", 1], ["01", 2]], bad_ordinal: 1, seen: "01", expected: "1" },     # zero padding
      { elements: (0..8).map { |i| [i.to_s, i] } + [["09", 9]],
        bad_ordinal: 9, seen: "09", expected: "9" }                                       # padding at ordinal 9
    ]

    cases.each do |case_data|
      bytes, key_positions = build_array_frame_with_positions(case_data[:elements])
      position = key_positions[case_data[:bad_ordinal]]

      [false, true].each do |fallback|
        error = strict_error(bytes, fallback: fallback)
        refute_nil(error, "expected rejection for #{case_data[:elements].inspect}")
        assert_equal case_data[:seen], error.seen_index
        assert_equal case_data[:expected], error.expected_index
        assert_equal position, error.position
        assert_equal position - 1, error.element_position
      end
    end
  end

  def test_option_aliases_and_default_content_order
    bytes = build_array_frame([["0", 10], ["02", 20], ["2", 30]])

    assert_raises(BSON::Error::ArrayIndexError) do
      ::Array.from_bson(BSON::ByteBuffer.new(bytes), strict: true)
    end
    assert_raises(BSON::Error::ArrayIndexError) do
      ::Array.from_bson(BSON::ByteBuffer.new(bytes), strict_indexes: true)
    end
    assert_raises(BSON::Error::ArrayIndexError) do
      BSON::ByteBuffer.new(bytes).get_array(strict_array_indexes: true)
    end

    # Normal mode keeps the historical content-order behavior.
    assert_equal [10, 20, 30], ::Array.from_bson(BSON::ByteBuffer.new(bytes))
    assert_equal [10, 20, 30],
                 ::Array.from_bson(RubyFallbackBuffer.new(BSON::ByteBuffer.new(bytes)))
  end

  def test_ordinary_document_key_01_is_accepted
    document = BSON::Document.new("01" => "kept", "samples" => [1, 2, 3])
    bytes = document.to_bson.to_s

    decoded_native = decode(bytes, kind: :document)
    decoded_ruby = decode(bytes, kind: :document, fallback: true)

    assert_equal "kept", decoded_native["01"]
    assert_equal [1, 2, 3], decoded_native["samples"]
    assert_equal decoded_native, decoded_ruby

    # A hand-built outer document carrying a "01" field alongside a legal
    # nested array is accepted with the strict switch on.
    hand_built = build_document_frame([
      [TYPE_STRING, "01", string_value("legacy")],
      [TYPE_ARRAY, "samples", build_array_frame([["0", 7], ["1", 8]])]
    ])
    strict = decode(hand_built, kind: :document)
    assert_equal "legacy", strict["01"]
    assert_equal [7, 8], strict["samples"]
  end

  def test_three_frame_sample_gate_triage
    manifest = sample_manifest
    roll = sample_roll
    result = BSON::StrictIngest::Gate.new.ingest(roll, manifest)
    expected = manifest["expectations"]["frame-2"]

    assert_equal ["frame-1", "frame-3"], result.accepted_ids
    assert_equal ["frame-2"], result.review_ids
    assert_equal 2, result.accepted_count
    assert_equal 1, result.review_count
    refute result.clean?

    item = result.review.first
    assert_equal "frame-2", item.frame_id
    assert_equal expected["array_path"], item.array_path
    assert_equal expected["seen_index"], item.seen_index
    assert_equal expected["expected_index"], item.expected_index
    assert_equal expected["key_position"], item.position
    assert_equal expected["element_position"], item.element_position

    # Native and Ruby fallback report the same rule and position for frame 2.
    frame2_entry = manifest["frames"][1]
    frame2_bytes = roll.byteslice(frame2_entry["offset"], frame2_entry["length"])
    native_error = strict_error(frame2_bytes)
    ruby_error = strict_error(frame2_bytes, fallback: true)
    assert_equal error_tuple(native_error),
                 [item.array_path, item.seen_index, item.expected_index,
                  item.position, item.element_position]
    assert_equal error_tuple(native_error), error_tuple(ruby_error)

    # Frame 1 keeps its normal samples and the ordinary "01" field.
    frame1 = result.accepted.first[:value]
    assert_equal [101, 202, 303, 404], frame1["samples"]
    assert_equal "legacy-index-shaped-key", frame1["01"]

    # Frame 3 is identical content but a distinct incoming record: it is
    # accepted independently and located at its own manifest offset.
    frame3_record = result.accepted.last
    assert_equal "frame-3", frame3_record[:id]
    assert_equal frame1, frame3_record[:value]
    frame1_frame = result.frames[0]
    frame3_frame = result.frames[2]
    assert_equal frame1_frame.bytes, frame3_frame.bytes
    refute_equal frame1_frame.offset, frame3_frame.offset
  end

  def test_repaired_frame_matches_normal_mode_values
    manifest = sample_manifest
    roll = sample_roll
    frame2_entry = manifest["frames"][1]
    bad_bytes = roll.byteslice(frame2_entry["offset"], frame2_entry["length"])
    repaired_path = File.join(SAMPLE_DIR, "frame2-repaired.bson")
    repaired_bytes = File.binread(repaired_path)

    normal_bad = BSON::StrictIngest.normal_decode(bad_bytes, kind: "array")
    strict_repaired = BSON::StrictIngest.strict_decode(repaired_bytes, kind: "array")
    normal_repaired = BSON::StrictIngest.normal_decode(repaired_bytes, kind: "array")

    assert_equal [10, 20, 30], normal_bad.first["values"]
    assert_equal normal_bad, strict_repaired
    assert_equal normal_bad, normal_repaired

    # The repair path (content-order decode then canonical re-encode) yields
    # bytes that pass the strict gate with the same values.
    reencoded = BSON::StrictIngest.repair(normal_bad)
    assert_equal normal_bad,
                 BSON::StrictIngest.strict_decode(reencoded, kind: "array")
  end

  def test_gate_rejects_manifest_slice_outside_roll
    manifest = {
      "frames" => [{ "id" => "bad-offset", "offset" => 999, "length" => 4 }]
    }
    assert_raises(ArgumentError) do
      BSON::StrictIngest::Gate.new.ingest("x", manifest)
    end
  end
end
