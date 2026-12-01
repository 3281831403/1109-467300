require "set"
require_relative "order_key"
require_relative "records"
require_relative "optimizer"

module Kiba
  module Ledger
    # Tracks how far one ledger has been read.  Rows are fed in the book's
    # original ascending work-order order (a work order may span several
    # pages), so seeing a key strictly greater than +key+ proves that every row
    # registered at +key+ has been collected.
    class BookFrontier
      def initialize
        @seen = Set.new
        @max_key = nil
        @eof = false
      end

      def observe(key)
        normalized = OrderKey.normalize(key)
        @seen.add(normalized)
        if @max_key.nil? || OrderKey.compare(normalized, @max_key) > 0
          @max_key = normalized
        end
      end

      def seen?(key)
        @seen.include?(OrderKey.normalize(key))
      end

      def past?(key)
        return true if @eof

        target = OrderKey.normalize(key)
        !@max_key.nil? && OrderKey.compare(@max_key, target) > 0
      end

      def eof!
        @eof = true
      end

      def eof?
        @eof
      end

      attr_reader :max_key
    end

    # Tiny union-find over [vehicle_key, work_order_key] nodes.  Correction
    # declarations are the only edges that merge adjacent work orders into one
    # mutually-influencing range.
    class DisjointSet
      def initialize
        @parents = {}
      end

      def add(node)
        @parents[node] ||= node
      end

      def find(node)
        add(node)
        root = node
        root = @parents[root] while @parents[root] != root
        while @parents[node] != node
          parent = @parents[node]
          @parents[node] = root
          node = parent
        end
        root
      end

      def union(left, right)
        left_root = find(left)
        right_root = find(right)
        @parents[right_root] = left_root if left_root != right_root
        left_root
      end

      def groups
        buckets = Hash.new { |hash, key| hash[key] = [] }
        @parents.each_key do |node|
          buckets[find(node)] << node
        end
        buckets.values
      end
    end

    # A closed-or-pending connected range of work orders.
    Group = Struct.new(:id, :vehicle_key, :orders, :node_keys,
                       :arrivals, :signatures, :sort_key, :results,
                       keyword_init: true)

    class Matcher
      attr_reader :adjacency_limit, :warnings, :results

      def initialize(adjacency_limit: 1)
        @adjacency_limit = adjacency_limit
        @warnings = []
        @arrival_frontier = BookFrontier.new
        @signature_frontier = BookFrontier.new
        @nodes = Hash.new { |hash, key| hash[key] = NodeBucket.new }
        @dsu = DisjointSet.new
        @arrival_positions = {}
        @signature_positions = {}
        @arrival_counter = 0
        @signature_counter = 0
        @closed = {}
        @emitted_group_ids = Set.new
        @results = []
        @finished = false
      end

      def add_arrival(row)
        arrival = coerce_arrival(row)
        position = @arrival_counter
        @arrival_counter += 1
        @arrival_positions[arrival.object_id] = position
        node = node_key(arrival.vehicle_key, arrival.order_key)
        @dsu.add(node)
        @nodes[node].arrivals << arrival
        @arrival_frontier.observe(arrival.order_key)
        arrival
      end

      def add_signature(row)
        signature = coerce_signature(row)
        position = @signature_counter
        @signature_counter += 1
        @signature_positions[signature.object_id] = position
        registered_node = node_key(signature.vehicle_key, signature.order_key)
        @dsu.add(registered_node)
        @nodes[registered_node].signatures << signature
        @signature_frontier.observe(signature.order_key)
        link_correction(signature, registered_node)
        signature
      end

      def mark_arrivals_finished
        @arrival_frontier.eof!
      end

      def mark_signatures_finished
        @signature_frontier.eof!
      end

      def finished?
        @finished
      end

      # Closes every range whose influence envelope is provably collected,
      # solves it, and releases closed groups in arrival original order.
      # Returns the MatchResult rows newly emitted by this call.
      def pump
        new_results = []
        groups = current_groups

        groups.each do |group|
          next if @closed.key?(group.id)

          if closable?(group)
            @closed[group.id] = solve_group(group)
          end
        end

        groups.sort_by(&:sort_key).each do |group|
          solved = @closed[group.id]
          break if solved.nil?

          next if @emitted_group_ids.include?(group.id)

          @emitted_group_ids.add(group.id)
          @results.concat(solved.results)
          new_results.concat(solved.results)
        end

        new_results
      end

      # Marks both books exhausted and flushes all remaining ranges.
      def finish
        @finished = true
        mark_arrivals_finished
        mark_signatures_finished
        pump
      end

      def each_result(&block)
        return enum_for(:each_result) unless block_given?

        @results.each { |result| yield result }
      end

      def all_results
        @results.dup
      end

      def unmatched_signatures
        emitted_signature_ids = @results.filter_map { |result| result.signature&.object_id }
        @nodes.values.flat_map(&:signatures).reject do |signature|
          emitted_signature_ids.include?(signature.object_id)
        end
      end

      # All connected ranges (adjacent claim-permission chains), ordered by the
      # original arrival position of their earliest arrival.
      def chains
        current_groups.sort_by(&:sort_key)
      end

      def group_for(work_order, vehicle: DEFAULT_VEHICLE)
        key = node_key(OrderKey.normalize(vehicle), OrderKey.normalize(work_order))
        current_groups.find { |group| group.node_keys.include?(key) }
      end

      # Answers a query about the early end of a chain.  When the range is still
      # open, the returned status names the adjacent work order(s) not yet
      # fully collected that keep influencing the queried order.
      def status_for(work_order, vehicle: DEFAULT_VEHICLE)
        vehicle_key = OrderKey.normalize(vehicle)
        order_key = OrderKey.normalize(work_order)
        group = group_for(order_key, vehicle: vehicle_key)
        group ||= find_group_by_order(order_key)

        if group.nil?
          return GroupStatus.new(
            work_order: order_key,
            vehicle_key: vehicle_key,
            state: :unknown,
            group_id: nil,
            group_work_orders: [],
            results: [],
            blockers: []
          )
        end

        emitted = @emitted_group_ids.include?(group.id)
        solved = @closed[group.id]
        blockers = emitted ? [] : build_blockers(group, order_key)

        GroupStatus.new(
          work_order: order_key,
          vehicle_key: group.vehicle_key,
          state: emitted ? :emitted : :pending,
          group_id: group.id,
          group_work_orders: group.orders,
          results: solved ? solved.results : [],
          blockers: blockers
        )
      end

      # Convenience lookup when the caller does not know the vehicle bucket:
      # returns the unique (or first ordered) chain containing the work order.
      def find_group_by_order(order_key)
        current_groups.find { |group| group.orders.any? { |order| OrderKey.equal?(order, order_key) } }
      end

      def blocking_influences(work_order, vehicle: DEFAULT_VEHICLE)
        status_for(work_order, vehicle: vehicle).blockers
      end

      # Human-readable explanation (Chinese) of why an early-end result is not
      # deliverable yet and which adjacent order is still affecting it.
      def explain(work_order, vehicle: DEFAULT_VEHICLE)
        status = status_for(work_order, vehicle: vehicle)
        return "工单 #{work_order} 不在任何已读关联范围中。" if status.state == :unknown
        return "工单 #{work_order} 所属范围 #{status.group_work_orders.inspect} 已配齐并交付。" if status.emitted?

        chain = status.group_work_orders.map { |order| order.to_s }.join("、")
        if status.blockers.empty?
          "工单 #{work_order} 所属相邻范围（#{chain}）已收齐，正在配对。"
        else
          mentions = status.blockers.map do |blocker|
            "相邻工单 #{blocker.work_order}（#{blocker.detail}）"
          end.join("；")
          "工单 #{work_order} 位于连续准领范围（#{chain}）的早端，配对暂不能交付：#{mentions} 仍在影响它。"
        end
      end

      private

      NodeBucket = Struct.new(:arrivals, :signatures) do
        def initialize
          super([], [])
        end
      end

      def coerce_arrival(row)
        return row if row.is_a?(Arrival)

        RecordCoercion.arrival(row)
      end

      def coerce_signature(row)
        return row if row.is_a?(Signature)

        RecordCoercion.signature(row)
      end

      def node_key(vehicle_key, order_key)
        [vehicle_key, order_key]
      end

      def link_correction(signature, registered_node)
        orders = signature.allowed_work_orders(@adjacency_limit)
        orders.each do |allowed_order|
          allowed_key = OrderKey.normalize(allowed_order)
          next if OrderKey.equal?(allowed_key, signature.order_key)

          if OrderKey.adjacent?(signature.order_key, allowed_key, limit: @adjacency_limit)
            target_node = node_key(signature.vehicle_key, allowed_key)
            @dsu.add(target_node)
            @nodes[target_node] # materialize the bucket so the node is known
            @dsu.union(registered_node, target_node)
          else
            @warnings << "签收 #{signature.id} 的更正目标 #{allowed_order} 超出原单号 " \
                         "#{signature.work_order} 最远差 #{@adjacency_limit} 号的关联范围，已按普通签收处理"
          end
        end
      end

      def current_groups
        @dsu.groups.map { |node_keys| build_group(node_keys) }.compact
      end

      def build_group(node_keys)
        vehicle_keys = node_keys.map(&:first).uniq
        return nil if vehicle_keys.size > 1

        vehicle_key = vehicle_keys.first
        orders = node_keys.map(&:last).uniq.sort { |left, right| OrderKey.compare(left, right) }
        arrivals = node_keys.flat_map { |node| @nodes[node].arrivals }
                            .sort_by { |arrival| @arrival_positions[arrival.object_id] || 0 }
        signatures = node_keys.flat_map { |node| @nodes[node].signatures }
                              .sort_by { |signature| @signature_positions[signature.object_id] || 0 }

        earliest_position = arrivals.map { |arrival| @arrival_positions[arrival.object_id] }.compact.min
        sort_key = if earliest_position
                     [0, earliest_position]
                   else
                     [1, orders.map(&:to_s).join("|")]
                   end

        Group.new(
          id: node_keys.sort.map { |node| "#{node.first}:#{node.last.inspect}" }.join(","),
          vehicle_key: vehicle_key,
          orders: orders,
          node_keys: node_keys,
          arrivals: arrivals,
          signatures: signatures,
          sort_key: sort_key,
          results: nil
        )
      end

      def closable?(group)
        arrival_ready = @arrival_frontier.past?(group.orders.max { |a, b| OrderKey.compare(a, b) })
        envelope = envelope_order(group.orders.max { |a, b| OrderKey.compare(a, b) })
        signature_ready = @signature_frontier.past?(envelope)
        arrival_ready && signature_ready
      end

      def envelope_order(max_order)
        stepped = OrderKey.next_key(max_order, @adjacency_limit)
        stepped || max_order
      end

      def solve_group(group)
        assignment = Optimizer.solve(group.arrivals, group.signatures,
                                     adjacency_limit: @adjacency_limit)
        results = group.arrivals.each_with_index.map do |arrival, index|
          signature_index = assignment.arrival_for[index]
          signature = signature_index.nil? ? nil : group.signatures[signature_index]
          MatchResult.new(
            arrival: arrival,
            signature: signature,
            group_id: group.id,
            group_work_orders: group.orders,
            position: index
          )
        end
        group.results = results
        group
      end

      def build_blockers(group, queried_order)
        blockers = []
        max_order = group.orders.max { |a, b| OrderKey.compare(a, b) }
        arrival_ready = @arrival_frontier.past?(max_order)
        envelope = envelope_order(max_order)
        signature_ready = @signature_frontier.past?(envelope)

        group.orders.each do |order|
          distance = OrderKey.distance(queried_order, order) || 0
          node = node_key(group.vehicle_key, order)
          bucket = @nodes[node]

          if !arrival_ready && OrderKey.compare(order, max_order) == 0
            blockers << PendingInfluence.new(
              work_order: order,
              vehicle_key: group.vehicle_key,
              distance_from_query: distance,
              reason: :arrival_range_not_confirmed,
              detail: "到货簿尚未越过工单号 #{order}（已见 #{bucket.arrivals.size} 张到货），该单可能仍跨页",
              arrival_count: bucket.arrivals.size,
              signature_count: bucket.signatures.size,
              collected: false
            )
          end

          if !signature_ready && OrderKey.compare(order, max_order) == 0
            blockers << PendingInfluence.new(
              work_order: order,
              vehicle_key: group.vehicle_key,
              distance_from_query: distance,
              reason: :signature_envelope_open,
              detail: "签收簿尚未越过 #{envelope} 号（当前止于 #{@signature_frontier.max_key.inspect}），" \
                      "不能排除相邻更正回连 #{group.orders.inspect}",
              arrival_count: bucket.arrivals.size,
              signature_count: bucket.signatures.size,
              collected: @signature_frontier.past?(order)
            )
          end
        end

        # Ensure every adjacent member of the chain is reported as a possible
        # influence even when the frontier only blocks at the far end.
        group.orders.each do |order|
          next if OrderKey.equal?(order, queried_order)
          next if blockers.any? { |blocker| OrderKey.equal?(blocker.work_order, order) }

          node = node_key(group.vehicle_key, order)
          bucket = @nodes[node]
          blockers << PendingInfluence.new(
            work_order: order,
            vehicle_key: group.vehicle_key,
            distance_from_query: OrderKey.distance(queried_order, order) || 0,
            reason: :adjacent_range_pending,
            detail: "相邻工单 #{order} 已接入同一准领链，范围尚未整体收齐",
            arrival_count: bucket.arrivals.size,
            signature_count: bucket.signatures.size,
            collected: arrival_ready && signature_ready
          )
        end

        blockers.sort_by(&:distance_from_query)
      end
    end

    # Drives the merge scan of two sequential books.  It never materialises a
    # whole book: only the current work-order level is drained and one head row
    # per stream is buffered, so unrelated later batches are not read early.
    class Driver
      def initialize(arrival_book, signature_book, matcher: nil, adjacency_limit: 1)
        @arrival_book = arrival_book
        @signature_book = signature_book
        @matcher = matcher || Matcher.new(adjacency_limit: adjacency_limit)
      end

      attr_reader :matcher

      def each
        return enum_for(:each) unless block_given?

        arrival_enum = coerced_enumerator(@arrival_book, :arrival)
        signature_enum = coerced_enumerator(@signature_book, :signature)
        arrival_head = peek(arrival_enum)
        signature_head = peek(signature_enum)

        until arrival_head.nil? && signature_head.nil?
          if arrival_head.nil?
            @matcher.mark_arrivals_finished
          elsif signature_head.nil?
            @matcher.mark_signatures_finished
          end

          if signature_head.nil? ||
             (arrival_head && OrderKey.compare(arrival_head.order_key, signature_head.order_key) <= 0)
            level = arrival_head.order_key
            while arrival_head && OrderKey.equal?(arrival_head.order_key, level)
              @matcher.add_arrival(arrival_enum.next)
              arrival_head = peek(arrival_enum)
            end
          else
            level = signature_head.order_key
            while signature_head && OrderKey.equal?(signature_head.order_key, level)
              @matcher.add_signature(signature_enum.next)
              signature_head = peek(signature_enum)
            end
          end

          @matcher.pump.each { |result| yield result }
        end

        @matcher.mark_arrivals_finished
        @matcher.mark_signatures_finished
        @matcher.finish.each { |result| yield result }
      end

      private

      def coerced_enumerator(book, kind)
        Enumerator.new do |yielder|
          book.each do |row|
            yielder << (kind == :arrival ? RecordCoercion.arrival(row) : RecordCoercion.signature(row))
          end
        end
      end

      def peek(enumerator)
        enumerator.peek
      rescue StopIteration
        nil
      end
    end

    # Final report of a complete two-book alignment run.
    class Report
      attr_reader :results, :matcher

      def initialize(results, matcher)
        @results = results
        @matcher = matcher
      end

      def pairs
        results.select(&:matched?)
      end

      def missing
        results.select(&:missing_signature?)
      end

      def unmatched_signatures
        matcher.unmatched_signatures
      end

      def to_h
        {
          results: results.map(&:to_h),
          pairs: pairs.map { |result| result.to_h },
          missing_signatures: missing.map { |result| result.to_h },
          unmatched_signatures: unmatched_signatures.map(&:to_h)
        }
      end
    end

    module_function

    # Runs the complete alignment of two ordered books and returns a Report.
    def match(arrival_book, signature_book, **options)
      matcher = Matcher.new(**options)
      driver = Driver.new(arrival_book, signature_book, matcher: matcher)
      results = []
      driver.each { |result| results << result }
      Report.new(results, matcher)
    end
  end
end
