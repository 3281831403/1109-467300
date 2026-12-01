# frozen_string_literal: true

require_relative "./errors"

class BatchLoader
  class Executor
    NAMESPACE = :batch_loader
    EXPORT_NAMESPACE = :batch_loader_export

    ClosedError = BatchLoader::ExportClosedError
    ExportClosedError = BatchLoader::ExportClosedError
    ExportClosed = BatchLoader::ExportClosedError

    class << self
      def ensure_current
        executor = current

        if executor.nil?
          executor = new
          self.current = executor
        end

        executor.assert_open!
        executor
      end

      def current
        executor = Thread.current[NAMESPACE]
        return executor unless executor.nil?

        inherited = export_storage_value
        return nil if inherited.nil? || inherited.closed?

        inherited
      end

      def current=(executor)
        executor = normalize(executor)
        Thread.current[NAMESPACE] = executor
        set_export_storage(executor && executor.export)
        executor
      end

      def with(executor)
        executor = normalize(executor)
        raise ArgumentError, "Please provide an export or an executor" if executor.nil?

        executor.assert_open!
        previous = raw_current
        self.current = executor
        begin
          yield executor
        ensure
          if executor.closed? && (previous.nil? || previous.equal?(executor))
            clear_current(executor) if current.nil? || current.equal?(executor)
          else
            restore(previous)
          end
        end
      end

      alias join with
      alias enter with
      alias with_current with

      def clear_current(executor = nil)
        return if !executor.nil? && !current.equal?(normalize(executor))

        Thread.current[NAMESPACE] = nil
        set_export_storage(nil)
        nil
      end

      private

      def raw_current
        Thread.current[NAMESPACE]
      end

      def normalize(value)
        if defined?(BatchLoader::Export) && value.is_a?(BatchLoader::Export)
          value.executor
        else
          value
        end
      end

      def restore(previous)
        self.current = previous
      end

      def export_storage_value
        return nil unless fiber_storage?

        value = Fiber[EXPORT_NAMESPACE]
        value ||= Fiber[NAMESPACE]
        normalize(value)
      end

      def set_export_storage(export)
        return unless fiber_storage?

        Fiber[EXPORT_NAMESPACE] = export
        Fiber[NAMESPACE] = export && export.executor
      end

      def fiber_storage?
        Fiber.respond_to?(:[]) && Fiber.respond_to?(:[]=)
      end
    end

    attr_reader :context
    attr_accessor :ledger
    attr_writer :export

    def initialize(ledger: nil)
      @items_by_block = Hash.new { |hash, key| hash[key] = Set.new }
      @loaded_values_by_block = Hash.new { |hash, key| hash[key] = {} }
      @context = {}
      @ledger = ledger
      @closed = false
    end

    def items_by_block
      assert_open!
      @items_by_block
    end

    def loaded_values_by_block
      assert_open!
      @loaded_values_by_block
    end

    def export
      @export
    end

    def [](key)
      @context[key]
    end

    def []=(key, value)
      @context[key] = value
    end

    def fetch(key, *args, &block)
      @context.fetch(key, *args, &block)
    end

    def key?(key)
      @context.key?(key)
    end

    def join(&block)
      self.class.with(self, &block)
    end

    alias with join
    alias enter join
    alias run join
    alias call join

    def close
      return self if @closed

      @closed = true
      @items_by_block.clear
      @loaded_values_by_block.clear
      @context.clear
      self.class.clear_current(self)
      self
    end

    def closed?
      @closed
    end

    def open?
      !@closed
    end

    def assert_open!
      raise ClosedError, "This export has already ended" if @closed

      self
    end
  end
end
