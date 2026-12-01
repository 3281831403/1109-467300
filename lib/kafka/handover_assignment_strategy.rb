# frozen_string_literal: true

require "set"

# The handover strategy is an opt-in assignment strategy for
# {Kafka::ConsumerGroup::Assignor}. It keeps the exact same per-member
# partition assignment shape as {Kafka::RoundRobinAssignmentStrategy}
# (`call(cluster:, members:, partitions:)` returns a hash mapping member ids
# to the partition objects they own) but chooses a *complete* assignment that
# minimizes the real cache bytes that have to be re-read during a shift
# handover.
#
# The input is a "work order" ({Kafka::HandoverWorkOrder}) describing, for the
# current generation:
#
# * the stable workstation (`station`) each current member belongs to -- a
#   reconnecting process keeps its workstation even though Kafka issues a new
#   member id;
# * the topics each member actually subscribes to (taken from the member
#   metadata passed to `call`);
# * how many partitions each member can accept (`capacity`, one slot per
#   partition);
# * the station where every partition's previous-generation cache was stored
#   (`previous_stations`);
# * the real number of bytes that must be re-read when a partition moves
#   (`move_bytes`);
# * pairs of partitions that share a load-time local index and therefore must
#   be handed over at the same station (`paired_partitions`). Each partition
#   still consumes one capacity slot.
#
# A partition costs zero re-read bytes whenever its assigned member lives at
# the partition's previous station -- changing only the member id on the same
# machine never reads the old cache a second time. Among all complete
# assignments (every partition with a subscriber gets exactly one eligible
# member, capacities and co-station pairs respected) the total moved bytes are
# minimized; ties are broken by the work order's partition order and then its
# station order. When no complete assignment exists,
# {Kafka::HandoverAssignmentError} lists the conflicting constraints instead
# of silently assigning a subset.
module Kafka
  # `Kafka::Error` is defined by the full `kafka` entry point; when this
  # strategy is loaded directly by a minimal test harness, fall back to
  # StandardError so the file has no hard dependency on the rest of the library.
  handover_error_base = defined?(Error) ? Error : StandardError

  # Raised when a handover work order cannot be satisfied by any complete
  # assignment. The message (and `#conflicts`) describe the exact subscription,
  # capacity or co-station constraints that clash.
  class HandoverAssignmentError < handover_error_base
    # @return [Array<String>] human readable descriptions of the conflicts
    attr_reader :conflicts

    def initialize(message, conflicts: [])
      @conflicts = Array(conflicts)
      super(message)
    end
  end

  # A row of the handover work order for one partition.
  HandoverPartitionEntry = Struct.new(
    :key,
    :aliases,
    :topic,
    :partition_id,
    :previous_station,
    :move_bytes,
    keyword_init: true
  )

  # One cache move that the chosen handover assignment would perform.
  HandoverMove = Struct.new(
    :partition,
    :key,
    :from_station,
    :to_station,
    :bytes,
    keyword_init: true
  )

  # The optimal complete handover assignment produced by {Kafka::HandoverSolver}.
  class HandoverPlan
    # @return [Hash<String, Array<Object>>] member id -> assigned partition objects
    attr_reader :assignments

    # @return [Hash<String, Array<Object>>] station -> assigned partition objects
    attr_reader :station_assignments

    # @return [Integer] total real bytes that must be re-read
    attr_reader :total_move_bytes

    # @return [Array<Kafka::HandoverMove>] partitions whose station changed
    attr_reader :moves

    # @return [Array<Array<Integer, Integer>>] tie-break vector in work order order
    attr_reader :tie_vector

    def initialize(assignments:, station_assignments:, total_move_bytes:, moves:, tie_vector: [])
      @assignments = assignments
      @station_assignments = station_assignments
      @total_move_bytes = total_move_bytes
      @moves = moves
      @tie_vector = tie_vector
    end

    # @return [Array<Object>] the partition objects that change station
    def moved_partitions
      moves.map(&:partition)
    end

    # @return [Array<Object>] the work-order keys of the partitions that move
    def moved_keys
      moves.map(&:key)
    end

    # @param member_id [String]
    # @return [Array<Object>]
    def assignment_for(member_id)
      assignments[member_id] || []
    end
  end

  # The ordered handover work order. It normalizes the several equivalent
  # table shapes accepted by the strategy (string/symbol keys, label keys,
  # `[topic, partition_id]` tuples or partition doubles) into one model.
  class HandoverWorkOrder
    # Maps arbitrary work-order keys to values and resolves lookups against
    # runtime partition doubles/structs through every equivalent key form.
    class KeyIndex
      def initialize(pairs = [])
        @primitive_keys = {}
        @object_keys = {}
        pairs.each { |key, value| self[key] = value }
      end

      def []=(key, value)
        aliases_for(key).each do |alias_key|
          if primitive_key?(alias_key)
            @primitive_keys[alias_key] = value
          else
            @object_keys[alias_key] = value
          end
        end
      end

      # @param keys [Array<Object>] runtime partition aliases, in priority order
      # @return [Object, nil]
      def fetch(*keys)
        keys.each do |key|
          return @object_keys.fetch(key) if @object_keys.key?(key)

          aliases_for(key).each do |alias_key|
            return @primitive_keys.fetch(alias_key) if @primitive_keys.key?(alias_key)
          end
        end
        nil
      end

      private

      def primitive_key?(key)
        key.is_a?(String) || key.is_a?(Symbol) || key.is_a?(Numeric) || key.is_a?(Array)
      end

      def aliases_for(key)
        HandoverWorkOrder.key_aliases(key)
      end
    end

    STATION_ATTRIBUTES = %i[station workstation stable_station station_id site machine station_name].freeze
    CAPACITY_ATTRIBUTES = %i[capacity max_partitions partition_capacity slots slot_count max_assignments capacity_limit].freeze
    PREVIOUS_STATION_ATTRIBUTES = %i[
      previous_station last_station cached_station cache_station previous_workstation
      previous_station_id stored_at
    ].freeze
    MOVE_BYTES_ATTRIBUTES = %i[
      move_bytes move_cost bytes read_bytes reread_bytes bytes_to_reread real_bytes
      re_read_bytes move_byte_count
    ].freeze
    PAIR_ATTRIBUTES = %i[paired_with co_station_with same_station_as pair_with shares_index_with].freeze

    # All identity forms a work-order partition key can take, including the
    # partition object itself, a `[topic, partition_id]` tuple and the topic.
    def self.key_aliases(key)
      return [] if key.nil?

      case key
      when String
        [key, key.to_sym]
      when Symbol
        [key.to_s, key]
      when Array
        topic, partition_id = key
        [key, [topic, partition_id], [topic.to_s, partition_id], [topic.to_s, partition_id.to_i]].uniq
      when Integer
        [key, key.to_s]
      else
        aliases = [key]
        if key.respond_to?(:topic) && key.respond_to?(:partition_id)
          topic = key.topic
          partition_id = key.partition_id
          aliases << [topic, partition_id]
          aliases << [topic.to_s, partition_id]
          aliases << [topic.to_s, partition_id.to_i]
          aliases << topic
          aliases << topic.to_s
        end
        %i[key label name partition_key].each do |accessor|
          if key.respond_to?(accessor)
            value = key.public_send(accessor)
            aliases.concat(key_aliases(value)) if value && value != key
          end
        end
        aliases.compact.uniq
      end
    end

    # @param source [HandoverWorkOrder, Hash, nil]
    # @return [HandoverWorkOrder]
    def self.coerce(source)
      return source if source.is_a?(HandoverWorkOrder)
      new(source)
    end

    attr_reader :partition_entries, :station_order, :member_stations,
                :member_capacities, :member_topics, :station_capacities,
                :previous_index, :move_bytes_index, :pairs

    # @param source [Hash, nil] a work-order hash, or `nil` for an empty order
    def initialize(source = nil)
      data =
        if source.nil?
          {}
        elsif source.is_a?(Hash)
          source
        elsif source.respond_to?(:to_h)
          source.to_h
        else
          raise ArgumentError, "HandoverWorkOrder expects a Hash, got #{source.class}"
        end

      @partition_entries = []
      @station_order = []
      @station_capacities = {}
      @member_stations = {}
      @member_capacities = {}
      @member_topics = {}
      @previous_raw = {}
      @move_bytes_raw = {}
      @pairs = []

      normalize_stations(pick(data, :stations, :station_order, :station_keys, :workstations, :station_list))
      normalize_station_capacities(pick(data, :station_capacities, :station_slots, :station_capacity))
      normalize_member_map(pick(data, :member_stations, :station_of_member, :member_station, :member_map, :members))
      normalize_member_capacities(pick(data, :member_capacities, :capacities, :capacity_of_member, :member_slots, :slots))

      partition_source = pick(data, :partition_order, :partitions, :partition_keys, :partition_list, :partition_table)
      Array(partition_source).each { |entry| add_partition_entry(entry) }

      rows_source = pick(data, :rows, :table, :entries)
      Array(rows_source).each { |row| add_partition_row(row) if row.is_a?(Hash) }

      previous_map = pick(data, :previous_stations, :previous, :last_stations, :cache_stations, :cached_stations, :previous_station)
      if previous_map.is_a?(Hash)
        previous_map.each { |key, station| @previous_raw[key] ||= normalize_station(station) }
      end

      bytes_map = pick(data, :move_bytes, :move_costs, :costs, :move_bytes_by_partition, :bytes_by_partition)
      if bytes_map.is_a?(Hash)
        bytes_map.each { |key, bytes| @move_bytes_raw[key] ||= bytes.to_i }
      end

      pairs_source = pick(data, :pairs, :paired_partitions, :co_station_pairs, :pair_constraints, :same_station_pairs, :linked_partitions, :paired)
      Array(pairs_source).each { |pair| add_pair(pair) }

      @previous_index = KeyIndex.new(@previous_raw.to_a)
      @move_bytes_index = KeyIndex.new(@move_bytes_raw.to_a)
    end

    # @param member_id [String]
    # @return [String, nil]
    def station_for(member_id)
      @member_stations[member_id.to_s] || @member_stations[member_id]
    end

    # @param member_id [String]
    # @return [Integer, nil] nil means unlimited
    def capacity_for(member_id)
      @member_capacities[member_id.to_s] || @member_capacities[member_id]
    end

    # @param station [String]
    # @return [Integer, nil] nil means unlimited
    def station_capacity_for(station)
      @station_capacities[station.to_s]
    end

    private

    def pick(data, *names)
      names.each do |name|
        return data[name] if data.key?(name)
        string_name = name.to_s
        return data[string_name] if data.key?(string_name)
      end
      nil
    end

    def normalize_station(value)
      value.nil? ? nil : value.to_s
    end

    def add_station(station)
      station = normalize_station(station)
      @station_order << station unless station.nil? || @station_order.include?(station)
      station
    end

    def normalize_stations(source)
      return if source.nil?

      case source
      when Hash
        source.each do |station, spec|
          station_name = add_station(station)
          if spec.is_a?(Hash)
            capacity = pick(spec, :capacity, :slots, :max_partitions, :count, :capacity_slots)
            @station_capacities[station_name] = capacity.to_i if capacity
          elsif spec.is_a?(Numeric)
            @station_capacities[station_name] = spec.to_i
          end
        end
      when Array
        source.each do |entry|
          if entry.is_a?(Hash)
            station = pick(entry, :name, :id, :station, :station_id, :key, :label)
            station_name = add_station(station)
            capacity = pick(entry, :capacity, :slots, :max_partitions, :count, :capacity_slots)
            @station_capacities[station_name] = capacity.to_i if capacity
          else
            add_station(entry)
          end
        end
      else
        add_station(source)
      end
    end

    def normalize_station_capacities(source)
      return unless source.is_a?(Hash)

      source.each do |station, capacity|
        @station_capacities[normalize_station(station)] = capacity.to_i
      end
    end

    def normalize_member_map(source)
      return unless source.is_a?(Hash)

      source.each do |member_id, spec|
        member_key = member_id.to_s
        if spec.is_a?(Hash)
          station = pick(spec, *STATION_ATTRIBUTES)
          capacity = pick(spec, *CAPACITY_ATTRIBUTES)
          topics = pick(spec, :topics, :subscriptions, :subscribed_topics)
          @member_stations[member_key] = add_station(station) if station
          @member_capacities[member_key] = capacity.to_i if capacity
          @member_topics[member_key] = Array(topics) if topics
        else
          @member_stations[member_key] = add_station(spec)
        end
      end
    end

    def normalize_member_capacities(source)
      return unless source.is_a?(Hash)

      source.each do |member_id, capacity|
        @member_capacities[member_id.to_s] = capacity.to_i
      end
    end

    def add_partition_entry(entry)
      return add_partition_row(entry) if entry.is_a?(Hash)

      aliases = self.class.key_aliases(entry)
      topic = entry.respond_to?(:topic) ? entry.topic : nil
      partition_id = entry.respond_to?(:partition_id) ? entry.partition_id : nil
      @partition_entries << HandoverPartitionEntry.new(
        key: entry,
        aliases: aliases,
        topic: topic,
        partition_id: partition_id
      )
    end

    def add_partition_row(row)
      key = pick(row, :key, :label, :name, :partition_key, :partition, :id)
      topic = pick(row, :topic, :topic_name)
      partition_id = pick(row, :partition_id, :pid)
      partition_object = pick(row, :partition)

      if partition_object.respond_to?(:topic) && partition_object.respond_to?(:partition_id)
        topic ||= partition_object.topic
        partition_id ||= partition_object.partition_id
        key ||= partition_object
      end
      partition_id ||= key if key.is_a?(Numeric)

      aliases = self.class.key_aliases(key)
      aliases.concat(self.class.key_aliases([topic, partition_id])) if topic || partition_id
      aliases << topic unless topic.nil?
      aliases << topic.to_s if topic
      aliases.compact!
      aliases.uniq!

      entry = HandoverPartitionEntry.new(
        key: key,
        aliases: aliases.uniq,
        topic: topic,
        partition_id: partition_id
      )
      @partition_entries << entry

      previous = pick(row, *PREVIOUS_STATION_ATTRIBUTES)
      @previous_raw[key] ||= normalize_station(previous) if previous

      bytes = pick(row, *MOVE_BYTES_ATTRIBUTES)
      @move_bytes_raw[key] ||= bytes.to_i if bytes

      pair = pick(row, *PAIR_ATTRIBUTES)
      @pairs << [key, pair] if pair
    end

    def add_pair(pair)
      case pair
      when Array
        @pairs << [pair.first, pair.last] if pair.size >= 2
      when Hash
        left = pick(pair, :left, :a, :first, :partition_a, :x)
        right = pick(pair, :right, :b, :second, :partition_b, :y)
        @pairs << [left, right] if left && right
      end
    end
  end

  # Exact solver for the handover work order: exhaustive ordered search with
  # capacity and co-station pruning, minimizing total move bytes and applying
  # the work-order partition/station tie-break.
  class HandoverSolver
    # @param work_order [Kafka::HandoverWorkOrder]
    # @param members [Hash<String, Object>] current member id -> metadata
    # @param partitions [Array<Object>] partition objects handed to the strategy
    # @return [Kafka::HandoverPlan]
    def solve(work_order:, members:, partitions:)
      context = build_context(work_order, members, partitions)
      solution = search(context)
      raise infeasible_error(context) if solution.nil?

      build_plan(context, solution)
    end

    private

    Node = Struct.new(:ref, :key, :aliases, :topic, :previous_station, :move_bytes, :component, keyword_init: true)
    MemberNode = Struct.new(:id, :metadata, :topics, :station, :capacity, :index, keyword_init: true)
    Context = Struct.new(:work_order, :nodes, :members, :station_order, :station_rank, :pair_edges, keyword_init: true)

    def build_context(work_order, members, partitions)
      runtime_partitions = Array(partitions)
      entries = work_order.partition_entries

      entry_by_alias = {}
      entries.each do |entry|
        entry.aliases.each { |alias_key| entry_by_alias[alias_key] ||= entry }
      end

      nodes = []
      claimed_refs = {}

      # Work-order partition order drives the search/tie-break variable order.
      entries.each do |entry|
        ref = runtime_partitions.find do |candidate|
          claimed_refs[candidate.object_id].nil? && matches_entry?(candidate, entry)
        end
        next unless ref

        claimed_refs[ref.object_id] = true
        nodes << build_node(work_order, ref, entry)
      end

      # Any runtime partition missing from the work order is appended in
      # runtime order so every subscribed partition is still handled.
      runtime_partitions.each do |ref|
        next if claimed_refs.key?(ref.object_id)

        claimed_refs[ref.object_id] = true
        nodes << build_node(work_order, ref, nil)
      end

      member_nodes = members.each_with_index.map do |(member_id, metadata), index|
        topics = extract_topics(metadata)
        station = resolve_member_station(work_order, member_id, metadata)
        capacity = resolve_member_capacity(work_order, member_id, metadata, station)
        MemberNode.new(
          id: member_id.to_s,
          metadata: metadata,
          topics: topics,
          station: station,
          capacity: capacity,
          index: index
        )
      end

      station_order = work_order.station_order.dup
      member_nodes.each { |member| station_order << member.station unless station_order.include?(member.station) }
      station_rank = station_order.each_with_index.to_h

      pair_edges = resolve_pair_edges(work_order, nodes)

      Context.new(
        work_order: work_order,
        nodes: nodes,
        members: member_nodes,
        station_order: station_order,
        station_rank: station_rank,
        pair_edges: pair_edges
      )
    end

    def matches_entry?(ref, entry)
      ref_aliases = HandoverWorkOrder.key_aliases(ref)
      return true if entry.aliases.any? { |alias_key| ref_aliases.include?(alias_key) }
      ref == entry.key
    end

    def build_node(work_order, ref, entry)
      aliases = HandoverWorkOrder.key_aliases(ref)
      aliases.concat(entry.aliases) if entry
      aliases.uniq!

      topic = ref.respond_to?(:topic) ? ref.topic : (entry&.topic)
      previous = work_order.previous_index.fetch(*aliases)
      previous ||= partition_attribute(ref, *HandoverWorkOrder::PREVIOUS_STATION_ATTRIBUTES)
      previous = previous.to_s if previous

      bytes = work_order.move_bytes_index.fetch(*aliases)
      if bytes.nil?
        raw_bytes = partition_attribute(ref, *HandoverWorkOrder::MOVE_BYTES_ATTRIBUTES)
        bytes = raw_bytes.to_i if raw_bytes
      end
      bytes ||= 0

      key = entry&.key || ref
      Node.new(
        ref: ref,
        key: key,
        aliases: aliases,
        topic: topic,
        previous_station: previous,
        move_bytes: bytes.to_i,
        component: 0
      )
    end

    def extract_topics(metadata)
      return [] if metadata.nil?
      topics = metadata.respond_to?(:topics) ? metadata.topics : nil
      Array(topics).map(&:to_s)
    end

    def resolve_member_station(work_order, member_id, metadata)
      station = work_order.station_for(member_id)
      station ||= member_attribute(metadata, *HandoverWorkOrder::STATION_ATTRIBUTES)
      station = station.to_s if station
      station ||= member_id.to_s
    end

    def resolve_member_capacity(work_order, member_id, metadata, station)
      capacity = work_order.capacity_for(member_id)
      capacity ||= member_attribute(metadata, *HandoverWorkOrder::CAPACITY_ATTRIBUTES)
      capacity = capacity.to_i if capacity
      capacity ||= work_order.station_capacity_for(station)
      # Also accept a capacities table keyed by stable station rather than
      # by current member id (e.g. `capacities: { "X" => 2, "Y" => 2 }`).
      capacity ||= work_order.capacity_for(station)
      capacity
    end

    def member_attribute(metadata, *names)
      return nil if metadata.nil?

      names.each do |name|
        return metadata.public_send(name) if metadata.respond_to?(name)
      end
      nil
    end

    def partition_attribute(ref, *names)
      names.each do |name|
        return ref.public_send(name) if ref.respond_to?(name)
      end
      nil
    end

    def resolve_pair_edges(work_order, nodes)
      edges = []

      work_order.pairs.each do |left_key, right_key|
        left = resolve_node_index(left_key, nodes)
        right = resolve_node_index(right_key, nodes)
        if left.nil? || right.nil?
          missing = left.nil? ? left_key : right_key
          raise HandoverAssignmentError.new(
            "Handover work order pair references unknown partition #{missing.inspect}; " \
            "every paired partition must appear on the work order",
            conflicts: ["pair constraint references unknown partition #{missing.inspect}"]
          )
        end
        edges << [left, right]
      end

      nodes.each_with_index do |node, index|
        hint = partition_attribute(node.ref, *HandoverWorkOrder::PAIR_ATTRIBUTES)
        next if hint.nil?

        other = resolve_node_index(hint, nodes)
        edges << [index, other] if other && other != index
      end

      parent = (0...nodes.size).to_a
      find_root = nil
      find_root = lambda do |index|
        parent[index] == index ? index : (parent[index] = find_root.call(parent[index]))
      end
      edges.each { |left, right| parent[find_root.call(left)] = find_root.call(right) }

      nodes.each_with_index { |node, index| node.component = find_root.call(index) }
      edges
    end

    def resolve_node_index(key, nodes)
      aliases = HandoverWorkOrder.key_aliases(key)
      nodes.each_with_index do |node, index|
        return index if aliases.any? { |alias_key| node.aliases.include?(alias_key) }
        return index if node.ref == key
        return index if node.key == key
      end
      nil
    end

    def eligible?(member, node)
      return true if node.topic.nil?

      member.topics.include?(node.topic.to_s)
    end

    def move_cost(node, member)
      if node.previous_station && node.previous_station == member.station
        0
      else
        node.move_bytes
      end
    end

    def search(context)
      nodes = context.nodes
      members = context.members
      ranks = context.station_rank

      candidate_lists = nodes.map do |node|
        members
          .select { |member| eligible?(member, node) }
          .sort_by { |member| [ranks.fetch(member.station, members.size), member.index] }
      end

      return nil if candidate_lists.any?(&:empty?)

      best = nil
      assignment = Array.new(nodes.size)
      used_slots = Array.new(members.size, 0)
      component_station = {}

      compare = lambda do |candidate, current_best|
        candidate_cost, candidate_tie = candidate[0], candidate[1]
        best_cost, best_tie = current_best[0], current_best[1]
        return -1 if candidate_cost < best_cost
        return 1 if candidate_cost > best_cost

        candidate_tie <=> best_tie || 0
      end

      dfs = nil
      dfs = lambda do |node_index, cost|
        if node_index == nodes.size
          tie_vector = assignment.map do |member_index|
            member = members[member_index]
            [ranks.fetch(member.station, members.size), member_index]
          end
          candidate = [cost, tie_vector, assignment.dup]
          best = candidate if best.nil? || compare.call(candidate, best) < 0
          return
        end

        node = nodes[node_index]
        component = node.component

        candidate_lists[node_index].each do |member|
          member_index = member.index
          capacity = member.capacity
          next if !capacity.nil? && used_slots[member_index] >= capacity

          target_station = member.station
          chosen_station = component_station[component]
          next if chosen_station && chosen_station != target_station

          step_cost = move_cost(node, member)
          next if best && cost + step_cost > best[0]

          used_slots[member_index] += 1
          previous_component_station = component_station[component]
          component_station[component] = target_station if previous_component_station.nil?
          assignment[node_index] = member_index

          dfs.call(node_index + 1, cost + step_cost)

          assignment[node_index] = nil
          component_station[component] = previous_component_station if previous_component_station.nil?
          used_slots[member_index] -= 1
        end
      end

      dfs.call(0, 0)
      best
    end

    def build_plan(context, solution)
      total_cost, tie_vector, assignment = solution
      members = context.members

      assignments = Hash.new { |hash, key| hash[key] = [] }
      station_assignments = Hash.new { |hash, key| hash[key] = [] }
      moves = []

      context.nodes.each_with_index do |node, node_index|
        member_index = assignment[node_index]
        member = members[member_index]

        assignments[member.id] << node.ref
        station_assignments[member.station] << node.ref

        cost = move_cost(node, member)
        if node.previous_station.nil? || node.previous_station != member.station
          moves << HandoverMove.new(
            partition: node.ref,
            key: node.key,
            from_station: node.previous_station,
            to_station: member.station,
            bytes: cost
          )
        end
      end

      HandoverPlan.new(
        assignments: assignments.to_h,
        station_assignments: station_assignments.to_h,
        total_move_bytes: total_cost,
        moves: moves,
        tie_vector: tie_vector
      )
    end

    def infeasible_error(context)
      conflicts = diagnose(context)
      message = "Cannot produce a complete handover assignment: #{conflicts.join('; ')}"
      HandoverAssignmentError.new(message, conflicts: conflicts)
    end

    def diagnose(context)
      nodes = context.nodes
      members = context.members
      conflicts = []

      nodes.each do |node|
        subscribers = members.select { |member| eligible?(member, node) }
        next unless subscribers.empty?

        conflicts << "partition #{label_for(node)} (topic #{node.topic.inspect}) has no current member subscribed to its topic"
      end

      capped_members = members.reject { |member| member.capacity.nil? }
      if capped_members.size == members.size
        total_slots = capped_members.sum { |member| member.capacity }
        if nodes.size > total_slots
          conflicts << "work order lists #{nodes.size} partitions but current members can accept only #{total_slots} partitions in total"
        end
      end

      components = context.nodes.group_by { |node| node.component }
      pair_roots = context.pair_edges.flat_map do |left, right|
        [context.nodes[left].component, context.nodes[right].component]
      end.uniq

      pair_roots.each do |component_root|
        component_nodes = components[component_root] || []
        size = component_nodes.size
        names = component_nodes.map { |node| label_for(node) }.join(" and ")

        host_stations = context.station_order.select do |station|
          station_members = members.select { |member| member.station == station }
          station_slots = station_members.sum { |member| member.capacity.to_i } unless station_members.any? { |member| member.capacity.nil? }
          next false if station_slots && station_slots < size

          component_nodes.all? do |node|
            station_members.any? { |member| eligible?(member, node) }
          end
        end

        if host_stations.empty?
          conflicts << "paired partitions #{names} share a load-time local index and must be handed over at one station, but no station has enough eligible capacity for the whole pair"
        end
      end

      if conflicts.empty?
        member_details = members.map do |member|
          "member #{member.id.inspect} at station #{member.station.inspect} " \
          "capacity=#{member.capacity.nil? ? 'unlimited' : member.capacity} " \
          "topics=#{member.topics.inspect}"
        end.join("; ")
        pair_details = context.work_order.pairs.map { |left, right| "#{label_key(left)}~#{label_key(right)}" }.join(", ")
        constraint = pair_details.empty? ? "subscription and capacity constraints" : "subscription, capacity and co-station pair constraints (#{pair_details})"
        conflicts << "no complete assignment satisfies the #{constraint}; current members: #{member_details}"
      end

      conflicts
    end

    def label_for(node)
      node.key.is_a?(Object) && !node.key.is_a?(Numeric) && !node.key.is_a?(String) ? node.topic.inspect : node.key.inspect
    end

    def label_key(key)
      key.respond_to?(:topic) ? key.topic.inspect : key.inspect
    end
  end

  # Optional handover strategy pluggable into
  # {Kafka::ConsumerGroup::Assignor} via `assignment_strategy:`.
  #
  # @example
  #   work_order = Kafka::HandoverWorkOrder.new(
  #     partition_order: %w[A B C D],
  #     station_order: %w[X Y],
  #     member_stations: { "new-member-x" => "X", "member-y" => "Y" },
  #     member_capacities: { "new-member-x" => 2, "member-y" => 2 },
  #     previous_stations: { "A" => "X", "B" => "X", "C" => "X", "D" => "Y" },
  #     move_bytes: { "A" => 9, "B" => 1, "C" => 3, "D" => 1 },
  #     paired_partitions: [["A", "C"]]
  #   )
  #   Kafka::HandoverAssignmentStrategy.new(work_order)
  class HandoverAssignmentStrategy
    # @param work_order [Kafka::HandoverWorkOrder, Hash, nil] the ordered work
    #   order, or a hash of the same attributes. When omitted, station,
    #   capacity, previous-station and move-byte data is read from the member
    #   and partition doubles passed to {#call}.
    # @param options [Hash] work-order attributes used when no `work_order`
    #   positional argument is given (e.g. `partition_order:`, `stations:`).
    def initialize(work_order = nil, **attributes)
      # Accept `HandoverAssignmentStrategy.new(work_order: order)` alongside
      # the positional `new(order)` and keyword work-order attributes.
      if work_order.nil? && attributes.key?(:work_order)
        work_order = attributes.delete(:work_order)
      end

      source =
        if work_order.nil?
          attributes.empty? ? nil : attributes
        elsif work_order.is_a?(Hash)
          attributes.empty? ? work_order : work_order.merge(attributes)
        else
          attributes.empty? ? work_order : raise(ArgumentError, "pass either a work order or keyword attributes, not both")
        end

      @work_order = HandoverWorkOrder.coerce(source)
      @last_plan = nil
    end

    # @return [String] the Kafka protocol name advertised by the assignor
    def protocol_name
      "handover"
    end

    # @return [nil] this strategy does not attach custom protocol user data
    def user_data
      nil
    end

    # Assigns every relevant partition to exactly one eligible current
    # member while minimizing moved cache bytes.
    #
    # @param cluster [Kafka::Cluster, nil] unused by this strategy, kept for the
    #   standard strategy contract
    # @param members [Hash<String, Object>] member id -> join-group metadata
    # @param partitions [Array<Object>] partitions to assign
    # @param work_order [Kafka::HandoverWorkOrder, Hash, nil] optional per-call
    #   work order overriding the one given to the constructor
    # @return [Hash<String, Array<Object>>] member id -> partition objects
    # @raise [Kafka::HandoverAssignmentError] when no complete assignment exists
    def call(cluster: nil, members:, partitions:, work_order: nil)
      order = work_order.nil? ? @work_order : HandoverWorkOrder.coerce(work_order)
      plan = HandoverSolver.new.solve(work_order: order, members: members, partitions: partitions)
      @last_plan = plan

      result = {}
      members.each_key do |member_id|
        result[member_id.to_s] = Array(plan.assignment_for(member_id.to_s))
      end
      result
    end

    # Solves the handover and returns the rich {Kafka::HandoverPlan} instead of
    # only the per-member partition hash.
    #
    # @return [Kafka::HandoverPlan]
    def plan(members:, partitions:, work_order: nil)
      call(members: members, partitions: partitions, work_order: work_order)
      @last_plan
    end

    # The plan produced by the most recent {#call} or {#plan} invocation.
    # @return [Kafka::HandoverPlan, nil]
    attr_reader :last_plan, :work_order

    # Allows callers that follow the older `strategy.assign(members:, partitions:)`
    # naming to use the same entry point.
    alias assign call
  end

  # Functional facade for solving a handover work order without instantiating
  # the strategy.
  module HandoverPlanner
    module_function

    # @param work_order [Kafka::HandoverWorkOrder, Hash]
    # @param members [Hash<String, Object>]
    # @param partitions [Array<Object>]
    # @return [Kafka::HandoverPlan]
    def plan(work_order, members:, partitions:)
      HandoverSolver.new.solve(
        work_order: HandoverWorkOrder.coerce(work_order),
        members: members,
        partitions: partitions
      )
    end
  end

  # Convenience aliases for callers using the "shift handover" naming.
  HandoverStrategy = HandoverAssignmentStrategy
  ShiftHandoverAssignmentStrategy = HandoverAssignmentStrategy
  ShiftAssignmentStrategy = HandoverAssignmentStrategy
  HandoverInfeasibleError = HandoverAssignmentError

  class HandoverAssignmentStrategy
    InfeasibleError = HandoverAssignmentError
  end
end
