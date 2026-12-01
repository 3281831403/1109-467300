module Kiba
  module Dependency
    class UnknownDependencyError < StandardError; end
    class DuplicateItemError < StandardError; end

    # Coordinates several factories reading into one Kiba line.
    #
    # Each factory is a Track and keeps its own receiving order. The scheduler
    # only releases an item when its dependencies were actually produced. It
    # never reorders a factory, never stops independent factories, and reports
    # a ring only once every external token it waits on is decided.
    class Scheduler
      attr_reader :tracks, :externals, :items, :entries

      def initialize
        @tracks = {}
        @externals = {}
        @items = {}
        @order = {}
        @entries = []
        @receipt = nil
      end

      def external(name)
        @externals[name] ||= External.new(name)
      end
      alias_method :table, :external
      alias_method :register_external, :external
      alias_method :token, :external

      def deliver(name, value = true)
        token = @externals[name]
        raise UnknownDependencyError, "Unknown external token: #{name.inspect}" unless token

        token.deliver(value)
        invalidate
        self
      end
      alias_method :send_external, :deliver
      alias_method :provide, :deliver

      def close_external(name)
        token = @externals[name]
        raise UnknownDependencyError, "Unknown external token: #{name.inspect}" unless token

        token.close
        invalidate
        self
      end
      alias_method :finish_external, :close_external
      alias_method :declare_external_finished, :close_external
      alias_method :close_token, :close_external

      def external_state(name)
        external(name).state
      end

      def track(name)
        @tracks[name] ||= Track.new(self, name)
      end
      alias_method :factory, :track
      alias_method :source, :track

      def close_track(name, **options)
        track(name).close(**options)
        invalidate
        self
      end

      def close(*names, **options)
        targets = names.empty? ? @tracks.values : names.map { |name| track(name) }
        targets.each { |target| target.close(**options) }
        invalidate
        self
      end

      def register(track:, key:, requirements:, outputs:, payload:, value:, tail:, on_deliver: nil)
        raise DuplicateItemError, "Duplicate item key: #{key.inspect}" if @items.key?(key)

        deps = Array(requirements).map { |entry| requirement(entry, track) }
        item = Item.new(
          track: track,
          key: key,
          requirements: deps,
          outputs: Array(outputs),
          payload: payload,
          value: value,
          tail: tail,
          position: track.items.size,
          on_deliver: on_deliver
        )
        @order[key] = @order.size
        track.items << item
        @items[key] = item
        invalidate
        item
      end

      def requirement(value, owner = nil)
        case value
        when Requirement
          rebind(value, owner)
        when External
          external(value.name)
          Requirement.external(value.name)
        when Item
          Requirement.item(value.key)
        when Track
          Requirement.close(value.name)
        when Hash
          hash_requirement(value)
        when Array
          array_requirement(value)
        else
          if @externals.key?(value)
            Requirement.external(value)
          else
            Requirement.item(value)
          end
        end
      end

      def run(max_steps: 100_000)
        steps = 0
        loop do
          raise "Scheduler exceeded #{max_steps} steps" if steps >= max_steps
          break unless run_once
          steps += 1
        end
        receipt
      end

      def run_once
        progressed = false
        @tracks.each_value do |track|
          item = track.next_candidate
          next unless item && deliverable?(item)
          deliver_item(item)
          progressed = true
        end
        invalidate if progressed
        progressed
      end

      def receipt
        @receipt ||= build_receipt
      end

      def pending
        @items.values.select(&:pending?)
      end

      def delivered
        @items.values.select(&:delivered?)
      end

      def pending_for(track_name)
        track(track_name).pending.map(&:key)
      end

      def status_for(key)
        receipt.status_for(key)
      end

      private

      def invalidate
        @receipt = nil
      end

      def rebind(requirement, owner)
        case requirement.kind
        when :external
          external(requirement.name)
          Requirement.external(requirement.name)
        when :item
          Requirement.item(requirement.key, track: requirement.track)
        when :output
          Requirement.output(requirement.key, requirement.name, track: requirement.track)
        when :tail
          Requirement.tail(requirement.track || owner&.name)
        when :close
          Requirement.close(requirement.track || owner&.name)
        end
      end

      def hash_requirement(value)
        if value.key?(:external)
          external(value[:external])
          Requirement.external(value[:external])
        elsif value.key?(:item)
          item_requirement(value[:item])
        elsif value.key?(:output)
          output_requirement(value)
        elsif value.key?(:tail)
          Requirement.tail(value[:tail])
        elsif value.key?(:close)
          Requirement.close(value[:close])
        else
          raise ArgumentError, "Cannot interpret dependency hash #{value.inspect}"
        end
      end

      def item_requirement(value)
        case value
        when Item then Requirement.item(value.key)
        when Hash then Requirement.item(value[:key], track: value[:track])
        else Requirement.item(value)
        end
      end

      def output_requirement(value)
        if value.key?(:producer)
          producer = value[:producer]
          producer = producer.key if producer.is_a?(Item)
          Requirement.output(producer, value[:name] || value[:output])
        elsif value[:output].is_a?(Hash)
          output = value[:output]
          Requirement.output(output[:key] || output[:producer], output[:name], track: output[:track])
        elsif value[:output].is_a?(Array)
          Requirement.output(value[:output][0], value[:output][1])
        elsif value.key?(:name)
          Requirement.output(value[:output], value[:name], track: value[:track])
        else
          Requirement.output(value[:key], value[:output], track: value[:track])
        end
      end

      def array_requirement(value)
        case value.first
        when :external
          external(value[1])
          Requirement.external(value[1])
        when :item
          Requirement.item(value[1], track: value[2])
        when :output
          Requirement.output(value[1], value[2], track: value[3])
        when :tail, :close
          Requirement.new(value.first, track: value[2])
        else
          raise ArgumentError, "Cannot interpret dependency array #{value.inspect}"
        end
      end

      def deliver_item(item)
        item.status = :delivered
        item.delivered_at = @entries.size
        result = if item.on_deliver
          item.on_deliver.call(item)
        elsif item.payload.nil?
          item.value
        else
          item.payload
        end
        @entries << {
          key: item.key,
          track: item.track.name,
          kind: item.tail? ? :tail : :original,
          outcome: :delivered,
          value: item.value,
          payload: result,
          requirements: item.requirements.map(&:description)
        }
        result
      end

      def deliverable?(item)
        return false unless item.track.allowed?(item)
        return false if item.tail? && !item.track.closed?
        return false if item.tail? && item.track.pending_originals.any?
        item.requirements.all? { |req| satisfied?(req) }
      end

      def satisfied?(requirement)
        case requirement.kind
        when :external
          @externals[requirement.name]&.available?
        when :item
          @items[requirement.key]&.delivered?
        when :output
          item = @items[requirement.key]
          item&.delivered? && item.produced?(requirement.name)
        when :tail
          target = @tracks[requirement.track]
          target&.closed? && target.tails.all?(&:delivered?)
        when :close
          @tracks[requirement.track]&.closed?
        else
          false
        end
      end

      def build_receipt
        graph = dependency_graph
        cycles = find_cycles(graph)
        statuses = classify(cycles)

        Receipt.new(
          entries: @entries.dup,
          cycles: cycles,
          blocked: blocked_groups(statuses),
          statuses: statuses,
          pending: @tracks.transform_values { |track| track.pending.map(&:key) },
          tails: @tracks.values.flat_map do |track|
            track.tails.map { |item| {track: track.name, key: item.key, status: item.status} }
          end,
          tracks: @tracks.transform_values(&:to_h),
          externals: @externals.transform_values(&:to_h)
        )
      end

      def dependency_graph
        pending.each_with_object({}) do |item, graph|
          edges = item.requirements.flat_map do |req|
            case req.kind
            when :item, :output
              producer = @items[req.key]
              producer&.pending? ? [producer.key] : []
            when :tail
              @tracks[req.track]&.pending&.map(&:key) || []
            else
              []
            end
          end

          preceding = item.track.items[0...item.position].select(&:pending?).map(&:key)
          graph[item.key] = (edges + preceding).uniq
        end
      end

      def find_cycles(graph)
        strongly_connected(graph).filter_map do |component|
          next unless component.size > 1 || self_loop?(graph, component.first)
          next if component.any? { |key| undecided_external?(@items[key]) }

          keys = sort_keys(component)
          {
            id: nil,
            keys: keys,
            tracks: keys.map { |key| @items[key].track.name }.uniq,
            waiting_on: keys.flat_map do |key|
              @items[key].requirements.map(&:description)
            end.uniq
          }
        end
      end

      def undecided_external?(item)
        item.requirements.any? do |req|
          req.external? && @externals[req.name]&.unknown?
        end
      end

      def classify(cycles)
        cycle_of = {}
        cycles.each_with_index do |cycle, index|
          cycle[:id] = index + 1
          cycle[:keys].each { |key| cycle_of[key] = cycle[:id] }
        end

        statuses = {}
        pending.each { |item| statuses[item.key] = initial_status(item, cycle_of) }

        propagate_blocked(statuses)
        classify_head_of_line(statuses)
        statuses
      end

      def initial_status(item, cycle_of)
        if cycle_of.key?(item.key)
          {status: :blocked, reason: :mutual_wait, cycle: cycle_of[item.key]}
        elsif !item.track.allowed?(item)
          {status: :blocked, reason: :out_of_range}
        elsif (requirement = dead_requirement(item))
          {status: :blocked, reason: blocked_reason(requirement)}
        elsif item.tail? && !item.track.closed?
          {status: :waiting, reason: :close_notice}
        else
          {status: :waiting, reason: :dependency_pending}
        end
      end

      def dead_requirement(item)
        item.requirements.find do |req|
          case req.kind
          when :external
            @externals[req.name]&.unavailable?
          when :item, :output
            @items[req.key].nil?
          when :tail, :close
            @tracks[req.track].nil?
          end
        end
      end

      def blocked_reason(requirement)
        case requirement.kind
        when :external then :external_unavailable
        when :item, :output then :missing_item
        when :tail then :missing_tail
        when :close then :missing_track
        end
      end

      def propagate_blocked(statuses)
        loop do
          changed = false

          pending.each do |item|
            next if statuses[item.key][:status] == :blocked
            next unless depends_on_blocked?(item, statuses)

            statuses[item.key] = {status: :blocked, reason: :dependency_blocked}
            changed = true
          end

          break unless changed
        end
      end

      def depends_on_blocked?(item, statuses)
        item.requirements.any? do |req|
          case req.kind
          when :item, :output
            statuses.dig(req.key, :status) == :blocked
          when :tail
            @tracks[req.track]&.items&.any? { |candidate| statuses.dig(candidate.key, :status) == :blocked }
          else
            false
          end
        end
      end

      def classify_head_of_line(statuses)
        @tracks.each_value do |track|
          blocked_ahead = false
          waiting_ahead = false

          track.items.each do |item|
            next if item.delivered?

            state = statuses[item.key]

            if blocked_ahead && state[:status] != :blocked
              statuses[item.key] = {status: :blocked, reason: :head_of_line}
            elsif waiting_ahead && state[:status] == :waiting
              statuses[item.key] = state.merge(reason: :head_of_line)
            end

            state = statuses[item.key]
            blocked_ahead ||= state[:status] == :blocked
            waiting_ahead ||= state[:status] == :waiting
          end
        end
      end

      def blocked_groups(statuses)
        groups = {}

        statuses.each do |key, state|
          next unless state[:status] == :blocked

          identity = state[:cycle] ? [:cycle, state[:cycle]] : [:reason, state[:reason]]
          groups[identity] ||= {cycle: state[:cycle], reason: state[:reason], keys: []}
          groups[identity][:keys] << key
        end

        groups.values.map do |group|
          keys = sort_keys(group[:keys])
          {
            cycle: group[:cycle],
            keys: keys,
            tracks: keys.map { |key| @items[key].track.name }.uniq,
            reason: group[:cycle] ? :mutual_wait : group[:reason],
            waiting_on: keys.flat_map do |key|
              @items[key].requirements.map(&:description)
            end.uniq
          }
        end.sort_by { |group| [group[:cycle] || Float::INFINITY, sort_keys(group[:keys])] }
      end

      def sort_keys(keys)
        keys.sort_by { |key| @order.fetch(key, Float::INFINITY) }
      end

      def self_loop?(graph, key)
        Array(graph[key]).include?(key)
      end

      def strongly_connected(graph)
        index = 0
        indices = {}
        lowlinks = {}
        stack = []
        on_stack = {}
        components = []

        visit = lambda do |node|
          indices[node] = index
          lowlinks[node] = index
          index += 1
          stack << node
          on_stack[node] = true

          Array(graph[node]).each do |neighbor|
            next unless graph.key?(neighbor)

            unless indices.key?(neighbor)
              visit.call(neighbor)
              lowlinks[node] = [lowlinks[node], lowlinks[neighbor]].min
            end

            if on_stack[neighbor]
              lowlinks[node] = [lowlinks[node], indices[neighbor]].min
            end
          end

          if lowlinks[node] == indices[node]
            component = []
            loop do
              member = stack.pop
              on_stack[member] = false
              component << member
              break if member == node
            end
            components << component
          end
        end

        graph.each_key { |node| visit.call(node) unless indices.key?(node) }
        components
      end
    end
  end
end
