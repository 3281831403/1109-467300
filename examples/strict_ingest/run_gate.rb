# frozen_string_literal: true
# rubocop:todo all

# Strict ingestion gate demonstration for the local three-frame sample.
#
# Runs the outer manifest + roll through BSON::StrictIngest::Gate, prints the
# triage report (accepted records vs. pending review with the array path,
# seen literal index, expected index and in-frame position), verifies native
# and pure-Ruby fallback parity, and checks the repaired-frame value parity.
#
# Usage:
#   bundle exec ruby examples/strict_ingest/run_gate.rb
#
# Exits with status 0 when every scenario criterion holds, 1 otherwise.

require "json"

ROOT = File.expand_path("../..", __dir__)
LIB = File.join(ROOT, "lib")
$LOAD_PATH.unshift(LIB) unless $LOAD_PATH.include?(LIB)

require "bson"

SAMPLE_DIR = __dir__

# Forces the pure-Ruby decoder fallback by hiding the native recursive
# get_array/get_hash methods while forwarding primitive reads.
class FallbackBuffer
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

def fail_with(message)
  warn "CHECK FAILED: #{message}"
  exit 1
end

manifest_path = File.join(SAMPLE_DIR, "manifest.json")
unless File.exist?(manifest_path)
  puts "Sample manifest missing; building the three-frame sample first..."
  load(File.join(SAMPLE_DIR, "build_sample.rb"))
end

manifest = JSON.parse(File.read(manifest_path))
roll = File.binread(File.join(SAMPLE_DIR, "roll.bson"))
expectations = manifest["expectations"]

puts "=== Strict ingestion gate: #{manifest["format"]} ==="
puts "Roll: #{File.join("examples", "strict_ingest", "roll.bson")} " \
     "(#{roll.bytesize} bytes), #{manifest["frames"].size} manifest frames"
puts

result = BSON::StrictIngest::Gate.new.ingest(roll, manifest)

puts "--- Accepted frames (#{result.accepted_count}) ---"
result.accepted.each do |record|
  frame = record[:frame]
  puts "  [ACCEPT] #{record[:id]}  offset=#{frame.offset} length=#{frame.length} " \
       "kind=#{frame.kind}"
  puts "           value=#{record[:value].inspect}"
end

puts
puts "--- Pending review (#{result.review_count}) ---"
result.review.each do |item|
  puts "  [REVIEW] frame=#{item.frame_id} (manifest index #{item.frame_index})"
  puts "           array             : #{item.array_path}"
  puts "           literal index seen : #{item.seen_index.inspect}"
  puts "           index expected     : #{item.expected_index.inspect}"
  puts "           position in frame  : byte #{item.position} " \
       "(key start; type byte at #{item.element_position})"
  puts "           reason             : #{item.message}"
end

puts
puts "--- Cross-reader parity (native C reader vs Ruby fallback) ---"
frame2_entry = manifest["frames"][1]
frame2_bytes = roll.byteslice(frame2_entry["offset"], frame2_entry["length"])

def capture_error(bytes, fallback)
  native = BSON::ByteBuffer.new(bytes)
  buffer = fallback ? FallbackBuffer.new(native) : native
  begin
    ::Array.from_bson(buffer, strict_array_indexes: true)
    nil
  rescue BSON::Error::ArrayIndexError => error
    [error.array_path, error.seen_index, error.expected_index,
     error.position, error.element_position]
  end
end

native_report = capture_error(frame2_bytes, false)
ruby_report = capture_error(frame2_bytes, true)
puts "  native : #{native_report.inspect}"
puts "  ruby   : #{ruby_report.inspect}"

puts
puts "--- Repair comparison ---"
repaired_bytes = File.binread(File.join(SAMPLE_DIR, "frame2-repaired.bson"))
normal_bad = BSON::StrictIngest.normal_decode(frame2_bytes, kind: "array")
strict_repaired = BSON::StrictIngest.strict_decode(repaired_bytes, kind: "array")
reencoded = BSON::StrictIngest.repair(normal_bad)
strict_reencoded = BSON::StrictIngest.strict_decode(reencoded, kind: "array")
puts "  normal decode of original bad frame : #{normal_bad.inspect}"
puts "  strict decode of repaired frame     : #{strict_repaired.inspect}"
puts "  strict decode of re-encoded repair : #{strict_reencoded.inspect}"

puts
puts "--- Ordinary document key '01' exemption ---"
doc_with_01 = BSON::Document.new("01" => "still ingested", "ok" => true)
decoded_01 = BSON::StrictIngest.strict_decode(doc_with_01.to_bson.to_s, kind: "document")
puts "  strict document decode with key \"01\": #{decoded_01.inspect}"

# ---- Scenario assertions -------------------------------------------------
expected_frame2 = expectations["frame-2"]

fail_with("only frame-2 should be held for review") unless result.review_ids == ["frame-2"]
fail_with("frames 1 and 3 must be accepted") unless result.accepted_ids == ["frame-1", "frame-3"]

item = result.review.first
fail_with("wrong array path") unless item.array_path == expected_frame2["array_path"]
fail_with("expected seen literal '02'") unless
  item.seen_index == expected_frame2["seen_index"] && item.seen_index == "02"
fail_with("expected expected index '1'") unless
  item.expected_index == expected_frame2["expected_index"] && item.expected_index == "1"
fail_with("wrong key position") unless item.position == expected_frame2["key_position"]
fail_with("wrong element position") unless item.element_position == expected_frame2["element_position"]

fail_with("native and Ruby fallback reports differ") unless native_report == ruby_report
fail_with("cross-reader report does not match gate report") unless
  native_report == [item.array_path, item.seen_index, item.expected_index,
                    item.position, item.element_position]

frame1_value = result.accepted[0][:value]
frame3_value = result.accepted[1][:value]
fail_with("frame 1 samples changed") unless frame1_value["samples"] == [101, 202, 303, 404]
fail_with("frame 1 must keep the ordinary '01' field") unless frame1_value["01"] == "legacy-index-shaped-key"
fail_with("frame 3 must equal frame 1 content") unless frame3_value == frame1_value
fail_with("frame 3 must be its own manifest record") unless
  result.frames[0].offset != result.frames[2].offset &&
  result.frames[0].bytes == result.frames[2].bytes

fail_with("repaired strict value must equal normal mode value") unless
  strict_repaired == normal_bad && strict_reencoded == normal_bad

fail_with("ordinary document key '01' must pass strict gate") unless decoded_01["01"] == "still ingested"

puts
puts "ALL SCENARIO CHECKS PASSED"
puts "  - frames 1 and 3 ingested as separate records (identical content preserved)"
puts "  - frame 2 routed to review: values wrote literal '02', expected '1' at " \
     "frame byte #{item.position}"
puts "  - native C reader and Ruby fallback agree on rule and position"
puts "  - repaired frame decodes identically under strict and original modes"
puts "  - ordinary document key '01' is not treated as an array index"
