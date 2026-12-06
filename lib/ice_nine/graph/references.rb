# encoding: utf-8

require 'ice_nine/graph_error'

module IceNine

  # Build deeply frozen, read-only publications of mutable object graphs
  # while preserving object identity, aliasing and cycles.
  #
  # The roots stay writable: every mutable instance reachable from a
  # root is represented by a dedicated frozen copy, whereas instances
  # outside that reachability set are reused as-is.
  module Graph

    # A single actual reference held by a container object
    Reference = ::Struct.new(:kind, :name, :target)

    # Enumerates the actual references contained in an object
    module References
      module_function

      # Test whether an object is a mutable container that is walked
      #
      # @param [Object] object
      #
      # @return [Boolean]
      #
      # @api private
      def traversable?(object)
        object.respond_to?(:freeze) &&
          !object.kind_of?(::Module) &&
          !object.kind_of?(::Numeric) &&
          !object.kind_of?(::Symbol) &&
          !object.equal?(nil) &&
          !object.equal?(true) &&
          !object.equal?(false)
      end

      # Collect every actual reference of an object
      #
      # @param [Object] object
      # @param [Array<Object>] path
      #
      # @return [Array<Reference>]
      #
      # @raise [GraphError] if a Hash generates dynamic default values
      #
      # @api private
      def collect(object, path)
        refs = []
        each(object, path) { |ref| refs << ref }
        refs
      end

      # Enumerate the references of an object by its container kind
      #
      # @param [Object] object
      # @param [Array<Object>] path
      #
      # @return [undefined]
      #
      # @api private
      def each(object, path)
        if object.kind_of?(::Hash)
          each_hash(object, path) { |ref| yield ref }
        elsif data?(object)
          each_data(object) { |ref| yield ref }
        elsif object.kind_of?(::Struct)
          each_struct(object) { |ref| yield ref }
        elsif object.kind_of?(::Array)
          each_array(object) { |ref| yield ref }
        elsif object.kind_of?(::Range)
          each_range(object) { |ref| yield ref }
        else
          each_ivars(object) { |ref| yield ref }
        end
      end

      # Test whether an object is a Data value object
      #
      # @param [Object] object
      #
      # @return [Boolean]
      #
      # @api private
      if defined?(::Data)
        def data?(object)
          object.kind_of?(::Data)
        end
      else
        def data?(_object)
          false
        end
      end

      # Enumerate a Hash's default, keys and values
      #
      # @param [Hash] hash
      # @param [Array<Object>] path
      #
      # @return [undefined]
      #
      # @raise [GraphError] when the Hash uses a default proc
      #
      # @api private
      def each_hash(hash, path)
        if hash.default_proc
          raise GraphError.new(hash, path)
        end

        default = hash.default
        unless default.nil?
          yield Reference.new(:hash_default, nil, default)
        end

        hash.each_pair do |key, value|
          yield Reference.new(:hash_key, key, key)
          yield Reference.new(:hash_value, key, value)
        end
      end

      # Enumerate a Data object's members
      #
      # @param [Data] data
      #
      # @return [undefined]
      #
      # @api private
      def each_data(data)
        data.members.each do |member|
          yield Reference.new(:data_member, member, data.public_send(member))
        end
      end

      # Enumerate a Struct's members and extra instance variables
      #
      # @param [Struct] struct
      #
      # @return [undefined]
      #
      # @api private
      def each_struct(struct)
        struct.members.each do |member|
          yield Reference.new(:struct_member, member, struct[member])
        end
        each_ivars(struct, member_ivars(struct.members)) { |ref| yield ref }
      end

      # Enumerate an Array's entries and instance variables
      #
      # @param [Array] array
      #
      # @return [undefined]
      #
      # @api private
      def each_array(array)
        array.each_with_index do |entry, index|
          yield Reference.new(:array_element, index, entry)
        end
        each_ivars(array) { |ref| yield ref }
      end

      # Enumerate a Range's endpoints and instance variables
      #
      # @param [Range] range
      #
      # @return [undefined]
      #
      # @api private
      def each_range(range)
        yield Reference.new(:range_endpoint, :begin, range.begin)
        yield Reference.new(:range_endpoint, :end, range.end)
        each_ivars(range) { |ref| yield ref }
      end

      # Enumerate an object's instance variables
      #
      # @param [Object] object
      # @param [Array<Symbol>] excluded
      #
      # @return [undefined]
      #
      # @api private
      def each_ivars(object, excluded = [])
        object.instance_variables.each do |name|
          next if excluded.include?(name)
          yield Reference.new(:ivar, name,
                              object.instance_variable_get(name))
        end
      end

      # The instance variable names backing Struct members
      #
      # @param [Array<Symbol>] members
      #
      # @return [Array<Symbol>]
      #
      # @api private
      def member_ivars(members)
        members.map { |member| :"@#{member}" }
      end

      private_class_method :member_ivars

    end # References
  end # Graph
end # IceNine
