# frozen_string_literal: true

require 'json'

module RSolr
  # A purely local stand-in for a Solr receiving point.
  #
  # It applies the agreed atomic-update semantics against an in-memory
  # ledger without contacting any directory service:
  #   * scalar fields: +set+ replaces, +inc+ adds the numeric delta
  #   * ordered array fields: +add+ appends each listed value in turn,
  #     +remove+ deletes every occurrence of each listed value, and
  #     +set+ replaces the whole array
  #
  # Every delivered JSON message is recorded with the HTTP status the stand
  # in would sign, and named checkpoints can inspect the ledger at points
  # between deliveries (for example to confirm a +remove+ is visible while a
  # later +add+ is not yet in force).
  class LedgerDouble
    Delivery = Struct.new(:order_index, :path, :status, :json, keyword_init: true)
    Observation = Struct.new(:name, :ledger, keyword_init: true)

    attr_reader :deliveries, :observations

    def initialize(seed_ledgers = {}, options = {})
      # Deep-ish copy so callers cannot mutate the stand-in through the seed.
      @ledgers = seed_ledgers.each_with_object({}) do |(id, fields), store|
        store[id.to_s] = fields.each_with_object({}) do |(field, value), field_store|
          field_store[field.to_sym] = value.is_a?(::Array) ? value.dup : value
        end
      end
      @status = options.fetch(:status, 200)
      @deliveries = []
      @observations = []
      @delivery_index = 0
    end

    def ledger_for(id)
      @ledgers[id.to_s]
    end

    # Applies one rendered update message for +id+ and logs the delivery.
    def receive(id:, path:, message:)
      document = @ledgers[id.to_s] ||= {}
      message.each_pair do |field, change|
        next if field == :id
        raise "expected one verb for #{field.inspect}, got #{change.inspect}" unless change.is_a?(Hash) && change.one?

        verb, value = change.first
        apply(document, field.to_sym, verb.to_sym, value)
      end

      @delivery_index += 1
      delivery = Delivery.new(
        order_index: @delivery_index,
        path: path,
        status: @status,
        json: ::JSON.generate(message)
      )
      @deliveries << delivery
      delivery
    end

    # Captures the current, fully independent view of one document's ledger.
    def checkpoint(name, id)
      ledger = ledger_for(id)
      snapshot = (ledger || {}).each_with_object({}) do |(field, value), copy|
        copy[field] = value.is_a?(::Array) ? value.dup : value
      end
      observation = Observation.new(name: name, ledger: snapshot)
      @observations << observation
      observation
    end

    private

    def apply(document, field, verb, value)
      case verb
      when :set
        document[field] = value.is_a?(::Array) ? value.dup : value
      when :inc
        raise "verb :inc needs a numeric value, got #{value.inspect}" unless value.is_a?(Numeric)
        document[field] = (document[field] || 0) + value
      when :add
        document[field] = to_array(document[field]).concat(to_array(value).dup)
      when :remove
        removals = to_array(value)
        document[field] = to_array(document[field]).reject { |existing| removals.include?(existing) }
      else
        raise "unsupported atomic verb #{verb.inspect}"
      end
    end

    # Mirrors Kernel#Array for nil and arrays without resolving to the
    # RSolr::Array module that lives in this namespace.
    def to_array(value)
      return [] if value.nil?
      value.is_a?(::Array) ? value : [value]
    end
  end
end
