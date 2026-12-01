require "msgpack"

module MessagePack
  # Consecutive packet collection with two receiver-supported wire formats.
  #
  # * +FORMAT_NAMED+ (:named): the packet is a MessagePack array of row maps.
  #   Every row sends its field names as ordinary string map keys, i.e. the
  #   packet is exactly the usual +MessagePack.pack(rows)+ encoding.
  # * +FORMAT_VOCAB+ (:vocab): the packet is a MessagePack array whose first
  #   element is the packet field-name vocabulary (an array of strings, ordered
  #   by the first actual occurrence of each field while scanning the packet
  #   rows in order) and whose remaining elements are row maps keyed by the
  #   vocabulary integer indices.
  #
  # Every candidate boundary is sized from pre-serialized field fragments.
  # Values obtained through one-shot extension callbacks are serialized exactly
  # once while staging; boundary trials only concatenate the staged bytes and
  # therefore never invoke the callbacks again.
  module PacketCollection
    FORMAT_NAMED = :named
    FORMAT_VOCAB = :vocab
    FORMATS = [FORMAT_NAMED, FORMAT_VOCAB].freeze

    FORMAT_RANK = { FORMAT_NAMED => 0, FORMAT_VOCAB => 1 }.freeze

    class PacketFormatError < ArgumentError; end
    class NoFeasibleSplit < StandardError; end

    # Exact MessagePack header / integer encodings used by packet assembly.
    # The value fragments themselves are produced by MessagePack, so only the
    # structural headers and vocabulary indices are emitted here.
    module Wire
      module_function

      def array_header(count)
        if count <= 0x0F
          [0x90 | count].pack("C")
        elsif count <= 0xFFFF
          [0xDC, count].pack("Cn")
        else
          [0xDD, count].pack("CN")
        end
      end

      def map_header(count)
        if count <= 0x0F
          [0x80 | count].pack("C")
        elsif count <= 0xFFFF
          [0xDE, count].pack("Cn")
        else
          [0xDF, count].pack("CN")
        end
      end

      def positive_integer(value)
        if value <= 0x7F
          [value].pack("C")
        elsif value <= 0xFF
          [0xCC, value].pack("CC")
        elsif value <= 0xFFFF
          [0xCD, value].pack("Cn")
        elsif value <= 0xFFFFFFFF
          [0xCE, value].pack("CN")
        else
          [0xCF].pack("C") + [value].pack("Q>")
        end
      end

      def positive_integer_width(value)
        positive_integer(value).bytesize
      end

      def row_contribution(row)
        total = map_header(row.fields.size).bytesize
        row.fields.each do |_name, key_bytes, value_bytes|
          total += key_bytes.bytesize + value_bytes.bytesize
        end
        total
      end
    end

    # Receiver-side commercial terms and the hard per-packet byte cap.
    class Policy
      attr_reader :limit_bytes, :fixed_fee, :byte_fee

      def initialize(limit_bytes:, fixed_fee:, byte_fee: 0)
        unless fixed_fee.is_a?(Hash) &&
               fixed_fee.key?(FORMAT_NAMED) && fixed_fee.key?(FORMAT_VOCAB)
          raise ArgumentError, "fixed_fee must provide #{FORMATS.inspect} keys"
        end
        @limit_bytes = Integer(limit_bytes)
        @fixed_fee = {
          FORMAT_NAMED => Integer(fixed_fee[FORMAT_NAMED]),
          FORMAT_VOCAB => Integer(fixed_fee[FORMAT_VOCAB])
        }.freeze
        @byte_fee = Integer(byte_fee)
        raise ArgumentError, "limit_bytes must be positive" if @limit_bytes <= 0
        raise ArgumentError, "fees must be non-negative" if
          @fixed_fee.values.any?(&:negative?) || @byte_fee.negative?
      end

      def fixed_handling_fee(format)
        @fixed_fee.fetch(format)
      end

      def packet_cost(format, bytesize)
        fixed_handling_fee(format) + @byte_fee * bytesize
      end

      def within_limit?(bytesize)
        bytesize <= @limit_bytes
      end
    end

    # One record with every field value already serialized once.
    # +fields+ is an ordered array of +[name, packed_key_bytes, packed_value_bytes]+.
    class StagedRow
      attr_reader :record, :position, :fields

      def initialize(record, position, fields)
        @record = record
        @position = position
        @fields = fields
      end

      def field_names
        @fields.map(&:first)
      end
    end

    # Serializes each field value a single time through a dedicated Factory.
    # The factory is supplied by the caller (and may carry extension type
    # registrations); the global MessagePack default factory is never touched.
    class Stager
      attr_reader :factory, :key_cache

      def initialize(factory: nil)
        @factory = factory || MessagePack::Factory.new
        @key_cache = {}
      end

      def key_bytes(name)
        string_name = name.to_s
        @key_cache[string_name] ||= @factory.dump(string_name)
      end

      def stage_value(value)
        @factory.dump(value)
      end

      def stage(records)
        records.each_with_index.map do |record, position|
          fields = record.each_with_object([]) do |(name, value), acc|
            string_name = name.to_s
            acc << [string_name, key_bytes(string_name), stage_value(value)]
          end
          StagedRow.new(record, position, fields)
        end
      end
    end

    # Exact layout of one candidate packet over a consecutive slice of staged
    # rows. Sizing and assembly share the same structural rules, and the
    # assembled blob is the real transmitted MessagePack.
    class PacketLayout
      attr_reader :format, :rows, :vocab, :vocab_key_bytes, :index_by_name, :size

      def initialize(rows, format)
        unless FORMATS.include?(format)
          raise ArgumentError, "unknown packet format #{format.inspect}"
        end
        @format = format
        @rows = rows
        @vocab = []
        @vocab_key_bytes = []
        @index_by_name = {}

        if format == FORMAT_VOCAB
          rows.each do |row|
            row.fields.each do |name, key_bytes, _value_bytes|
              next if @index_by_name.key?(name)

              @index_by_name[name] = @vocab.size
              @vocab << name
              @vocab_key_bytes << key_bytes
            end
          end
        end

        @size = measure
      end

      def assemble
        payload = String.new(capacity: @size, encoding: Encoding::BINARY)

        case @format
        when FORMAT_NAMED
          payload << Wire.array_header(@rows.size)
          @rows.each do |row|
            payload << Wire.map_header(row.fields.size)
            row.fields.each do |_name, key_bytes, value_bytes|
              payload << key_bytes
              payload << value_bytes
            end
          end
        when FORMAT_VOCAB
          payload << Wire.array_header(@rows.size + 1)
          payload << Wire.array_header(@vocab.size)
          @vocab_key_bytes.each { |key_bytes| payload << key_bytes }
          @rows.each do |row|
            payload << Wire.map_header(row.fields.size)
            row.fields.each do |name, _key_bytes, value_bytes|
              payload << Wire.positive_integer(@index_by_name[name])
              payload << value_bytes
            end
          end
        end

        payload
      end

      private

      def measure
        total = 0

        case @format
        when FORMAT_NAMED
          total += Wire.array_header(@rows.size).bytesize
          @rows.each do |row|
            total += Wire.row_contribution(row)
          end
        when FORMAT_VOCAB
          total += Wire.array_header(@rows.size + 1).bytesize
          total += Wire.array_header(@vocab.size).bytesize
          @vocab_key_bytes.each { |key_bytes| total += key_bytes.bytesize }
          @rows.each do |row|
            total += Wire.map_header(row.fields.size).bytesize
            row.fields.each do |name, _key_bytes, value_bytes|
              total += Wire.positive_integer_width(@index_by_name[name])
              total += value_bytes.bytesize
            end
          end
        end

        total
      end
    end

    # A finalized packet: the exact bytes that go on the wire plus metadata.
    class Packet
      attr_reader :segment, :format, :rows, :layout, :data
      attr_accessor :sequence

      def initialize(segment:, sequence:, format:, rows:, layout:, data:)
        @segment = segment
        @sequence = sequence
        @format = format
        @rows = rows
        @layout = layout
        @data = data
      end

      def bytesize
        @data.bytesize
      end

      def vocab
        @layout.vocab
      end

      def cost(policy)
        policy.packet_cost(@format, bytesize)
      end

      def decoded_rows(receiver)
        receiver.decode(@data)
      end
    end

    # A record that no small-packet format can carry inside the cap.
    class OverflowRecord
      attr_reader :segment, :original_position, :record, :named_size, :vocab_size

      def initialize(segment:, original_position:, record:, named_size:, vocab_size:)
        @segment = segment
        @original_position = original_position
        @record = record
        @named_size = named_size
        @vocab_size = vocab_size
      end

      def fits_named?(limit)
        @named_size <= limit
      end

      def fits_vocab?(limit)
        @vocab_size <= limit
      end

      def both_exceed?(limit)
        !fits_named?(limit) && !fits_vocab?(limit)
      end

      def occupied_sizes
        { FORMAT_NAMED => @named_size, FORMAT_VOCAB => @vocab_size }
      end
    end

    # Result of planning one named segment (or one collected stream).
    class Plan
      attr_reader :segment, :policy, :packets, :overflow, :staged_rows

      def initialize(segment:, policy:, packets:, overflow:, staged_rows:)
        @segment = segment
        @policy = policy
        @packets = packets
        @overflow = overflow
        @staged_rows = staged_rows
      end

      def total_cost
        @packets.sum { |packet| packet.cost(@policy) }
      end

      def total_wire_bytes
        @packets.sum(&:bytesize)
      end

      def small_channel_records
        @packets.flat_map { |packet| packet.rows.map(&:record) }
      end

      def decoded_rows(receiver)
        @packets.flat_map { |packet| packet.decoded_rows(receiver) }
      end

      def packet_report(receiver: nil)
        @packets.map do |packet|
          {
            segment: @segment,
            sequence: packet.sequence,
            format: packet.format,
            bytesize: packet.bytesize,
            limit_bytes: @policy.limit_bytes,
            within_limit: @policy.within_limit?(packet.bytesize),
            cost: packet.cost(@policy),
            row_positions: packet.rows.map(&:position),
            vocab: packet.format == FORMAT_VOCAB ? packet.vocab : nil,
            decoded_rows: receiver ? packet.decoded_rows(receiver) : nil
          }
        end
      end
    end

    # Minimal independent lane for records the small-packet cap cannot hold.
    # It serializes the overflow record on its own, uncapped channel.
    class LargeItem
      attr_reader :overflow, :data

      def initialize(overflow, data)
        @overflow = overflow
        @data = data
      end

      def bytesize
        @data.bytesize
      end
    end

    class LargeItemChannel
      attr_reader :factory, :items

      def initialize(factory: nil)
        @factory = factory || MessagePack::Factory.new
        @items = []
      end

      def submit(overflow)
        data = @factory.dump(overflow.record)
        item = LargeItem.new(overflow, data)
        @items << item
        item
      end
    end

    # Decodes both established packet formats back to ordinary String-keyed
    # rows. Format detection is structural: a vocab packet is an array whose
    # first element is the vocabulary array of strings; a named packet is an
    # array of row maps.
    class Receiver
      attr_reader :factory

      def initialize(factory: nil)
        @factory = factory || MessagePack::Factory.new
      end

      def decode(data)
        value = @factory.load(data)
        if vocab_envelope?(value)
          decode_vocab_envelope(value)
        else
          value
        end
      end
      alias unpack decode

      def decode_named(data)
        @factory.load(data)
      end

      def decode_vocab(data)
        decode_vocab_envelope(@factory.load(data))
      end

      def vocab_envelope?(value)
        return false unless value.is_a?(Array) && !value.empty?

        vocab = value.first
        return false unless vocab.is_a?(Array) && vocab.all? { |entry| entry.is_a?(String) }

        value[1..].all? { |row| row.is_a?(Hash) }
      end

      private

      def decode_vocab_envelope(envelope)
        vocab = envelope.first
        envelope[1..].map do |row|
          row.each_with_object({}) do |(index, field_value), decoded|
            name = vocab[index]
            raise PacketFormatError, "vocabulary index #{index} is out of range" if name.nil?

            decoded[name] = field_value
          end
        end
      end
    end

    # Builds the minimum-cost consecutive packet split for a record collection
    # under a Policy. Dynamic programming over prefixes: dp[end] keeps the best
    # (cost, packet count) state for the first +end+ staged rows, and every
    # candidate interval is priced with its exact assembled byte length.
    class Planner
      attr_reader :policy, :stager

      def initialize(policy, factory: nil, stager: nil)
        @policy = policy
        @stager = stager || Stager.new(factory: factory)
      end

      def plan(records, segment: "segment")
        staged_rows = @stager.stage(records)

        overflow = []
        eligible = []
        staged_rows.each do |row|
          named_size = PacketLayout.new([row], FORMAT_NAMED).size
          vocab_size = PacketLayout.new([row], FORMAT_VOCAB).size
          if !@policy.within_limit?(named_size) && !@policy.within_limit?(vocab_size)
            overflow << OverflowRecord.new(
              segment: segment,
              original_position: row.position,
              record: row.record,
              named_size: named_size,
              vocab_size: vocab_size
            )
          else
            eligible << row
          end
        end

        packets = optimize(eligible, segment)

        Plan.new(
          segment: segment,
          policy: @policy,
          packets: packets,
          overflow: overflow,
          staged_rows: staged_rows
        )
      end

      # Plans several independent segments under the SAME receiver policy so
      # the two (or more) workloads are evaluated against one cap and fee set.
      # +segments+ may be a Hash of name => records or an Array of pairs.
      def plan_segments(segments)
        pairs = segments.is_a?(Hash) ? segments.to_a : segments
        pairs.map { |name, records| plan(records, segment: name.to_s) }
      end

      def combined_cost(plans)
        plans.sum(&:total_cost)
      end

      private

      def optimize(rows, segment)
        count = rows.size
        dp = Array.new(count + 1)
        choice = Array.new(count + 1)
        dp[0] = { cost: 0, packets: 0 }

        (1..count).each do |end_index|
          (0...end_index).each do |start_index|
            slice = rows[start_index...end_index]

            FORMATS.each do |format|
              layout = PacketLayout.new(slice, format)
              next unless @policy.within_limit?(layout.size)

              previous = dp[start_index]
              next if previous.nil?

              candidate_cost = previous[:cost] + @policy.packet_cost(format, layout.size)
              candidate_packets = previous[:packets] + 1
              current = dp[end_index]
              current_format = choice[end_index]&.at(1)

              if current.nil? ||
                 candidate_cost < current[:cost] ||
                 (candidate_cost == current[:cost] &&
                   (candidate_packets < current[:packets] ||
                    (candidate_packets == current[:packets] &&
                     FORMAT_RANK[format] < FORMAT_RANK[current_format])))
                dp[end_index] = { cost: candidate_cost, packets: candidate_packets }
                choice[end_index] = [start_index, format, layout]
              end
            end
          end
        end

        raise NoFeasibleSplit, "no packet split satisfies the byte limit" if dp[count].nil?

        packets = []
        end_index = count
        sequence = 0
        while end_index.positive?
          start_index, format, layout = choice[end_index]
          data = layout.assemble

          if data.bytesize != layout.size
            raise PacketFormatError,
                  "assembled #{format} packet length #{data.bytesize} != measured #{layout.size}"
          end
          unless @policy.within_limit?(data.bytesize)
            raise PacketFormatError,
                  "assembled #{format} packet #{data.bytesize} bytes exceeds limit #{@policy.limit_bytes}"
          end

          packets << Packet.new(
            segment: segment,
            sequence: sequence,
            format: format,
            rows: rows[start_index...end_index],
            layout: layout,
            data: data
          )

          sequence += 1
          end_index = start_index
        end

        packets.reverse!
        packets.each_with_index { |packet, index| packet.sequence = index }
        packets
      end
    end
  end
end
