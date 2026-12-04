require_relative "contract"
require "gyoku/xml_key"

module Gyoku
  module Intake
    # One attribute specification traced from the Ruby input that Gyoku turns
    # into XML. Every spec keeps its source layer so the intake can tell an
    # +:attributes!+ occurrence from an explicit +@+ occurrence and preserve
    # originals that Gyoku's own qname merge suppressed before serialization.
    class TraceAttr
      attr_reader :qname, :value, :layer, :emitted, :suppressed_by, :array_index

      def initialize(qname:, value:, layer:, emitted: true, suppressed_by: nil, array_index: nil)
        @qname = qname
        @value = value
        @layer = layer
        @emitted = emitted
        @suppressed_by = suppressed_by
        @array_index = array_index
      end

      def emitted?
        @emitted
      end

      def mark_suppressed!(suppressed_by_qname)
        @emitted = false
        @suppressed_by = suppressed_by_qname
      end

      def to_h
        {
          qname: @qname,
          value: @value,
          layer: @layer,
          emitted: @emitted,
          suppressed_by: @suppressed_by,
          array_index: @array_index
        }.compact
      end
    end

    # The traced counterpart of a ReadNode: same stable path, the attribute
    # specs Gyoku sourced for the tag and the namespace bindings in scope.
    class TraceNode
      attr_reader :path, :tag, :attrs, :bindings, :parent_path

      def initialize(path:, tag:, attrs:, bindings:, parent_path:)
        @path = path
        @tag = tag
        @attrs = attrs
        @bindings = bindings
        @parent_path = parent_path
      end

      def emitted_attrs
        @attrs.select(&:emitted?)
      end

      def attr_for(qname)
        @attrs.find { |attr| attr.qname == qname && attr.emitted? }
      end

      def to_h
        {
          path: @path,
          tag: @tag,
          parent_path: @parent_path,
          bindings: @bindings,
          attrs: @attrs.map(&:to_h)
        }
      end
    end

    # Complete Ruby-side provenance trace for one Gyoku document.
    class Trace
      attr_reader :nodes

      def initialize(nodes)
        @nodes = nodes
        @by_path = nodes.each_with_object({}) { |node, out| out[node.path] = node }
      end

      def node(path)
        @by_path[path]
      end

      def to_h
        { nodes: @nodes.map(&:to_h) }
      end
    end

    # Walks the Ruby hash using the same attribute sourcing rules as
    # Gyoku::Hash#iterate_with_xml and Gyoku::Array#iterate_array, while
    # assigning the same node paths the XML reader computes.
    class ProvenanceTracer
      LAYER_AT = :at
      LAYER_ATTRIBUTES_BANG = :attributes_bang

      def self.trace(hash, options = {})
        new(hash, options).run
      end

      def initialize(hash, options = {})
        @root = hash
        @options = options || {}
        @nodes = []
        @counters = ::Hash.new { |hash, key| hash[key] = {} }
        @bindings_by_path = {}
      end

      def run
        trace_hash(@root, nil, nil)
        Trace.new(@nodes)
      end

      private

      def trace_hash(hash, parent_path, inherited_bindings)
        return unless hash.is_a?(::Hash)

        attrs_bang = hash[:attributes!] || hash["attributes!"] || {}
        order_keys = element_keys(hash)

        order_keys.each do |key|
          tag = Gyoku::XMLKey.create(key, @options)
          value = hash[key]
          container = normalize_attr_map(lookup_attributes_bang(attrs_bang, key))

          if value.is_a?(::Array)
            trace_array(value, tag, parent_path, container, inherited_bindings)
          elsif value.is_a?(::Hash)
            path = allocate_path(parent_path, tag)
            specs, bindings = build_node_specs(container, extract_explicit_attrs(value),
                                               inherited_bindings)
            record_node(path, tag, specs, bindings, parent_path)
            trace_hash(value, path, bindings)          else
            path = allocate_path(parent_path, tag)
            specs = container.map { |qname, raw| TraceAttr.new(qname: qname, value: raw, layer: LAYER_ATTRIBUTES_BANG) }
            bindings = compute_bindings(inherited_bindings, specs)
            record_node(path, tag, specs, bindings, parent_path)
          end
        end
      end

      def trace_array(array, tag, parent_path, container, inherited_bindings)
        array.each_with_index do |item, index|
          path = allocate_path(parent_path, tag)
          base_specs = indexed_container_specs(container, index)
          item_at = item.is_a?(::Hash) ? extract_explicit_attrs(item).transform_values { |v| v.to_s } : {}

          specs = merge_layer_specs(base_specs, item_at)
          bindings = compute_bindings(inherited_bindings, specs)
          record_node(path, tag, specs, bindings, parent_path)

          if item.is_a?(::Hash)
            trace_hash(item, path, bindings)
          elsif item.is_a?(::Array)
            nested = item
            nested.each_with_index do |nested_item, nested_index|
              nested_path = allocate_path(path, Gyoku::Array::NESTED_ELEMENT_NAME)
              nested_specs = if nested_item.is_a?(::Hash)
                               extract_explicit_attrs(nested_item).map do |qname, val|
                                 TraceAttr.new(qname: qname, value: val.to_s, layer: LAYER_AT,
                                               array_index: nested_index)
                               end
                             else
                               []
                             end
              nested_bindings = compute_bindings(bindings, nested_specs)
              record_node(nested_path, Gyoku::Array::NESTED_ELEMENT_NAME, nested_specs,
                          nested_bindings, path)
              trace_hash(nested_item, nested_path, nested_bindings) if nested_item.is_a?(::Hash)
            end
          end
        end
      end

      # Applies Gyoku::Array#tag_attributes: Array attribute values are picked
      # per index; falsey per-index values are omitted.
      def indexed_container_specs(container, index)
        container.filter_map do |qname, raw|
          value = raw.is_a?(::Array) ? raw[index] : raw
          next if value.nil? || value == false
          TraceAttr.new(qname: qname, value: value, layer: LAYER_ATTRIBUTES_BANG, array_index: index)
        end
      end

      # Merges :attributes! specs with @ specs using the "@ wins by qname"
      # rule. Losing :attributes! specs are retained as non-emitted evidence.
      def merge_layer_specs(base_specs, at_attrs)
        specs = base_specs.dup
        at_qnames = at_attrs.keys
        specs.each do |spec|
          spec.mark_suppressed!(spec.qname) if at_qnames.include?(spec.qname)
        end
        at_attrs.each do |qname, value|
          specs << TraceAttr.new(qname: qname, value: value, layer: LAYER_AT)
        end
        specs
      end

      # For a hash-valued element node, Gyoku merges the container
      # :attributes! map with the @ keys found inside the value hash.
      def build_node_specs(container, at_attrs, inherited_bindings)
        base_specs = container.map { |qname, raw| TraceAttr.new(qname: qname, value: raw, layer: LAYER_ATTRIBUTES_BANG) }
        specs = merge_layer_specs(base_specs, at_attrs)
        bindings = compute_bindings(inherited_bindings, specs)
        [specs, bindings]
      end

      def extract_explicit_attrs(hash)
        hash.each_with_object({}) do |(key, value), out|
          name = key.to_s
          next unless name.start_with?("@")
          out[name[1..]] = value
        end
      end

      def normalize_attr_map(attr_hash)
        return {} unless attr_hash.is_a?(::Hash)
        attr_hash.each_with_object({}) { |(key, value), out| out[key.to_s] = value }
      end

      def lookup_attributes_bang(attrs_bang, key)
        return attrs_bang[key] if attrs_bang.key?(key)
        string_key = key.to_s
        return attrs_bang[string_key] if attrs_bang.key?(string_key)
        symbol_key = string_key.to_sym
        attrs_bang[symbol_key]
      end

      # Mirrors Gyoku::Hash#order for traversal purposes: honors :order!, drops
      # the control keys and the explicit "@" attributes from element iteration,
      # and keeps insertion order otherwise.
      def element_keys(hash)
        order = hash[:order!] || hash["order!"]
        if order.is_a?(::Array)
          order.reject { |key| key.to_s.start_with?("@") }.dup
        else
          hash.keys.reject do |key|
            name = key.to_s
            %w[:attributes! attributes! :order! order! :content! content!].include?(name) ||
              name.start_with?("@")
          end
        end
      end

      def allocate_path(parent_path, tag)
        siblings = @counters[parent_path]
        index = (siblings[tag] || 0) + 1
        siblings[tag] = index
        "#{parent_path || ""}/#{tag}[#{index}]"
      end

      def compute_bindings(inherited, specs)
        bindings = (inherited || {}).dup
        specs.each do |spec|
          next unless spec.emitted?
          name = spec.qname
          value = spec.value.to_s
          if name == "xmlns"
            bindings[nil] = value
          elsif name.start_with?("xmlns:")
            bindings[name[6..]] = value
          end
        end
        bindings
      end

      def record_node(path, tag, specs, bindings, parent_path)
        @bindings_by_path[path] = bindings
        @nodes << TraceNode.new(path: path, tag: tag, attrs: specs, bindings: bindings,
                                parent_path: parent_path)
      end
    end
  end
end
