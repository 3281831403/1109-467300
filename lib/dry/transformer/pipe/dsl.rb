# frozen_string_literal: true

require "dry/transformer/compiler"
require_relative "../pure"

module Dry
  module Transformer
    class Pipe
      # @api public
      class DSL
        # @api private
        attr_reader :container

        # @api private
        attr_reader :ast

        # @api private
        def initialize(container, ast: [], &block)
          @container = container
          @ast = ast
          instance_eval(&block) if block
        end

        # @api public
        def t(name, *args)
          container[name, *args]
        end

        # Reference an annotated pure conversion. Within a single
        # {Dry::Transformer::Pipe#call} run, usages resolving to the same
        # source cell, version and effective parameters share one execution.
        #
        # @example
        #   define! do
        #     copy_keys "08" => %i[warehouse_value display_value]
        #     map_value :warehouse_value, pure(:parse_cell)
        #     map_value :display_value, pure(:parse_cell, params: { precision: 2 })
        #   end
        #
        # @param [Symbol] name registered pure conversion name
        # @param [Object] cell explicit source-cell identity
        # @param [Hash] params per-usage parameter overrides
        #
        # @return [Dry::Transformer::Pure::Function]
        #
        # @api public
        def pure(name, cell: nil, params: {})
          Pure.function(name, cell: cell, params: params)
        end

        # @api private
        def dup
          self.class.new(container, ast: ast.dup)
        end

        # @api private
        def call(transformer)
          Compiler.new(container, transformer).(ast)
        end

        private

        # @api private
        def node(&block)
          [:t, self.class.new(container, &block).ast]
        end

        # @api private
        def respond_to_missing?(method, _include_private = false)
          super || container.contain?(method)
        end

        # @api private
        def method_missing(meth, *args, &block)
          arg_nodes = *args.map { |a| [:arg, a] }
          ast << [:fn, (block ? [meth, [*arg_nodes, node(&block)]] : [meth, arg_nodes])]
        end
      end
    end
  end
end
