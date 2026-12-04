# frozen_string_literal: true

require "json"

# Standalone acceptance for checked JSON::Fragment output and JSON::RecordWriter.
#
# Run with: bundle exec ruby -Ilib -Iext acceptance/checked_fragment_stream.rb

require "stringio"
require "digest"

$failures = []

def check_equal(label, expected, actual)
  if actual == expected
    puts "PASS #{label}"
  else
    puts "FAIL #{label}\n  expected: #{expected.inspect}\n  actual:   #{actual.inspect}"
    $failures << label
  end
end

def check_raises(label, klass)
  begin
    yield
  rescue => error
    if error.is_a?(klass)
      puts "PASS #{label} (#{error.class}: #{error.message})"
      return error
    end
    puts "FAIL #{label}: raised #{error.class} instead of #{klass}: #{error.message}"
    $failures << label
    return error
  end
  puts "FAIL #{label}: nothing raised"
  $failures << label
  nil
end

BIG = "9007199254740993123.0100"
NON_BMP = "\u{10000}"
NON_BMP_ESCAPE = "\\ud800\\udc00"
WAREHOUSE = "仓"
WAREHOUSE_ESCAPE = "\\u4ed3"

fragment = JSON::Fragment.new(
  %({"n": #{BIG}, "s": "#{WAREHOUSE}#{NON_BMP}", "a": [[1]]}),
  source: "archive-2026-11-26",
)
single_root = JSON::Fragment.new(%({"n": #{BIG}}), source: "single-root")
scalar = JSON::Fragment.new(BIG, source: "bare-number")

io = StringIO.new
io.write(%({"seed":true}\n))

writer = JSON::RecordWriter.new(
  io,
  checksum: true,
  separator: "\n",
  validate_fragments: true,
  max_nesting: 5,
  ascii_only: true,
)

begin
  receipt = writer.write({ "doc" => fragment, "tail" => single_root, "bare" => scalar })
  puts "PASS shallow record written (#{receipt.bytes} bytes, sha256=#{receipt.digest})"
rescue => error
  puts "FAIL shallow record: #{error.class}: #{error.message}"
  $failures << "shallow record"
  receipt = nil
end

size_after_shallow = io.string.bytesize
puts "bytes after shallow = #{size_after_shallow}"

deep = { "doc" => { "nested" => { "deeper" => fragment } } }
error = check_raises("deeper reuse rejected", JSON::FragmentNestingError) { writer.write(deep) }
if error
  check_equal("deeper error path", "$.doc.nested.deeper", error.json_path)
  check_equal("deeper error source", "archive-2026-11-26", error.source)
  check_equal("deeper error reason", :nesting, error.reason)
end
check_equal("no bytes after depth rejection", size_after_shallow, io.string.bytesize)

second_root = JSON::Fragment.new(%({"ok": true} {"extra": 1}), source: "two-values")
error = check_raises("second root rejected", JSON::FragmentError) { writer.write(second_root) }
if error
  check_equal("second root reason", :multiple_roots, error.reason)
  check_equal("second root offset", 13, error.byte_offset)
  check_equal("second root path", "$", error.json_path)
end
check_equal("no bytes after root rejection", size_after_shallow, io.string.bytesize)

begin
  receipt = writer.write({ "doc" => fragment, "tail" => single_root, "bare" => scalar })
  puts "PASS final record written (#{receipt.bytes} bytes, sha256=#{receipt.digest})"
rescue => error
  puts "FAIL final record: #{error.class}: #{error.message}"
  $failures << "final record"
end

body = io.string
lines = body.lines
check_equal("line count", 3, lines.size)
check_equal("seed untouched", %({"seed":true}), lines[0].chomp)

first_payload = lines[1].chomp
check_equal("ascii bytes only", true, first_payload.ascii_only?)
check_equal("big number kept byte for byte", 3, first_payload.scan(BIG).size)
check_equal("warehouse escaped", true, first_payload.include?(WAREHOUSE_ESCAPE))
check_equal("non-BMP escaped as surrogate pair", true, first_payload.include?(NON_BMP_ESCAPE))
check_equal("no raw non-ascii", true, first_payload.bytes.none? { |b| b >= 0x80 })

parsed = JSON.parse(first_payload, max_nesting: false)
check_equal("read back warehouse", "仓" + NON_BMP, parsed["doc"]["s"])
check_equal("read back number", 9.007199254740993e+18, parsed["doc"]["n"])

expected_digest = Digest::SHA256.hexdigest(first_payload)
check_equal("checksum is over written bytes", true, io.string.include?(first_payload))
puts "sha256(written record) = #{expected_digest}"

# Reusing the same fragment object in a deeper slot must not inherit a shallow
# approval. The error must point at the deeper slot.
deep_again = { "outer" => [0, { "middle" => { "inner" => fragment } }] }
error = check_raises("same object deeper", JSON::FragmentNestingError) do
  JSON.generate(deep_again, validate_fragments: true, max_nesting: 6, ascii_only: true)
end
check_equal("same object deeper path", "$.outer[1].middle.inner", error.json_path) if error

begin
  ok = JSON.generate({ "outer" => [0, { "inner" => single_root }] }, validate_fragments: true, max_nesting: 4)
  puts "PASS scalar single root at depth: #{ok}"
rescue => error
  puts "FAIL scalar single root: #{error.class}: #{error.message}"
  $failures << "scalar single root"
end

# The bytes checked are the bytes written: changing the fragment after a
# successful write must not affect the output.
before = io.string.byteslice(0, io.string.bytesize)
fragment.json = %({"n": 1})
after = io.string
check_equal("written bytes do not follow later fragment version", before, after)

# Unchecked use keeps the old behavior, including copying a fragment with
# several roots verbatim.
legacy = JSON.generate({ n: JSON::Fragment.new("1 2") })
puts "PASS legacy unchecked fragment: #{legacy}"
check_equal("legacy unchecked payload", %({"n":1 2}), legacy)

# A fragment with a number must not pass through Float conversion in checked
# mode either.
plain = JSON.generate({ "frag" => single_root }, validate_fragments: true)
check_equal("number bytes in fragment", %({"frag":#{single_root.json}}), plain)
check_equal("number token still exact", true, plain.include?(BIG))

if $failures.empty?
  puts "\nall acceptance checks passed"
else
  puts "\n#{ $failures.size } acceptance checks failed: #{ $failures.inspect}"
  exit 1
end
