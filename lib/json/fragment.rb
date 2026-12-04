# frozen_string_literal: true

module JSON
  # Raised when a JSON::Fragment cannot be checked for inclusion.
  #
  # The exception carries the offending fragment, its optional source label,
  # the JSONPath of the inclusion slot, and, for a second root value, the
  # byte offset at which that value starts.
  class FragmentError < GeneratorError
    attr_reader :fragment, :source, :json_path, :byte_offset, :reason

    def initialize(message, fragment: nil, source: nil, json_path: nil, byte_offset: nil, reason: nil)
      super(message, fragment)
      @fragment = fragment
      @source = source || (fragment.origin if fragment.respond_to?(:origin))
      @json_path = json_path
      @byte_offset = byte_offset
      @reason = reason
    end

    # The fragment bytes that failed to check, when they differ from the
    # invalid object recorded by the base exception.
    def fragment_json
      @fragment.respond_to?(:json) ? @fragment.json : @fragment
    end

  end

  # Raised when a checked fragment would make the surrounding document deeper
  # than +max_nesting+ allows.
  class FragmentNestingError < NestingError
    attr_reader :fragment, :source, :reason

    def initialize(message, fragment: nil, source: nil, json_path: nil, reason: :nesting)
      super(message)
      @fragment = fragment
      @source = source || (fragment.origin if fragment.respond_to?(:origin))
      @json_path = json_path
      @reason = reason
    end
  end

  # Internal support for checked JSON::Fragment inclusion.
  #
  # A fragment is scanned once, byte by byte. When +ascii_only+ is requested
  # only the contents of string literals are rewritten; number literals,
  # escapes, whitespace and every other byte are copied verbatim. The scan
  # does not build an object tree, so nesting depth and trailing roots are
  # checked without expanding the fragment.
  module FragmentSupport # :nodoc:
    WHITESPACE = [0x20, 0x09, 0x0A, 0x0D].freeze
    SIMPLE_ESCAPES = [0x22, 0x5C, 0x2F, 0x62, 0x66, 0x6E, 0x72, 0x74].freeze
    HEX_DIGITS = {
      "0" => 0, "1" => 1, "2" => 2, "3" => 3, "4" => 4, "5" => 5, "6" => 6, "7" => 7,
      "8" => 8, "9" => 9, "a" => 10, "b" => 11, "c" => 12, "d" => 13, "e" => 14, "f" => 15,
      "A" => 10, "B" => 11, "C" => 12, "D" => 13, "E" => 14, "F" => 15,
    }.freeze

    class Scanner
      def initialize(source, ascii_only, script_safe)
        @source = source
        @bytes = source.b
        @length = @bytes.bytesize
        @pos = 0
        @ascii_only = ascii_only
        @script_safe = script_safe
        @output = ascii_only ? String.new(capacity: @length, encoding: Encoding::BINARY) : nil
        @max_nesting = 0
      end

      def scan
        skip_whitespace
        error!("fragment does not contain a JSON value", @pos) if @pos >= @length

        parse_value(0)

        skip_whitespace
        if @pos < @length
          if value_start?(@pos)
            raise_fragment_error(
              "fragment contains a second JSON value starting at byte offset #{@pos}",
              :multiple_roots,
              @pos,
            )
          end
          error!("unexpected trailing character after JSON value", @pos)
        end

        if @output
          @output.force_encoding(Encoding::UTF_8)
        else
          @source
        end
      end

      attr_reader :max_nesting

      private

      def current_byte
        @bytes.getbyte(@pos)
      end

      def byte_at(index)
        @bytes.getbyte(index)
      end

      def copy_char
        @output << @bytes.getbyte(@pos) if @output
      end

      def copy_span(from, to)
        @output << @bytes.byteslice(from, to - from) if @output
      end

      def skip_whitespace
        while @pos < @length && WHITESPACE.include?(byte_at(@pos))
          copy_char if @output
          @pos += 1
        end
      end

      def value_start?(index)
        return false if index >= @length

        case byte_at(index)
        when 0x7B, 0x5B, 0x22, 0x2D, 0x74, 0x66, 0x6E, 0x30..0x39
          true
        else
          false
        end
      end

      def parse_value(depth)
        case current_byte
        when 0x7B # {
          parse_object(depth + 1)
        when 0x5B # [
          parse_array(depth + 1)
        when 0x22 # "
          parse_string
        when 0x2D, 0x30..0x39 # - or digit
          parse_number
        when 0x74 # t
          parse_literal("true")
        when 0x66 # f
          parse_literal("false")
        when 0x6E # n
          parse_literal("null")
        else
          error!("expected a JSON value", @pos)
        end
      end

      def enter(depth)
        @max_nesting = depth if depth > @max_nesting
      end

      def parse_object(depth)
        enter(depth)
        copy_char
        @pos += 1
        skip_whitespace

        if current_byte == 0x7D # }
          copy_char
          @pos += 1
          return
        end

        loop do
          skip_whitespace
          error!("expected an object key", @pos) unless current_byte == 0x22
          parse_string
          skip_whitespace
          error!("expected ':' after object key", @pos) unless current_byte == 0x3A # :
          copy_char
          @pos += 1
          skip_whitespace
          parse_value(depth)
          skip_whitespace

          case current_byte
          when 0x2C # ,
            copy_char
            @pos += 1
          when 0x7D # }
            copy_char
            @pos += 1
            return
          else
            error!("expected ',' or '}' in object", @pos)
          end
        end
      end

      def parse_array(depth)
        enter(depth)
        copy_char
        @pos += 1
        skip_whitespace

        if current_byte == 0x5D # ]
          copy_char
          @pos += 1
          return
        end

        loop do
          skip_whitespace
          parse_value(depth)
          skip_whitespace

          case current_byte
          when 0x2C # ,
            copy_char
            @pos += 1
          when 0x5D # ]
            copy_char
            @pos += 1
            return
          else
            error!("expected ',' or ']' in array", @pos)
          end
        end
      end

      def parse_number
        start = @pos

        if current_byte == 0x2D # -
          @pos += 1
          error!("invalid number: missing digit after '-'", @pos) if @pos >= @length
        end

        if current_byte == 0x30 # 0
          @pos += 1
          error!("invalid number: leading zero", @pos) if digit?(current_byte)
        elsif digit?(current_byte)
          @pos += 1 while digit?(current_byte)
        else
          error!("invalid number", @pos)
        end

        if current_byte == 0x2E # .
          @pos += 1
          error!("invalid number: missing fraction digit", @pos) unless digit?(current_byte)
          @pos += 1 while digit?(current_byte)
        end

        if current_byte == 0x65 || current_byte == 0x45 # e E
          @pos += 1
          @pos += 1 if current_byte == 0x2B || current_byte == 0x2D # + -
          error!("invalid number: missing exponent digit", @pos) unless digit?(current_byte)
          @pos += 1 while digit?(current_byte)
        end

        copy_span(start, @pos)
      end

      def parse_literal(literal)
        if @bytes.byteslice(@pos, literal.bytesize) == literal
          copy_span(@pos, @pos + literal.bytesize)
          @pos += literal.bytesize
        else
          error!("invalid literal", @pos)
        end
      end

      def parse_string
        # Locate the closing quote while validating and, when needed, rewriting
        # non-ASCII code points. Everything is appended inside this method so
        # the surrounding bytes are untouched.
        copy_char
        @pos += 1

        loop do
          error!("unterminated string", @pos) if @pos >= @length

          ch = current_byte
          case ch
          when 0x22 # closing quote
            copy_char
            @pos += 1
            return
          when 0x5C # backslash
            parse_escape
          when 0x00..0x1F
            error!("invalid control character in string", @pos)
          when 0x00..0x7F
            copy_char
            @pos += 1
          else
            parse_utf8_sequence
          end
        end
      end

      def parse_escape
        escape_at = @pos
        copy_char # backslash
        @pos += 1
        error!("incomplete escape sequence", @pos) if @pos >= @length

        code = current_byte
        unless SIMPLE_ESCAPES.include?(code) || code == 0x75 # u
          error!("invalid escape character", escape_at)
        end

        if code != 0x75
          copy_char
          @pos += 1
          return
        end

        # \uXXXX
        copy_char
        @pos += 1
        codepoint = read_hex4(escape_at)

        if codepoint >= 0xD800 && codepoint <= 0xDBFF
          # A leading surrogate must be followed by a trailing one.
          unless current_byte == 0x5C && byte_at(@pos + 1) == 0x75
            error!("incomplete surrogate pair", escape_at)
          end
          copy_char
          copy_char_at(@pos + 1)
          @pos += 2
          low = read_hex4(escape_at)
          unless low >= 0xDC00 && low <= 0xDFFF
            error!("invalid trailing surrogate", escape_at)
          end
        elsif codepoint >= 0xDC00 && codepoint <= 0xDFFF
          error!("unpaired trailing surrogate", escape_at)
        end
      end

      def copy_char_at(index)
        @output << @bytes.getbyte(index) if @output
      end

      def read_hex4(escape_at)
        digits = @bytes.byteslice(@pos, 4)
        unless digits && digits.bytesize == 4 && digits.each_byte.all? { |b| HEX_DIGITS.key?(b.chr) }
          error!("invalid unicode escape", escape_at)
        end

        value = 0
        4.times { |i| value = (value << 4) | HEX_DIGITS.fetch(digits.getbyte(i).chr) }
        copy_span(@pos, @pos + 4)
        @pos += 4
        value
      end

      def parse_utf8_sequence
        start = @pos
        ch = current_byte

        if ch < 0xC2 || ch > 0xF4
          error!("invalid UTF-8 byte sequence", start)
        end

        if ch <= 0xDF
          length = 2
          codepoint = ch & 0x1F
          min = 0x80
        elsif ch <= 0xEF
          length = 3
          codepoint = ch & 0x0F
          min = 0x800
        else
          length = 4
          codepoint = ch & 0x07
          min = 0x10000
        end

        error!("invalid UTF-8 byte sequence", start) if @pos + length > @length

        (1...length).each do |i|
          continuation = byte_at(@pos + i)
          unless continuation && continuation >= 0x80 && continuation <= 0xBF
            error!("invalid UTF-8 byte sequence", start)
          end
          codepoint = (codepoint << 6) | (continuation & 0x3F)
        end

        if codepoint < min || codepoint > 0x10FFFF || (codepoint >= 0xD800 && codepoint <= 0xDFFF)
          error!("invalid UTF-8 byte sequence", start)
        end

        if @ascii_only
          append_unicode_escape(codepoint)
        else
          copy_span(start, start + length)
        end

        @pos += length
      end

      def append_unicode_escape(codepoint)
        if codepoint <= 0xFFFF
          @output << format("\\u%04x", codepoint)
        else
          codepoint -= 0x10000
          high = 0xD800 + (codepoint >> 10)
          low = 0xDC00 + (codepoint & 0x3FF)
          @output << format("\\u%04x\\u%04x", high, low)
        end
      end

      def digit?(byte)
        byte && byte >= 0x30 && byte <= 0x39
      end

      def error!(message, offset)
        raise_fragment_error("#{message} at byte offset #{offset}", :invalid_json, offset)
      end

      def raise_fragment_error(message, reason, offset)
        raise FragmentEscape.new(message, reason, offset)
      end
    end

    class FragmentEscape < StandardError
      attr_reader :reason, :byte_offset

      def initialize(message, reason, byte_offset)
        super(message)
        @reason = reason
        @byte_offset = byte_offset
      end
    end

    module_function

    def json_path(segments)
      path = segments.filter_map do |segment|
        case segment
        when Integer
          "[#{segment}]"
        when String, Symbol
          segment = segment.to_s
          if !segment.valid_encoding?
            segment = segment.b.gsub(/["\\]/n, { '"' => '\\"', '\\' => '\\\\' }).force_encoding(Encoding::UTF_8)
            %{["#{segment}"]}
          elsif segment.match?(/\A[a-zA-Z\$\_][a-zA-Z\$\_0-9]*\z/)
            ".#{segment}"
          else
            segment = segment.gsub(/["\\]/, { '"' => '\\"', '\\' => '\\\\' })
            %{["#{segment}"]}
          end
        else
          next
        end
      end.join
      "$#{path}"
    end

    def source_description(fragment)
      if fragment.respond_to?(:source) && fragment.source
        "source #{fragment.source.inspect}"
      elsif fragment.respond_to?(:origin) && fragment.origin
        "source #{fragment.origin.inspect}"
      else
        json = fragment.json.to_s
        snippet = json.byteslice(0, 40)
        snippet += "..." if snippet.bytesize < json.bytesize
        "fragment #{snippet.inspect}"
      end
    end

    def render(fragment, depth, max_nesting, ascii_only, script_safe, segments)
      json = fragment.json
      json = String.try_convert(json) || raise(TypeError, "no implicit conversion of #{json.class} into String")
      # Hold the exact version that is checked. No later lookup of the
      # fragment's payload can change which bytes get emitted.
      json = json.dup

      if json.encoding == Encoding::ASCII_8BIT
        unless json.ascii_only?
          raise FragmentError.new(
            "invalid fragment #{source_description(fragment)} at #{json_path(segments)}: " \
            "non-ASCII bytes in ASCII-8BIT fragment",
            fragment: fragment,
            source: fragment.source || fragment.origin,
            json_path: json_path(segments),
            reason: :invalid_encoding,
          )
        end
      elsif json.encoding != Encoding::UTF_8 && json.encoding != Encoding::US_ASCII
        begin
          json = json.encode(Encoding::UTF_8)
        rescue Encoding::UndefinedConversionError, Encoding::InvalidByteSequenceError => error
          raise FragmentError.new(
            "invalid fragment #{source_description(fragment)} at #{json_path(segments)}: #{error.message}",
            fragment: fragment,
            source: fragment.source || fragment.origin,
            json_path: json_path(segments),
            reason: :invalid_encoding,
          )
        end
      end

      json.freeze
      scanner = Scanner.new(json, ascii_only, script_safe)
      result = scanner.scan
      fragment_depth = scanner.max_nesting
      return result if fragment_depth.zero? # scalar fragment

      limit = max_nesting ? max_nesting.to_i : 0
      if limit > 0 && depth + fragment_depth > limit
        attempted = depth + fragment_depth
        path = json_path(segments)
        description = source_description(fragment)
        raise FragmentNestingError.new(
          "nesting of #{attempted} is too deep for fragment #{description} at #{path}. " \
          "Did you try to serialize objects with circular references?",
          fragment: fragment,
          source: fragment.source || fragment.origin,
          json_path: path,
        )
      end

      result
    rescue FragmentEscape => escape
      path = json_path(segments)
      description = source_description(fragment)
      reason = escape.reason
      message =
        if reason == :multiple_roots
          "fragment #{description} at #{path} contains more than one JSON value; " \
          "the second value starts at byte offset #{escape.byte_offset}"
        else
          "invalid fragment #{description} at #{path}: #{escape.message}"
        end
      raise FragmentError.new(
        message,
        fragment: fragment,
        source: fragment.source || fragment.origin,
        json_path: path,
        byte_offset: escape.byte_offset,
        reason: reason,
      )
    end
  end

  # Called by the generator extension at each checked fragment inclusion slot.
  def self._render_checked_fragment(fragment, depth, max_nesting, ascii_only, script_safe, path)
    FragmentSupport.render(fragment, depth, max_nesting, ascii_only, script_safe, path)
  end
  private_class_method :_render_checked_fragment
end
