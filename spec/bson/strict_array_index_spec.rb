# rubocop:todo all
# frozen_string_literal: true

require "spec_helper"
require "json"

# Forces the pure-Ruby decoder fallback by hiding the native recursive
# get_array/get_hash methods while forwarding primitive reads.
class RSpecRubyFallbackBuffer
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

describe BSON::StrictArrayIndex do
  let(:int32_type) { 0x10.chr(Encoding::BINARY) }
  let(:null_byte) { BSON::NULL_BYTE }
  let(:sample_dir) { File.expand_path("../../examples/strict_ingest", __dir__) }

  def array_frame(elements)
    positions = []
    buffer = BSON::ByteBuffer.new
    start = buffer.write_position
    buffer.put_int32(0)
    elements.each do |key, value|
      buffer.put_byte(int32_type)
      positions << buffer.write_position
      buffer.put_cstring(key)
      buffer.put_int32(value)
    end
    buffer.put_byte(null_byte)
    buffer.replace_int32(start, buffer.write_position - start)
    [buffer.to_s, positions]
  end

  def strict_decode(bytes, fallback: false, kind: :array, **options)
    native = BSON::ByteBuffer.new(bytes)
    buffer = fallback ? RSpecRubyFallbackBuffer.new(native) : native
    opts = { strict_array_indexes: true }.merge(options)
    if kind == :array
      ::Array.from_bson(buffer, **opts)
    else
      BSON::Document.from_bson(buffer, **opts)
    end
  end

  def strict_error(bytes, **kwargs)
    strict_decode(bytes, **kwargs)
    nil
  rescue BSON::Error::ArrayIndexError => error
    error
  end

  describe "canonical index rule" do
    it "accepts arrays with keys 0, 1, 2, ... on the native reader" do
      bytes, = array_frame([["0", 1], ["1", 2], ["2", 3]])
      expect(strict_decode(bytes)).to eq([1, 2, 3])
    end

    it "accepts the same array through the pure-Ruby fallback" do
      bytes, = array_frame([["0", 1], ["1", 2], ["2", 3]])
      expect(strict_decode(bytes, fallback: true)).to eq([1, 2, 3])
    end

    it "rejects zero-padded, skipped and duplicated literals" do
      cases = [
        { elements: [["0", 10], ["02", 20], ["2", 30]], ordinal: 1, seen: "02", expected: "1" },
        { elements: [["0", 1], ["2", 2]], ordinal: 1, seen: "2", expected: "1" },
        { elements: [["0", 1], ["0", 2]], ordinal: 1, seen: "0", expected: "1" },
        { elements: [["1", 1]], ordinal: 0, seen: "1", expected: "0" },
        { elements: [["0", 1], ["01", 2]], ordinal: 1, seen: "01", expected: "1" }
      ]

      cases.each do |case_data|
        bytes, positions = array_frame(case_data[:elements])
        [false, true].each do |fallback|
          error = strict_error(bytes, fallback: fallback)
          expect(error).to be_a(BSON::Error::ArrayIndexError)
          expect(error.seen_index).to eq(case_data[:seen])
          expect(error.expected_index).to eq(case_data[:expected])
          expect(error.position).to eq(positions[case_data[:ordinal]])
          expect(error.element_position).to eq(positions[case_data[:ordinal]] - 1)
        end
      end
    end

    it "reports identical details from the native reader and Ruby fallback" do
      bytes, = array_frame([["0", 10], ["02", 20], ["2", 30]])
      native = strict_error(bytes)
      ruby = strict_error(bytes, fallback: true)

      expect([native.array_path, native.seen_index, native.expected_index,
              native.position, native.element_position])
        .to eq([ruby.array_path, ruby.seen_index, ruby.expected_index,
                ruby.position, ruby.element_position])
      expect(native.array_path).to eq("$")
      expect(native.position).to eq(bytes.index("02\0".b))
    end

    it "supports the :strict and :strict_indexes aliases" do
      bytes, = array_frame([["0", 10], ["02", 20]])
      expect { ::Array.from_bson(BSON::ByteBuffer.new(bytes), strict: true) }
        .to raise_error(BSON::Error::ArrayIndexError)
      expect { ::Array.from_bson(BSON::ByteBuffer.new(bytes), strict_indexes: true) }
        .to raise_error(BSON::Error::ArrayIndexError)
    end

    it "keeps content-order behavior when the option is absent" do
      bytes, = array_frame([["0", 10], ["02", 20], ["2", 30]])
      expect(::Array.from_bson(BSON::ByteBuffer.new(bytes))).to eq([10, 20, 30])
    end
  end

  describe "ordinary document keys" do
    it "does not apply the array rule to a document key exactly named 01" do
      document = BSON::Document.new("01" => "kept", "samples" => [1, 2])
      bytes = document.to_bson.to_s

      expect(strict_decode(bytes, kind: :document)["01"]).to eq("kept")
      expect(strict_decode(bytes, kind: :document, fallback: true)["01"]).to eq("kept")
    end

    it "still rejects an array literal key 01" do
      bytes, = array_frame([["0", 1], ["01", 2]])
      error = strict_error(bytes)
      expect(error.seen_index).to eq("01")
      expect(error.expected_index).to eq("1")
    end
  end

  describe "nested array paths" do
    it "reports the path through the outer array element and document field" do
      frame = BSON::ByteBuffer.new
      outer_start = frame.write_position
      frame.put_int32(0)
      frame.put_byte(0x03.chr(Encoding::BINARY))
      frame.put_cstring("0")
      doc_start = frame.write_position
      frame.put_int32(0)
      frame.put_byte(0x04.chr(Encoding::BINARY))
      frame.put_cstring("values")
      values_start = frame.write_position
      frame.put_int32(0)
      frame.put_byte(int32_type)
      frame.put_cstring("0")
      frame.put_int32(10)
      bad_element_position = frame.write_position
      frame.put_byte(int32_type)
      bad_key_position = frame.write_position
      frame.put_cstring("02")
      frame.put_int32(20)
      frame.put_byte(int32_type)
      frame.put_cstring("2")
      frame.put_int32(30)
      frame.put_byte(null_byte)
      frame.replace_int32(values_start, frame.write_position - values_start)
      frame.put_byte(null_byte)
      frame.replace_int32(doc_start, frame.write_position - doc_start)
      frame.put_byte(null_byte)
      frame.replace_int32(outer_start, frame.write_position - outer_start)

      error = strict_error(frame.to_s)
      expect(error.array_path).to eq("$[0].values")
      expect(error.seen_index).to eq("02")
      expect(error.expected_index).to eq("1")
      expect(error.position).to eq(bad_key_position)
      expect(error.element_position).to eq(bad_element_position)
    end
  end

  describe BSON::StrictIngest::Gate do
    let(:manifest) { JSON.parse(File.read(File.join(sample_dir, "manifest.json"))) }
    let(:roll) { File.binread(File.join(sample_dir, "roll.bson")) }

    before do
      load(File.join(sample_dir, "build_sample.rb")) unless
        File.exist?(File.join(sample_dir, "manifest.json"))
    end

    it "accepts frames 1 and 3 and sends only frame 2 to review" do
      result = BSON::StrictIngest::Gate.new.ingest(roll, manifest)
      expected = manifest["expectations"]["frame-2"]

      expect(result.accepted_ids).to eq(["frame-1", "frame-3"])
      expect(result.review_ids).to eq(["frame-2"])

      item = result.review.first
      expect(item.array_path).to eq(expected["array_path"])
      expect(item.seen_index).to eq(expected["seen_index"])
      expect(item.expected_index).to eq(expected["expected_index"])
      expect(item.position).to eq(expected["key_position"])
      expect(item.element_position).to eq(expected["element_position"])
    end

    it "keeps the identical third frame as a separate accepted record" do
      result = BSON::StrictIngest::Gate.new.ingest(roll, manifest)
      first = result.accepted.first[:value]
      third = result.accepted.last[:value]

      expect(third).to eq(first)
      expect(result.frames[0].bytes).to eq(result.frames[2].bytes)
      expect(result.frames[0].offset).not_to eq(result.frames[2].offset)
    end

    it "accepts the ordinary 01 field on frame 1" do
      result = BSON::StrictIngest::Gate.new.ingest(roll, manifest)
      expect(result.accepted.first[:value]["01"]).to eq("legacy-index-shaped-key")
    end

    it "produces equal values after repairing frame 2" do
      entry = manifest["frames"][1]
      bad = roll.byteslice(entry["offset"], entry["length"])
      repaired = File.binread(File.join(sample_dir, "frame2-repaired.bson"))

      normal_bad = BSON::StrictIngest.normal_decode(bad, kind: "array")
      strict_repaired = BSON::StrictIngest.strict_decode(repaired, kind: "array")

      expect(strict_repaired).to eq(normal_bad)
    end
  end
end
