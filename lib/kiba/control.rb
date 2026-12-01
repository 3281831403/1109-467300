module Kiba
  class Control
    def pre_processes
      @pre_processes ||= []
    end

    def config
      @config ||= {}
    end

    def sources
      @sources ||= []
    end

    def transforms
      @transforms ||= []
    end

    def destinations
      @destinations ||= []
    end

    def rejection_destinations
      @rejection_destinations ||= []
    end

    def acceptance
      @acceptance
    end

    def acceptance=(configuration)
      @acceptance = configuration
    end

    def post_processes
      @post_processes ||= []
    end
  end
end
