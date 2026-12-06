# encoding: utf-8

require 'ice_nine/graph/references'

module IceNine
  module Graph

    # Produces frozen publications for a set of roots while keeping the
    # roots and every mutable instance they can reach writable.
    #
    # The work happens in three phases. Marking walks every actual
    # reference without freezing or mutating anything and records the
    # reverse edges. Resolving keeps only the frozen closure reusable
    # in place. Building creates and wires one copy per remaining marked
    # instance, then rehashes every Hash and freezes every copy only
    # after the whole graph is wired, so cross-referenced Hash keys
    # keep valid hash codes. A failure while marking therefore leaves
    # every object untouched.
    class Publisher

      # Initialize a publisher
      #
      # @param [Array<Object>] roots
      #
      # @api private
      def initialize(roots)
        @roots    = roots
        @marked   = identity_map
        @reverse  = identity_map
        @reusable = identity_map
        @copies   = identity_map
        @created  = identity_map
      end

      # Publish all roots as one handoff
      #
      # @return [Array<Object>] frozen publications aligned with roots
      #
      # @raise [GraphError] if the graph cannot be sealed
      #
      # @api private
      def call
        mark
        resolve_reusable
        @roots.each { |root| build(root) }
        finalize
        @roots.map { |root| published_identity(root) }
      end

      private

      # Build an identity keyed map
      #
      # @return [Hash]
      #
      # @api private
      def identity_map
        ::Hash.new.compare_by_identity
      end

      # Mark every traversable instance reachable from a root and
      # record the reverse reference edges
      #
      # @return [undefined]
      #
      # @raise [GraphError] if a sealable reference cannot be listed
      #
      # @api private
      def mark
        @roots.each { |root| walk(root, []) }
      end

      # Recursively mark an object and its actual references
      #
      # @param [Object] object
      # @param [Array<Object>] path
      #
      # @return [undefined]
      #
      # @api private
      def walk(object, path)
        return unless References.traversable?(object)
        return if @marked.key?(object)

        @marked[object] = nil
        current_path = path + [object]
        References.collect(object, current_path).each do |reference|
          target = reference.target
          next unless References.traversable?(target)

          (@reverse[target] ||= []) << object
          walk(target, current_path)
        end
      end

      # Keep the frozen closure reusable and reject every node that
      # eventually reaches a writable instance
      #
      # @return [undefined]
      #
      # @api private
      def resolve_reusable
        @marked.each_key { |object| @reusable[object] = nil if object.frozen? }

        pending = @marked.keys.reject(&:frozen?)
        visited = identity_map
        until pending.empty?
          object = pending.shift
          next if visited.key?(object)

          visited[object] = nil
          parents = @reverse[object]
          next unless parents

          parents.each do |parent|
            next unless @reusable.key?(parent)

            @reusable.delete(parent)
            pending << parent
          end
        end
      end

      # Build and wire the published identity for an object
      #
      # @param [Object] object
      #
      # @return [Object]
      #
      # @api private
      def build(object)
        return object unless References.traversable?(object)
        return @copies[object] if @copies.key?(object)
        return reuse(object) if @reusable.key?(object)

        build_copy(object)
      end

      # Reuse an already frozen object by its original identity
      #
      # @param [Object] object
      #
      # @return [Object]
      #
      # @api private
      def reuse(object)
        @copies[object] = object
        object
      end

      # Create and wire a distinct copy of an object
      #
      # @param [Object] object
      #
      # @return [Object]
      #
      # @api private
      def build_copy(object)
        if object.kind_of?(::Range)
          build_range(object)
        elsif defined?(::Data) && object.kind_of?(::Data)
          build_data(object)
        else
          copy = object.dup
          @copies[object]  = copy
          @created[object] = copy
          wire(copy, object)
          copy
        end
      end

      # Reconstruct a Data value object with published members
      #
      # The instance is allocated and registered before the members
      # are built so cycles that lead back through a member resolve to
      # the same in-progress identity.
      #
      # @param [Data] original
      #
      # @return [Data]
      #
      # @api private
      def build_data(original)
        copy = original.class.allocate
        @copies[original] = copy
        attributes = original.members.each_with_object({}) do |member, attrs|
          attrs[member] = build(original.public_send(member))
        end
        copy.send(:initialize, **attributes)
        copy
      end

      # Reconstruct a Range whose endpoints are published
      #
      # @param [Range] original
      #
      # @return [Range]
      #
      # @api private
      def build_range(original)
        copy = original.class.new(
          build(original.begin),
          build(original.end),
          original.exclude_end?
        )
        copy = copy.dup if copy.frozen?
        @copies[original]  = copy
        @created[original] = copy
        wire_ivars(copy, original)
        copy
      end

      # Rewire every actual reference of a copy to published targets
      #
      # @param [Object] copy
      # @param [Object] original
      #
      # @return [undefined]
      #
      # @api private
      def wire(copy, original)
        if original.kind_of?(::Hash)
          wire_hash(copy, original)
        elsif original.kind_of?(::Struct)
          wire_struct(copy, original)
        elsif original.kind_of?(::Array)
          wire_array(copy, original)
        else
          wire_ivars(copy, original)
        end
      end

      # Rewire a Hash copy, rebuilding its entries one pair at a time
      #
      # @param [Hash] copy
      # @param [Hash] original
      #
      # @return [undefined]
      #
      # @api private
      def wire_hash(copy, original)
        copy.clear
        default = original.default
        copy.default = build(default) unless default.nil?
        original.each_pair do |key, value|
          copy[build(key)] = build(value)
        end
        wire_ivars(copy, original)
      end

      # Rewire a Struct copy member by member
      #
      # @param [Struct] copy
      # @param [Struct] original
      #
      # @return [undefined]
      #
      # @api private
      def wire_struct(copy, original)
        original.members.each do |member|
          copy[member] = build(original[member])
        end
        wire_ivars(copy, original, member_ivars(original.members))
      end

      # Rewire an Array copy entry by entry
      #
      # @param [Array] copy
      # @param [Array] original
      #
      # @return [undefined]
      #
      # @api private
      def wire_array(copy, original)
        original.each_with_index do |entry, index|
          copy[index] = build(entry)
        end
        wire_ivars(copy, original)
      end

      # Rewire the instance variables of a copy
      #
      # @param [Object] copy
      # @param [Object] original
      # @param [Array<Symbol>] excluded
      #
      # @return [undefined]
      #
      # @api private
      def wire_ivars(copy, original, excluded = [])
        original.instance_variables.each do |name|
          next if excluded.include?(name)
          copy.instance_variable_set(
            name, build(original.instance_variable_get(name))
          )
        end
      end

      # Rehash every Hash copy and then freeze every created copy
      #
      # @return [undefined]
      #
      # @api private
      def finalize
        @created.each_value do |copy|
          copy.rehash if copy.kind_of?(::Hash)
        end
        @created.each_value(&:freeze)
      end

      # Return the published identity recorded for an object
      #
      # @param [Object] object
      #
      # @return [Object]
      #
      # @api private
      def published_identity(object)
        @copies.key?(object) ? @copies[object] : object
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

    end # Publisher
  end # Graph
end # IceNine
