# frozen_string_literal: true

class BatchLoader
  class Middleware
    def initialize(app)
      @app = app
    end

    def call(env)
      begin
        @app.call(env)
      ensure
        BatchLoader::Executor.clear_current
        BatchLoader::Outbound::Registry.clear_current if defined?(BatchLoader::Outbound::Registry)
      end
    end
  end
end
