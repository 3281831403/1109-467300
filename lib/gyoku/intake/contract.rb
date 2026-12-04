module Gyoku
  module Intake
    # A single publicly releasable column of an upstream field contract.
    #
    # Every column is identified by the *attribute* namespace URI and local
    # name as resolved at the actual XML node (prefix literals are irrelevant),
    # and carries the field name it is published under in the new schema.
    class Column
      TYPES = %i[string integer decimal boolean date_time enum].freeze

      attr_reader :field, :namespace_uri, :local_name, :type, :allowed_values,
                  :required, :selection, :note

      def initialize(field:, namespace_uri:, local_name:, type: :string,
                     values: nil, allowed: nil, required: false,
                     selection: nil, note: nil, **_options)
        @field = field.to_s
        @namespace_uri = normalize_uri(namespace_uri)
        @local_name = local_name.to_s
        @type = normalize_type(type)
        @allowed_values = Array(values || allowed).map(&:to_s) unless (values || allowed).nil?
        @required = required
        @selection = selection
        @note = note
      end

      # Builds a Column from a plain Hash (string or symbol keys). This lets
      # field contracts be expressed as JSON/YAML/Ruby data without coupling
      # the intake to a particular contract loader.
      def self.from_h(data)
        data = stringify_keys(data)
        new(
          field: data["field"] || data["name"] || data["output"] || data["target"] ||
                 data["publish_as"] || data["column"],
          namespace_uri: data["namespace_uri"] || data["namespace-uri"] ||
                         data["namespace"] || data["uri"] || data["ns"],
          local_name: data["local_name"] || data["local-name"] || data["local"] ||
                      data["attr"] || data["attribute"],
          type: data["type"] || data["data_type"] || data["value_type"] || :string,
          values: data["values"] || data["allowed_values"] || data["allowed"],
          required: data.fetch("required", false),
          selection: data["selection"] || data["choice"] || data["pick"]
        )
      end

      # The canonical identity of the source attribute: [namespace URI, local name].
      # A +nil+ URI means an unprefixed attribute, which per the XML Namespaces
      # specification never inherits the default namespace.
      def identity
        [@namespace_uri, @local_name]
      end

      def identity_key
        identity
      end

      # Validates +raw_value+ against the column's type permission. Returns
      # +[coerced_value, nil]+ on success or +[nil, reason]+ when the value is
      # not admitted by the contract.
      def admit(raw_value)
        raw = raw_value.nil? ? nil : raw_value.to_s
        case @type
        when :string
          [raw, nil]
        when :integer
          return [nil, :type_mismatch] unless raw && /\A[+-]?\d+\z/.match?(raw.strip)
          [Integer(raw.strip, 10), nil]
        when :decimal
          return [nil, :type_mismatch] unless raw && /\A[+-]?(\d+\.\d+|\d+|\.\d+)([eE][+-]?\d+)?\z/.match?(raw.strip)
          [Float(raw.strip), nil]
        when :boolean
          case raw&.strip
          when "true", "1", "yes" then [true, nil]
          when "false", "0", "no" then [false, nil]
          else [nil, :type_mismatch]
          end
        when :date_time
          return [raw, nil] if raw.nil? || iso_date_time?(raw)
          [nil, :type_mismatch]
        when :enum
          return [nil, :type_mismatch] unless @allowed_values.empty? || @allowed_values.include?(raw)
          [raw, nil]
        else
          [raw, nil]
        end
      end

      def to_h
        {
          field: @field,
          namespace_uri: @namespace_uri,
          local_name: @local_name,
          type: @type,
          allowed_values: @allowed_values,
          required: @required,
          selection: @selection,
          note: @note
        }.compact
      end

      private

      def normalize_uri(uri)
        return nil if uri.nil?
        uri = uri.to_s
        uri.empty? ? nil : uri
      end

      def normalize_type(type)
        normalized = type.to_s.tr("-", "_").to_sym
        TYPES.include?(normalized) ? normalized : :string
      end

      def iso_date_time?(value)
        require "date"
        DateTime.iso8601(value) rescue false
      end

      def self.stringify_keys(hash)
        hash.each_with_object({}) { |(key, value), out| out[key.to_s] = value }
      end
    end

    # A versioned field contract: the set of columns one upstream version is
    # allowed to publish, keyed by attribute identity.
    class Contract
      attr_reader :version, :name, :columns

      def initialize(version:, columns: [], name: nil)
        @version = version.to_s
        @name = name || @version
        @columns = Array(columns).map { |column| column.is_a?(Column) ? column : Column.from_h(column) }
      end

      def self.from_h(data)
        data = data.each_with_object({}) { |(key, value), out| out[key.to_s] = value }
        new(
          version: data["version"] || data["source"] || data["system"] || data["name"] || "default",
          name: data["name"],
          columns: data["columns"] || data["fields"] || []
        )
      end

      # Wraps a Contract, a plain contract Hash, or anything duck-typing the
      # contract interface into a Contract.
      def self.wrap(contract)
        return contract if contract.is_a?(Contract)
        return Contract.from_h(contract) if contract.is_a?(::Hash)
        if contract.respond_to?(:columns) && contract.respond_to?(:version)
          columns = Array(contract.columns).map do |column|
            column.is_a?(Column) ? column : Column.from_h(column.respond_to?(:to_h) ? column.to_h : column)
          end
          Contract.new(version: contract.version, name: contract.respond_to?(:name) ? contract.name : nil,
                       columns: columns)
        else
          raise ArgumentError, "Unsupported field contract: #{contract.inspect}"
        end
      end

      def identities
        @columns.map(&:identity)
      end

      def columns_for(identity)
        @columns.select { |column| column.identity == identity }
      end

      # All columns publishing to +field_name+. A new contract may map several
      # distinct valid attributes onto the same public column; the intake then
      # has to resolve (or park) that column.
      def columns_for_field(field_name)
        @columns.select { |column| column.field == field_name.to_s }
      end

      def to_h
        { version: @version, name: @name, columns: @columns.map(&:to_h) }
      end
    end

    # A collection of versioned contracts (the two exact contracts of the two
    # legacy supply systems, for example).
    class ContractSet
      attr_reader :contracts

      def initialize(contracts)
        @contracts = Array(contracts).map { |contract| Contract.wrap(contract) }
      end

      def self.wrap(contracts)
        return contracts if contracts.is_a?(ContractSet)
        return ContractSet.new([contracts]) if contracts.is_a?(Contract) || contracts.is_a?(::Hash) ||
                                               (contracts.respond_to?(:columns) && contracts.respond_to?(:version))
        ContractSet.new(Array(contracts))
      end

      def for_version(version)
        @contracts.find { |contract| contract.version == version.to_s }
      end

      def each(&block)
        @contracts.each(&block)
      end

      def to_a
        @contracts
      end

      def to_h
        { contracts: @contracts.map(&:to_h) }
      end
    end
  end
end
