class Nori

  # A namespace-qualified identity for a position group or child field: the
  # actual namespace URI plus the local name. The XML prefix is presentation
  # only, so `pos:zone` in URI U1 and `oth:zone` in URI U2 are different
  # groups even though both strip to the local name `zone`.
  class PositionQName

    attr_reader :namespace_uri, :local_name

    def initialize(namespace_uri, local_name)
      @namespace_uri = namespace_uri.to_s.empty? ? nil : namespace_uri.to_s
      @local_name = local_name.to_s
    end

    # @param node [Nori::XMLUtilityNode] a parsed tree node carrying metadata
    # @return [PositionQName]
    def self.from_node(node)
      new(node.namespace_uri, node.local_name)
    end

    # Coerces a QName, a `[uri, local]` pair, a canonical `{uri}local`
    # string or a qualified `prefix:local` string (resolved with +scope+)
    # into a {PositionQName}.
    def self.parse(value, scope = {})
      return value if value.is_a?(PositionQName)
      return new(value[0], value[1]) if value.is_a?(Array)

      text = value.to_s
      if text.start_with?("{") && (closing = text.index("}"))
        new(text[1...closing], text[(closing + 1)..])
      elsif text.include?(":")
        prefix, local = text.split(":", 2)
        new(scope[prefix] || scope[prefix.to_s], local)
      else
        new(nil, text)
      end
    end

    def key
      [namespace_uri, local_name]
    end

    # Canonical string form used as a stable hash key and event identifier.
    def to_s
      namespace_uri ? "{#{namespace_uri}}#{local_name}" : local_name
    end

    alias inspect to_s

    def ==(other)
      other.is_a?(PositionQName) && key == other.key
    end

    alias eql? ==

    def hash
      key.hash
    end

    def bare
      local_name
    end

    def same_local?(name)
      local_name.downcase == name.to_s.downcase
    end
  end

  # The supplier's original supplement order number (原补单号). Precedence
  # in the merge follows this number, never the receipt order. Values like
  # `10`, `20` and `30` compare numerically; `BU-20261110-10` sorts by its
  # digit runs so embedded sequences keep their order.
  class PositionOrder
    include Comparable

    attr_reader :raw, :sort_key

    def initialize(raw)
      @raw = raw.to_s.strip
      @sort_key = self.class.natural_key(@raw)
    end

    def self.natural_key(value)
      value.to_s.scan(/\d+|\D+/).map do |token|
        token =~ /\A\d+\z/ ? [0, token.to_i] : [1, token.downcase]
      end
    end

    def <=>(other)
      return nil unless other.is_a?(PositionOrder)

      sort_key <=> other.sort_key
    end

    def to_s
      raw
    end

    def ==(other)
      other.is_a?(PositionOrder) && raw == other.raw
    end

    alias eql? ==

    def hash
      raw.hash
    end

    def numeric?
      raw =~ /\A-?\d+\z/
    end

    def numeric_value
      numeric? ? raw.to_i : nil
    end
  end
end
