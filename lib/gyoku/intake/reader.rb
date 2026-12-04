require "strscan"

module Gyoku
  module Intake
    # One physical XML attribute as read from the serialized Gyoku output.
    class ReadAttribute
      attr_reader :qname, :prefix, :local_name, :namespace_uri, :value,
                  :declaration, :declaration_prefix, :position

      def initialize(qname:, value:, namespace_uri:, position:, declaration: false,
                     declaration_prefix: nil)
        @qname = qname
        @value = value
        @namespace_uri = namespace_uri
        @position = position
        @declaration = declaration
        @declaration_prefix = declaration_prefix
        if qname.include?(":")
          @prefix, @local_name = qname.split(":", 2)
        else
          @prefix = nil
          @local_name = qname
        end
      end

      # The resolved attribute identity: [namespace URI, local name].
      # Unprefixed attributes resolve to a +nil+ URI even when a default
      # xmlns is in scope (the default namespace applies to elements only).
      def identity
        [@namespace_uri, @local_name]
      end

      def declaration?
        @declaration
      end

      def to_h
        {
          qname: @qname,
          prefix: @prefix,
          local_name: @local_name,
          namespace_uri: @namespace_uri,
          value: @value,
          declaration: @declaration,
          position: @position
        }
      end
    end

    # One element node in the read XML tree.
    class ReadNode
      attr_reader :path, :qname, :prefix, :local_name, :namespace_uri,
                  :attributes, :bindings, :parent_path, :sibling_index, :text

      def initialize(path:, qname:, namespace_uri:, attributes:, bindings:,
                     parent_path:, sibling_index:)
        @path = path
        @qname = qname
        @prefix = qname.include?(":") ? qname.split(":", 2).first : nil
        @local_name = qname.include?(":") ? qname.split(":", 2).last : qname
        @namespace_uri = namespace_uri
        @attributes = attributes
        @bindings = bindings
        @parent_path = parent_path
        @sibling_index = sibling_index
        @text = +""
      end

      def add_text(chunk)
        @text << chunk
      end

      def data_attributes
        @attributes.reject(&:declaration?)
      end

      def namespace_declarations
        @attributes.select(&:declaration?)
      end

      def attribute(qname)
        @attributes.find { |attribute| attribute.qname == qname }
      end

      def to_h
        {
          path: @path,
          qname: @qname,
          prefix: @prefix,
          local_name: @local_name,
          namespace_uri: @namespace_uri,
          parent_path: @parent_path,
          sibling_index: @sibling_index,
          bindings: @bindings.transform_keys { |key| key.nil? ? nil : key },
          attributes: @attributes.map(&:to_h),
          text: @text.empty? ? nil : @text
        }
      end
    end

    # The result of reading an XML document: elements in document (start-tag)
    # order plus lookup helpers.
    class ReadDocument
      attr_reader :nodes, :root, :engine

      def initialize(nodes, root:, engine: :namespace_scanner)
        @nodes = nodes
        @root = root
        @engine = engine
      end

      def node(path)
        @nodes.find { |node| node.path == path }
      end

      def each_node(&block)
        return enum_for(:each_node) unless block_given?
        @nodes.each(&block)
      end

      def to_h
        { engine: @engine, root: @root&.path, nodes: @nodes.map(&:to_h) }
      end
    end

    # A small, standards-correct namespace-aware XML reader used as the ground
    # truth for the Gyoku output. Unlike strict validating readers it does not
    # reject documents where two prefixes on one element expand to the same
    # attribute identity; the intake is precisely where that identity collision
    # is reconciled (override, duplicate rejection or pending column).
    #
    # The scanner understands the constructs Gyoku emits (elements, attributes,
    # namespace declarations, text, comments, PIs and CDATA) and resolves every
    # attribute's namespace against the declarations actually in scope at its
    # own node, including prefix rebinding on that node.
    class XmlReader
      NAME_START = /[A-Za-z_:]/.freeze
      NAME_CHAR = /[\w.\-:]/.freeze
      QNAME = /[A-Za-z_:][\w.\-:]*/.freeze

      module Entities
        MAP = {
          "amp" => "&", "lt" => "<", "gt" => ">",
          "quot" => '"', "apos" => "'"
        }.freeze

        module_function

        def decode(value)
          value.gsub(/&(?:([a-zA-Z][a-zA-Z0-9]*)|#(\d+)|#x([0-9a-fA-F]+));/) do
            if $1
              MAP.fetch($1, $&)
            elsif $2
              value_of_codepoint($2.to_i)
            else
              value_of_codepoint($3.to_i(16))
            end
          end
        end

        def value_of_codepoint(codepoint)
          [codepoint].pack("U") rescue $&
        end
      end

      class << self
        def read(xml)
          new(xml).parse
        end

        # Reads with REXML (the ordinary Ruby XML reader that ships with Gyoku's
        # dependencies). Raises REXML::ParseException for the deliberate
        # expanded-name collision; callers can fall back to #read.
        def read_with_rexml(xml)
          require "rexml/document"
          REXML::Document.new(xml)
        end
      end

      def initialize(xml)
        @source = xml.to_s
        @scanner = StringScanner.new(@source)
        @nodes = []
        @stack = []
        @counters = ::Hash.new { |hash, key| hash[key] = {} }
        @root = nil
      end

      def parse
        until @scanner.eos?
          if @scanner.scan(/<\?xml[^?]*\?>/)
            next
          elsif @scanner.scan(/<!--.*?-->/m)
            next
          elsif @scanner.scan(/<!\[CDATA\[(.*?)\]\]>/m)
            append_text(Entities.decode($1))
            next
          elsif @scanner.scan(/<\?.*?\?>/m)
            next
          elsif @scanner.scan(/<!DOCTYPE[^>]*>/i) || @scanner.scan(/<!DOCTYPE.*?\]>/m)
            next
          elsif @scanner.match?(/<\//)
            parse_end_tag
          elsif @scanner.match?(/</)
            parse_start_tag
          else
            chunk = @scanner.scan(/[^<]+/)
            append_text(chunk) if chunk
          end
        end
        ReadDocument.new(@nodes, root: @root, engine: :namespace_scanner)
      end

      private

      def parse_end_tag
        @scanner.pos += 1 # '<'
        @scanner.scan(%r{/})
        name = @scanner.scan(QNAME)
        @scanner.scan(/\s*/)
        @scanner.scan(/>/)
        @stack.pop if @stack.last&.qname == name
      end

      def parse_start_tag
        @scanner.pos += 1 # '<'
        qname = @scanner.scan(QNAME)
        raise "Invalid XML tag at position #{@scanner.pos}: #{@source[@scanner.pos, 40]}" unless qname

        raw_attributes = []
        self_closing = false
        loop do
          @scanner.scan(/\s+/)
          if @scanner.scan(%r{/>})
            self_closing = true
            break
          elsif @scanner.scan(/>/)
            break
          end

          attr_name = @scanner.scan(QNAME)
          unless attr_name
            # Skip any stray character to avoid an infinite loop on bad input.
            @scanner.pos += 1
            next
          end
          @scanner.scan(/\s*/)
          if @scanner.scan(/=/)
            @scanner.scan(/\s*/)
            quote = @scanner.scan(/["']/)
            raw_value = quote ? @scanner.scan(/.*?#{quote}/m)&.chomp(quote) : @scanner.scan(/[^\s>]+/)
            @scanner.scan(/\s*/)
          else
            raw_value = nil
          end
          raw_attributes << [attr_name, raw_value]
        end

        parent = @stack.last
        parent_path = parent&.path
        siblings = @counters[parent_path]
        index = (siblings[qname] || 0) + 1
        siblings[qname] = index
        path = "#{parent_path || ""}/#{qname}[#{index}]"

        bindings = (parent&.bindings || {}).dup
        declarations = {}
        raw_attributes.each do |name, raw_value|
          value = Entities.decode(raw_value || "")
          if name == "xmlns"
            bindings[nil] = value
            declarations[nil] = value
          elsif name.start_with?("xmlns:")
            prefix = name[6..]
            bindings[prefix] = value
            declarations[prefix] = value
          end
        end

        attributes = raw_attributes.each_with_index.map do |(name, raw_value), position|
          value = Entities.decode(raw_value || "")
          if name == "xmlns"
            ReadAttribute.new(qname: name, value: value, namespace_uri: value,
                              position: position, declaration: true, declaration_prefix: nil)
          elsif name.start_with?("xmlns:")
            prefix = name[6..]
            ReadAttribute.new(qname: name, value: value, namespace_uri: value,
                              position: position, declaration: true, declaration_prefix: prefix)
          elsif name.include?(":")
            prefix = name.split(":", 2).first
            ReadAttribute.new(qname: name, value: value,
                              namespace_uri: bindings[prefix], position: position)
          else
            # Unprefixed attributes are in NO namespace: the default xmlns does
            # not apply to attributes.
            ReadAttribute.new(qname: name, value: value, namespace_uri: nil,
                              position: position)
          end
        end

        element_uri = if qname.include?(":")
                        bindings[qname.split(":", 2).first]
                      else
                        bindings[nil]
                      end

        node = ReadNode.new(path: path, qname: qname, namespace_uri: element_uri,
                            attributes: attributes, bindings: bindings,
                            parent_path: parent_path, sibling_index: index)
        @nodes << node
        @root ||= node
        @stack.push(node) unless self_closing
      end

      def append_text(chunk)
        @stack.last&.add_text(Entities.decode(chunk))
      end
    end
  end
end
