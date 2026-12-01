# frozen_string_literal: false
require 'test/unit'
require 'resolv'

# Offline byte-level re-lookup (NameTrace) for decoded DNS names.
#
# The fixture is one ordinary compressed response built from raw octets:
#
#   header      qd=1 an=2 ns=1 ar=0
#   Q0          a.inventory.invalid            (all labels written literally)
#   AN0 CNAME   owner: b + ptr -> Q0 inventory suffix   (b.inventory.invalid)
#               rdata: ptr -> AN0's own b label         (body also references b)
#   AN1 unknown type 60000
#               owner: c + ptr -> AN0's b label         (c.b.inventory.invalid)
#               rdata: raw bytes holding the same pointer-like octets as P1
#                      (kept as Generic data, never indexed as a name)
#   NS0 SOA     owner: soa.example
#               mname: inventory.invalid       (a second, uncompressed copy of
#                      the Q0 suffix characters with its own byte ranges)
#               rname: admin.inventory.invalid
#
# Offsets below are the real original-message offsets; the builder records
# every mark so the expectations stay tied to the bytes actually written.
class TestResolvDNSNameTrace < Test::Unit::TestCase
  Message = Resolv::DNS::Message
  NameTrace = Message::NameTrace

  class WireBuilder
    attr_reader :buf, :marks

    def initialize
      @buf = +''
      @marks = {}
    end

    def bytes(value)
      @buf << value.b
      self
    end

    def u16(value)
      @buf << [value].pack('n')
      self
    end

    def u32(value)
      @buf << [value].pack('N')
      self
    end

    # Writes a length-prefixed label and records the offset of its length
    # octet under +mark+. Returns [label_start, label_end).
    def label(text, mark = nil)
      start_offset = @buf.bytesize
      @marks[mark] = start_offset if mark
      @buf << [text.bytesize].pack('C') << text.b
      [start_offset, @buf.bytesize]
    end

    # Writes a compression pointer to the label marked +mark+. Returns
    # [pointer_offset, target_offset).
    def pointer(mark)
      pointer_offset = @buf.bytesize
      target = @marks.fetch(mark)
      @buf << [0xc000 | target].pack('n')
      [pointer_offset, target]
    end

    def root
      @buf << "\0"
      self
    end

    def rr_fixed(type, klass, ttl, rdlength)
      u16(type).u16(klass).u32(ttl).u16(rdlength)
    end
  end

  def build_scenario
    wire = WireBuilder.new

    wire.u16(0x1234).u16(0x8180).u16(1).u16(2).u16(1).u16(0)

    # Q0: a.inventory.invalid, written verbatim.
    wire.label('a', :q_a)
    wire.label('inventory', :q_inventory)
    wire.label('invalid', :q_invalid)
    q_root = wire.buf.bytesize
    wire.root
    wire.u16(1).u16(1) # QTYPE=A, QCLASS=IN

    # AN0: CNAME whose owner is b followed by a pointer to Q0's inventory.
    r1_b = wire.label('b', :r1_b)
    r1_pointer = wire.pointer(:q_inventory)
    wire.rr_fixed(5, 1, 300, 2) # CNAME / IN / TTL / RDLENGTH
    # The CNAME body is a name consisting of one pointer straight at AN0's b.
    r1_rdata_pointer = wire.pointer(:r1_b)

    # AN1: unknown type whose owner is c followed by a pointer to AN0's b.
    r2_c = wire.label('c', :r2_c)
    r2_pointer = wire.pointer(:r1_b)
    trap = [0xc0, wire.marks[:q_inventory]].pack('C2') + "\x00\x01\x02".b
    wire.rr_fixed(60000, 1, 300, trap.bytesize)
    r2_rdata_start = wire.buf.bytesize
    wire.bytes(trap)

    # NS0: SOA with an uncompressed inventory.invalid as mname.
    wire.label('soa')
    wire.label('example')
    wire.root
    wire.u16(6).u16(1).u32(300) # SOA / IN / TTL
    soa_rdlength_pos = wire.buf.bytesize
    wire.u16(0) # patched after the rdata is written
    soa_rdata_start = wire.buf.bytesize
    m_inventory = wire.label('inventory', :m_inventory)
    m_invalid = wire.label('invalid', :m_invalid)
    m_root = wire.buf.bytesize
    wire.root
    r_admin = wire.label('admin')
    r_inventory = wire.label('inventory', :r_inventory)
    r_invalid = wire.label('invalid', :r_invalid)
    r_root = wire.buf.bytesize
    wire.root
    wire.u32(2026120201).u32(7200).u32(3600).u32(1209600).u32(86400)
    soa_rdata_end = wire.buf.bytesize
    wire.buf[soa_rdlength_pos, 2] =
      [soa_rdata_end - soa_rdata_start].pack('n')

    {
      bytes: wire.buf,
      marks: wire.marks,
      trap: trap,
      offsets: {
        q_root: q_root,
        r1_b: r1_b,
        r1_pointer: r1_pointer,
        r1_rdata_pointer: r1_rdata_pointer,
        r2_c: r2_c,
        r2_pointer: r2_pointer,
        r2_rdata_start: r2_rdata_start,
        m_inventory: m_inventory,
        m_invalid: m_invalid,
        m_root: m_root,
        r_admin: r_admin,
        r_inventory: r_inventory,
        r_invalid: r_invalid,
        r_root: r_root,
        total: wire.buf.bytesize,
      },
    }
  end

  def decode_trace(scenario, **kwargs)
    Message.decode(scenario[:bytes], **kwargs)
  end

  def test_fixture_bytes_are_the_expected_raw_message
    s = build_scenario
    o = s[:offsets]
    m = s[:marks]

    # Hand-checked anchor offsets for the headline evidence.
    assert_equal 12, m[:q_a]
    assert_equal 14, m[:q_inventory]
    assert_equal 24, m[:q_invalid]
    assert_equal 32, o[:q_root]
    assert_equal [37, 39], o[:r1_b]
    assert_equal [39, 14], o[:r1_pointer]
    assert_equal [51, 37], o[:r1_rdata_pointer]
    assert_equal [53, 55], o[:r2_c]
    assert_equal [55, 37], o[:r2_pointer]
    assert_equal 67, o[:r2_rdata_start]
    assert_equal [95, 105], o[:m_inventory]
    assert_equal [120, 130], o[:r_inventory]
    assert_equal 159, o[:total]

    # The trap really carries the same two pointer-like octets as P1.
    assert_equal "\xc0\x0e\x00\x01\x02".b, s[:trap]
    assert_equal [0xc0, 14], s[:trap].byteslice(0, 2).bytes
    assert_equal "\xc0\x0e".b, s[:bytes].byteslice(39, 2)
    assert_equal "\xc0\x0e".b, s[:bytes].byteslice(67, 2)
  end

  def test_decoded_message_values_are_unchanged_and_usable
    s = build_scenario
    traced = decode_trace(s, trace: true)
    plain = Message.decode(s[:bytes])

    assert_equal 'a.inventory.invalid', traced.question.first[0].to_s
    assert_equal Resolv::DNS::Resource::IN::A, traced.question.first[1]

    an0_name, an0_ttl, an0 = traced.answer[0]
    an1_name, an1_ttl, an1 = traced.answer[1]
    ns0_name, ns0_ttl, ns0 = traced.authority[0]

    assert_equal 300, an0_ttl
    assert_equal 'b.inventory.invalid', an0_name.to_s
    assert_kind_of Resolv::DNS::Resource::IN::CNAME, an0
    assert_equal 'b.inventory.invalid', an0.name.to_s
    assert_equal 300, an0.ttl

    assert_equal 300, an1_ttl
    assert_equal 'c.b.inventory.invalid', an1_name.to_s
    assert_equal 60000, an1.class::TypeValue
    assert_kind_of Resolv::DNS::Resource::Generic, an1
    assert_equal s[:trap], an1.data,
      'unknown-type rdata stays ordinary raw data'

    assert_equal 300, ns0_ttl
    assert_equal 'soa.example', ns0_name.to_s
    assert_kind_of Resolv::DNS::Resource::IN::SOA, ns0
    assert_equal 'inventory.invalid', ns0.mname.to_s
    assert_equal 'admin.inventory.invalid', ns0.rname.to_s
    assert_equal 2026120201, ns0.serial
    assert_equal 7200, ns0.refresh
    assert_equal 3600, ns0.retry
    assert_equal 1209600, ns0.expire
    assert_equal 86400, ns0.minimum

    # Tracing is observational: the decoded message compares equal to the
    # ordinary decode and the native objects keep working.
    assert_equal plain, traced
    assert_nil plain.name_trace
    assert_nil plain.trace
    assert_equal traced, Message.decode(traced.encode)
  end

  def test_trace_is_opt_in_and_available_under_several_entry_styles
    s = build_scenario
    assert_nil Message.decode(s[:bytes]).name_trace
    assert_not_nil Message.decode(s[:bytes], true).name_trace
    assert_not_nil Message.decode(s[:bytes], trace: true).name_trace
    assert_not_nil Message.decode(s[:bytes], provenance: true).name_trace
    assert_not_nil Message.decode(s[:bytes], evidence: true).name_trace
    assert_not_nil Message.decode(s[:bytes], track: true).name_trace
    assert_not_nil Message.decode(s[:bytes], { trace: true }).name_trace

    traced = Message.decode(s[:bytes], trace: true)
    assert_same traced.name_trace, traced.trace
    assert_same traced.name_trace, traced.provenance
    assert_same traced.name_trace, traced.evidence
  end

  def test_occurrences_follow_actual_field_order
    s = build_scenario
    trace = decode_trace(s, trace: true).name_trace

    assert_equal 7, trace.occurrences.size
    assert_equal [
      [:question, 0, :name],
      [:answer, 0, :owner],
      [:answer, 0, :rdata, :name],
      [:answer, 1, :owner],
      [:authority, 0, :owner],
      [:authority, 0, :rdata, :mname],
      [:authority, 0, :rdata, :rname],
    ], trace.occurrences.map(&:path)

    assert_equal 'a.inventory.invalid', trace.occurrences[0].name.to_s
    assert_equal 'b.inventory.invalid', trace.occurrences[1].name.to_s
    assert_equal 'b.inventory.invalid', trace.occurrences[2].name.to_s
    assert_equal 'c.b.inventory.invalid', trace.occurrences[3].name.to_s
    assert_equal 'soa.example', trace.occurrences[4].name.to_s
    assert_equal 'inventory.invalid', trace.occurrences[5].name.to_s
    assert_equal 'admin.inventory.invalid', trace.occurrences[6].name.to_s
  end

  def test_c_record_trace_reports_self_label_other_b_suffixes_and_both_pointers
    s = build_scenario
    trace = decode_trace(s, trace: true).name_trace
    c_record = trace.occurrence([:answer, 1, :owner])

    assert_equal 'c.b.inventory.invalid', c_record.name.to_s
    assert_equal ['c', 'b', 'inventory', 'invalid'],
      c_record.labels.map(&:text)
    assert_equal [[53, 55], [37, 39], [14, 24], [24, 32]],
      c_record.label_ranges.map(&:to_a)

    c_label, b_label, inventory_label, invalid_label = c_record.labels
    assert_equal [53, 55], c_label.range.to_a
    assert c_label.literal?
    assert_nil c_label.via_pointer

    assert_equal 'b', b_label.text
    assert_equal [37, 39], b_label.range.to_a
    assert b_label.compressed?
    assert_equal 55, b_label.via_pointer

    assert_equal 'inventory', inventory_label.text
    assert_equal [14, 24], inventory_label.range.to_a
    assert inventory_label.compressed?
    assert_equal 39, inventory_label.via_pointer

    assert_equal 'invalid', invalid_label.text
    assert_equal [24, 32], invalid_label.range.to_a
    assert_equal 32, c_record.root_offset

    # The two jumps are reported at the pointers' real original offsets:
    # P2 is inline in the c record (@55); P1 physically lives in AN0's owner
    # (@39) even though the c chain traverses it.
    assert_equal 2, c_record.pointers.size
    p2, p1 = c_record.pointers
    assert_equal [55, 57], p2.range.to_a
    assert_equal 55, p2.offset
    assert_equal 37, p2.target
    assert_equal 0xc025, p2.value

    assert_equal [39, 41], p1.range.to_a
    assert_equal 39, p1.offset
    assert_equal 14, p1.target
    assert_equal 0xc00e, p1.value

    # The parser's resume position after the c name is right after P2, where
    # AN1's type/klass/ttl/rdlength fields begin; the body never bleeds into
    # the next record.
    assert_equal 53, c_record.start_offset
    assert_equal 57, c_record.next_offset
    assert_equal [60000, 1, 300].pack('nnN'),
      s[:bytes].byteslice(c_record.next_offset, 8)
    assert_equal "\x00\x05".b, s[:bytes].byteslice(65, 2) # RDLENGTH = 5
    assert_equal 67, s[:offsets][:r2_rdata_start]
    # The five trap octets end exactly where the SOA owner begins; the unknown
    # body's bytes never run into the next record.
    assert_equal 72, s[:offsets][:r2_rdata_start] + s[:trap].bytesize
    assert_equal 3, s[:bytes].getbyte(72) # SOA owner's first label length
  end

  def test_owner_and_cname_body_evidence
    s = build_scenario
    trace = decode_trace(s, trace: true).name_trace

    owner = trace.occurrence([:answer, 0, :owner])
    assert_equal 'b.inventory.invalid', owner.name.to_s
    assert_equal [[37, 39], [14, 24], [24, 32]], owner.label_ranges.map(&:to_a)
    assert_equal [[39, 41]], owner.pointer_ranges.map(&:to_a)
    assert_equal 41, owner.next_offset # AN0 fixed fields start right after P1
    assert_equal [5, 1, 300].pack('nnN'), s[:bytes].byteslice(41, 8)

    cname_body = trace.occurrence([:answer, 0, :rdata, :name])
    assert_equal 'b.inventory.invalid', cname_body.name.to_s
    assert_equal [[37, 39], [14, 24], [24, 32]], cname_body.label_ranges.map(&:to_a)
    assert_equal [[51, 53], [39, 41]], cname_body.pointer_ranges.map(&:to_a)
    assert_equal [51, 37], [cname_body.pointers[0].offset, cname_body.pointers[0].target]
    assert_equal [39, 14], [cname_body.pointers[1].offset, cname_body.pointers[1].target]
    assert_equal 53, cname_body.next_offset # exactly the CNAME rdata end / AN1 start
  end

  def test_field_path_and_position_field_lookup
    s = build_scenario
    trace = decode_trace(s, trace: true).name_trace

    q = trace.occurrence([:question, 0, :name])
    assert_equal [[12, 14], [14, 24], [24, 32]], q.label_ranges.map(&:to_a)
    assert_equal 33, q.next_offset # QTYPE starts after the root zero @32
    assert_equal [1, 1].pack('nn'), s[:bytes].byteslice(33, 4)

    mname = trace.find(section: :authority, index: 0, field: :mname)
    assert_equal [:authority, 0, :rdata, :mname], mname.path
    assert_equal 'inventory.invalid', mname.name.to_s
    assert_equal [[95, 105], [105, 113]], mname.label_ranges.map(&:to_a)
    assert_equal 114, mname.next_offset # RNAME starts immediately after mname root

    rname = trace.find(section: :authority, index: 0, field: :rname)
    assert_equal 'admin.inventory.invalid', rname.name.to_s
    assert_equal [[114, 120], [120, 130], [130, 138]], rname.label_ranges.map(&:to_a)
    assert_equal 139, rname.next_offset # SOA serial starts after rname root

    assert_nil trace.occurrence([:answer, 1, :rdata])
    assert_nil trace.find(section: :answer, index: 1, field: :rdata_name)
  end

  def test_reverse_lookup_from_b_label_finds_all_real_references
    s = build_scenario
    trace = decode_trace(s, trace: true).name_trace

    expected = [
      [:answer, 0, :owner],
      [:answer, 0, :rdata, :name],
      [:answer, 1, :owner],
    ]
    assert_equal expected, trace.referencing([37, 39]).map(&:path)
    assert_equal expected, trace.references(NameTrace::ByteRange.new(37, 39)).map(&:path)
    assert_equal expected, trace.reverse_lookup(37).map(&:path)
    assert_equal expected, trace.referencing(38).map(&:path) # octet inside b
    assert_equal expected, trace.referencing(37...39).map(&:path) # Ruby range
  end

  def test_reverse_lookup_from_question_suffix_follows_compression_chains
    s = build_scenario
    trace = decode_trace(s, trace: true).name_trace

    inventory_refs = [
      [:question, 0, :name],
      [:answer, 0, :owner],
      [:answer, 0, :rdata, :name],
      [:answer, 1, :owner],
    ]
    assert_equal inventory_refs, trace.referencing([14, 24]).map(&:path)

    invalid_refs = [
      [:question, 0, :name],
      [:answer, 0, :owner],
      [:answer, 0, :rdata, :name],
      [:answer, 1, :owner],
    ]
    assert_equal invalid_refs, trace.referencing([24, 32]).map(&:path)

    # The self-written c label is referenced by exactly its own field.
    assert_equal [[:answer, 1, :owner]],
      trace.referencing([53, 55]).map(&:path)
    assert_equal [[:question, 0, :name]],
      trace.referencing([12, 14]).map(&:path)
  end

  def test_identical_suffix_text_keeps_own_bytes_and_reverse_identity
    s = build_scenario
    trace = decode_trace(s, trace: true).name_trace

    # The uncompressed SOA mname copy of "inventory" has its own range @95.
    assert_equal [[:authority, 0, :rdata, :mname]],
      trace.referencing([95, 105]).map(&:path)
    assert_equal 'inventory', trace.referencing([95, 105]).first.labels.find {
      |l| l.offset == 95
    }.text

    # The SOA rname's inline inventory is a third, distinct range @120.
    assert_equal [[:authority, 0, :rdata, :rname]],
      trace.referencing([120, 130]).map(&:path)

    # None of the compression-chain fields mention the literal SOA copies,
    # and the SOA fields never alias the question's offsets.
    q_inventory = trace.occurrence([:question, 0, :name]).labels[1].range
    m_inventory = trace.find(section: :authority, index: 0, field: :mname).labels[0].range
    assert_not_equal q_inventory.to_a, m_inventory.to_a
    assert_equal [14, 24], q_inventory.to_a
    assert_equal [95, 105], m_inventory.to_a
  end

  def test_pointer_like_bytes_in_unknown_rdata_are_not_names
    s = build_scenario
    trace = decode_trace(s, trace: true).name_trace

    # No occurrence is attached to the unknown RR's rdata field.
    assert_empty trace.occurrences.select {|o| o.path[0] == :answer && o.path[1] == 1 && o.path[2] == :rdata }

    # The trap's pointer-shaped span @67..69 is not any recorded label range,
    # and no reverse lookup on the pointed-at question suffix pulls in AN1's
    # opaque body as a field.
    all_label_keys = trace.occurrences.flat_map {|o| o.label_ranges.map(&:to_a) }
    refute_includes all_label_keys, [67, 69]
    an1_paths = trace.referencing([14, 24]).map(&:path)
    refute_includes an1_paths, [:answer, 1, :rdata]

    # The unknown resource still exposes the exact raw bytes via the native
    # decoded Message.
    _, _, generic = Message.decode(s[:bytes]).answer[1]
    assert_equal 60000, generic.class::TypeValue
    assert_equal "\xc0\x0e\x00\x01\x02".b, generic.data
  end

  def test_ptr_rdata_body_name_is_traced_with_field_name
    # A minimal well-formed PTR response: question q.example IN PTR plus one
    # PTR answer whose rdata is host.q.example written literally.
    wire = WireBuilder.new
    wire.u16(0x4242).u16(0x8180).u16(1).u16(1).u16(0).u16(0)
    wire.label('q')
    wire.label('example')
    wire.root
    wire.u16(12).u16(1) # QTYPE=PTR, QCLASS=IN

    wire.label('q')
    wire.label('example')
    wire.root
    wire.rr_fixed(12, 1, 60, 0) # RDLENGTH patched below
    rdlen_pos = wire.buf.bytesize - 2
    rdata_start = wire.buf.bytesize
    wire.label('host')
    wire.label('q')
    wire.label('example')
    wire.root
    rdata_end = wire.buf.bytesize
    wire.buf[rdlen_pos, 2] = [rdata_end - rdata_start].pack('n')

    message = Message.decode(wire.buf, trace: true)
    ptr = message.answer.first[2]
    assert_kind_of Resolv::DNS::Resource::IN::PTR, ptr
    assert_equal 'host.q.example', ptr.name.to_s

    trace = message.name_trace
    assert_equal [
      [:question, 0, :name],
      [:answer, 0, :owner],
      [:answer, 0, :rdata, :name],
    ], trace.occurrences.map(&:path)

    body = trace.occurrence([:answer, 0, :rdata, :name])
    assert_equal 'host.q.example', body.name.to_s
    assert_equal ['host', 'q', 'example'], body.labels.map(&:text)
    assert_equal [[rdata_start, rdata_start + 5],
                  [rdata_start + 5, rdata_start + 7],
                  [rdata_start + 7, rdata_start + 15]],
      body.label_ranges.map(&:to_a)
    assert_equal rdata_end, body.next_offset
  end

  def test_tracing_does_not_change_compression_error_behavior
    # The hardened pointer-chain limit must still fire with tracing enabled.
    hops = 130
    header = [0, 0, 0, 2, 0, 0].pack('n6')
    carrier = "\x00" + [60000, 1, 0].pack('nnN')
    chain = +"\x00"
    prev = 23
    hops.times { |j| chain << [0xc000 | prev].pack('n'); prev = 24 + 2 * j }
    carrier << [chain.bytesize].pack('n') << chain
    top = 24 + 2 * (hops - 1)
    victim = [0xc000 | top].pack('n') + [60000, 1, 0, 0].pack('nnNn')
    broken = header + carrier + victim

    assert_raise_with_message(Resolv::DNS::DecodeError, /too many compression pointers/) do
      Message.decode(broken)
    end
    assert_raise_with_message(Resolv::DNS::DecodeError, /too many compression pointers/) do
      Message.decode(broken, trace: true)
    end
  end
end
