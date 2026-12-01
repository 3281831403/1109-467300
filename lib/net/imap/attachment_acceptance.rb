# frozen_string_literal: true

require "json"
require "digest/sha2"

# When loaded directly (without first requiring +net/imap+), make sure the
# Net::IMAP parser and fetch data classes are available.  When this file is
# loaded from the tail of +lib/net/imap.rb+, the guard skips the require.
require_relative "../imap" unless defined?(Net::IMAP::ResponseParser)

module Net
  class IMAP
    # = Single-attachment acceptance ledger for stored IMAP FETCH packets
    #
    # This module is the "single attachment acceptance entry point" that sits
    # next to Net::IMAP read results.  A mail attachment archive has stored a
    # batch of IMAP FETCH responses for one letter: some packets only carry a
    # BODY fragment of one MIME part (the transfer-encoded bytes, e.g.
    # Base64 with CRLF folding), while others fetch several segments of the
    # same part with +BINARY+ (the already decoded body).
    #
    # The ledger reconciles both kinds of evidence into one coverage record
    # keyed by **decoded offset**:
    #
    # * BODY segment offsets are octet offsets into the *folded Base64 raw
    #   bytes* of the part (<tt>BODY[2]\<3\></tt> counts the CRLF fold).
    # * BINARY segment offsets are octet offsets into the *decoded body*
    #   (<tt>BINARY[2]\<2\></tt>).
    # * Confirmed Base64 four-character group starts (anchors) tie raw group
    #   positions to decoded group starts.  A group cut across several BODY
    #   packets is stitched from the adjacent segment evidence: once all four
    #   characters of an anchored quantum have been observed (from any
    #   packets in the same source scope), the quantum is decoded.
    # * Bytes without evidence are never filled with zeroes.
    # * Every byte witness keeps its original response position (packet id,
    #   attribute key, segment offset, literal index and absolute offset), so
    #   an overlap conflict can be traced back to both responses.
    # * Evidence is combined only inside the four-coordinate source scope
    #   <tt>(mailbox, UIDVALIDITY, UID, part path)</tt>.  A packet that shares
    #   UID and part number but comes from another UIDVALIDITY is routed to a
    #   separate scope and can never fill the first letter's gaps.
    #
    # No network access is performed: packets are fed in as parsed
    # {Net::IMAP::FetchData} objects, raw FETCH response text (parsed by
    # {Net::IMAP::ResponseParser}), or plain batch hashes/JSON.
    #
    # == Quick start
    #
    #   ledger = Net::IMAP::AttachmentAcceptance::Ledger.new
    #   ledger.ingest_batch(JSON.parse(File.read("batch.json")))
    #   ledger.reports.each { |report| puts report.to_json }
    #
    # Or drive one attachment directly:
    #
    #   acceptor = Net::IMAP::AttachmentAcceptance::Acceptor.new(
    #     Net::IMAP::AttachmentAcceptance::Source.new(
    #       mailbox: "INBOX", uidvalidity: 17, uid: 42, part: "2"))
    #   acceptor.add_anchor(raw_offset: 0, decoded_offset: 0)
    #   acceptor.add_body_segment(packet_id: "p1", attribute: "BODY[2]<0>",
    #                             offset: 0, data: "QUJ")
    #   acceptor.add_body_segment(packet_id: "p2", attribute: "BODY[2]<3>",
    #                             offset: 3, data: "D\r\n")
    #   acceptor.add_binary_segment(packet_id: "p3", attribute: "BINARY[2]<2>",
    #                               offset: 2, data: "CDE")
    #   report = acceptor.report
    #   report.coverage(2).status   # => :verified (C from both sides)
    #   report.fragments.map(&:data)  # => ["AB", "DE"] once a conflicting
    #                                #    XDE packet is also ingested
    module AttachmentAcceptance
      FORMAT = "net-imap-attachment-acceptance/1"
      BATCH_FORMAT = "net-imap-attachment-batch/1"

      BASE64_ALPHABET =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
      BASE64_VALUE = BASE64_ALPHABET.chars.each_with_index.to_h.freeze

      # Raised for malformed acceptance input (unknown section keys, missing
      # identity coordinates, unreadable batch files, ...).
      class Error < StandardError; end

      # The four coordinates that uniquely identify one stored attachment
      # evidence scope.  Evidence is merged only when all four are equal.
      Source = Struct.new(:mailbox, :uidvalidity, :uid, :part, keyword_init: true) do
        # Hash key used by {Ledger}; every coordinate is normalized to a
        # comparable scalar.
        def key
          [mailbox.to_s, uidvalidity.to_i, uid.to_i, part.to_s]
        end

        def to_h
          { mailbox: mailbox, uidvalidity: uidvalidity, uid: uid, part: part }
        end

        def label
          "#{mailbox} / UIDVALIDITY=#{uidvalidity} / UID=#{uid} / part=#{part}"
        end
      end

      # A confirmed Base64 four-character quantum start on the folded raw
      # BODY.  +raw_offset+ is the octet offset of the first of the four
      # consecutive Base64 characters (fold bytes sit between quanta and are
      # not part of the window); +decoded_offset+ is the offset of the first
      # of the three decoded bytes produced by the quantum.
      Anchor = Struct.new(:raw_offset, :decoded_offset, :group, keyword_init: true)

      # The exact original position of one byte inside one stored response.
      #
      # * +kind+ is +:body+ (folded Base64 raw domain) or +:binary+ (decoded
      #   domain).
      # * +segment_offset+ is the offset carried by the section key
      #   (<tt><n></tt>, or 0 when absent).
      # * +index+ is the byte index inside the returned literal.
      # * +raw_offset+ is the absolute folded-BODY octet for BODY witnesses.
      # * +decoded_offset+ is the absolute decoded-body octet for BINARY
      #   witnesses (and for derived coverage records).
      Locator = Struct.new(
        :packet_id, :response_seq, :attribute, :kind,
        :segment_offset, :index, :raw_offset, :decoded_offset,
        :byte, :excerpt,
        keyword_init: true
      )

      # One piece of evidence for a decoded byte.  +sources+ are the real
      # response positions that support the value: a single BINARY byte
      # locator, or the four raw Base64 character locators of an assembled
      # BODY quantum.  +derivation+ is +nil+ for direct BINARY evidence and a
      # description hash for BODY-derived bytes.
      Evidence = Struct.new(:value, :sources, :derivation, keyword_init: true)

      # One candidate byte value at a conflicted decoded offset.
      Candidate = Struct.new(:value, :evidence, keyword_init: true)

      # Per-decoded-offset coverage entry.
      # +status+ is +:verified+ (all witnesses agree), +:conflict+ (multiple
      # distinct values) or +:missing+ (no evidence at all).
      ByteCoverage = Struct.new(
        :offset, :status, :value, :evidence, :candidates,
        keyword_init: true
      )

      # An explicit disagreement at one decoded offset.
      Conflict = Struct.new(:offset, :candidates, keyword_init: true)

      # A maximal run of unanimously verified decoded bytes that is safe to
      # hand to the attachment warehouse.  Conflicts and missing bytes break
      # runs; nothing is zero-filled.
      Fragment = Struct.new(
        :start_offset, :end_offset, :length, :data,
        :evidence_kinds, :packet_ids, :sha256,
        keyword_init: true
      )

      # The full acceptance record for one {Source} scope.
      CoverageReport = Struct.new(
        :source, :anchors, :size_hint, :size_hint_sources,
        :packets, :offsets, :conflicts, :fragments, :warnings,
        keyword_init: true
      ) do
        # Returns the {ByteCoverage} for a decoded offset, or +nil+.
        def coverage(offset)
          offsets.find { |entry| entry.offset == offset }
        end

        def conflict_at?(offset)
          coverage(offset)&.status == :conflict
        end

        def missing_offsets
          offsets.select { |entry| entry.status == :missing }.map(&:offset)
        end

        def conflict_offsets
          conflicts.map(&:offset)
        end

        # Plain JSON-native hash (see {ReportSerializer}).
        def to_h
          ReportSerializer.serialize_report(self)
        end

        def to_json(*args)
          JSON.generate(to_h, *args)
        end
      end

      # Parses a FETCH attribute key such as
      # <tt>"BODY[2]<0>"</tt>, <tt>"BINARY[1.2]<2>"</tt> or
      # <tt>"BINARY.SIZE[2]"</tt>.  Returns +nil+ for unrelated keys.
      def self.parse_section_key(key)
        match = key.to_s.match(SECTION_KEY_RE)
        return nil unless match
        token, section, offset = match.captures
        kind =
          case token
          when "BODY" then :body
          when "BINARY" then :binary
          when "BINARY.SIZE" then :binary_size
          end
        {
          kind: kind,
          section: section.strip,
          offset: offset ? offset.to_i : 0,
          raw_key: key.to_s,
        }
      end

      SECTION_KEY_RE =
        /\A(BINARY\.SIZE|BINARY|BODY)(?:\.PEEK)?\[([^\]]+)\](?:<(\d+)>)?\z/
      private_constant :SECTION_KEY_RE

      # Normalizes an anchor hash/object into an {Anchor}.
      def self.anchor_from(value)
        return value if value.is_a?(Anchor)
        raise Error, "anchor must be an Anchor or a Hash" unless value.is_a?(Hash)
        raw = value[:raw_offset] || value["raw_offset"]
        decoded = value[:decoded_offset] || value["decoded_offset"]
        group = value[:group] || value["group"]
        raise Error, "anchor needs raw_offset and decoded_offset" if raw.nil? || decoded.nil?
        Anchor.new(raw_offset: Integer(raw), decoded_offset: Integer(decoded),
                   group: group && group.to_s)
      end

      # Renders reports as deterministic JSON-native hashes.
      module ReportSerializer
        module_function

        def serialize_report(report)
          {
            "format" => FORMAT,
            "source" => serialize_source(report.source),
            "scope_key" => report.source.key.map(&:to_s),
            "anchors" => report.anchors.map { |anchor| serialize_anchor(anchor) },
            "binary_size_hint" => serialize_size_hint(report),
            "packet_count" => report.packets.length,
            "packets" => report.packets.map { |packet| packet.to_h },
            "offsets" => report.offsets.map { |entry| serialize_coverage(entry) },
            "conflicts" => report.conflicts.map { |conflict| serialize_conflict(conflict) },
            "fragments" => report.fragments.map { |fragment| serialize_fragment(fragment) },
            "verified_offsets" => report.offsets
              .select { |entry| entry.status == :verified }.map(&:offset),
            "conflict_offsets" => report.conflict_offsets,
            "missing_offsets" => report.missing_offsets,
            "warnings" => report.warnings,
          }
        end

        def serialize_source(source)
          {
            "mailbox" => source.mailbox.to_s,
            "uidvalidity" => source.uidvalidity.to_i,
            "uid" => source.uid.to_i,
            "part" => source.part.to_s,
          }
        end

        def serialize_anchor(anchor)
          {
            "raw_offset" => anchor.raw_offset,
            "decoded_offset" => anchor.decoded_offset,
            "group" => anchor.group,
          }
        end

        def serialize_size_hint(report)
          return nil if report.size_hint.nil?
          source = report.size_hint_sources.last || {}
          {
            "value" => report.size_hint,
            "packet_id" => source[:packet_id],
            "attribute" => source[:attribute],
            "response_seq" => source[:response_seq],
            # BINARY.SIZE is metadata about the decoded length; it is never
            # byte evidence and must not be used to fill unread offsets.
            "proves_byte_coverage" => false,
          }
        end

        def serialize_coverage(entry)
          result = { "offset" => entry.offset, "status" => entry.status.to_s }
          case entry.status
          when :verified
            result["value"] = entry.value
            result["char"] = byte_char(entry.value)
            result["evidence"] = entry.evidence.map { |evidence| serialize_evidence(evidence) }
          when :conflict
            result["candidates"] = entry.candidates.map { |candidate|
              serialize_candidate(candidate)
            }
          end
          result
        end

        def serialize_candidate(candidate)
          {
            "value" => candidate.value,
            "char" => byte_char(candidate.value),
            "evidence" => candidate.evidence.map { |evidence| serialize_evidence(evidence) },
            "locations" => candidate.evidence.flat_map { |evidence|
              evidence.sources.map { |locator| serialize_locator(locator) }
            },
          }
        end

        def serialize_conflict(conflict)
          {
            "offset" => conflict.offset,
            "candidates" => conflict.candidates.map { |candidate|
              serialize_candidate(candidate)
            },
          }
        end

        def serialize_evidence(evidence)
          result = {
            "value" => evidence.value,
            "char" => byte_char(evidence.value),
            "sources" => evidence.sources.map { |locator| serialize_locator(locator) },
          }
          result["derivation"] = evidence.derivation if evidence.derivation
          result
        end

        def serialize_locator(locator)
          {
            "packet_id" => locator.packet_id,
            "response_seq" => locator.response_seq,
            "attribute" => locator.attribute,
            "kind" => locator.kind.to_s,
            "segment_offset" => locator.segment_offset,
            "index" => locator.index,
            "raw_offset" => locator.raw_offset,
            "decoded_offset" => locator.decoded_offset,
            "byte" => locator.byte,
            "char" => byte_char(locator.byte),
            "excerpt" => locator.excerpt,
          }
        end

        def serialize_fragment(fragment)
          {
            "start_offset" => fragment.start_offset,
            "end_offset" => fragment.end_offset,
            "length" => fragment.length,
            "data" => fragment.data.ascii_only? ? fragment.data : nil,
            "data_hex" => fragment.data.unpack1("H*"),
            "sha256" => fragment.sha256,
            "evidence_kinds" => fragment.evidence_kinds,
            "packet_ids" => fragment.packet_ids,
          }
        end

        def byte_char(byte)
          return nil if byte.nil?
          [byte].pack("C").force_encoding(Encoding::UTF_8)
        end
      end

      # Human-readable rendering of one or more {CoverageReport}s.  The
      # machine-checkable artifact is the JSON record from {CoverageReport#to_h}.
      module TextReport
        module_function

        def render_all(ledger_or_reports)
          reports =
            if ledger_or_reports.is_a?(Ledger) then ledger_or_reports.reports
            else Array(ledger_or_reports)
            end
          reports.map { |report| render(report) }.join("\n")
        end

        def render(report)
          lines = []
          lines << "== 单附件验收覆盖记录 (#{FORMAT}) =="
          lines << "来源 Source: #{report.source.label}"
          if report.anchors.any?
            anchors = report.anchors.map { |a|
              "raw@#{a.raw_offset} -> decoded@#{a.decoded_offset}" \
                "#{a.group ? " group=#{a.group.inspect}" : ""}"
            }.join(", ")
            lines << "Base64 四字符起点 anchors: #{anchors}"
          end
          if report.size_hint
            src = report.size_hint_sources.last || {}
            lines << "BINARY.SIZE 长度提示: #{report.size_hint} " \
                     "(#{src[:packet_id]} #{src[:attribute]}) —— 仅元数据，不算已读字节"
          end
          lines << "回包 packets: #{report.packets.map { |p| p[:id] }.join(", ")}"
          lines << "按解码偏移 coverage (decoded offset):"
          report.offsets.each do |entry|
            lines << render_coverage(entry)
          end
          if report.conflicts.any?
            lines << ""
            lines << "明确冲突 CONFLICTS (可定位两份回包原位置):"
            report.conflicts.each { |conflict| lines << render_conflict(conflict) }
          end
          lines << ""
          lines << "确已能入仓的片段 storable fragments (无证据字节不补零，冲突/缺失切段):"
          if report.fragments.empty?
            lines << "  (none)"
          else
            report.fragments.each { |fragment| lines << render_fragment(fragment) }
          end
          unless report.missing_offsets.empty?
            lines << "仍缺证据 missing offsets: #{report.missing_offsets.join(", ")}"
          end
          report.warnings.each { |warning| lines << "WARNING: #{warning}" }
          lines.join("\n")
        end

        def render_coverage(entry)
          prefix = "  [%<offset>2d] " % { offset: entry.offset }
          case entry.status
          when :verified
            evidence_desc = entry.evidence.map { |evidence| render_evidence(evidence) }.join(" + ")
            "#{prefix}OK      #{char(entry.value)} (0x#{format("%02X", entry.value)})  <= #{evidence_desc}"
          when :conflict
            candidates = entry.candidates.map { |candidate|
              "#{char(candidate.value)}(0x#{format("%02X", candidate.value)})={" \
              "#{candidate.evidence.map { |e| render_evidence(e) }.join(" | ")}"
            }.join("  VS  ")
            "#{prefix}CONFLICT #{candidates}"
          else
            "#{prefix}MISSING (无证据，不补零)"
          end
        end

        def render_conflict(conflict)
          out = ["  @decoded_offset #{conflict.offset}:"]
          conflict.candidates.each do |candidate|
            out << "    值 #{char(candidate.value)} (0x#{format("%02X", candidate.value)}):"
            candidate.evidence.each do |evidence|
              if evidence.derivation
                out << "      - BODY 量子 #{evidence.derivation["group"]} " \
                       "(anchor raw@#{evidence.derivation["anchor_raw_offset"]} " \
                       "-> decoded@#{evidence.derivation["anchor_decoded_offset"]})"
                evidence.sources.each { |locator| out << "          #{render_locator(locator)}" }
              else
                evidence.sources.each { |locator| out << "      - #{render_locator(locator)}" }
              end
            end
          end
          out.join("\n")
        end

        def render_fragment(fragment)
          "  [#{fragment.start_offset}..#{fragment.end_offset}] " \
          "len=#{fragment.length} data=#{fragment.data.inspect} " \
          "sha256=#{fragment.sha256[0, 16]}… kinds=#{fragment.evidence_kinds.join("+")} " \
          "packets=#{fragment.packet_ids.join(",")}"
        end

        def render_evidence(evidence)
          if evidence.derivation
            "BODY-base64/#{evidence.derivation["group"]}#{render_source_brief(evidence.sources)}"
          else
            locator = evidence.sources.first
            "BINARY #{render_locator_brief(locator)}"
          end
        end

        def render_source_brief(locators)
          packets = locators.map { |l| l.packet_id }.uniq.join("+")
          " via #{packets} (#{locators.length} raw chars)"
        end

        def render_locator(locator)
          "#{locator.packet_id} #{locator.attribute} literal[#{locator.index}]" \
          "#{locator.response_seq ? " (FETCH seq=#{locator.response_seq})" : ""}" \
          " segment_offset=#{locator.segment_offset}" \
          "#{locator.raw_offset ? " raw_offset=#{locator.raw_offset}" : ""}" \
          "#{locator.decoded_offset ? " decoded_offset=#{locator.decoded_offset}" : ""}" \
          " byte=#{locator.byte}(#{char(locator.byte)}) excerpt=#{locator.excerpt.inspect}"
        end

        def render_locator_brief(locator)
          "#{locator.packet_id} #{locator.attribute}[#{locator.index}]" \
          " dec@#{locator.decoded_offset} byte=#{char(locator.byte)}" \
          " excerpt=#{locator.excerpt.inspect}"
        end

        def char(byte)
          byte.nil? ? "?" : [byte].pack("C")
        end
      end

      # Per-scope acceptor: accumulates evidence for one {Source} four-tuple
      # and produces a {CoverageReport}.  Use {Ledger} to route a batch of
      # mixed packets to the right acceptors.
      class Acceptor
        attr_reader :source, :anchors, :packets, :warnings

        def initialize(source)
          @source = source
          @anchors = []
          @raw = Hash.new { |hash, offset| hash[offset] = [] }
          @binary = Hash.new { |hash, offset| hash[offset] = [] }
          @size_hints = []
          @packets = []
          @warnings = []
        end

        # Registers a confirmed Base64 quantum start.  Re-registering the same
        # raw offset with the same mapping is idempotent; conflicting anchors
        # raise {Error}.
        def add_anchor(raw_offset:, decoded_offset:, group: nil)
          anchor = Anchor.new(raw_offset: Integer(raw_offset),
                              decoded_offset: Integer(decoded_offset),
                              group: group && group.to_s)
          existing = @anchors.find { |candidate| candidate.raw_offset == anchor.raw_offset }
          if existing
            if existing.decoded_offset != anchor.decoded_offset ||
               (anchor.group && existing.group && existing.group != anchor.group)
              raise Error, "conflicting Base64 anchor at raw_offset=#{anchor.raw_offset}"
            end
            @anchors.delete(existing)
          end
          @anchors << anchor
          @anchors.sort_by!(&:raw_offset)
          self
        end

        # Feeds a <tt>BODY[part]\<offset></tt> fragment.  +offset+ is the raw
        # octet origin in the folded Base64 encoded part (the section key
        # offset); +data+ is the literal bytes returned for that range.
        def add_body_segment(packet_id:, attribute:, data:, offset: 0, response_seq: nil)
          raise Error, "BODY segment data must be a String" unless data.is_a?(String)
          data = data.b
          offset = Integer(offset)
          packet_id = packet_id.to_s
          data.each_byte.with_index do |byte, index|
            raw_offset = offset + index
            locator = Locator.new(
              packet_id: packet_id, response_seq: response_seq, attribute: attribute,
              kind: :body, segment_offset: offset, index: index,
              raw_offset: raw_offset, decoded_offset: nil,
              byte: byte, excerpt: data.dup
            )
            @raw[raw_offset] << locator
          end
          note_packet(packet_id, response_seq, [:body], [attribute])
          self
        end

        # Feeds a <tt>BINARY[part]\<offset></tt> segment.  +offset+ is the
        # octet origin in the already decoded body.
        def add_binary_segment(packet_id:, attribute:, data:, offset: 0, response_seq: nil)
          raise Error, "BINARY segment data must be a String" unless data.is_a?(String)
          data = data.b
          offset = Integer(offset)
          packet_id = packet_id.to_s
          data.each_byte.with_index do |byte, index|
            decoded_offset = offset + index
            locator = Locator.new(
              packet_id: packet_id, response_seq: response_seq, attribute: attribute,
              kind: :binary, segment_offset: offset, index: index,
              raw_offset: nil, decoded_offset: decoded_offset,
              byte: byte, excerpt: data.dup
            )
            @binary[decoded_offset] << locator
          end
          note_packet(packet_id, response_seq, [:binary], [attribute])
          self
        end

        # Records a <tt>BINARY.SIZE[part]</tt> value as length metadata only.
        # It never creates byte evidence.
        def add_binary_size(size, packet_id:, attribute:, response_seq: nil)
          @size_hints << {
            value: Integer(size), packet_id: packet_id.to_s,
            attribute: attribute, response_seq: response_seq,
          }
          note_packet(packet_id.to_s, response_seq, [:binary_size], [attribute])
          self
        end

        # Builds the current {CoverageReport} for this scope.
        def report
          body_evidence = build_body_evidence
          merged = Hash.new { |hash, offset| hash[offset] = [] }
          @binary.each do |offset, locators|
            merged[offset].concat(locators.map do |locator|
              Evidence.new(value: locator.byte, sources: [locator], derivation: nil)
            end)
          end
          body_evidence.each do |offset, evidence|
            merged[offset].concat(evidence)
          end

          size_hint = @size_hints.last&.fetch(:value, nil)
          max_evidence_offset = merged.keys.max || -1
          extent = [size_hint || 0, max_evidence_offset + 1].max
          entries = (0...extent).map { |offset| build_coverage(offset, merged[offset]) }

          conflicts = entries.select { |entry| entry.status == :conflict }.map do |entry|
            Conflict.new(offset: entry.offset, candidates: entry.candidates)
          end
          fragments = build_fragments(entries)

          CoverageReport.new(
            source: @source,
            anchors: @anchors.dup,
            size_hint: size_hint,
            size_hint_sources: @size_hints.dup,
            packets: @packets.dup,
            offsets: entries,
            conflicts: conflicts,
            fragments: fragments,
            warnings: @warnings.dup,
          )
        end

        private

        def note_packet(packet_id, response_seq, kinds, attributes)
          existing = @packets.find { |packet| packet[:id] == packet_id }
          if existing
            existing[:kinds] = (existing[:kinds] + kinds).uniq
            existing[:attributes] = (existing[:attributes] + attributes).uniq
            existing[:response_seq] ||= response_seq
          else
            @packets << {
              id: packet_id, response_seq: response_seq,
              kinds: kinds.uniq, attributes: attributes.uniq,
            }
          end
        end

        # Decodes every fully observed anchored quantum, stitching characters
        # that may arrive in different BODY packets.  Returns
        # +{decoded_offset => [Evidence, ...]}+.
        def build_body_evidence
          result = Hash.new { |hash, offset| hash[offset] = [] }
          @anchors.each do |anchor|
            quantum_readings(anchor).each do |reading|
              if anchor.group && anchor.group != reading[:group]
                @warnings << "anchor raw@#{anchor.raw_offset} declares group " \
                             "#{anchor.group.inspect} but evidenced quantum is " \
                             "#{reading[:group].inspect}"
              end
              reading[:bytes].each_with_index do |byte, index|
                decoded_offset = anchor.decoded_offset + index
                derivation = {
                  "type" => "base64_quantum",
                  "group" => reading[:group],
                  "anchor_raw_offset" => anchor.raw_offset,
                  "anchor_decoded_offset" => anchor.decoded_offset,
                }
                result[decoded_offset] << Evidence.new(
                  value: byte, sources: reading[:sources], derivation: derivation
                )
              end
            end
          end
          result
        end

        # All consistent decodings of the four characters at an anchor's raw
        # window.  An empty array means the group is still cut/incomplete and
        # must not produce bytes.  Multiple readings mean raw-character
        # disagreement (overlapping BODY packets conflict).
        def quantum_readings(anchor)
          positions = (0..3).map { |index| anchor.raw_offset + index }
          choices = positions.map do |raw_offset|
            locators = @raw[raw_offset]
            return [] if locators.nil? || locators.empty?
            locators.group_by(&:byte).map { |byte, witnesses|
              { value: byte, sources: witnesses }
            }
          end

          combinations = choices.first.product(*choices.drop(1))
          combinations.filter_map do |combination|
            char_values = combination.map { |choice| choice[:value] }
            chars = char_values.map { |byte| [byte].pack("C") }
            alphabet_values = chars.map { |char| BASE64_VALUE[char] }
            next if alphabet_values.any?(&:nil?)

            v0, v1, v2, v3 = alphabet_values
            bytes = [
              (v0 << 2) | (v1 >> 4),
              ((v1 & 0b1111) << 4) | (v2 >> 2),
              ((v2 & 0b11) << 6) | v3,
            ]
            sources = combination.flat_map { |choice| choice[:sources] }
            { group: chars.join, bytes: bytes, sources: sources }
          end
        end

        def build_coverage(offset, evidence)
          return ByteCoverage.new(
            offset: offset, status: :missing, value: nil,
            evidence: [], candidates: []
          ) if evidence.empty?

          grouped = evidence.group_by(&:value)
          if grouped.length == 1
            value, witnesses = grouped.first
            return ByteCoverage.new(
              offset: offset, status: :verified, value: value,
              evidence: witnesses, candidates: []
            )
          end

          candidates = grouped.sort_by(&:first).map do |value, witnesses|
            Candidate.new(value: value, evidence: witnesses)
          end
          ByteCoverage.new(
            offset: offset, status: :conflict, value: nil,
            evidence: [], candidates: candidates
          )
        end

        def build_fragments(entries)
          fragments = []
          run = nil
          entries.each do |entry|
            if entry.status == :verified
              run ||= { start_offset: entry.offset, entries: [] }
              run[:entries] << entry
            elsif run
              fragments << make_fragment(run)
              run = nil
            end
          end
          fragments << make_fragment(run) if run
          fragments
        end

        def make_fragment(run)
          entries = run[:entries]
          data = entries.map { |entry| entry.value }.pack("C*")
          evidence = entries.flat_map(&:evidence)
          packet_ids = evidence
            .flat_map { |item| item.sources }
            .map(&:packet_id)
            .compact
            .uniq
            .sort
          kinds = evidence.map { |item| item.derivation ? "body-base64" : "binary" }.uniq.sort
          Fragment.new(
            start_offset: run[:start_offset],
            end_offset: entries.last.offset,
            length: entries.length,
            data: data,
            evidence_kinds: kinds,
            packet_ids: packet_ids,
            sha256: Digest::SHA256.hexdigest(data),
          )
        end
      end

      # Routes stored FETCH packets to {Acceptor} scopes keyed by the full
      # four-coordinate source identity.  This is the batch entry point used
      # by the CLI and by archive ingestion code.
      class Ledger
        def initialize
          @acceptors = {}
          @packet_count = 0
        end

        # Returns the {Acceptor} for an explicit four-tuple, creating it on
        # first use.
        def acceptor(mailbox:, uidvalidity:, uid:, part:)
          source = Source.new(
            mailbox: mailbox, uidvalidity: uidvalidity, uid: uid, part: part.to_s
          )
          acceptor_for(source)
        end

        def acceptor_for(source)
          @acceptors[source.key] ||= Acceptor.new(source)
        end

        def sources
          @acceptors.values.map(&:source)
        end

        # All acceptance reports, ordered by scope key.
        def reports
          @acceptors.values.sort_by { |acceptor| acceptor.source.key }.map(&:report)
        end

        def report_for(mailbox:, uidvalidity:, uid:, part:)
          acceptor(mailbox: mailbox, uidvalidity: uidvalidity, uid: uid, part: part).report
        end

        def to_h
          {
            "format" => FORMAT,
            "scopes" => reports.map { |report| report.to_h },
          }
        end

        def to_json(*args)
          JSON.generate(to_h, *args)
        end

        # Feeds one parsed {Net::IMAP::FetchData} (or UIDFetchData).  The
        # mailbox and UIDVALIDITY come from the archive/session context
        # (they are not FETCH attributes); UID comes from the fetch result
        # itself and the part path from each BODY/BINARY attribute key.
        def ingest_fetch_data(fetch_data, mailbox:, uidvalidity:, packet_id: nil, anchors: nil)
          uid = fetch_data.respond_to?(:uid) ? fetch_data.uid : nil
          seqno = fetch_data.respond_to?(:seqno) ? fetch_data.seqno : nil
          ingest_attrs(
            fetch_data.attr,
            mailbox: mailbox, uidvalidity: uidvalidity, uid: uid,
            packet_id: packet_id, response_seq: seqno, anchors: anchors
          )
        end

        # Feeds the array returned by Net::IMAP#fetch / #uid_fetch (or a
        # single FetchData) — the "entry point next to Net::IMAP read
        # results".  Every result shares the same mailbox/UIDVALIDITY
        # context; each result's UID and section keys supply the rest of the
        # four-coordinate scope.
        def ingest_fetch_results(results, mailbox:, uidvalidity:, anchors: nil)
          Array(results).each_with_index do |fetch_data, index|
            ingest_fetch_data(
              fetch_data, mailbox: mailbox, uidvalidity: uidvalidity,
              packet_id: "fetch-result-#{index + 1}", anchors: anchors
            )
          end
          self
        end

        # Parses raw untagged FETCH response text with Net::IMAP's own
        # response parser and ingests the resulting FetchData.  No socket or
        # network is involved.
        def ingest_response_text(text, mailbox:, uidvalidity:, packet_id: nil, anchors: nil)
          parser = Net::IMAP::ResponseParser.new
          parsed = parser.parse(text)
          fetch_data = extract_fetch_data(parsed)
          ingest_fetch_data(
            fetch_data, mailbox: mailbox, uidvalidity: uidvalidity,
            packet_id: packet_id, anchors: anchors
          )
          fetch_data
        end

        # Ingests one stored packet hash.  A packet is either
        #   {"id" => ..., "raw_response" => "* 1 FETCH (...)"}
        # or
        #   {"id" => ..., "attrs" => {"BODY[2]<0>" => "QUJ", "UID" => 42}}.
        # Per-packet +mailbox+/+uidvalidity+/+uid+/+part+ override the batch
        # defaults (this is how a same-UID/different-UIDVALIDITY letter is
        # kept apart).  +anchors+ is an optional array of anchor hashes.
        def ingest_packet(packet, defaults = {}, batch_anchors = nil)
          packet = normalize_hash(packet)
          defaults = normalize_hash(defaults)
          context = defaults.slice("mailbox", "uidvalidity", "uid", "part")
          context.merge!(packet.slice("mailbox", "uidvalidity", "uid", "part"))
          packet_id = packet["id"] || packet["packet_id"] || next_packet_id
          anchors =
            if packet.key?("anchors") then Array(packet["anchors"])
            elsif batch_anchors then Array(batch_anchors)
            else []
            end

          if packet["raw_response"]
            ingest_response_text(
              packet["raw_response"],
              mailbox: context["mailbox"], uidvalidity: context["uidvalidity"],
              packet_id: packet_id, anchors: anchors
            )
          elsif packet["attrs"]
            ingest_attrs(
              normalize_hash(packet["attrs"]),
              mailbox: context["mailbox"], uidvalidity: context["uidvalidity"],
              uid: context["uid"], packet_id: packet_id, anchors: anchors
            )
          else
            raise Error, "packet #{packet_id.inspect} must contain 'raw_response' or 'attrs'"
          end
          self
        end

        # Ingests a whole batch hash (see {BATCH_FORMAT}) or its JSON string.
        def ingest_batch(batch)
          batch = JSON.parse(batch) if batch.is_a?(String)
          batch = normalize_hash(batch)
          defaults = batch.slice("mailbox", "uidvalidity", "uid", "part")
          batch.fetch("packets") do
            raise Error, "batch must contain a 'packets' array"
          end.each do |packet|
            ingest_packet(packet, defaults, batch["anchors"])
          end
          self
        end

        # Reads and ingests a batch JSON file from disk.
        def ingest_batch_file(path)
          ingest_batch(File.read(path))
        end

        # Core dispatch over a fetch attribute hash.
        def ingest_attrs(attrs, mailbox:, uidvalidity:, uid: nil,
                         packet_id: nil, response_seq: nil, anchors: nil)
          attrs = normalize_hash(attrs)
          uid ||= attrs["UID"]
          if mailbox.nil? || uidvalidity.nil? || uid.nil?
            raise Error, "source identity requires mailbox, UIDVALIDITY and UID"
          end
          packet_id ||= next_packet_id
          anchor_objects = Array(anchors).map { |anchor| AttachmentAcceptance.anchor_from(anchor) }

          attrs.each do |key, value|
            spec = AttachmentAcceptance.parse_section_key(key)
            next unless spec
            source = Source.new(
              mailbox: mailbox.to_s,
              uidvalidity: Integer(uidvalidity),
              uid: Integer(uid),
              part: spec[:section]
            )
            acceptor = acceptor_for(source)
            anchor_objects.each { |anchor| acceptor.add_anchor(**anchor.to_h.slice(:raw_offset, :decoded_offset, :group)) }

            case spec[:kind]
            when :body
              acceptor.add_body_segment(
                packet_id: packet_id, response_seq: response_seq,
                attribute: key, offset: spec[:offset], data: value.to_s
              ) if value.is_a?(String)
            when :binary
              acceptor.add_binary_segment(
                packet_id: packet_id, response_seq: response_seq,
                attribute: key, offset: spec[:offset], data: value.to_s
              ) if value.is_a?(String)
            when :binary_size
              acceptor.add_binary_size(
                Integer(value), packet_id: packet_id, response_seq: response_seq, attribute: key
              ) if value.is_a?(Integer) || value.is_a?(String) && value.match?(/\A\d+\z/)
            end
          end
          self
        end

        private

        def next_packet_id
          @packet_count += 1
          "packet-%03d" % @packet_count
        end

        def normalize_hash(hash)
          return hash if hash.nil?
          unless hash.is_a?(Hash)
            raise Error, "expected a Hash packet/batch, got #{hash.class}"
          end
          hash.transform_keys(&:to_s)
        end

        def extract_fetch_data(parsed)
          if parsed.is_a?(Net::IMAP::FetchData)
            parsed
          elsif parsed.respond_to?(:data) && parsed.data.is_a?(Net::IMAP::FetchData)
            parsed.data
          elsif parsed.respond_to?(:fetch_data)
            parsed.fetch_data
          else
            raise Error, "parsed response does not contain a Net::IMAP::FetchData"
          end
        end
      end

      # Command-line entry point used by +bin/attachment-acceptance+ and
      # +sample/attachment_acceptance_demo.rb+.  All output streams are
      # injectable for tests.
      class CLI
        def initialize(stdout: $stdout, stderr: $stderr)
          @stdout = stdout
          @stderr = stderr
        end

        def run(argv)
          args = Array(argv).dup
          command = args.shift || "demo"
          case command
          when "demo" then run_demo(args)
          when "ingest" then run_ingest(args)
          when "-h", "--help", "help" then print_usage(@stdout); 0
          else
            @stderr.puts "attachment-acceptance: unknown command #{command.inspect}"
            print_usage(@stderr)
            2
          end
        rescue Error => error
          @stderr.puts "attachment-acceptance: #{error.message}"
          1
        end

        private

        def run_demo(args)
          json_path = "tmp/attachment_acceptance_coverage.json"
          format = "text"
          while args.any?
            arg = args.shift
            case arg
            when /\A--json=(.+)\z/ then json_path = Regexp.last_match(1)
            when "--json" then json_path = args.shift
            when /\A--format=(text|json)\z/ then format = Regexp.last_match(1)
            when "--format" then format = args.shift
            when "-h", "--help" then print_demo_usage(@stdout); return 0
            else @stderr.puts "demo: unknown option #{arg.inspect}"; return 2
            end
          end

          result = Scenario.run
          ledger = result[:ledger]
          reports = ledger.reports

          if format == "json"
            @stdout.write(JSON.pretty_generate(ledger.to_h))
            @stdout.puts
          else
            @stdout.puts(TextReport.render_all(ledger))
          end

          if json_path != "-"
            require "fileutils"
            path = File.expand_path(json_path)
            FileUtils.mkdir_p(File.dirname(path))
            File.write(path, JSON.pretty_generate(ledger.to_h))
            @stdout.puts
            @stdout.puts "coverage record (decoded-offset keyed JSON): #{path}"
          end
          0
        end

        def run_ingest(args)
          out_path = nil
          format = "json"
          positionals = []
          while args.any?
            arg = args.shift
            case arg
            when /\A--out=(.+)\z/ then out_path = Regexp.last_match(1)
            when "--out" then out_path = args.shift
            when /\A--format=(text|json)\z/ then format = Regexp.last_match(1)
            when "--format" then format = args.shift
            when "-h", "--help" then print_ingest_usage(@stdout); return 0
            else positionals << arg
            end
          end
          batch_path = positionals.first
          if batch_path.nil?
            @stderr.puts "ingest: a batch JSON path is required"
            print_ingest_usage(@stderr)
            return 2
          end

          ledger = Ledger.new.ingest_batch_file(batch_path)
          json = JSON.pretty_generate(ledger.to_h)
          if out_path
            require "fileutils"
            FileUtils.mkdir_p(File.dirname(File.expand_path(out_path)))
            File.write(out_path, json)
            @stdout.puts "wrote coverage record: #{File.expand_path(out_path)}"
            @stdout.puts(TextReport.render_all(ledger)) if format == "text"
          elsif format == "text"
            @stdout.puts(TextReport.render_all(ledger))
          else
            @stdout.write(json)
            @stdout.puts
          end
          0
        end

        def print_usage(stream)
          stream.puts <<~USAGE
            usage: attachment-acceptance COMMAND [options]

            Commands:
              demo                 Run the documented ABCDEF/QUJD CRLF REVG
                                   scenario through Net::IMAP's parser and
                                   print the decoded-offset coverage record,
                                   conflicts and storable fragments.
              ingest BATCH.json    Ingest a stored FETCH batch (JSON) and emit
                                   the coverage record.

            Options:
              demo [--json PATH|-] [--format text|json]
              ingest BATCH.json [--out PATH] [--format text|json]
          USAGE
        end

        def print_demo_usage(stream)
          stream.puts <<~USAGE
            usage: attachment-acceptance demo [--json PATH] [--format text|json]
            default JSON record: tmp/attachment_acceptance_coverage.json
          USAGE
        end

        def print_ingest_usage(stream)
          stream.puts <<~USAGE
            usage: attachment-acceptance ingest BATCH.json [--out PATH] [--format text|json]
          USAGE
        end
      end
    end
  end
end

require_relative "attachment_acceptance/scenario"
