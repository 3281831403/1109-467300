# frozen_string_literal: true

require_relative "function"

module Dry
  module Transformer
    # Annotates a small number of genuinely pure conversions with a fixed
    # version and fixed parameters, and deduplicates their execution within a
    # single composition run.
    #
    # A run is created for every {Pipe#call} and is keyed by the pure
    # conversion identity (name + version), the effective parameters and the
    # identity of the source cell the value came from. The same source cell
    # referenced by `copy_keys` into several columns therefore triggers the
    # expensive conversion only once, while a different cell (even with
    # identical text), different parameters or a fresh correction pass still
    # computes separately.
    #
    # Every handed-out result is a deep copy, so a Hash carrying Arrays can be
    # edited independently by each usage without polluting the shared result.
    #
    # @example annotating a pure calibration at the workstation
    #
    #   Dry::Transformer::Pure.register(:parse_cell, version: "cal-2026.11",
    #                                   params: { precision: 3 }) do |raw, params|
    #     raw.split(",").map { |part| part.to_f.round(params[:precision]) }
    #   end
    #
    #   class Cleaning < Dry::Transformer::Pipe
    #     import Dry::Transformer::HashTransformations
    #
    #     define! do
    #       copy_keys "08" => %i[warehouse_value display_value]
    #       map_value :warehouse_value, pure(:parse_cell)
    #       map_value :display_value, pure(:parse_cell)
    #     end
    #   end
    #
    #   recorder = Dry::Transformer::Pure::Recorder.new
    #   Cleaning.new.call({ "08" => "12.5,13.5" }, recorder: recorder)
    #   recorder.events.count { |e| e.status == :computed } # => 1
    #
    # @api public
    module Pure
      # Raised when an unregistered pure conversion is referenced.
      class DefinitionNotFoundError < StandardError
        # @api private
        def initialize(name)
          super("Pure conversion #{name.inspect} is not registered; " \
                "register it with Dry::Transformer::Pure.register")
        end
      end

      # One recorded step of a composition run.
      #
      # @!attribute [r] order
      #   @return [Integer] execution order within the run
      # @!attribute [r] kind
      #   @return [Symbol] `:pure` for annotated conversions, `:function` otherwise
      # @!attribute [r] name
      #   @return [Symbol] registered conversion or downstream function name
      # @!attribute [r] version
      #   @return [Object, nil] fixed annotation version
      # @!attribute [r] cell
      #   @return [Object, nil] resolved source-cell identity
      # @!attribute [r] params
      #   @return [Hash, nil] effective fixed parameters
      # @!attribute [r] status
      #   @return [Symbol] `:computed` (real execution), `:shared` (cache reuse),
      #                     or `:executed` for ordinary functions
      Event = Struct.new(
        :order, :kind, :name, :version, :cell, :params, :status,
        keyword_init: true
      )

      # A registered pure conversion: its callable, fixed version and default
      # parameters.
      #
      # @api private
      class Definition
        attr_reader :name, :fn, :version, :params

        def initialize(name, fn, version:, params:)
          @name = name.to_sym
          @fn = fn
          @version = version
          @params = params.dup.freeze
        end

        def effective_params(overrides)
          return params if overrides.nil? || overrides.empty?

          params.merge(overrides)
        end
      end

      # Collects the events of one run; may be passed to {Pipe#call}.
      #
      # @api public
      class Recorder
        attr_reader :events

        def initialize
          @events = []
        end

        def record(event)
          @events << event
        end

        def computed_pure_events
          events.select { |event| event.kind == :pure && event.status == :computed }
        end

        def shared_pure_events
          events.select { |event| event.kind == :pure && event.status == :shared }
        end

        def function_events
          events.select { |event| event.kind == :function }
        end

        def merged_keys
          shared_pure_events.map { |event| pure_key(event) }
        end

        private

        def pure_key(event)
          [event.name, event.version, event.cell, event.params]
        end
      end

      # A single composition run: the memoization cache, source-cell provenance
      # and the ordered event log.
      #
      # @api private
      class Run
        attr_reader :events, :origins

        def initialize(recorder: nil)
          @cache = {}
          @origins = {}
          @key_stack = []
          @events = []
          @recorder = recorder
          @sequence = 0
        end

        def tag_origin(destination, origin)
          origins[destination] = origin
        end

        def origin_for(key)
          origins.fetch(key, key)
        end

        def with_key(key)
          @key_stack.push(key)
          yield
        ensure
          @key_stack.pop
        end

        def current_key
          @key_stack.last
        end

        # Resolve a pure usage: compute once per key, otherwise hand out a
        # fresh deep copy of the cached result.
        def fetch(definition, value, cell:, params:)
          resolved_cell = cell || origin_for(current_key)
          effective = definition.effective_params(params)
          cache_key = [definition.name, definition.version, effective, resolved_cell, value]

          if @cache.key?(cache_key)
            emit(:pure, definition, resolved_cell, effective, :shared)
            deep_copy(@cache[cache_key])
          else
            result = definition.fn.call(value, effective)
            @cache[cache_key] = result
            emit(:pure, definition, resolved_cell, effective, :computed)
            deep_copy(result)
          end
        end

        def record_function(name)
          emit_function(name)
        end

        def computed_pure_events
          events.select { |event| event.kind == :pure && event.status == :computed }
        end

        def shared_pure_events
          events.select { |event| event.kind == :pure && event.status == :shared }
        end

        def function_events
          events.select { |event| event.kind == :function }
        end

        private

        def emit(kind, definition, cell, params, status)
          @sequence += 1
          event = Event.new(
            order: @sequence,
            kind: kind,
            name: definition.name,
            version: definition.version,
            cell: cell,
            params: params,
            status: status
          )
          @events << event
          @recorder.record(event) if @recorder.respond_to?(:record)
          event
        end

        def emit_function(name)
          @sequence += 1
          event = Event.new(
            order: @sequence,
            kind: :function,
            name: name.to_sym,
            version: nil,
            cell: nil,
            params: nil,
            status: :executed
          )
          @events << event
          @recorder.record(event) if @recorder.respond_to?(:record)
          event
        end

        def deep_copy(value)
          Pure.deep_copy(value)
        end
      end

      # A cache-aware transformation function used from the DSL via `pure`.
      #
      # @api private
      class Function < Dry::Transformer::Function
        attr_reader :definition, :cell, :overrides

        def initialize(definition, cell: nil, params: {})
          @definition = definition
          @cell = cell
          @overrides = params
          super(definition.fn, name: definition.name, args: [])
        end

        def call(value, *_rest)
          run = Pure.current_run || Run.new
          run.fetch(definition, value, cell: cell, params: overrides)
        end

        # The base `Function` aliases `[]` to its own `call`; override the
        # alias here so `fn[value]` (used by `map_value` and conditionals)
        # dispatches to the cache-aware implementation.
        def [](*args)
          call(*args)
        end

        def to_proc
          proc { |*values| call(*values) }
        end
      end

      # Annotation registry for pure conversions.
      #
      # @api private
      class Registry
        def initialize
          @definitions = {}
        end

        def register(name, fn = nil, version: nil, params: {}, &block)
          callable = fn || block
          unless callable.respond_to?(:call)
            raise ArgumentError, "a callable or block is required to register #{name.inspect}"
          end

          @definitions[name.to_sym] = Definition.new(
            name, callable, version: version, params: params
          )
          self
        end

        def fetch(name)
          @definitions.fetch(name.to_sym) do
            raise DefinitionNotFoundError, name
          end
        end

        def contain?(name)
          @definitions.key?(name.to_sym)
        end

        def names
          @definitions.keys
        end

        def reset!
          @definitions.clear
        end
      end

      @registry = Registry.new

      # @api public
      def self.registry
        @registry
      end

      # Annotate a pure conversion with its fixed version and parameters.
      #
      # @return [Registry]
      #
      # @api public
      def self.register(name, fn = nil, version: nil, params: {}, &block)
        registry.register(name, fn, version: version, params: params, &block)
      end

      # @api public
      def self.fetch(name)
        registry.fetch(name)
      end

      # @api public
      def self.contain?(name)
        registry.contain?(name)
      end

      # Remove all annotations (mainly for test isolation).
      #
      # @api public
      def self.reset!
        registry.reset!
      end

      # Build a cache-aware function for a registered pure conversion.
      #
      # @param [Symbol] name registered conversion name
      # @param [Object] cell explicit source-cell identity (defaults to the
      #   provenance recorded by `copy_keys` / the current `map_value` key)
      # @param [Hash] params per-usage parameter overrides merged over the
      #   annotation's fixed parameters
      #
      # @return [Pure::Function]
      #
      # @api public
      def self.function(name, cell: nil, params: {})
        Function.new(fetch(name), cell: cell, params: params)
      end

      # @api public
      def self.[](name, **options)
        function(name, **options)
      end

      # Current run for the executing thread, or `nil` outside a {Pipe#call}.
      #
      # @api private
      def self.current_run
        stack = Thread.current[:dry_transformer_pure_run_stack]
        stack&.last
      end

      # Run a block within a fresh pure run context.
      #
      # @api private
      def self.with_run(run)
        stack = Thread.current[:dry_transformer_pure_run_stack] ||= []
        stack.push(run)
        yield
      ensure
        stack.pop
        Thread.current[:dry_transformer_pure_run_stack] = nil if stack.empty?
      end

      # Record a `copy_keys` mapping as source-cell provenance for the current
      # run. No-op outside a run.
      #
      # @api private
      def self.track_copy(mapping)
        run = current_run
        return unless run

        mapping.each do |original_key, new_keys|
          Array(new_keys).each { |new_key| run.tag_origin(new_key, original_key) }
        end
      end

      # Execute a `map_value` function with its destination key on the context
      # stack so pure usages can resolve their source cell.
      #
      # @api private
      def self.with_key(key)
        run = current_run
        return yield unless run

        run.with_key(key) { yield }
      end

      # Record an actually executed ordinary (non-pure) downstream function.
      #
      # @api public
      def self.record_function(name)
        current_run&.record_function(name)
      end

      # Deep-copy Hash/Array graphs so cached results cannot alias between
      # usages. Scalars and other objects are returned as-is.
      #
      # @api public
      def self.deep_copy(value)
        case value
        when ::Hash
          value.each_with_object({}) do |(key, item), output|
            output[key] = deep_copy(item)
          end
        when ::Array
          value.map { |item| deep_copy(item) }
        else
          value
        end
      end
    end
  end
end
