# frozen_string_literal: true

require_relative "./executor"

class BatchLoader
  class ExecutorProxy
    attr_reader :default_value, :block, :executor

    def initialize(default_value, key, executor: nil, export: nil, &block)
      @default_value = default_value
      @block = block
      @block_hash_key = [block.source_location, key]
      @executor = executor || (export && export.executor) || BatchLoader::Executor.ensure_current
      @executor.assert_open!
    end

    alias global_executor executor

    def export
      executor.export
    end

    def add(item:)
      ensure_open!
      items_to_load << item
    end

    def list_items
      ensure_open!
      items_to_load.to_a.freeze
    end

    def delete(items:)
      ensure_open!
      executor.items_by_block[@block_hash_key] = items_to_load - items
    end

    def load(item:, value:)
      ensure_open!
      loaded[item] = value
    end

    def loaded_value(item:)
      ensure_open!

      if value_loaded?(item: item)
        loaded[item]
      else
        @default_value.dup
      end
    end

    def value_loaded?(item:)
      ensure_open!
      loaded.key?(item)
    end

    def unload_value(item:)
      ensure_open!
      loaded.delete(item)
    end

    private

    def ensure_open!
      executor.assert_open!
    end

    def items_to_load
      executor.items_by_block[@block_hash_key]
    end

    def loaded
      executor.loaded_values_by_block[@block_hash_key]
    end
  end
end
