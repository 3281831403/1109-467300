# frozen_string_literal: true

class BatchLoader
  class Executor
    NAMESPACE = :batch_loader

    def self.ensure_current
      Thread.current[NAMESPACE] ||= new
    end

    def self.current
      Thread.current[NAMESPACE]
    end

    def self.clear_current
      Thread.current[NAMESPACE] = nil
    end

    attr_reader :items_by_block, :loaded_values_by_block, :in_batch_by_block, :errors_by_block

    def initialize
      @items_by_block = Hash.new { |hash, key| hash[key] = Set.new }
      @loaded_values_by_block = Hash.new { |hash, key| hash[key] = {} }
      @in_batch_by_block = Hash.new { |hash, key| hash[key] = Set.new }
      @errors_by_block = Hash.new { |hash, key| hash[key] = {} }
      @resolution_stack = []
      @mutex = Mutex.new
    end

    def synchronize(&block)
      @mutex.synchronize(&block)
    end

    def push_entry(entry)
      @resolution_stack.push(entry)
    end

    def pop_entry
      @resolution_stack.pop
    end

    def stack_index(entry)
      @resolution_stack.index(entry)
    end

    def stack_empty?
      @resolution_stack.empty?
    end

    def last_stack_index_matching_block(block_hash_key)
      @resolution_stack.rindex { |stack_block_key, _item| stack_block_key == block_hash_key }
    end

    def stack_entries_from(index)
      @resolution_stack[index..].dup
    end
  end
end
