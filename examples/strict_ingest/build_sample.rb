# frozen_string_literal: true
# rubocop:todo all

# Builds the local three-frame BSON sample used by the strict ingestion gate.
#
# Layout (all files live next to this script):
#   roll.bson              concatenation of the three frame bytes
#   manifest.json          outer manifest: actual offset/length per frame
#   frame2-repaired.bson   frame 2 rewritten with canonical "0","1","2" keys
#
# Frame contents, as required by the task:
#   frame-1  ordinary document with normal sample points under "samples" and
#            an ordinary document key exactly "01" (must NOT be index-checked)
#   frame-2  outer array whose literal key "0" is a document holding a
#            "values" array with literal keys "0", "02", "2" (the "02" is
#            the first violation: expected "1")
#   frame-3  byte-identical to frame-1 but a separate manifest record
#
# Run: bundle exec ruby examples/strict_ingest/build_sample.rb
# (or: ruby examples/strict_ingest/build_sample.rb with bson on the load path)

require "json"
require "fileutils"

ROOT = File.expand_path("../..", __dir__)
LIB = File.join(ROOT, "lib")
$LOAD_PATH.unshift(LIB) unless $LOAD_PATH.include?(LIB)

require "bson"

SAMPLE_DIR = __dir__

TYPE_STRING   = 0x02.chr(Encoding::BINARY)
TYPE_DOCUMENT = 0x03.chr(Encoding::BINARY)
TYPE_ARRAY    = 0x04.chr(Encoding::BINARY)
TYPE_INT32    = 0x10.chr(Encoding::BINARY)
NULL_BYTE     = BSON::NULL_BYTE

# Write a length-prefixed BSON document/array payload inline into +buffer+:
# int32 size (back-patched), the elements written by the block, and the
# terminating null byte.
def write_payload(buffer)
  start_position = buffer.write_position
  buffer.put_int32(0)
  yield(buffer)
  buffer.put_byte(NULL_BYTE)
  buffer.replace_int32(start_position, buffer.write_position - start_position)
end

# Write one element header (type byte + cstring key) and yield so the value
# bytes can be written inline.
def write_element(buffer, type_byte, key)
  buffer.put_byte(type_byte)
  buffer.put_cstring(key)
  yield(buffer) if block_given?
end

# Write a BSON string value (int32 byte length including NUL, UTF-8 bytes, NUL).
def write_string_value(buffer, value)
  bytes = value.encode(Encoding::UTF_8)
  buffer.put_int32(bytes.bytesize + 1)
  buffer.put_bytes(bytes)
  buffer.put_byte(NULL_BYTE)
end

# Write a canonical int32 array payload with keys 0, 1, 2, ...
def write_int32_array(buffer, values)
  write_payload(buffer) do |payload|
    values.each_with_index do |value, index|
      write_element(payload, TYPE_INT32, index.to_s) { |b| b.put_int32(value) }
    end
  end
end

# Frame 1 / frame 3: ordinary outer document with normal sample points and a
# plain document field whose key is exactly "01".
def build_frame_one
  document = BSON::ByteBuffer.new
  write_payload(document) do |doc|
    write_element(doc, TYPE_ARRAY, "samples") do |array_buffer|
      write_int32_array(array_buffer, [101, 202, 303, 404])
    end
    write_element(doc, TYPE_STRING, "01") do |string_buffer|
      write_string_value(string_buffer, "legacy-index-shaped-key")
    end
  end
  document.to_s
end

# Frame 2: root is the outer array; its key "0" is a document containing the
# bad "values" array with literal keys "0", "02", "2". Returns the bytes and
# the exact in-frame positions of the offending "02" key. Every level is
# length-framed so the only defect is the non-canonical literal index.
def build_frame_two
  frame = BSON::ByteBuffer.new
  expectations = {}

  write_payload(frame) do |outer_array|
    write_element(outer_array, TYPE_DOCUMENT, "0") do |outer_document|
      write_payload(outer_document) do |document_payload|
        write_element(document_payload, TYPE_ARRAY, "values") do |values|
          write_payload(values) do |values_array|
            write_element(values_array, TYPE_INT32, "0") { |b| b.put_int32(10) }

            # write_position points at the next element's type byte.
            expectations[:element_position] = values_array.write_position
            write_element(values_array, TYPE_INT32, "02") { |b| b.put_int32(20) }
            # The key cstring starts one byte after the type byte.
            expectations[:key_position] = expectations[:element_position] + 1

            write_element(values_array, TYPE_INT32, "2") { |b| b.put_int32(30) }
          end
        end
      end
    end
  end

  [frame.to_s, expectations]
