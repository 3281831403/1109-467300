# frozen_string_literal: true

module RSolr
  # Plans the delivery of several atomic-update work orders for the same
  # document without ever reading the document's current ledger.
  #
  # A work order is a hash of field => { verb => value } pairs, optionally
  # carrying the receiving path in +:update_path+:
  #
  #   { id: 'part-1', update_path: 'alpha',
  #     quantity: { inc: 2 }, tags: { remove: ['a'] } }
  #
  # The agreed verbs are:
  #   * scalar fields (e.g. a quantity): +:set+, +:inc+
  #   * ordered array fields (e.g. tags): +:set+, +:add+, +:remove+
  #
  # One rendered JSON message may touch several fields, but a given field may
  # carry only one verb in a message. When a field accumulates another verb,
  # the batch is cut into a new ordered segment. Adjacent operations that use
  # the same mergeable verb are folded together so each document receives as
  # few update messages as possible:
  #   * +inc+ + +inc+ => one +inc+ with the summed delta
  #   * +add+ + +add+ => one +add+ listing every appended value in order
  #   * +remove+ + +remove+ => one +remove+ with the union of listed values
  #   * +set+ is never merged: it always starts a new segment
  #
  # Fields a segment does not touch are simply omitted from its message, so
  # every value the document already holds is preserved regardless of which
  # allowed ledger sample is in place.
  class AtomicUpdateBatch
    SCALAR_VERBS = %i[set inc].freeze
    ARRAY_VERBS = %i[set add remove].freeze
    VERBS = (SCALAR_VERBS | ARRAY_VERBS).freeze
    MERGEABLE_VERBS = %i[inc add remove].freeze
    PATH_KEY = :update_path

    Operation = Struct.new(:field, :verb, :value, :order_index, keyword_init: true)
    Segment = Struct.new(:index, :id, :path, :operations, :contributions, keyword_init: true)

    attr_reader :id_field

    def initialize(id_field: :id)
      @id_field = id_field.to_sym
      @orders = []
      @operations = []
    end

    # Records one work order and returns its 0-based ordinal.
    def add_order(raw_order)
      raise ArgumentError, 'atomic update order must be a Hash' unless raw_order.is_a?(Hash)

      order = raw_order.dup
      unless order.key?(@id_field)
        raise ArgumentError, "atomic update order is missing the #{@id_field.inspect} field"
      end

      index = @orders.length
      path = order.delete(PATH_KEY)
      @orders << { index: index, id: order[@id_field], path: path }

      seen_fields = {}
      order.each_pair do |field, change|
        next if field == @id_field
        unless change.is_a?(Hash) && change.any?
          raise ArgumentError, "field #{field.inspect} must map an atomic verb to its value, got #{change.inspect}"
        end

        change.each_pair do |verb, value|
          symbolized_field = field.to_sym
          if seen_fields.key?(symbolized_field)
            raise ArgumentError, "field #{symbolized_field.inspect} uses more than one verb in order #{index}"
          end
          seen_fields[symbolized_field] = true

          symbolized_verb = verb.to_sym
          unless VERBS.include?(symbolized_verb)
            raise ArgumentError, "unsupported atomic verb #{symbolized_verb.inspect} on field #{symbolized_field.inspect}"
          end

          @operations << Operation.new(
            field: symbolized_field,
            verb: symbolized_verb,
            value: normalize_value(symbolized_verb, value),
            order_index: index
          )
        end
      end

      index
    end

    # Ordered segment descriptions: [{ index:, id:, path:, operations:,
    # contributions: }, ...] across every document, in delivery order.
    def segments
      @segments ||= build_segments
    end

    # One ready-to-send hash per segment, in delivery order.
    def deliveries
      segments.map do |segment|
        message = { @id_field => segment.id }
        segment.operations.each do |operation|
          if message.key?(operation.field)
            raise ArgumentError, "field #{operation.field.inspect} would carry two verbs in one message"
          end
          message[operation.field] = { operation.verb => operation.value }
        end
        { segment: segment.index, id: segment.id, path: segment.path, message: message }
      end
    end

    # Per-order audit trail of which original actions were merged and where
    # each order had to be split across segments.
    def manifest
      entries = @orders.map do |order|
        { order: order[:index], id: order[:id], path: order[:path], segments: [] }
      end

      segments.each do |segment|
        segment.contributions.each do |order_index, changes|
          entries[order_index][:segments] << {
            segment: segment.index,
            path: segment.path,
            changes: changes,
            merged_orders: (segment.contributions.keys - [order_index]).sort
          }
        end
      end

      entries
    end

    private

    def normalize_value(verb, value)
      if ARRAY_VERBS.include?(verb) && verb != :set
        raise ArgumentError, "verb #{verb.inspect} needs a value" if value.nil?
        RSolr::Array.wrap(value).dup
      elsif verb == :inc
        unless value.is_a?(Numeric)
          raise ArgumentError, "verb :inc needs a numeric value, got #{value.inspect}"
        end
        value
      else
        value
      end
    end

    def build_segments
      cut = []
      @operations.each do |operation|
        append_operation(cut, operation)
      end
      cut.each_with_index { |segment, index| segment.index = index }
      cut
    end

    def append_operation(segments, operation)
      order = @orders[operation.order_index]
      current = segments.last
      same_document = current && current.id == order[:id]
      occupied = same_document && current.operations.find { |existing| existing.field == operation.field }

      if same_document && current.path == order[:path] && occupied.nil?
        attach(current, operation)
      elsif same_document && current.path == order[:path] && occupied && mergeable?(occupied, operation)
        occupied.value = merge_values(occupied, operation)
        current.contributions[operation.order_index] ||= []
        current.contributions[operation.order_index] << [operation.field, operation.verb]
        current.contributions[operation.order_index].uniq!
      else
        segments << Segment.new(
          index: nil,
          id: order[:id],
          path: order[:path],
          operations: [operation],
          contributions: { operation.order_index => [[operation.field, operation.verb]] }
        )
      end
    end

    def attach(segment, operation)
      segment.operations << operation
      segment.contributions[operation.order_index] ||= []
      segment.contributions[operation.order_index] << [operation.field, operation.verb]
    end

    def mergeable?(existing, operation)
      existing.verb == operation.verb && MERGEABLE_VERBS.include?(existing.verb)
    end

    def merge_values(existing, operation)
      case existing.verb
      when :inc
        existing.value + operation.value
      when :add
        existing.value + operation.value
      when :remove
        (existing.value + operation.value).uniq
      end
    end
  end
end
