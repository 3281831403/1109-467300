# frozen_string_literal: true

require "set"

module Bunny
  module Replay
    # Merges two reliably ordered monitoring feeds whose absolute clocks are
    # only partially comparable.
    #
    # Feeds are never merged by input arrival time. Nodes are the operations
    # themselves, with same-+global_event_id+ reports collapsed into one node;
    # feed order and any explicit cross-feed constraints form a partial order.
    # Every topological interleaving compatible with the signed receipts is
    # replayed. Conclusions shared by every compatible replay are certain;
    # anything that differs stays undetermined with the orders that prove it.
    class Reconciliation
      MAX_SCENARIOS = 200

      Scenario = Struct.new(:index, :order, :replay, keyword_init: true)

      # @param feeds [Array<MonitorFeed>] the two monitoring feeds
      # @param records [Array<MessageRecord>] all real arrivals
      # @param constraints [Array<Hash>] known cross-feed orderings, each
      #   +{after_feed:, after_seq:, before_feed:, before_seq:}+
      def initialize(feeds:, records:, constraints: [], max_scenarios: MAX_SCENARIOS)
        @feeds         = feeds
        @records       = records
        @constraints   = constraints
        @max_scenarios = max_scenarios
        @scenario_cache = {}
        @incompatible  = {}

        build_nodes
        apply_feed_edges
        apply_constraint_edges
        reject_cycles!
      end

      def queues
        @records.map(&:queue).uniq
      end

      # Logical operations for one queue with their feed provenance. The
      # archiver's global event id (not the per-channel delivery_tag) is what
      # identifies duplicate cross-feed reports.
      def merged_operations(queue)
        nodes_for(queue).map do |node_index|
          node = @nodes[node_index]
          {
            operation: node[:canonical],
            global_event_id: node[:canonical].global_event_id,
            reported_by: node[:sources].map { |feed_name, op| { feed: feed_name, seq: op.seq } }
          }
        end
      end

      def scenarios(queue)
        @scenario_cache[queue] ||= build_scenarios(queue)
      end

      # Interleavings that contradict the signed FIFO receipts, with reasons.
      def incompatible_orders(queue)
        scenarios(queue)
        @incompatible[queue] ||= []
      end

      # Findings that hold in every replay compatible with both feed orders.
      def conclusions(queue)
        plays = compatible_scenarios(queue)
        certain_expired   = intersection(plays.map { |scenario| scenario.replay.expired_removed })
        certain_retrieved = intersection(plays.map { |scenario| scenario.replay.retrieved_tickets })
        certain_receipts  = intersection(plays.map { |scenario| scenario.replay.dead_letter_receipt })
        certain_occupying  = intersection(plays.map { |scenario| occupying_tickets(scenario.replay) })
        observed_only     = plays.flat_map { |scenario| scenario.replay.dead_letter_observations.map { |event| event[:ticket_id] } }.uniq - certain_receipts

        {
          queue: queue,
          certain_expired_removed: certain_expired,
          certain_retrieved: certain_retrieved,
          certain_occupying: certain_occupying,
          dead_letter_receipts: certain_receipts,
          observations_without_arrival: observed_only,
          undetermined: undetermined_tickets(plays),
          scenario_count: plays.size,
          truncated: scenario_count_capped?(queue)
        }
      end

      # Occupancy on a clock known to be comparable across the feeds.
      def occupancy_at(queue, at)
        snapshots = compatible_scenarios(queue).map { |scenario| scenario.replay.snapshot_at(at) }
        summarize_snapshots(queue, snapshots, at: at)
      end

      # Occupancy at one feed's position when the absolute clocks are not
      # comparable; the feed position is translated into a per-scenario step.
      def occupancy_after_feed_seq(queue, feed_name, seq)
        target_node = @index_by_feed_seq.fetch([feed_name, seq]) do
          raise ReplayError, "no operation at #{feed_name.inspect} seq=#{seq}"
        end
        target_operation = @nodes[target_node][:canonical]
        snapshots = compatible_scenarios(queue).map do |scenario|
          step = scenario.order.index { |op| op.equal?(target_operation) }
          if step.nil?
            next scenario.replay.snapshot_after_step(0)
          end

          scenario.replay.snapshot_after_step(step + 1)
        end
        summarize_snapshots(queue, snapshots, feed: feed_name, seq: seq)
      end

      def audit_lines(queue)
        compatible_scenarios(queue).flat_map do |scenario|
          provenance = scenario.order.map { |op| sources_label(op) }.join(" -> ")
          ["# scenario #{scenario.index}: #{provenance}"] + scenario.replay.audit_lines
        end
      end

      private

      def sources_label(operation)
        node = @nodes.find { |entry| entry[:canonical].equal?(operation) }
        return "#{operation.feed}##{operation.seq}" if node.nil?

        node[:sources].map { |feed_name, op| "#{feed_name}##{op.seq}" }.sort.join("|")
      end

      def build_nodes
        @nodes = []
        @index_by_event = {}
        @index_by_feed_seq = {}

        @feeds.each do |feed|
          feed.operations.each do |op|
            existing = op.global_event_id.nil? ? nil : @index_by_event[op.global_event_id]
            if existing
              merge_into_node(existing, feed.name, op)
            else
              node = { canonical: op, sources: { feed.name => op }, queue: op.queue }
              @nodes << node
              index = @nodes.size - 1
              @index_by_event[op.global_event_id] = index unless op.global_event_id.nil?
              @index_by_feed_seq[[feed.name, op.seq]] = index
            end
          end
        end

        @edges = Hash.new { |hash, key| hash[key] = Set.new }
      end

      def merge_into_node(node_index, feed_name, op)
        node = @nodes[node_index]
        canonical = node[:canonical]
        if canonical.kind != op.kind || canonical.ticket_id != op.ticket_id || canonical.queue != op.queue
          raise ReplayError, "global event #{op.global_event_id.inspect} reports conflicting operations"
        end

        node[:sources][feed_name] = op
        @index_by_feed_seq[[feed_name, op.seq]] = node_index
      end

      def apply_feed_edges
        @feeds.each do |feed|
          previous_node = nil
          feed.operations.each do |op|
            node_index = @index_by_feed_seq[[feed.name, op.seq]]
            if previous_node && previous_node != node_index
              @edges[previous_node] << node_index
            end
            previous_node = node_index
          end
        end
      end

      def apply_constraint_edges
        @constraints.each do |constraint|
          earlier = @index_by_feed_seq.fetch([constraint[:after_feed], constraint[:after_seq]])
          later   = @index_by_feed_seq.fetch([constraint[:before_feed], constraint[:before_seq]])
          @edges[earlier] << later
        end
      rescue KeyError => error
        raise ReplayError, "constraint references an unknown operation: #{error.message}"
      end

      def nodes_for(queue)
        (0...@nodes.size).select { |index| @nodes[index][:queue] == queue }
      end

      def reject_cycles!
        visiting = Set.new
        visited = Set.new
        visit = lambda do |node|
          return if visited.include?(node)
          raise ReplayError, "cross-feed constraints form a cycle at seq=#{@nodes[node][:canonical].seq}" if visiting.include?(node)

          visiting.add(node)
          @edges[node].each { |downstream| visit.call(downstream) }
          visiting.delete(node)
          visited.add(node)
        end
        @nodes.each_index { |index| visit.call(index) }
      end

      def occupying_tickets(replay)
        gone = replay.expired_removed + replay.retrieved_tickets
        replay.records.map(&:ticket_id).reject { |ticket_id| gone.include?(ticket_id) }
      end

      def build_scenarios(queue)
        node_indices = nodes_for(queue)
        orders = topological_orders(node_indices)
        records = @records.select { |record| record.queue == queue }

        orders.each_with_index.with_object([]) do |(order, index), plays|
          replay = QueueReplay.new(queue: queue, records: records, operations: order)
          plays << Scenario.new(index: index, order: order, replay: replay)
        rescue ReplayError => error
          (@incompatible[queue] ||= []) << { order: order, reason: error.message }
        end
      end

      def compatible_scenarios(queue)
        plays = scenarios(queue)
        return plays unless plays.empty?

        reasons = incompatible_orders(queue).map { |entry| entry[:reason] }.uniq
        raise ReplayError, "no replay of #{queue.inspect} is compatible with the signed receipts: #{reasons.join('; ')}"
      end

      def scenario_count_capped?(queue)
        node_indices = nodes_for(queue)
        count_orders_up_to(node_indices, @max_scenarios) > @max_scenarios
      end

      # All topological orders of the induced subgraph, capped for safety.
      def topological_orders(node_indices)
        remaining = node_indices.to_set
        indegree = indegree_within(node_indices)
        results = []

        visit = lambda do |chosen|
          return if results.size >= @max_scenarios

          available = remaining.select { |node| indegree[node].zero? }
          if available.empty?
            results << chosen.map { |node| @nodes[node][:canonical] }
            return
          end

          available.sort_by { |node| node_key(node) }.each do |node|
            remaining.delete(node)
            @edges[node].each { |downstream| indegree[downstream] -= 1 if remaining.include?(downstream) }
            visit.call(chosen + [node])
            @edges[node].each { |downstream| indegree[downstream] += 1 if remaining.include?(downstream) }
            remaining.add(node)
            break if results.size >= @max_scenarios
          end
        end
        visit.call([])
        results
      end

      def count_orders_up_to(node_indices, cap)
        remaining = node_indices.to_set
        indegree = indegree_within(node_indices)
        count = 0
        count_visit = lambda do
          return if count > cap

          available = remaining.select { |node| indegree[node].zero? }
          if available.empty?
            count += 1
            return
          end

          available.each do |node|
            remaining.delete(node)
            @edges[node].each { |downstream| indegree[downstream] -= 1 if remaining.include?(downstream) }
            count_visit.call
            @edges[node].each { |downstream| indegree[downstream] += 1 if remaining.include?(downstream) }
            remaining.add(node)
            break if count > cap
          end
        end
        count_visit.call
        count
      end

      def indegree_within(node_indices)
        indegree = node_indices.each_with_object({}) { |node, acc| acc[node] = 0 }
        node_indices.each do |node|
          @edges[node].each do |downstream|
            indegree[downstream] += 1 if node_indices.include?(downstream)
          end
        end
        indegree
      end

      def node_key(node)
        op = @nodes[node][:canonical]
        [op.feed.to_s, op.seq, op.kind.to_s, op.ticket_id.to_s]
      end

      def undetermined_tickets(plays)
        outcomes = Hash.new { |hash, key| hash[key] = Set.new }
        plays.each do |scenario|
          replay = scenario.replay
          replay.records.each do |record|
            ticket_id = record.ticket_id
            if replay.expired_removed.include?(ticket_id)
              outcomes[ticket_id] << :expired_removed
            elsif replay.retrieved_tickets.include?(ticket_id)
              outcomes[ticket_id] << :retrieved
            else
              outcomes[ticket_id] << :occupying
            end
          end
        end
        outcomes.select { |_, observed| observed.size > 1 }.keys
      end

      def intersection(lists)
        lists.reduce(nil) do |acc, list|
          acc.nil? ? list.uniq : (acc & list)
        end || []
      end

      def summarize_snapshots(queue, snapshots, marker)
        occupancies = snapshots.map { |snapshot| snapshot[:occupancy] }.uniq
        physical = snapshots.map { |snapshot| snapshot[:physical].map { |entry| entry[:ticket_id] } }.uniq
        {
          queue: queue,
          certain: occupancies.size == 1,
          occupancy: occupancies.size == 1 ? occupancies.first : nil,
          possible_occupancies: occupancies,
          possible_physical_orders: physical,
          snapshots: snapshots
        }.merge(marker)
      end
    end
  end
end