end

# Repaired frame 2: same structure and values, keys rewritten to the truly
# contiguous canonical sequence "0", "1", "2".
def build_frame_two_repaired
  frame = BSON::ByteBuffer.new
  write_payload(frame) do |outer_array|
    write_element(outer_array, TYPE_DOCUMENT, "0") do |outer_document|
      write_payload(outer_document) do |document_payload|
        write_element(document_payload, TYPE_ARRAY, "values") do |values|
          write_payload(values) do |values_array|
            write_element(values_array, TYPE_INT32, "0") { |b| b.put_int32(10) }
            write_element(values_array, TYPE_INT32, "1") { |b| b.put_int32(20) }
            write_element(values_array, TYPE_INT32, "2") { |b| b.put_int32(30) }
          end
        end
      end
    end
  end
  frame.to_s
end

frame_one = build_frame_one
frame_two, frame_two_expect = build_frame_two
frame_three = frame_one.dup
frame_two_repaired = build_frame_two_repaired

# Sanity-check the recorded positions against the emitted bytes.
bad_key = "02".b
actual_key_at_position = frame_two.byteslice(frame_two_expect[:key_position], bad_key.bytesize)
raise "builder position mismatch" unless actual_key_at_position == bad_key
raise "builder element position mismatch" unless frame_two.getbyte(frame_two_expect[:element_position]) == 0x10

roll = frame_one + frame_two + frame_three

offset_one = 0
offset_two = frame_one.bytesize
offset_three = offset_two + frame_two.bytesize

manifest = {
  "format" => "gsb-bson-frame-manifest/1",
  "roll" => "roll.bson",
  "description" => "Three legacy BSON frames with outer manifest offsets and lengths.",
  "frames" => [
    {
      "id" => "frame-1",
      "index" => 0,
      "offset" => offset_one,
      "length" => frame_one.bytesize,
      "kind" => "document",
      "note" => "normal sample points under samples; ordinary document key 01"
    },
    {
      "id" => "frame-2",
      "index" => 1,
      "offset" => offset_two,
      "length" => frame_two.bytesize,
      "kind" => "array",
      "note" => "outer array[0] is a document with values keys 0, 02, 2"
    },
    {
      "id" => "frame-3",
      "index" => 2,
      "offset" => offset_three,
      "length" => frame_three.bytesize,
      "kind" => "document",
      "note" => "byte-identical to frame-1; a separate incoming record"
    }
  ],
  "expectations" => {
    "frame-1" => {
      "samples" => [101, 202, 303, 404],
      "key_01" => "legacy-index-shaped-key"
    },
    "frame-2" => {
      "array_path" => "$[0].values",
      "seen_index" => "02",
      "expected_index" => "1",
      "key_position" => frame_two_expect[:key_position],
      "element_position" => frame_two_expect[:element_position],
      "inner_values" => [10, 20, 30]
    }
  }
}

File.binwrite(File.join(SAMPLE_DIR, "roll.bson"), roll)
File.binwrite(File.join(SAMPLE_DIR, "frame2-repaired.bson"), frame_two_repaired)
File.write(File.join(SAMPLE_DIR, "manifest.json"), JSON.pretty_generate(manifest) + "\n")

puts "Wrote #{File.join(SAMPLE_DIR, 'roll.bson')} (#{roll.bytesize} bytes)"
puts "  frame-1: offset=#{offset_one} length=#{frame_one.bytesize} (document)"
puts "  frame-2: offset=#{offset_two} length=#{frame_two.bytesize} (array)"
puts "    bad key '02' at frame byte #{frame_two_expect[:key_position]} " \
     "(type byte at #{frame_two_expect[:element_position]})"
puts "  frame-3: offset=#{offset_three} length=#{frame_three.bytesize} (document, copy of frame-1)"
puts "Wrote #{File.join(SAMPLE_DIR, 'frame2-repaired.bson')} (#{frame_two_repaired.bytesize} bytes)"
puts "Wrote #{File.join(SAMPLE_DIR, 'manifest.json')}"
