# frozen_string_literal: true

require_relative "./executor"

class BatchLoader
  class ExecutorProxy
    attr_reader :default_value, :block, :global_executor, :block_hash_key
    attr_accessor :args

    def initialize(default_value, key, &block)
      @default_value = default_value
      @block = block
      @block_hash_key = [block.source_location, key]
      @args = {default_value: default_value, cache: true, replace_methods: true, key: key}
      @global_executor = BatchLoader::Executor.ensure_current
      @loader_mutex = Mutex.new
    end

    def add(item:)
      items_to_load << item
    end

    def list_items
      items_to_load.to_a.freeze
    end

    def delete(items:)
      global_executor.items_by_block[@block_hash_key] = items_to_load - items
    end

    def load(item:, value:)
      loaded[item] = value unless errors.key?(item)
    end

    def loaded_value(item:)
      if value_loaded?(item: item)
        loaded[item]
      else
        @default_value.dup
      end
    end

    def value_loaded?(item:)
      loaded.key?(item)
    end

    def error_loaded?(item:)
      errors.key?(item)
    end

    def unload_value(item:)
      loaded.delete(item)
      errors.delete(item)
      in_batch.delete(item)
    end

    def ensure_loaded(item:)
      entry = [block_hash_key, item]

      outermost = global_executor.synchronize do
        nested = !global_executor.stack_empty?

        if errors.key?(item)
          raise errors[item] unless nested
          return
        end
        return if loaded.key?(item)

        exact_index = global_executor.stack_index(entry)
        if exact_index
          mark_cycle!(exact_index, entry, exact: true)
          return
        end

        sibling_index = global_executor.last_stack_index_matching_block(block_hash_key)
        if sibling_index && in_batch.include?(item)
          mark_cycle!(sibling_index, entry, exact: false)
          return
        end

        global_executor.push_entry(entry)
        !nested
      end

      begin
        run_pending until finished?(item)
        global_executor.synchronize do
          raise errors[item] if errors.key?(item) && outermost
        end
      ensure
        global_executor.synchronize { global_executor.pop_entry }
      end
    end

    def build_loader
      -> (item, value = (no_value = true; nil), &block) do
        if no_value && !block
          raise ArgumentError, "Please pass a value or a block"
        elsif block && !no_value
          raise ArgumentError, "Please pass a value or a block, not both"
        end

        @loader_mutex.synchronize do
          next_value = block ? block.call(loaded_value(item: item)) : value
          load(item: item, value: next_value)
        end
      end
    end

    private

    def run_pending
      pending = take_pending
      return if pending.empty?

      begin
        @block.call(pending.freeze, build_loader, @args)
      rescue StandardError
        global_executor.synchronize { in_batch.subtract(pending) }
        raise
      end

      global_executor.synchronize do
        pending.each do |item|
          next if loaded.key?(item) || errors.key?(item)
          loaded[item] = @default_value.dup
        end
        items_to_load.subtract(pending)
        in_batch.subtract(pending)
      end
    end

    def take_pending
      global_executor.synchronize do
        pending = items_to_load.reject do |item|
          loaded.key?(item) || errors.key?(item) || in_batch.include?(item)
        end
        in_batch.merge(pending)
        pending
      end
    end

    def finished?(item)
      global_executor.synchronize { loaded.key?(item) || errors.key?(item) }
    end

    def mark_cycle!(stack_index, entry, exact:)
      if exact
        path = global_executor.stack_entries_from(stack_index) + [entry]
      else
        path = [entry] + global_executor.stack_entries_from(stack_index + 1) + [entry]
      end

      error = BatchLoader::CyclicDependencyError.new(path)
      path.each do |block_key, cycle_item|
        global_executor.errors_by_block[block_key][cycle_item] = error
      end
    end

    def items_to_load
      global_executor.items_by_block[block_hash_key]
    end

    def loaded
      global_executor.loaded_values_by_block[block_hash_key]
    end

    def in_batch
      global_executor.in_batch_by_block[block_hash_key]
    end

    def errors
      global_executor.errors_by_block[block_hash_key]
    end
  end
end
