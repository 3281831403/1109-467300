module Kiba
  module DSLExtensions
    module Acceptance
      def acceptance(options = nil, &block)
        configuration = (@control.acceptance ||= Kiba::Acceptance::Configuration.new)
        configuration.apply(options) if options.is_a?(Hash)

        if block
          Kiba::AcceptanceContext.new(configuration, @control).instance_exec(&block)
        end

        configuration
      end

      alias_method :accept, :acceptance
      alias_method :whole_order, :acceptance
      alias_method :acceptance_mode, :acceptance

      def rejection_destination(klass, *initialization_params)
        definition = {klass: klass, args: initialization_params}
        @control.rejection_destinations << definition
        definition
      end

      alias_method :returned_destination, :rejection_destination
    end
  end
end
