# frozen_string_literal: true

require_relative "./executor"
require_relative "./export"

class BatchLoader
  class Middleware
    EXPORT_ENV_KEY = "batch_loader.export"
    LEDGER_ENV_KEY = "batch_loader.ledger"
    LEDGER_ENV_KEYS = [LEDGER_ENV_KEY, :"batch_loader.ledger", "ledger", :ledger, :batch_loader_ledger].freeze

    class BodyProxy
      def initialize(body, export)
        @body = body
        @export = export
        @closed = false
      end

      attr_reader :body, :export

      def executor
        @export.executor
      end

      def ledger
        @export.ledger
      end

      def batch_loader_export
        @export
      end
      alias stream_export batch_loader_export

      def each
        return if @closed
        return enum_for(:each) unless block_given?

        @export.join do
          @body.each do |chunk|
            break if @closed

            yield chunk
          end
        end
      end

      def call(stream)
        return if @closed

        @export.join do
          @body.call(stream)
        end
      end if Rack::BodyProxy.instance_methods.include?(:call) rescue nil

      def close
        return if @closed

        @closed = true
        begin
          @body.close if @body.respond_to?(:close)
        ensure
          @export.close
        end
      end

      def close!
        close
      end

      def closed?
        @closed
      end

      def respond_to_missing?(method_name, include_private = false)
        @body.respond_to?(method_name, include_private)
      end

      def method_missing(method_name, *args, **kwargs, &block)
        if @body.respond_to?(method_name)
          @body.public_send(method_name, *args, **kwargs, &block)
        else
          super
        end
      end
    end

    Export = BodyProxy

    class << self
      def wrap_body(body, export)
        BodyProxy.new(body, export)
      end
    end

    def initialize(app, ledger: nil)
      @app = app
      @ledger = ledger
    end

    def call(env)
      export = existing_export(env) || BatchLoader::Export.new(ledger: ledger_for(env))
      export[EXPORT_ENV_KEY] = export
      env[EXPORT_ENV_KEY] = export if env.respond_to?(:[]=)
      env[:batch_loader_export] = export if env.respond_to?(:[]=)

      response = export.join { @app.call(env) }

      unless rack_response?(response)
        export.close
        BatchLoader::Executor.clear_current
        return response
      end

      status, headers, body = response

      if streaming?(body)
        [status, headers, BodyProxy.new(body, export)]
      else
        export.close
        BatchLoader::Executor.clear_current
        [status, headers, body]
      end
    rescue Exception
      export.close if export
      BatchLoader::Executor.clear_current
      raise
    end

    private

    def existing_export(env)
      return nil unless env.respond_to?(:[])

      value = env[EXPORT_ENV_KEY]
      value = env[:batch_loader_export] if value.nil? && env.respond_to?(:key?)
      value.is_a?(BatchLoader::Export) ? value : nil
    end

    def rack_response?(response)
      response.is_a?(Array) && response.length == 3
    end

    def ledger_for(env)
      ledger = @ledger
      ledger = ledger.call(env) if ledger.respond_to?(:call)

      if ledger.nil? && env.respond_to?(:[])
        LEDGER_ENV_KEYS.each do |key|
          next unless env.respond_to?(:key?) ? env.key?(key) : true

          value = env[key]
          unless value.nil?
            ledger = value
            break
          end
        end
      end

      ledger
    end

    def streaming?(body)
      return false if body.nil?
      return false if body.is_a?(Array) || body.is_a?(String)
      return true if body.is_a?(Enumerator)
      return true if body.respond_to?(:close)

      body.respond_to?(:each) && !body.respond_to?(:to_ary)
    end
  end
end
