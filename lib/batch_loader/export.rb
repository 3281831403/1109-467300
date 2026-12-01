# frozen_string_literal: true

require_relative "./errors"
require_relative "./executor"

class BatchLoader
  class Export
    ClosedError = BatchLoader::ExportClosedError

    class << self
      def current
        executor = BatchLoader::Executor.current
        export = executor && executor.export
        export && !export.closed? ? export : nil
      end

      def start(ledger: nil)
        export = new(ledger: ledger)
        export.enter { yield export }
      end
      alias open start
      alias run start

      def create(ledger: nil)
        new(ledger: ledger)
      end
      alias new_export create

      def with(export, &block)
        export.join(&block)
      end
      alias join with
      alias enter with
      alias use with
    end

    attr_reader :executor

    def initialize(ledger: nil, executor: nil)
      @executor = executor || BatchLoader::Executor.new(ledger: ledger)
      @executor.export = self
      @executor.ledger = ledger unless ledger.nil?
    end

    def ledger
      executor.ledger
    end

    def ledger=(value)
      executor.ledger = value
    end

    def context
      executor.context
    end

    def state
      context
    end

    def args
      {export: self, ledger: ledger, context: context}
    end

    def begin!
      join { yield self }
    end
    alias open! begin!

    def end!
      close
    end
    alias finish end!
    alias finish! end!

    def closed
      closed?
    end

    def [](key)
      executor[key]
    end

    def []=(key, value)
      executor[key] = value
    end

    def fetch(key, *args, &block)
      executor.fetch(key, *args, &block)
    end

    def key?(key)
      executor.key?(key)
    end

    def items_by_block
      executor.items_by_block
    end

    def loaded_values_by_block
      executor.loaded_values_by_block
    end

    def join(&block)
      BatchLoader::Executor.with(self, &block)
    end
    alias with join
    alias enter join
    alias call join
    alias run join
    alias use join
    alias build join
    alias scope join

    def for(item)
      BatchLoader.for(item, export: self)
    end
    alias new_loader for
    alias batch_loader for
    alias loader for

    def close
      executor.close
      self
    end

    def closed?
      executor.closed?
    end

    def open?
      executor.open?
    end

    def assert_open!
      executor.assert_open!
      self
    end

    def fiber_storage
      {
        BatchLoader::Executor::NAMESPACE => executor,
        BatchLoader::Executor::EXPORT_NAMESPACE => self,
      }
    end
    alias storage fiber_storage

    def inspect
      "#<BatchLoader::Export ledger=#{ledger.inspect} closed=#{closed?}>"
    end
  end
end
