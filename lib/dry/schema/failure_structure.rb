# frozen_string_literal: true

module Dry
  module Schema
    # Builds locale-independent, countable representations of a result AST
    #
    # Unlike {MessageCompiler}, which turns rule results into translated
    # sentences, this class walks the AST captured while the result was being
    # produced. No rules are evaluated again: changing translations never
    # changes this structure, which makes it safe to count rejected inbound
    # records and to tell which concrete rule blocked an incoming delivery.
    #
    # @see Result#failure_structure
    #
    # @api public
    class FailureStructure
      # Key used to group the alternatives of an OR rule
      #
      # @return [Symbol]
      #
      # @api public
      OR_KEY = :or

      # Key used to mark predicates that must hold together within an OR branch
      #
      # @return [Symbol]
      #
      # @api public
      AND_KEY = :and

      # Key holding the rule identifier on every predicate leaf
      #
      # @return [Symbol]
      #
      # @api public
      PREDICATE_KEY = :predicate

      # Build a nested failure structure from a result AST
      #
      # @param ast [Array] rule result AST captured by {Result}
      # @param include_hints [Boolean] whether to keep hint nodes
      #
      # @return [Hash]
      #
      # @api public
      def self.call(ast, include_hints: false)
        new(ast, include_hints: include_hints).to_h
      end

      # Build a flat list of failing predicates from a result AST
      #
      # Every entry carries the full `:path`, so callers can count rejected
      # array elements by grouping on the path instead of deduplicating
      # translated sentences.
      #
      # @param ast [Array] rule result AST captured by {Result}
      # @param include_hints [Boolean] whether to keep hint nodes
      #
      # @return [Array<Hash>]
      #
      # @api public
      def self.failures(ast, include_hints: false)
        new(ast, include_hints: include_hints).entries
      end

      # @api private
      def initialize(ast, include_hints: false)
        @ast = ast
        @include_hints = include_hints
      end

      # Nested structure preserving OR branches and AND conjunctions
      #
      # Every predicate leaf is a hash with `:predicate`, `:path`, `:args`
      # and `:input`. OR alternatives stay under `:or` and the predicates of
      # each branch stay together under `:and`, so a passing predicate is
      # never borrowed from another branch.
      #
      # @return [Hash]
      #
      # @api public
      def to_h
        @to_h ||= merge_trees(@ast.map { |node| build(node, EMPTY_ARRAY) }).freeze
      end

      # Flat list of every failing predicate leaf, in AST traversal order
      #
      # @return [Array<Hash>]
      #
      # @api public
      def entries
        @entries ||=
          if leaf?(to_h)
            [to_h]
          elsif to_h.is_a?(::Array)
            to_h.select { |element| leaf?(element) }
          else
            flatten(to_h)
          end.freeze
      end

      private

      # @api private
      def build(node, path)
        type, rest = node
        __send__(:"build_#{type}", rest, path)
      end

      # @api private
      def build_key(node, path)
        name, other = node
        {name => build(other, [*path, name])}
      end

      # @api private
      def build_set(node, path)
        merge_trees(node.map { |child| build(child, path) })
      end

      # @api private
      def build_and(node, path)
        merge_trees(node.map { |child| build(child, path) })
      end

      # @api private
      def build_or(node, path)
        branches = node.map do |child|
          {AND_KEY => build(child, path)}
        end

        {OR_KEY => branches}
      end

      # @api private
      def build_not(node, path)
        mark(build(node, path), :negated, true)
      end

      # @api private
      def build_failure(node, path)
        _rule, other = node
        build(other, path)
      end

      # @api private
      def build_hint(node, path)
        return EMPTY_HASH unless @include_hints

        mark(build(node, path), :hint, true)
      end

      # @api private
      def build_predicate(node, path)
        predicate, arg_nodes = node
        args, input = extract_args(arg_nodes)
        leaf_path = predicate.equal?(:key?) ? [*path, args[:name]] : path

        leaf = {
          PREDICATE_KEY => predicate,
          :path => leaf_path,
          :args => args,
          :input => input
        }

        predicate.equal?(:key?) ? {args[:name] => leaf} : leaf
      end

      # @api private
      def build_unexpected_key(node, path)
        name, input = node
        leaf_path = [*path, name]

        leaf = {
          PREDICATE_KEY => :unexpected_key,
          :path => leaf_path,
          :args => {name: name},
          :input => input
        }

        {name => leaf}
      end

      # @api private
      def build_check(node, path)
        keys, other = node
        build(other, [*path, *keys])
      end
      alias_method :build_attr, :build_check

      # @api private
      def build_each(node, path)
        build(node, path)
      end

      # @api private
      def build_xor(node, path)
        merge_trees(node.map { |child| build(child, path) })
      end

      # @api private
      def build_namespace(node, path)
        _namespace, rest = node
        build(rest, path)
      end

      # @api private
      def mark(tree, key, value)
        each_leaf(tree) { |leaf| leaf[key] = value }
        tree
      end

      # @api private
      def merge_trees(trees)
        trees.reduce(nil) { |merged, tree| combine(merged, tree) } || EMPTY_HASH.dup
      end

      # @api private
      def combine(existing, incoming)
        return existing if incoming == EMPTY_HASH
        return incoming if existing.nil?

        if leaf?(existing) || leaf?(incoming)
          as_entries(existing) + as_entries(incoming)
        elsif existing.is_a?(::Hash) && incoming.is_a?(::Hash)
          incoming.each { |key, value| existing[key] = combine(existing[key], value) }
          existing
        else
          as_entries(existing) + as_entries(incoming)
        end
      end

      # @api private
      def as_entries(value)
        value.is_a?(::Array) ? value : [value]
      end

      # @api private
      def leaf?(value)
        value.is_a?(::Hash) && value.key?(PREDICATE_KEY)
      end

      # @api private
      def each_leaf(node, &)
        case node
        when ::Array
          node.each { |element| each_leaf(element, &) }
        when ::Hash
          if leaf?(node)
            yield(node)
          else
            node.each_value { |value| each_leaf(value, &) }
          end
        end
      end

      # @api private
      def flatten(tree, output = EMPTY_ARRAY.dup)
        tree.each do |key, value|
          case key
          when OR_KEY
            value.each { |branch| flatten(branch, output) }
          when AND_KEY
            flatten(value, output)
          else
            descend(value, output)
          end
        end
        output
      end

      # @api private
      def descend(value, output)
        if leaf?(value)
          output << value
        elsif value.is_a?(::Array)
          value.each { |element| descend(element, output) }
        elsif value.is_a?(::Hash)
          flatten(value, output)
        end
      end

      # @api private
      def extract_args(arg_nodes)
        args = arg_nodes.each_with_object(EMPTY_HASH.dup) do |(name, value), hash|
          hash[name] = value unless name.equal?(:input)
        end

        input = arg_nodes.assoc(:input)&.last

        [args, input]
      end
    end
  end
end
