module Roo
  module Xls
    # A versioned, controllable character interpretation (字表).
    #
    # The old equipment stores raw text in the XLS; a char table explains the
    # raw tokens/codepoints as display characters. The first table may be
    # incomplete and discard characters it cannot display, which can make two
    # physically distinct pages share one display name. A later corrected table
    # gives the proper explanation.
    #
    # A table is immutable once registered: a reference claims one table version
    # and keeps interpreting every cell through that version, even after the
    # intake switches to a newer table.
    class CharTable
      attr_reader :version, :label, :mappings, :interpreter, :drop_unmapped

      # @param version [String, Symbol] stable version id, e.g. 'v1-old'
      # @param mappings [Hash{String => String, nil}] raw token -> display text.
      #   A nil/false replacement explicitly discards the matched token.
      # @param interpreter [#call, nil] optional callable receiving the raw
      #   string and returning the interpreted string; overrides +mappings+.
      # @param drop_unmapped [Boolean] when true, raw characters/tokens without
      #   a mapping are discarded (the old table "舍掉不能显示字符"). When false
      #   (default), unmatched text passes through unchanged.
      def initialize(version, mappings = nil, interpreter: nil, drop_unmapped: false, label: nil)
        raise ArgumentError, 'CharTable 需要版本号' if version.nil? || version.to_s.empty?

        @version = version.to_s
        @label = label ? label.to_s : @version
        @mappings = normalize_mappings(mappings || {})
        @token_keys_sorted = @mappings.keys.sort_by { |token| -token.length }.freeze
        @interpreter = interpreter
        @drop_unmapped = drop_unmapped ? true : false
        freeze
      end

      alias id version
      alias name label

      # Interprets a raw sheet name or cell string through this table version.
      def interpret(raw)
        return '' if raw.nil?

        raw_text = raw.to_s
        return @interpreter.call(raw_text) if @interpreter

        interpret_by_mappings(raw_text)
      end

      alias display interpret
      alias call interpret

      def ==(other)
        other.is_a?(CharTable) && other.version == version
      end
      alias eql? ==

      def hash
        version.hash
      end

      def inspect
        "#<Roo::Xls::CharTable version=#{version.inspect} " \
          "mappings=#{mappings.size} drop_unmapped=#{drop_unmapped}>"
      end

      private

      def normalize_mappings(mappings)
        normalized = {}
        mappings.each do |raw_token, replacement|
          token = raw_token.to_s
          normalized[token] =
            if replacement.nil? || replacement == false
              nil
            else
              replacement.to_s
            end
        end
        normalized.freeze
      end

      def interpret_by_mappings(raw_text)
        result = +''
        position = 0

        while position < raw_text.length
          token = longest_matching_token(raw_text, position)
          if token
            replacement = @mappings[token]
            result << replacement unless replacement.nil?
            position += token.length
          elsif @drop_unmapped
            position += 1
          else
            result << raw_text[position]
            position += 1
          end
        end

        result
      end

      def longest_matching_token(raw_text, position)
        @token_keys_sorted.each do |token|
          return token if raw_text[position, token.length] == token
        end
        nil
      end
    end

    # A pass-through table: raw characters are their own explanation.
    class IdentityCharTable < CharTable
      def initialize(version = 'identity')
        super(version, {}, interpreter: ->(raw) { raw })
      end
    end

    CharacterTable = CharTable
  end
end
