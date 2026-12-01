# frozen_string_literal: true

module Dry
  module Schema
    # Translates a {FailureStructure} without changing its relations or counts
    #
    # The report reuses the AST captured on the {Result}: rules are never run
    # again. Switching locale, turning field-name prefixes on (`full:`) or
    # enabling hints only changes the translated `:text` of each leaf; the
    # paths, predicates, `:or` branches and `:and` groups stay identical, so
    # machine consumers keep stable failure relations and counts.
    #
    # @see Result#failure_report
    #
    # @api public
    class FailureReport
      # @return [Result]
      #
      # @api private
      attr_reader :result

      # @return [Hash]
      #
      # @api private
      attr_reader :options

      # @api private
      def initialize(result, **options)
        @result = result
        @options = options
        @include_hints = options.fetch(:hints, false)
      end

      # Nested display structure with translated text on every leaf
      #
      # @return [Hash]
      #
      # @api public
      def to_h
        @to_h ||= translate(structure.to_h)
      end
      alias_method :to_hash, :to_h

      # Flat list of translated leaves, one entry per failing predicate
      #
      # @return [Array<Hash>]
      #
      # @api public
      def entries
        @entries ||= structure.entries.map { |leaf| decorate(leaf) }
      end

      # Number of failing predicate leaves
      #
      # Identical array rows keep distinct paths, so each rejected source line
      # is counted separately instead of being folded into one sentence.
      #
      # @return [Integer]
      #
      # @api public
      def count
        entries.size
      end

      # Flat list of translated sentences
      #
      # @return [Array<String>]
      #
      # @api public
      def texts
        entries.map { |leaf| leaf[:text] }
      end

      # Locale-independent structure backing the report
      #
      # @return [FailureStructure]
      #
      # @api public
      def structure
        @structure ||= FailureStructure.new(result.result_ast, include_hints: @include_hints)
      end

      private

      # @api private
      def translate(node)
        node.each_with_object(EMPTY_HASH.dup) do |(key, value), translated|
          translated[key] =
            case key
            when FailureStructure::OR_KEY
              value.map { |child| translate(child) }
            when FailureStructure::AND_KEY
              translate(value)
            else
              translate_value(value)
            end
        end
      end

      # @api private
      def translate_value(value)
        case value
        when ::Array
          value.map { |element| translate_value(element) }
        when ::Hash
          if leaf?(value)
            decorate(value)
          else
            translate(value)
          end
        else
          value
        end
      end

      # @api private
      def decorate(leaf)
        leaf.merge(text: lookup(leaf))
      end

      # @api private
      def leaf?(value)
        value.is_a?(::Hash) && value.key?(FailureStructure::PREDICATE_KEY)
      end

      # @api private
      def lookup(leaf)
        message = messages.detect { |candidate| matching?(candidate, leaf) }
        message ? message.text : fallback_text(leaf)
      end

      # @api private
      def matching?(message, leaf)
        return false unless message.path == leaf[:path]
        return false unless message.predicate == leaf[:predicate]

        comparable_args = leaf[:args].except(:name)
        comparable_args.empty? || message.args == comparable_args.values
      end

      # @api private
      def fallback_text(leaf)
        compiler = result.message_compiler.with(**compiler_options)
        node = ast_node(leaf)
        opts = MessageCompiler::VisitorOpts.new.dup.(path: leaf[:path])
        Array(compiler.visit(node, opts)).map(&:text).first
      end

      # @api private
      def ast_node(leaf)
        predicate = leaf[:predicate]

        if predicate.equal?(:unexpected_key)
          [:unexpected_key, [leaf[:args][:name], leaf[:input]]]
        else
          arg_nodes = leaf[:args].map { |name, value| [name, value] }
          arg_nodes << [:input, leaf[:input]]
          [:predicate, [predicate, arg_nodes]]
        end
      end

      # @api private
      def messages
        @messages ||= flatten_messages(result.message_set(**compiler_options))
      end

      # @api private
      def compiler_options
        compiler = options.slice(:locale, :full)
        compiler[:hints] = @include_hints if hints_supported?
        compiler
      end

      # @api private
      def hints_supported?
        result.message_compiler.respond_to?(:hints?)
      end

      # @api private
      def flatten_messages(value)
        case value
        when Message
          [value]
        when Message::Or::Abstract
          flatten_messages(value.left) + flatten_messages(value.right)
        when MessageSet
          value.messages.flat_map { |element| flatten_messages(element) }
        when ::Array
          value.flat_map { |element| flatten_messages(element) }
        else
          EMPTY_ARRAY
        end
      end
    end
  end
end
