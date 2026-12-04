# frozen_string_literal: true

require_relative 'test_helper'
require 'digest'

class JSONRecordWriterTest < Test::Unit::TestCase
  include JSON

  def setup
    @fragment = JSON::Fragment.new(
      %({"n": 9007199254740993123.0100, "s": "仓", "a": [[1]]}),
      source: "archived-v1",
    )
    @options = { validate_fragments: true, max_nesting: 4, ascii_only: true }
  end

  def test_writes_complete_records_and_keeps_existing_records
    io = StringIO.new
    io.write(%({"preexisting":true}\n))

    writer = JSON::RecordWriter.new(io, checksum: true, **@options)
    first = writer.write({ "id" => 1, "payload" => @fragment })
    second = writer.write({ "id" => 2, "payload" => @fragment })

    lines = io.string.lines
    assert_equal 3, lines.size
    assert_equal %({"preexisting":true}), lines[0].chomp
    assert_match(/\A\{"id":1,/, lines[1])
    assert_equal first.offset + first.bytes, second.offset
    assert_equal first.bytes + second.bytes, io.string.bytesize - %({"preexisting":true}\n).bytesize

    first_json = lines[1]
    assert_equal Digest::SHA256.hexdigest(first_json), first.digest
    assert_equal "仓", JSON.parse(first_json)["payload"]["s"]
    assert_include first_json, "9007199254740993123.0100"
    assert_equal true, first_json.ascii_only?
  end

  def test_rejected_record_leaves_no_bytes_after_record_start
    io = StringIO.new
    writer = JSON::RecordWriter.new(io, **@options)

    writer.write({ "id" => 1, "payload" => @fragment })
    size = io.string.bytesize
    offset = size

    deep = { "id" => 2, "payload" => { "deep" => { "deeper" => @fragment } } }
    error = assert_raise(JSON::FragmentNestingError) { writer.write(deep) }
    assert_equal "$.payload.deep.deeper", error.json_path
    assert_equal size, io.string.bytesize

    duplicate = { "id" => 3, "tail" => JSON::Fragment.new("1 2", source: "dup-at-end") }
    error = assert_raise(JSON::FragmentError) { writer.write(duplicate) }
    assert_equal :multiple_roots, error.reason
    assert_equal 2, error.byte_offset
    assert_equal size, io.string.bytesize

    writer.write({ "id" => 4, "payload" => @fragment })
    assert_equal 2, io.string.lines.size
    assert_equal offset + io.string.lines.last.bytesize, io.string.bytesize
    assert_equal "$.tail", error.json_path
  end

  def test_record_is_checked_before_any_byte_is_written
    io = RecordingIO.new
    writer = JSON::RecordWriter.new(io, **@options)

    assert_raise(JSON::FragmentError) do
      writer.write({ "tail" => JSON::Fragment.new("null 1") })
    end
    assert_equal [], io.chunks
  end

  def test_checked_version_is_the_version_written
    io = StringIO.new
    writer = JSON::RecordWriter.new(io, **@options, checksum: true)
    writer.write({ "payload" => @fragment })

    expected = io.string.dup
    @fragment.json = %({"n": 1})

    assert_equal expected, io.string
    assert_include expected, "9007199254740993123.0100"
  end

  def test_writes_in_chunks_without_buffering_whole_record
    fragment_body = "[" + (["1"] * 100_000).join(",") + "]"
    fragment = JSON::Fragment.new(fragment_body)
    io = CountingIO.new

    writer = JSON::RecordWriter.new(io, validate_fragments: true, chunk_size: 1024)
    receipt = writer.write({ "payload" => fragment })

    assert_operator io.chunks.size, :>, 1
    assert_equal receipt.bytes, io.bytes
    assert_include io.data, fragment_body
  end

  def test_separator_may_be_disabled
    io = StringIO.new
    writer = JSON::RecordWriter.new(io, separator: nil, validate_fragments: true)
    writer.write({ "a" => 1 })
    writer.write({ "b" => 2 })
    assert_equal '{"a":1}{"b":2}', io.string
  end

  def test_short_write_rolls_back_if_output_supports_truncate
    io = ShortWriteIO.new
    writer = JSON::RecordWriter.new(io, validate_fragments: true)
    assert_raise(IOError) { writer.write({ "a" => 1 }) }
    assert_equal 0, io.string.bytesize
  end

  class RecordingIO
    attr_reader :chunks

    def initialize
      @chunks = []
    end

    def write(chunk)
      @chunks << chunk
      chunk.bytesize
    end
  end

  class CountingIO
    attr_reader :chunks
    attr_reader :bytes
    attr_reader :data

    def initialize
      @chunks = []
      @bytes = 0
      @data = +""
    end

    def write(chunk)
      @chunks << chunk
      @bytes += chunk.bytesize
      @data << chunk
      chunk.bytesize
    end
  end

  class ShortWriteIO
    attr_reader :string

    def initialize
      @string = +""
    end

    def write(chunk)
      @string << chunk
      chunk.bytesize / 2
    end

    def flush; end

    def truncate(length)
      @string = @string.byteslice(0, length)
    end

    def pos
      0
    end
  end
end
