module Kiba
  class Context
    def initialize(control)
      @control = control
    end

    def pre_process(&block)
      @control.pre_processes << {block: block}
    end

    def source(klass, *initialization_params)
      @control.sources << {klass: klass, args: initialization_params}
    end

    def transform(klass = nil, *initialization_params, &block)
      @control.transforms << {klass: klass, args: initialization_params, block: block}
    end

    def destination(klass, *initialization_params)
      @control.destinations << {klass: klass, args: initialization_params}
    end

    def post_process(&block)
      @control.post_processes << {block: block}
    end

    def rejection_destination(klass, *initialization_params)
      definition = {klass: klass, args: initialization_params}
      @control.rejection_destinations << definition
      definition
    end

    alias_method :returned_destination, :rejection_destination
    alias_method :returns_to, :rejection_destination

    def acceptance(options = nil, &block)
      configuration = (@control.acceptance ||= Kiba::Acceptance::Configuration.new)
      configuration.apply(options) if options.is_a?(Hash)

      if block
        AcceptanceContext.new(configuration, @control).instance_exec(&block)
      end

      configuration
    end

    alias_method :accept, :acceptance
    alias_method :whole_order, :acceptance
    alias_method :acceptance_mode, :acceptance

    def config(context, context_config)
      (@control.config[context] ||= {}).merge!(context_config)
    end

    [:source, :transform, :destination, :rejection_destination].each do |m|
      ruby2_keywords(m) if respond_to?(:ruby2_keywords, true)
    end
  end

  # DSL scope for an `acceptance do ... end` block.
  class AcceptanceContext
    def initialize(configuration, control)
      @configuration = configuration
      @control = control
    end

    def on_rejection(&block)
      @configuration.on_rejection(&block)
    end

    alias_method :on_reject, :on_rejection
    alias_method :rejection, :on_rejection

    def rejections_to(klass, *initialization_params)
      definition = {klass: klass, args: initialization_params}
      @control.rejection_destinations << definition
      definition
    end

    alias_method :returned_to, :rejections_to
    alias_method :returns_to, :rejections_to

    def enabled(value = true)
      @configuration.enabled = value
    end
  end
end
