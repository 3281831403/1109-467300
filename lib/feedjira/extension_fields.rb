# frozen_string_literal: true

module Feedjira
  # Builds one-off parser classes that understand extra fields without
  # changing any parser class globally.
  module ExtensionFields
    Declaration = Struct.new(:tag, :output, :level, :namespace, keyword_init: true)

    TAG_KEYS = %i[tag element name selector path xml tag_name xpath qname node].freeze
    OUTPUT_KEYS = %i[as to output key field attribute alias accessor].freeze
    LEVEL_KEYS = %i[from level scope target on source in type location belongs_to parent].freeze
    NAMESPACE_KEYS = %i[namespace ns uri].freeze

    GROUP_LEVELS = {
      "feed" => :feed,
      "feed_level" => :feed,
      "feed_element" => :feed,
      "entry" => :entry,
      "entry_level" => :entry,
      "entry_element" => :entry
    }.freeze

    DECLARATION_OPTIONS = {
      fields: nil,
      field: nil,
      declarations: nil,
      field_declarations: nil,
      extension_fields: nil,
      extension_specs: nil,
      extensions: nil,
      extra_fields: nil,
      extra_elements: nil,
      custom: nil,
      custom_fields: nil,
      custom_elements: nil,
      elements: nil,
      entry: :entry,
      entries: :entry,
      in_entries: :entry,
      entry_fields: :entry,
      entry_field: :entry,
      entry_elements: :entry,
      entry_declarations: :entry,
      custom_entry_fields: :entry,
      custom_entry_elements: :entry,
      feed: :feed,
      in_feed: :feed,
      feed_fields: :feed,
      feed_field: :feed,
      feed_elements: :feed,
      feed_declarations: :feed,
      custom_feed_fields: :feed,
      custom_feed_elements: :feed
    }.freeze

    module_function

    def extract(field_args, options)
      options = options.dup
      fields = options.delete(:fields)
      default_level = options.delete(:level) || options.delete(:from) ||
                      options.delete(:scope) || options.delete(:target)
      default_level = normalize_level(default_level) if default_level

      declarations = normalize_field_args(field_args, default_level)
      declarations.concat(normalize(fields, default_level)) unless fields.nil?
      declarations.concat(extract_declarations(options, default_level))
      declarations.uniq { |decl| [decl.tag, decl.output, decl.level, decl.namespace] }
    end

    def normalize_field_args(field_args, default_level)
      return field_args.flat_map { |value| normalize(value, default_level) } unless scalar_list?(field_args)

      normalize(field_args, default_level)
    end

    def scalar_list?(values)
      values.length > 1 && values.all? { |value| value.is_a?(String) || value.is_a?(Symbol) }
    end

    def extract_declarations(options, default_level = nil)
      declarations = []
      declarations.concat(normalize(options, default_level)) if declaration_hash?(options)

      options.each do |key, value|
        level = DECLARATION_OPTIONS[key.to_sym]
        next if level.nil? && !DECLARATION_OPTIONS.key?(key.to_sym)
        next if value == true || value == false

        declarations.concat(normalize(value, level || default_level))
      end

      declarations
    end

    def normalize(value, default_level = nil)
      case value
      when Hash
        normalize_hash(value, default_level)
      when Array
        normalize_array(value, default_level)
      else
        []
      end
    end

    def normalize_hash(value, default_level)
      return [] if value.empty?
      return [hash_declaration(value, default_level)].compact if declaration_hash?(value)

      value.flat_map do |key, item|
        level = GROUP_LEVELS[key.to_s]
        level ? normalize(item, level) : normalize_entry(key, item, default_level)
      end
    end

    def normalize_array(value, default_level)
      return [] if value.empty?

      if value.all? { |item| item.is_a?(Hash) || item.is_a?(Array) }
        value.flat_map { |item| normalize(item, default_level) }
      else
        [array_declaration(value, default_level)]
      end
    end

    def normalize_entry(key, item, default_level)
      case item
      when Hash then entry_hash(key, item, default_level)
      when Array then [array_declaration(item, default_level, key)]
      when String, Symbol then [scalar_declaration(key, item, default_level)]
      else []
      end
    end

    def entry_hash(key, item, default_level)
      return nested_level(key, item, default_level) if nested_level_hash?(item)
      return keyed_tag_hash(key, item, default_level) if keyed_tag_hash?(key, item)

      if declaration_hash?(item)
        tag = declaration_tag(item, key)
        return [hash_declaration(item.merge(tag: tag), default_level, key)]
      end
      return output_level_hash(key, item, default_level) if output_level_hash?(item)

      [hash_declaration({ tag: key }.merge(item), default_level, key)]
    end

    def keyed_tag_hash?(key, item)
      !tag_like?(key) && !GROUP_LEVELS.key?(key.to_s) &&
        item.length == 1 && tag_like?(item.keys.first)
    end

    def keyed_tag_hash(key, item, default_level)
      tag, value = item.first
      output = GROUP_LEVELS.key?(value.to_s) ? key : tag
      level = GROUP_LEVELS[value.to_s]
      [hash_declaration({ tag: tag, as: output }, level || default_level)]
    end

    def nested_level(key, item, default_level)
      level, tag = item.first
      [Declaration.new(tag: tag.to_s, output: key.to_s,
                       level: GROUP_LEVELS[level.to_s] || default_level || :entry)]
    end

    def output_level_hash(key, item, default_level)
      item.map do |output, level|
        Declaration.new(tag: key.to_s, output: output.to_s,
                        level: GROUP_LEVELS[level.to_s] || default_level || :entry)
      end
    end

    def scalar_declaration(key, item, default_level)
      key = key.to_s
      item = item.to_s

      if preference_tag?(key, item)
        hash_declaration({ tag: key, as: item }, default_level)
      elsif preference_tag?(item, key)
        hash_declaration({ tag: item, as: key }, default_level)
      else
        hash_declaration({ tag: key, as: item }, default_level)
      end
    end

    def hash_declaration(value, default_level, fallback_output = nil)
      symbol = value.transform_keys(&:to_sym)
      tag = TAG_KEYS.filter_map { |name| symbol[name] }.first
      return if tag.nil?

      namespace = NAMESPACE_KEYS.filter_map { |name| symbol[name] }.first
      output = OUTPUT_KEYS.filter_map { |name| symbol[name] }.first || fallback_output || tag
      level = level_from_hash(symbol) || default_level || :entry
      Declaration.new(tag: tag.to_s, output: output.to_s, level: level.to_sym,
                      namespace: namespace&.to_s)
    end

    def array_declaration(value, default_level, output = nil)
      items = value.map(&:to_s)
      level = extract_level!(items) || default_level || :entry
      if output
        tag = items.first || output
      else
        tag = items.first
        output = items[1] || tag
      end
      Declaration.new(tag: tag, output: output, level: level.to_sym)
    end

    def extract_level!(items)
      index = items.index { |item| GROUP_LEVELS.key?(item) }
      return unless index

      items.delete_at(index)
    end

    def level_from_hash(symbol)
      explicit = LEVEL_KEYS.filter_map { |name| symbol[name] }.first
      return normalize_level(explicit) if explicit

      return :feed if symbol[:feed] == true || symbol[:feed_level] == true
      return :entry if symbol[:entry] == true || symbol[:entry_level] == true
    end

    def normalize_level(value)
      GROUP_LEVELS[value.to_s] || value.to_sym
    end

    def declaration_hash?(value)
      keys = value.keys.map(&:to_sym)
      (keys & (TAG_KEYS + NAMESPACE_KEYS)).any?
    end

    def nested_level_hash?(value)
      value.length == 1 && GROUP_LEVELS.key?(value.keys.first.to_s)
    end

    def output_level_hash?(value)
      value.any? && value.values.all? { |item| GROUP_LEVELS.key?(item.to_s) }
    end

    def declaration_tag(item, key)
      TAG_KEYS.filter_map { |name| item[name] || item[name.to_s] }.first || key
    end

    def preference_tag?(candidate, other)
      tag_like?(candidate) && !tag_like?(other) && other != other.to_s.upcase
    end

    def tag_like?(value)
      value.to_s.include?(":") || value.to_s.start_with?("{")
    end

    def scoped_class(base, declarations, xml = nil)
      declarations = resolve_namespaces(declarations, xml) if xml
      declarations = declarations.select(&:tag)

      feed_declarations, entry_declarations = declarations.partition { |decl| decl.level == :feed }
      scoped = build_subclass(base)

      apply_declarations(scoped, feed_declarations)
      apply_entry_declarations(scoped, entry_declarations)

      scoped
    end

    def resolve_namespaces(declarations, xml)
      prefixes = namespace_prefixes(xml)
      declarations.map do |decl|
        decl.dup.tap { |resolved| resolved.tag = namespaced_tag(decl, prefixes) }
      end
    end

    def namespace_prefixes(xml)
      xml.scan(/xmlns:([A-Za-z_][\w.-]*)\s*=\s*["']([^"']+)["']/).to_h
    end

    def namespaced_tag(decl, prefixes)
      tag = decl.tag.to_s
      return tag if tag.include?(":") && !tag.start_with?("{")

      uri, local = clark_tag(tag)
      namespace = decl.namespace || uri
      prefix = prefix_for(namespace, prefixes)
      tag = local || tag
      prefix ? "#{prefix}:#{tag}" : tag
    end

    def clark_tag(tag)
      match = tag.match(/\A\{([^}]*)\}(.+)\z/)
      [match[1], match[2]] if match
    end

    def prefix_for(namespace, prefixes)
      return namespace if prefixes.key?(namespace)

      prefixes.key(namespace)
    end

    def build_subclass(base)
      scoped = Class.new(base)
      scoped.include(ExtensionValues)
      copy_config(scoped, base)
      copy_preprocess_flag(scoped, base)
      scoped
    end

    def copy_preprocess_flag(scoped, base)
      return unless base.instance_variable_defined?(:@preprocess_xml)

      scoped.instance_variable_set(:@preprocess_xml, base.instance_variable_get(:@preprocess_xml))
    end

    def apply_entry_declarations(scoped_feed, declarations)
      scoped_entries = {}

      collection_configs(scoped_feed).each do |config|
        entry_class = scoped_entries[config.data_class] ||=
          build_entry_subclass(config.data_class, declarations)
        config.instance_variable_set(:@class, entry_class)
      end
    end

    def collection_configs(scoped_feed)
      scoped_feed.sax_config.collection_elements.values.flatten.select { |config| entry_collection?(config) }
    end

    def entry_collection?(config)
      config.accessor == "entries" && config.data_class.is_a?(Class)
    end

    def scoped_entry_class(base, declarations)
      entry_declarations = declarations.select { |decl| decl.tag && decl.level == :entry }
      build_entry_subclass(base, entry_declarations)
    end

    def build_entry_subclass(base, declarations)
      scoped = build_subclass(base)
      apply_declarations(scoped, declarations)
      scoped
    end

    def copy_config(target, source)
      config = SAXMachine::SAXConfig.new
      copy_hash_of_arrays(config.top_level_elements, source.sax_config.top_level_elements)
      copy_hash_of_arrays(config.collection_elements, source.sax_config.collection_elements)
      config.top_level_attributes.concat(source.sax_config.top_level_attributes)
      config.top_level_element_value.concat(source.sax_config.top_level_element_value)
      config.ancestors.concat(source.sax_config.ancestors)
      target.instance_variable_set(:@sax_config, config)
    end

    def copy_hash_of_arrays(target, source)
      source.each { |key, configs| target[key] = configs.map(&:dup) }
    end

    def apply_declarations(scoped, declarations)
      record_extension_declarations(scoped, declarations)
      declarations.each_with_index do |decl, index|
        existing = existing_alias(scoped, decl.tag)
        if existing
          alias_extension(scoped, decl, existing)
        else
          attribute = "__feedjira_extension_#{index}_#{decl.output}"
          define_extension_writer(scoped, decl, attribute)
          scoped.element(decl.tag, as: attribute)
        end
        define_extension_reader(scoped, decl)
      end
    end

    def existing_alias(scoped, tag)
      config = scoped.sax_config.element_config_for_tag(tag, {})
      config&.as
    end

    def alias_extension(scoped, decl, existing)
      output = decl.output
      scoped.send(:define_method, :"#{existing}=") do |value|
        extensions[output] = value
        super(value)
      end
    end

    def record_extension_declarations(scoped, declarations)
      scoped.instance_variable_set(:@__feedjira_extension_declarations,
                                   declarations.to_h { |decl| [decl.output, true] })
      scoped.define_singleton_method(:extension_declared?) do |name|
        instance_variable_get(:@__feedjira_extension_declarations).key?(name.to_s)
      end
    end

    def define_extension_writer(scoped, decl, attribute)
      scoped.send(:define_method, attribute) { extension(decl.output) }
      scoped.send(:define_method, :"#{attribute}=") do |value|
        extensions[decl.output] = value
      end
    end

    def define_extension_reader(scoped, decl)
      output = decl.output
      define_method_unless_defined(scoped, output) { extension(output) }
      define_method_unless_defined(scoped, "#{output}?") { extension?(output) }
      define_method_unless_defined(scoped, "has_#{output}?") { extension?(output) }
    end

    def define_method_unless_defined(scoped, name, &block)
      scoped.send(:define_method, name, &block) unless scoped.method_defined?(name)
    end

    def parse_scoped(scoped_class, xml, *legacy_args, &block)
      scoped_class.new.parse(xml, *legacy_args, &block)
    end
  end

  # Hash-like extension storage that accepts string and symbol names.
  class ExtensionHash < Hash
    def self.[](*args)
      target = new
      values = args.length == 1 ? args.first : args
      if values.is_a?(Hash)
        target.update(values)
      else
        pairs = values.empty? || values.first.is_a?(Array) ? values : values.each_slice(2)
        pairs.each { |key, value| target[key] = value }
      end
      target
    end

    def update(*others)
      others.each do |other|
        pairs = other.is_a?(Array) ? pair_entries(other) : other.each_pair
        pairs.each { |key, value| self[key] = value }
      end
      self
    end
    alias merge! update

    def pair_entries(list)
      return [] if list.empty?

      list.first.is_a?(Array) ? list : list.each_slice(2)
    end

    def [](key)
      super(normalize_key(key))
    end

    def []=(key, value)
      super(normalize_key(key), value)
    end
    alias store []=

    def merge(*others)
      dup.update(*others)
    end

    def fetch(key, *args, &block)
      super(normalize_key(key), *args, &block)
    end

    def key?(key)
      super(normalize_key(key))
    end
    alias has_key? key?
    alias include? key?
    alias member? key?

    def delete(key, &block)
      super(normalize_key(key), &block)
    end

    def dig(key, *rest)
      super(normalize_key(key), *rest)
    end

    def values_at(*keys)
      super(*keys.map { |key| normalize_key(key) })
    end

    def slice(*keys)
      self.class[keys.to_h { |key| [normalize_key(key), self[key]] }]
    end

    def to_h
      each_with_object({}) { |(key, value), hash| hash[key] = value }
    end

    private

    def normalize_key(key)
      key.is_a?(Symbol) ? key : key.to_s.to_sym
    end
  end

  # Mixed into the one-off classes built by ExtensionFields.
  module ExtensionValues
    def extensions
      @__feedjira_extensions ||= ExtensionHash.new
    end

    def extension(name)
      extensions[name]
    end
    alias extension_value extension
    alias custom_field extension
    alias custom_element extension
    alias parse_extension extension

    def extension?(name)
      extensions.key?(name)
    end
    alias extension_seen? extension?
    alias custom_field? extension?
    alias has_extension? extension?
    alias has_custom_field? extension?

    def extension_names
      extensions.keys
    end

    def extensions?
      !extensions.empty?
    end

    def extension_value!(name)
      extensions.fetch(name)
    end

    def [](field)
      key = field.to_s
      return extension(key) if extension_declared?(key)

      value = instance_variable_get(:"@#{key}")
      value.nil? ? extension(key) : value
    end

    def []=(field, value)
      key = field.to_s
      if extension_declared?(key)
        extensions[key] = value
      else
        instance_variable_set(:"@#{key}", value)
      end
    end

    def extension_declared?(name)
      if self.class.respond_to?(:extension_declared?)
        self.class.extension_declared?(name)
      else
        false
      end
    end
  end
end
