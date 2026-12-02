module Groupdate
  module Summary
    OPERATIONS = [:count, :sum]

    class Row
      attr_reader :values, :buckets, :raw_buckets, :value, :declarations

      def initialize(declarations:, values:, buckets:, raw_buckets:, value:)
        @declarations = declarations
        @values = values
        @buckets = buckets
        @raw_buckets = raw_buckets
        @value = value
      end

      def keys
        bucket_keys
      end

      def display
        values
      end

      alias_method :labels, :display
      alias_method :display_values, :display

      def bucket(index = nil)
        index.nil? ? first_bucket(buckets) : bucket_at(buckets, index)
      end

      def raw_bucket(index = nil)
        index.nil? ? first_bucket(raw_buckets) : bucket_at(raw_buckets, index)
      end

      alias_method :key, :bucket
      alias_method :raw_key, :raw_bucket
      alias_method :bucket_key, :bucket
      alias_method :raw_bucket_key, :raw_bucket
      alias_method :source_bucket, :raw_bucket

      def bucket_keys
        buckets
      end

      def raw_bucket_keys
        raw_buckets
      end

      def aggregate
        value
      end

      def bucket_for(field)
        bucket_at(buckets, field)
      end

      def raw_bucket_for(field)
        bucket_at(raw_buckets, field)
      end

      def bucket_map
        declarations.each_index.each_with_object({}) do |index, result|
          next unless declarations[index][:field]

          result[declarations[index][:field]] = buckets[index]
        end
      end

      def raw_bucket_map
        declarations.each_index.each_with_object({}) do |index, result|
          next unless declarations[index][:field]

          result[declarations[index][:field]] = raw_buckets[index]
        end
      end

      def [](key)
        case key
        when Integer, Range
          values[key]
        when :values, :display, :labels, :display_values
          values
        when :buckets, :bucket_keys, :keys
          buckets
        when :raw_buckets, :raw_bucket_keys
          raw_buckets
        when :value, :aggregate, :sum, :count
          value
        when :bucket, :bucket_key, :key
          bucket
        when :raw_bucket, :raw_bucket_key, :raw_key
          raw_bucket
        when :declarations
          declarations
        when :bucket_map
          bucket_map
        when :raw_bucket_map
          raw_bucket_map
        else
          indexes = declarations.each_index.select { |index| declarations[index][:field].to_s == key.to_s }
          case indexes.size
          when 0
            public_send(key) if respond_to?(key)
          when 1
            values[indexes.first]
          else
            indexes.map { |index| values[index] }
          end
        end
      end

      def to_h
        {
          values: values,
          buckets: buckets,
          raw_buckets: raw_buckets,
          value: value
        }
      end

      def to_a
        values
      end

      def deconstruct_keys(_keys)
        to_h
      end

      def ==(other)
        if other.is_a?(Hash)
          to_h == other
        elsif other.is_a?(Array) && other.size == 2 && other[0].is_a?(Array)
          [values, value] == other
        else
          super
        end
      end

      def inspect
        "#<#{self.class.name} values=#{values.inspect} buckets=#{buckets.inspect} value=#{value.inspect}>"
      end

      private

      def first_bucket(collection)
        declarations.each_index do |index|
          next unless declarations[index][:kind] == :groupdate

          return collection[index]
        end
        nil
      end

      def bucket_at(collection, index)
        if index.is_a?(Integer) || index.is_a?(Range)
          return collection[index]
        end

        indexes = declarations.each_index.select { |i| declarations[i][:field].to_s == index.to_s }
        case indexes.size
        when 0
          nil
        when 1
          collection[indexes.first]
        else
          indexes.map { |i| collection[i] }
        end
      end
    end

    class Result < Array
      def rows
        self
      end

      def values
        map(&:values)
      end

      def aggregate_values
        map(&:value)
      end
      alias_method :aggregates, :aggregate_values

      def bucket_keys
        map(&:bucket_keys)
      end

      def raw_bucket_keys
        map(&:raw_bucket_keys)
      end

      def each_value
        return enum_for(:each_value) unless block_given?

        each { |row| yield row.values, row.value }
      end

      def to_h
        each_with_object({}) do |row, result|
          key = row.values.size == 1 ? row.values.first : row.values
          result[key] = row.value
        end
      end

      def to_a
        map(&:to_h)
      end
    end

    class Relation
      attr_reader :relation

      def initialize(relation)
        @relation = relation
      end

      def calculate(operation, column_name = nil)
        operation = operation.to_s.downcase.to_sym
        unless OPERATIONS.include?(operation)
          raise ArgumentError, "Unsupported summary operation: #{operation}"
        end

        check_adapter!

        declarations = summary_declarations
        raw_result =
          ActiveRecord::Calculations.instance_method(:calculate).bind_call(relation, operation, column_name)

        result = Result.new
        raw_result.each do |key, value|
          keys = key.is_a?(Array) ? key : [key]
          values = []
          buckets = []
          raw_buckets = []

          declarations.each do |declaration|
            raw_key = keys[declaration[:physical_index]]

            if declaration[:kind] == :groupdate
              magic = declaration[:magic]
              bucket = magic.cast_method.call(raw_key)
              values << magic.key_format.call(bucket)
              buckets << bucket
              raw_buckets << raw_key
            else
              values << raw_key
              buckets << nil
              raw_buckets << nil
            end
          end

          result << Row.new(
            declarations: declarations.map { |declaration| declaration.slice(:kind, :field, :period, :options) },
            values: values,
            buckets: buckets,
            raw_buckets: raw_buckets,
            value: value
          )
        end
        result
      end

      def count(column_name = nil)
        calculate(:count, column_name)
      end

      def sum(column_name = nil)
        calculate(:sum, column_name)
      end

      private

      def check_adapter!
        adapter_name = relation.connection_pool.with_connection { |connection| connection.adapter_name }
        raise Groupdate::Error, "Summary results are only supported for SQLite" unless adapter_name.match?(/sqlite/i)
      end

      def summary_declarations
        declarations = relation.groupdate_declarations
        if declarations.nil? || declarations.empty?
          raise Groupdate::Error, "No Groupdate declarations found"
        end

        declarations
      end
    end
  end
end
