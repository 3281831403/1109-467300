module Kiba
  module Acceptance
    class Configuration
      OPTION_KEYS = %i[
        acceptance whole_order whole_order_acceptance atomic atomic_acceptance
        transactional transactional_acceptance order_acceptance group_acceptance
        acceptance_mode acceptance_runner
      ].freeze

      CAPABILITY_HOOKS = %i[
        checkpoint snapshot save_state capture_state state acceptance_state
        get_state savepoint
      ].freeze

      GROUP_WRITE_METHODS = %i[
        write_group write_all write_rows write_rejections accept_group
      ].freeze

      def self.for(control)
        config = control.config
        options = {}
        explicit = false

        if control.respond_to?(:acceptance) && control.acceptance
          options = normalize(control.acceptance)
          explicit = true
        end

        config.each do |key, value|
          if OPTION_KEYS.include?(key)
            options = options.merge(normalize(value))
            explicit = true
          elsif key.is_a?(Hash)
            key.each do |nested_key, nested_value|
              if OPTION_KEYS.include?(nested_key)
                options = options.merge(normalize(nested_value))
                explicit = true
              end
            end
          end

          if value.is_a?(Hash)
            value.each do |nested_key, nested_value|
              if OPTION_KEYS.include?(nested_key)
                options = options.merge(normalize(nested_value))
                explicit = true
              end
            end
          end
        end

        configuration = new(options)
        configuration.enabled = false unless explicit || capability_opt_in?(control)
        configuration
      end

      def self.capability_opt_in?(control)
        return false unless control.respond_to?(:transforms) && control.respond_to?(:destinations)

        transforms = Array(control.transforms).map { |definition| definition[:klass] }
        destinations = Array(control.destinations).map { |definition| definition[:klass] }

        transforms.any? { |klass| checkpoint_component?(klass) } &&
          destinations.any? { |klass| capability_component?(klass, GROUP_WRITE_METHODS) }
      end

      def self.checkpoint_component?(klass)
        return false unless klass.respond_to?(:instance_methods)

        capture = CAPABILITY_HOOKS.any? { |name| klass.instance_methods.include?(name) }
        restore = Kiba::Acceptance::Checkpoint::RESTORE_METHODS.any? do |name|
          klass.instance_methods.include?(name)
        end
        capture && restore
      end

      def self.capability_component?(klass, methods)
        return false unless klass.respond_to?(:instance_methods)
        methods.any? { |name| klass.instance_methods.include?(name) }
      end

      def self.normalize(value)
        case value
        when Configuration
          value.to_h
        when Hash
          value
        when false, nil
          {enabled: false}
        when String, Symbol
          {enabled: true, mode: value.to_sym}
        else
          {enabled: true}
        end
      end

      attr_accessor :enabled, :group_destinations, :mode
      attr_reader :rejection_destinations

      def initialize(options = {})
        @enabled = true
        @rejection_destinations = []
        @rejection_handlers = []
        apply(options) if options.is_a?(Hash)
      end

      def enabled?
        !!@enabled
      end

      def apply(options)
        options.each do |key, value|
          case key.to_sym
          when :enabled, :accept, :accepted, :whole_order, :whole_order_acceptance,
            :atomic, :atomic_acceptance, :transactional, :transactional_acceptance,
            :order_acceptance, :group_acceptance
            @enabled = (value != false)
          when :on_rejection, :on_reject, :rejection, :rejected, :returned
            Array(value).each { |handler| on_rejection(&handler) }
          when :rejection_destination, :rejection_destinations, :rejections_to,
            :returned_destination, :returns_to, :returns
            Array(value).each { |destination| rejections_to(destination) }
          when :group_destinations, :destinations
            @group_destinations = value
          when :mode
            @mode = value
          end
        end
        self
      end

      def on_rejection(&block)
        @rejection_handlers << block if block
        self
      end

      alias_method :on_reject, :on_rejection
      alias_method :rejection, :on_rejection
      alias_method :rejected, :on_rejection

      def rejection_handlers
        @rejection_handlers
      end

      def rejections_to(*destinations)
        destinations.each do |destination|
          next if @rejection_destinations.any? do |existing|
            existing == destination ||
              (existing.is_a?(Hash) && destination.is_a?(Hash) &&
                existing[:klass] == destination[:klass] && existing[:args] == destination[:args])
          end
          @rejection_destinations << destination
        end
        self
      end

      alias_method :rejection_destination=, :rejections_to
      alias_method :returned_to, :rejections_to
      alias_method :returns_to, :rejections_to

      def rejections_to=(destinations)
        rejections_to(*Array(destinations))
      end

      def rejection_destination
        @rejection_destinations.first
      end

      def rejection_destination=(destination)
        @rejection_destinations = []
        rejections_to(destination)
      end

      def to_h
        {
          enabled: @enabled,
          on_rejection: rejection_handlers,
          rejection_destinations: @rejection_destinations,
          group_destinations: @group_destinations,
          mode: @mode
        }
      end
    end
  end
end
