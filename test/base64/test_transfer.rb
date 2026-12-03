# coding: US-ASCII
# frozen_string_literal: true
require "test/unit"
require "base64"
require "base64/transfer"
require "digest"
require "securerandom"
require "stringio"
require "tempfile"

class TestBase64Transfer < Test::Unit::TestCase
  ENTRY = "manifest-7"

  def plaintext(length)
    Array.new(length) { |i| ((i * 37) + 11) & 0xFF }.pack("C*")
  end

  # Builds positive chunk sizes whose boundaries include the given forced
  # cuts, a cut one character before the end, and cuts inside quartets.
  def chunk_sizes(length, seed:, forced: [])
    random = Random.new(seed)
    cuts = [0]
    cuts.concat(forced.select { |point| point > 0 && point < length })
    cuts << length - 1 if length > 1
    position = 0
    while position < length
      position += random.rand(1..13)
      cuts << position if position < length
    end
    cuts << length
    sizes = cuts.uniq.sort.each_cons(2).map { |from, to| to - from }
    cumulative = 0
    inside_quartet = sizes[0...-1].any? do |size|
      cumulative += size
      cumulative % 4 != 0
    end
    assert(inside_quartet || length < 4, "seed #{seed} should cut inside a quartet")
    assert_equal(length, sizes.sum)
    sizes
  end

  def feed(receiver, source, sizes)
    position = 0
    sizes.each do |size|
      receiver.push(source.byteslice(position, size))
      position += size
    end
    position
  end

  def random_sizes(length, random)
    return [] if length.zero?

    sizes = []
    remaining = length
    while remaining.positive?
      size = [remaining, random.rand(1..25)].min
      sizes << size
      remaining -= size
    end
    sizes
  end

  def run_transfer(mode, source, sizes, **options)
    receiver = Base64::Transfer::Receiver.new(mode: mode, entry: ENTRY, **options)
    feed(receiver, source, sizes)
    receiver.finish
  end

  def assert_matches_one_shot(committed, original)
    assert_equal(Base64.encode64(original), committed.read)
    assert_equal(Digest::SHA256.hexdigest(original), committed.digest_hex)
    assert_equal(Base64.encode64(original).bytesize, committed.bytesize)
  end

  def test_urlsafe_unpadded_repack_with_cut_inside_quartet_before_last_char_and_at_line
    original = plaintext(120)
    source = Base64.urlsafe_encode64(original, padding: false)
    assert_operator(source.length, :>, 60)
    expected = Base64.encode64(original)

    [1, 2, 3].each do |seed|
      sizes = chunk_sizes(source.length, seed: seed, forced: [60, 120])
      committed = run_transfer(Base64::Transfer::URLSAFE_UNPADDED, source, sizes)
      assert_equal(ENTRY, committed.entry)
      assert_equal(expected, committed.read)
      assert_equal(Digest::SHA256.hexdigest(original), committed.digest_hex)
      assert_equal(source.length, committed.source_offset)
    end

    assert_equal(expected, run_transfer(Base64::Transfer::URLSAFE_UNPADDED, source, [source.length]).read)
    assert_equal(expected, run_transfer(Base64::Transfer::URLSAFE_UNPADDED, source, [1] * source.length).read)
  end

  def test_strict_repack_with_padding_and_same_cut_conditions
    original = plaintext(121)
    source = Base64.strict_encode64(original)
    assert(source.end_with?("="))
    assert_operator(source.length, :>, 60)
    expected = Base64.encode64(original)

    [4, 5, 6].each do |seed|
      sizes = chunk_sizes(source.length, seed: seed, forced: [60, 120])
      committed = run_transfer(Base64::Transfer::STRICT, source, sizes)
      assert_equal(expected, committed.read)
      assert_equal(Digest::SHA256.hexdigest(original), committed.digest_hex)
    end

    assert_equal(expected, run_transfer(Base64::Transfer::STRICT, source, [source.length]).read)
    assert_equal(expected, run_transfer(Base64::Transfer::STRICT, source, [1] * source.length).read)
  end

  def test_valid_unpadded_tails_of_two_and_three_characters
    two_char_tail = plaintext(49)
    source = Base64.urlsafe_encode64(two_char_tail, padding: false)
    assert_equal(2, source.length % 4)
    assert_matches_one_shot(
      run_transfer(Base64::Transfer::URLSAFE_UNPADDED, source, chunk_sizes(source.length, seed: 7)),
      two_char_tail
    )

    three_char_tail = plaintext(50)
    source = Base64.urlsafe_encode64(three_char_tail, padding: false)
    assert_equal(3, source.length % 4)
    assert_matches_one_shot(
      run_transfer(Base64::Transfer::URLSAFE_UNPADDED, source, chunk_sizes(source.length, seed: 8)),
      three_char_tail
    )
  end

  def test_empty_input
    committed = run_transfer(Base64::Transfer::URLSAFE_UNPADDED, "", [])
    assert_equal("", committed.read)
    assert_equal(Digest::SHA256.hexdigest(""), committed.digest_hex)
    assert_equal(0, committed.bytesize)
  end

  def test_randomized_inputs_and_chunkings_match_one_shot_in_both_modes
    random = Random.new(2026)
    40.times do
      length = random.rand(0..500)
      original = Array.new(length) { random.rand(0..255) }.pack("C*")
      expected = Base64.encode64(original)

      [
        [Base64::Transfer::URLSAFE_UNPADDED, Base64.urlsafe_encode64(original, padding: false)],
        [Base64::Transfer::STRICT, Base64.strict_encode64(original)]
      ].each do |mode, source|
        3.times do
          sizes = random_sizes(source.length, random)
          committed = run_transfer(mode, source, sizes)
          assert_equal(expected, committed.read)
          assert_equal(Digest::SHA256.hexdigest(original), committed.digest_hex)
          assert_equal(source.length, committed.source_offset)
        end
      end
    end
  end

  def test_randomized_corruption_reports_first_bad_supplied_offset_regardless_of_chunking
    random = Random.new(99)
    original = Array.new(220) { |i| (i * 7 + 3) & 0xFF }.pack("C*")
    source = Base64.urlsafe_encode64(original, padding: false)
    bad_offset = random.rand(0...source.length)
    corrupted = source.dup
    corrupted.setbyte(bad_offset, "+".ord)

    offsets = Array.new(4) do
      receiver = Base64::Transfer::Receiver.new(mode: Base64::Transfer::URLSAFE_UNPADDED, entry: ENTRY)
      error = assert_raise(Base64::Transfer::InvalidInput) do
        feed(receiver, corrupted, random_sizes(corrupted.length, random))
        receiver.finish
      end
      error.offset
    end
    assert_equal([bad_offset] * 4, offsets)
  end

  def test_urlsafe_order_forbids_standard_alphabet_padding_and_whitespace
    original = plaintext(60)
    base = Base64.urlsafe_encode64(original, padding: false)
    replacements = {
      "+" => 7,
      "/" => 13,
      "=" => 19,
      " " => 23,
      "\n" => 29,
      "\t" => 31,
      "\r" => 37,
      "*" => 41
    }
    replacements.each do |character, offset|
      corrupted = base.dup
      corrupted.setbyte(offset, character.ord)
      receiver = Base64::Transfer::Receiver.new(mode: Base64::Transfer::URLSAFE_UNPADDED, entry: ENTRY)
      error = assert_raise(Base64::Transfer::InvalidInput) { feed(receiver, corrupted, [corrupted.length]) }
      assert_equal(offset, error.offset)
      assert_equal(ENTRY, error.entry)
      assert_equal(:staging, receiver.state)
    end
  end

  def test_strict_mode_rejects_unpadded_tail_with_group_start_offset
    source = Base64.strict_encode64(plaintext(48)) + "A"
    receiver = Base64::Transfer::Receiver.new(mode: Base64::Transfer::STRICT, entry: ENTRY)
    feed(receiver, source, [30, source.length - 30])
    error = assert_raise(Base64::Transfer::InvalidInput) { receiver.finish }
    assert_equal(64, error.offset)
    assert_equal(ENTRY, error.entry)
  end

  def test_strict_mode_rejects_padding_before_final_quartet
    source = "AA==QQ=="
    receiver = Base64::Transfer::Receiver.new(mode: Base64::Transfer::STRICT, entry: ENTRY)
    error = assert_raise(Base64::Transfer::InvalidInput) { feed(receiver, source, [source.length]) }
    assert_equal(4, error.offset)
  end

  def test_strict_mode_rejects_newline_urlsafe_alphabet_and_bad_quartet
    {
      "YWJj\n" => 4,
      "QQ--" => 2,
      "AB==" => 0,
      "AAB=" => 0
    }.each do |source, offset|
      receiver = Base64::Transfer::Receiver.new(mode: Base64::Transfer::STRICT, entry: ENTRY)
      error = assert_raise(Base64::Transfer::InvalidInput) { feed(receiver, source, [source.length]) }
      assert_equal(offset, error.offset, source)
    end
  end

  def test_single_character_residual_keeps_prefix_staged_but_rejects_whole
    prefix = Base64.urlsafe_encode64(plaintext(48), padding: false)
    assert_equal(64, prefix.length)
    source = prefix + "A"

    [[5], [2, 3], [1] * 5].each do |sizes|
      receiver = Base64::Transfer::Receiver.new(mode: Base64::Transfer::URLSAFE_UNPADDED, entry: ENTRY)
      receiver.push(source.byteslice(0, 60))
      token = receiver.confirm!
      assert_equal(61, token.target_offset)
      assert_equal(60, token.source_offset)
      staged_before_error = receiver.target_offset

      rest = source.byteslice(60, source.length - 60)
      feed(receiver, rest, sizes)
      error = assert_raise(Base64::Transfer::InvalidInput) { receiver.finish }
      assert_equal(64, error.offset)
      assert_equal(ENTRY, error.entry)
      assert_equal(:staging, receiver.state)
      assert_equal(staged_before_error, receiver.target_offset)
      receiver.abort
      assert_equal(0, receiver.target_offset)
    end
  end

  def test_different_chunkings_yield_identical_artifact_or_identical_error_offset
    original = plaintext(333)
    source = Base64.urlsafe_encode64(original, padding: false)
    expected = Base64.encode64(original)
    chunkings = [
      [source.length],
      [1] * source.length,
      chunk_sizes(source.length, seed: 11, forced: [60]),
      chunk_sizes(source.length, seed: 12, forced: [120, 180])
    ]
    artifacts = chunkings.map do |sizes|
      committed = run_transfer(Base64::Transfer::URLSAFE_UNPADDED, source, sizes)
      [committed.read, committed.digest_hex]
    end
    assert_equal([[expected, Digest::SHA256.hexdigest(original)]] * chunkings.length, artifacts)

    broken = source + "Q"
    offsets = chunkings.map do |sizes|
      receiver = Base64::Transfer::Receiver.new(mode: Base64::Transfer::URLSAFE_UNPADDED, entry: ENTRY)
      feed(receiver, broken, sizes + [1])
      assert_raise(Base64::Transfer::InvalidInput) { receiver.finish }.offset
    end
    assert_equal([source.length] * chunkings.length, offsets)
  end

  def test_working_memory_does_not_grow_with_attachment_length
    Tempfile.create("transfer-staging") do |target|
      receiver = Base64::Transfer::Receiver.new(
        mode: Base64::Transfer::URLSAFE_UNPADDED,
        entry: ENTRY,
        target: target
      )
      source = Base64.urlsafe_encode64(plaintext(100_000), padding: false)
      position = 0
      chunks = 0
      observations = []
      while position < source.length
        size = 37
        receiver.push(source.byteslice(position, size))
        position += size
        chunks += 1
        if chunks % 100 == 0 || position >= source.length
          line_buffer = receiver.instance_variable_get(:@line_buf).bytesize
          carry = receiver.instance_variable_get(:@carry).bytesize
          observations << [line_buffer, carry]
        end
      end
      assert(observations.length > 1)
      assert(observations.all? { |line_buffer, carry| line_buffer <= 60 && carry < 4 })
      committed = receiver.finish
      target.rewind
      assert_equal(Base64.encode64(plaintext(100_000)), target.read)
      assert_equal(Digest::SHA256.hexdigest(plaintext(100_000)), committed.digest_hex)
    end
  end

  def test_abort_empties_staging_and_blocks_further_delivery
    receiver = Base64::Transfer::Receiver.new(mode: Base64::Transfer::URLSAFE_UNPADDED, entry: ENTRY)
    receiver.push(Base64.urlsafe_encode64(plaintext(80), padding: false))
    receiver.abort
    assert_equal(:aborted, receiver.state)
    assert_equal(0, receiver.target_offset)
    assert_raise(Base64::Transfer::Error) { receiver.push("QQ") }
  end

  def test_confirmation_credentials_cover_whole_lines_only
    original = plaintext(120)
    source = Base64.urlsafe_encode64(original, padding: false)
    receiver = Base64::Transfer::Receiver.new(mode: Base64::Transfer::URLSAFE_UNPADDED, entry: ENTRY)
    receiver.push(source.byteslice(0, 60))
    token = receiver.confirm!
    assert_equal(ENTRY, token.entry)
    assert_equal(61, token.target_offset)
    assert_equal(60, token.source_offset)
    assert_equal(token, receiver.resume_token)

    receiver.push(source.byteslice(60, 7))
    assert(!receiver.line_boundary?)
    assert_raise(Base64::Transfer::Error) { receiver.confirm! }
  end

  def test_resume_after_unconfirmed_partial_line_rebuilds_one_shot_artifact
    interrupted_resume(described_crash: :staged_unconfirmed)
  end

  def test_resume_after_confirmation_response_lost_rebuilds_one_shot_artifact
    interrupted_resume(described_crash: :confirmed_but_ack_lost)
  end

  def test_resume_rejects_foreign_and_tampered_credentials
    original = plaintext(120)
    source = Base64.urlsafe_encode64(original, padding: false)
    receiver = Base64::Transfer::Receiver.new(mode: Base64::Transfer::URLSAFE_UNPADDED, entry: ENTRY)
    receiver.push(source.byteslice(0, 60))
    token = receiver.confirm!

    foreign = Base64::Transfer::ResumeToken.new(
      entry: "other-entry",
      target_offset: token.target_offset,
      source_offset: token.source_offset,
      signature: token.signature
    )
    assert_raise(Base64::Transfer::Conflict) { receiver.resume(foreign) }

    tampered = Base64::Transfer::ResumeToken.new(
      entry: ENTRY,
      target_offset: token.target_offset,
      source_offset: token.source_offset,
      signature: token.signature.sub(/\A./, token.signature.start_with?("0") ? "1" : "0")
    )
    assert_raise(Base64::Transfer::InvalidInput) { receiver.resume(tampered) }

    mismatched = Base64::Transfer::ResumeToken.new(
      entry: ENTRY,
      target_offset: token.target_offset + 61,
      source_offset: token.source_offset,
      signature: "0" * 64
    )
    assert_raise(Base64::Transfer::Conflict) { receiver.resume(mismatched) }
  end

  def test_credentials_from_a_different_staging_entry_report_conflict
    shared_secret = SecureRandom.bytes(32)
    first = Base64::Transfer::Receiver.new(
      mode: Base64::Transfer::URLSAFE_UNPADDED, entry: ENTRY, secret: shared_secret
    )
    first.push(Base64.urlsafe_encode64(plaintext(45), padding: false))
    first_token = first.confirm!

    other = Base64::Transfer::Receiver.new(
      mode: Base64::Transfer::URLSAFE_UNPADDED, entry: "sibling-entry", secret: shared_secret
    )
    other.push(Base64.urlsafe_encode64(plaintext(45), padding: false))
    other_token = other.confirm!

    assert_raise(Base64::Transfer::Conflict) { first.resume(other_token) }
    assert_raise(Base64::Transfer::Conflict) { other.resume(first_token) }

    # Same entry name, secret and offsets, but a different confirmed prefix
    # cannot produce a signature that the receiver accepts.
    decoy = Base64::Transfer::Receiver.new(
      mode: Base64::Transfer::URLSAFE_UNPADDED, entry: ENTRY, secret: shared_secret
    )
    decoy.push("B" * 60)
    decoy_token = decoy.confirm!
    assert_equal(first_token.target_offset, decoy_token.target_offset)
    assert_raise(Base64::Transfer::InvalidInput) { first.resume(decoy_token) }
  end

  def test_confirmed_prefix_is_still_voided_when_tail_is_invalid
    original = plaintext(60)
    source = Base64.urlsafe_encode64(original, padding: false) + "A"
    receiver = Base64::Transfer::Receiver.new(mode: Base64::Transfer::URLSAFE_UNPADDED, entry: ENTRY)
    receiver.push(source.byteslice(0, 60))
    receiver.confirm!
    receiver.push(source.byteslice(60, source.length - 60))
    error = assert_raise(Base64::Transfer::InvalidInput) { receiver.finish }
    assert_equal(source.length - 1, error.offset)
    assert_equal(:staging, receiver.state)
    assert_raise(Base64::Transfer::Error) { receiver.confirm! }
  end

  def test_supplier_double_retransmits_only_unconfirmed_tail
    source = "A" * 125
    supplier = Base64::Transfer::Supplier.new(StringIO.new(source), entry: ENTRY)
    chunks = []
    chunks << supplier.send_chunk(60)
    assert(!supplier.eof?)
    supplier.confirm!(60)
    chunks << supplier.send_chunk(40)
    supplier.retransmit!
    assert_equal(60, supplier.delivered_offset)
    chunks << supplier.send_chunk(40)
    supplier.confirm!(100)
    chunks << supplier.send_chunk(40)
    assert(supplier.eof?)
    assert_equal(source, chunks.values_at(0, 2, 3).join)
    assert_equal(ENTRY, supplier.entry)
  end

  def test_existing_base64_interface_semantics_unchanged
    assert_equal("U2VuZCByZWluZm9yY2VtZW50cw==\n", Base64.encode64("Send reinforcements"))
    assert_equal("Send reinforcements", Base64.decode64("U2VuZCByZWluZm9yY2VtZW50cw==\n"))
    assert_raise(ArgumentError) { Base64.strict_decode64("A") }
  end

  private

  def interrupted_resume(described_crash:)
    original = plaintext(257)
    source = Base64.urlsafe_encode64(original, padding: false)
    expected = Base64.encode64(original)

    supplier = Base64::Transfer::Supplier.new(StringIO.new(source.dup.b), entry: ENTRY)
    receiver = Base64::Transfer::Receiver.new(mode: Base64::Transfer::URLSAFE_UNPADDED, entry: ENTRY)

    # First, confirm a complete line (60 supplied characters).
    receiver.push(supplier.send_chunk(60))
    first_token = receiver.confirm!
    supplier.confirm!(first_token.source_offset)
    assert_equal(60, first_token.source_offset)

    case described_crash
    when :staged_unconfirmed
      # A partial line is staged but not confirmed before the interruption.
      receiver.push(supplier.send_chunk(20))
      assert(!receiver.line_boundary?)
      supplier.retransmit!
      restart_offset = receiver.rollback!
      assert_equal(60, restart_offset)
      assert_equal(first_token.target_offset, receiver.target_offset)
    when :confirmed_but_ack_lost
      # Another whole line is confirmed by the receiver, but the response is
      # lost so the supplier still expects to resend from offset 60.
      receiver.push(supplier.send_chunk(60))
      second_token = receiver.confirm!
      supplier.retransmit!
      restart_offset = receiver.resume(second_token)
      supplier.confirm!(restart_offset)
      supplier.seek(restart_offset)
      assert_equal(120, restart_offset)
      assert_equal(second_token.target_offset, receiver.target_offset)
    end

    # Resume with a different block cutting than the first attempt.
    while supplier.delivered_offset < source.length
      chunk = supplier.send_chunk(23)
      break if chunk.empty?

      receiver.push(chunk)
    end
    assert(supplier.eof?)

    committed = receiver.finish
    assert_equal(expected, committed.read)
    assert_equal(Digest::SHA256.hexdigest(original), committed.digest_hex)
    assert_equal(source.length, committed.source_offset)
  end
end
