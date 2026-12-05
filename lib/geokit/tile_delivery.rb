require 'geokit/longitude_interval'

module Geokit
  # Checks whether one or two receiving parties can issue out-bound survey
  # tiles for a catalogue of longitude spans.
  #
  # Rules implemented here:
  #
  # * every span is walked west to east and may cross the date line;
  # * an item's complete span must fit inside one issued box;
  # * box endpoints must be grid points approved by that receiver;
  # * no issued box may touch a forbidden longitude span, even when the box
  #   holds no item there;
  # * full-longitude, arc and single-meridian inputs stay distinct;
  # * a common item is issued to every receiver with the same real pair of
  #   bounds, never re-interpreted per receiver;
  # * a physical box issued to both parties is listed once on the transport
  #   manifest, while a box issued to one party is listed once as usual;
  # * the total limit is the sum of widths of the physical boxes actually
  #   shipped; each party still checks its own boxes against its own quota;
  # * plans rank by fewest physical boxes, then least total width, then the
  #   receivers' approved grid order.
  #
  # == Example
  #
  #   receipt = Geokit::TileDelivery.plan(
  #     :items => [
  #       { :id => 'U', :west => 170, :east => -170, :shared => true },
  #       { :id => 'V', :west => -20, :east => 20, :receiver => :a },
  #       { :id => 'W', :west => 95, :east => 105, :receiver => :b }
  #     ],
  #     :receivers => [
  #       { :id => :a, :grid => [-150, -30, 30, 90, 150],
  #         :forbidden => [[-80, -60]], :quota => 120, :max_boxes => 2 },
  #       { :id => :b, :grid => [-150, -30, 30, 90, 120, 150],
  #         :forbidden => [[45, 55]], :quota => 120, :max_boxes => 2 }
  #     ],
  #     :total_quota => 240
  #   )
  #
  # == Item markers
  #
  #   { :west => 170, :east => -170 }          # an eastward arc
  #   { :point => 150 }                        # exactly one meridian
  #   { :full => true }                        # the whole longitude circle
  #   { :interval => Geokit::LongitudeInterval.point(150) }
  #
  # +:receiver+ / +:receivers+ names the parties that must receive a private
  # item.  +:shared+ (or +:common+) marks an item every receiver must get
  # with the same real box.  +:shared_group+ labels related common items but
  # does not force different groups onto one box.
  #
  # A plain +Geokit::Bounds+ is accepted as an arc; its west and east
  # longitudes are read literally so a date-line-crossing bounds keeps its
  # original direction.
  class TileDelivery
    EPSILON = LongitudeInterval::EPSILON

    class Box
      attr_reader :west, :east, :kind

      def self.arc(west, east)
        new(west: LongitudeInterval.normalize_longitude(west),
            east: LongitudeInterval.normalize_longitude(east),
            kind: :arc)
      end

      def self.point(longitude)
        longitude = LongitudeInterval.normalize_longitude(longitude)
        new(west: longitude, east: longitude, kind: :point)
      end

      def self.full
        new(west: nil, east: nil, kind: :full)
      end

      def initialize(west:, east:, kind: :arc)
        @west = west
        @east = east
        @kind = kind
        freeze
      end

      def interval
        case kind
        when :full then LongitudeInterval.full
        when :point then LongitudeInterval.point(west)
        else LongitudeInterval.arc(west, east)
        end
      end

      def width
        interval.width
      end

      def full?
        kind == :full
      end

      def point?
        kind == :point
      end

      def covers?(item)
        interval.cover?(item.interval)
      end

      def key
        case kind
        when :full then [:full]
        when :point then [:point, rounded(west)]
        else [:arc, rounded(west), rounded(east)]
        end
      end

      def ==(other)
        other.is_a?(Box) && key == other.key
      end
      alias eql? ==

      def hash
        key.hash
      end

      def endpoints
        full? ? [] : [west, east]
      end

      def to_a
        return [] if full?
        point? ? [west] : [west, east]
      end

      def to_h
        if full?
          { kind: :full, width: width }
        else
          { kind: kind, west: west, east: east, width: width }
        end
      end

      def to_s
        full? ? "full longitude box (width #{width})" : "#{west} east to #{east} (width #{width})"
      end

      private

      def rounded(value)
        value.nil? ? nil : value.round(9)
      end
    end

    class Item
      attr_reader :id, :interval, :source, :shared_group

      def initialize(id:, interval:, source: nil, shared: false, shared_group: nil,
                     receivers: nil)
        @id = id
        @interval = interval
        @source = source
        @shared_group = shared_group
        @receivers = receivers && Array(receivers).flatten.map(&:to_sym)
        @shared = !!(shared || !shared_group.nil? ||
                     (@receivers && @receivers.uniq.size > 1))
        freeze
      end

      def shared?
        @shared
      end
      alias common? shared?

      def receiver_ids
        @receivers
      end

      def to_h
        {
          id: id,
          interval: interval.to_h,
          source: source,
          shared: shared?,
          shared_group: shared_group,
          receivers: receiver_ids
        }
      end
    end

    class Receiver
      attr_reader :id, :grid, :forbidden, :quota, :max_boxes, :box_order

      def initialize(id:, grid:, forbidden:, quota:, max_boxes:, box_order: nil,
                     full_only: false)
        @id = id.to_sym
        @grid = grid.map { |point| LongitudeInterval.normalize_longitude(point) }
        @forbidden = forbidden.map { |band| LongitudeInterval.from(band) }
        @quota = quota.nil? ? nil : quota.to_f
        @max_boxes = (max_boxes || 2).to_i
        @box_order = box_order && Array(box_order)
        @full_only = full_only
        @grid_ranks = {}
        @grid.each_with_index { |point, index| @grid_ranks[point.round(9)] ||= index }
        freeze
      end

      def legal_box?(box)
        return forbidden.empty? if box.full?
        return false if full_only? && !box.full?
        grid_has?(box.west) &&
          grid_has?(box.east) &&
          forbidden.none? { |band| box.interval.intersect?(band) }
      end

      def full_only?
        @full_only
      end

      def grid_has?(longitude)
        @grid_ranks.key?(longitude.round(9))
      end

      def grid_rank(longitude)
        @grid_ranks[longitude.round(9)] || grid.size
      end

      def order_rank(longitude)
        return grid_rank(longitude) unless box_order && !box_order.empty?
        index = box_order.index do |point|
          point.respond_to?(:west) ? LongitudeInterval.longitude_equal?(point.west, longitude) :
            LongitudeInterval.longitude_equal?(point, longitude)
        end
        index || box_order.size
      end

      def to_h
        {
          id: id,
          grid: grid,
          forbidden: forbidden.map(&:to_h),
          quota: quota,
          max_boxes: max_boxes,
          box_order: box_order
        }
      end
    end

    Assignment = Struct.new(:policy_id, :box, :item_ids, :source, :width, :shared,
                            keyword_init: true) do
      def policy
        policy_id
      end

      def quota_used
        width
      end

      def to_h
        {
          policy: policy_id,
          box: box.to_h,
          items: item_ids,
          source: source,
          width: width,
          shared: shared
        }
      end
    end

    TransportBox = Struct.new(:box, :policies, :item_ids, :shared, :issued, keyword_init: true) do
      def width
        box.width
      end

      def items_for(policy_id)
        (issued || {})[policy_id.to_sym] || []
      end

      def to_h
        {
          box: box.to_h,
          policies: policies,
          items: item_ids,
          issued: (issued || {}).transform_keys(&:to_sym),
          shared: shared,
          width: width
        }
      end
    end

    class Receipt
      attr_reader :policies, :items, :assignments, :transport, :boxes,
                  :quota_used, :total_width, :failures, :reused_boxes, :input,
                  :total_quota

      def initialize(policies:, items:, assignments:, transport:, quota_used:,
                     failures: [], reused_boxes: [], input: nil, total_quota: nil)
        @policies = policies
        @items = items
        @assignments = assignments
        @transport = transport
        @boxes = transport.map(&:box)
        @quota_used = quota_used
        @total_width = transport.sum(&:width)
        @failures = failures
        @reused_boxes = reused_boxes
        @input = input
        @total_quota = total_quota
        freeze
      end

      def feasible?
        failures.empty?
      end
      alias valid? feasible?

      def policy_ids
        policies.map(&:id)
      end

      def id
        policy_ids.length == 1 ? policy_ids.first : policy_ids
      end

      def box_count
        transport.size
      end

      def transport_boxes
        boxes
      end

      def assignments_for(policy_id)
        policy_id = policy_id.to_sym
        assignments.select { |assignment| assignment.policy_id == policy_id }
      end
      alias for_policy assignments_for

      def box_for(policy_id, item_id)
        assignment = assignments.find do |candidate|
          candidate.policy_id == policy_id.to_sym && candidate.item_ids.include?(item_id)
        end
        assignment && assignment.box
      end

      def item_ids
        assignments.flat_map(&:item_ids).uniq
      end

      def issues_box_for?(policy_id, box)
        assignments_for(policy_id).any? { |assignment| assignment.box == box }
      end

      def reused_for?(box)
        reused_boxes.any? { |entry| entry[:box] == box }
      end

      def quota
        quota_used
      end

      def within_total_quota?
        total_quota.nil? || total_width <= total_quota + EPSILON
      end

      def to_h
        {
          feasible: feasible?,
          policies: policies.map(&:to_h),
          items: items.map(&:to_h),
          boxes: transport.map(&:to_h),
          assignments: assignments.map(&:to_h),
          quota_used: quota_used,
          total_width: total_width,
          total_quota: total_quota,
          reused_boxes: reused_boxes.map do |entry|
            { box: entry[:box].to_h, policies: entry[:policies], items: entry[:item_ids] }
          end,
          failures: failures
        }
      end

      # Re-runs the order from its captured input.  An old work order keeps
      # working even after a later order changes grids, forbidden spans or
      # quotas.
      def reverify
        TileDelivery.plan(input)
      end
      alias recompute reverify

      # Adds items to this receipt.  Already signed boxes stay signed; new
      # items are first placed into boxes that can still carry them, and only
      # then into fresh boxes within each receiver's quota.
      def replan(options = {})
        TileDelivery.replan(self, options)
      end
      alias supplement replan
    end

    Candidate = Struct.new(:box, :mask, :width, :order_key, keyword_init: true)

    class << self
      def plan(options = {})
        Planner.new(options).plan
      end
      alias verify plan
      alias check plan
      alias receipt plan

      def plan_pair(receivers, items, options = {})
        plan(options.merge(receivers: receivers, items: items))
      end

      def replan(previous, options = {})
        base = previous.input || {}
        old_items = Array(base[:items] || base[:item] || base[:deliveries])
        new_items = Array(options[:items] || options[:item] || options[:deliveries])
        merged = base.merge(options).merge(items: old_items + new_items,
                                           previous: previous,
                                           previous_pinned: true)
        plan(merged)
      end

      def item(value, options = {})
        return value if value.is_a?(Item)

        if value.is_a?(Hash)
          options = value.merge(options)
          value = options[:id]
        end

        interval =
          if options.key?(:interval)
            LongitudeInterval.from(options[:interval])
          elsif options.key?(:west) || options.key?(:east)
            LongitudeInterval.arc(options[:west], options[:east])
          elsif options.key?(:point)
            LongitudeInterval.point(options[:point])
          elsif options.key?(:full)
            LongitudeInterval.full
          else
            LongitudeInterval.from(value)
          end

        receivers = options[:receivers] || options[:receiver_ids] ||
                    (options[:receiver] && [options[:receiver]])
        shared = options.fetch(:shared, options.fetch(:common, false))
        Item.new(
          id: options[:id] || value,
          interval: interval,
          source: options[:source],
          shared: shared,
          shared_group: options[:shared_group] || options[:group],
          receivers: receivers
        )
      end

      def receiver(value, options = {})
        return value if value.is_a?(Receiver)
        options = value.merge(options) if value.is_a?(Hash)
        Receiver.new(
          id: options[:id] || options[:policy_id] || :receiver,
          grid: options[:grid] || options[:grid_points] || [],
          forbidden: options[:forbidden] || options[:forbidden_arcs] || [],
          quota: options.key?(:quota) ? options[:quota] : options[:width_limit],
          max_boxes: options[:max_boxes] || options[:boxes] || 2,
          box_order: options[:box_order] || options[:approved_order],
          full_only: options.fetch(:full_only, false)
        )
      end

      def box(value)
        case value
        when Box then value
        when Array
          unless value.size == 2
            raise ArgumentError, 'a box needs a west and east longitude'
          end
          LongitudeInterval.longitude_equal?(value[0], value[1]) ?
            Box.point(value[0]) : Box.arc(value[0], value[1])
        when Hash
          if value[:full] || value['full']
            Box.full
          elsif value.key?(:point) || value.key?('point')
            Box.point(value[:point] || value['point'])
          else
            west = value[:west] || value['west']
            east = value[:east] || value['east']
            LongitudeInterval.longitude_equal?(west, east) ?
              Box.point(west) : Box.arc(west, east)
          end
        else
          raise ArgumentError, "#{value.inspect} cannot be read as a delivery box"
        end
      end
    end

    class Planner
      # Ruby integers are arbitrary precision, so a catalogue larger than 64
      # items still uses one coverage mask per candidate.
      Option = Struct.new(:boxes, :mapping, :width, :order_key, :mask, keyword_init: true)
      CommonSet = Struct.new(:boxes, :mapping, :width, :order_key, keyword_init: true)

      def initialize(options)
        @options = options
        @receivers = normalize_receivers(options)
        @items = normalize_items(options)
        @total_quota = fetch_total_quota(options)
        @previous = options[:previous]
        @pinned = previous_assignments
        @candidate_cache = {}
        validate!
      end

      def plan
        return plan_pinned if @pinned.any?
        @receivers.size == 1 ? plan_single : plan_pair
      end

      private

      def normalize_receivers(options)
        raw = options[:receivers] || options[:receiver] || options[:policies] || options[:policy]
        raw = [options] if raw.nil? && options[:grid]
        raise ArgumentError, 'receivers are required' if raw.nil?
        Array(raw).map { |entry| TileDelivery.receiver(entry) }
      end

      def normalize_items(options)
        raw = options[:items] || options[:item] || options[:deliveries] || options[:catalogue]
        raise ArgumentError, 'items are required' if raw.nil?
        Array(raw).map { |entry| TileDelivery.item(entry) }
      end

      def fetch_total_quota(options)
        value = options[:total_quota] || options[:total_limit] || options[:combined_quota]
        value && value.to_f
      end

      def validate!
        raise ArgumentError, 'one or two receivers are supported' if @receivers.size > 2
        if @receivers.map(&:id).uniq.size != @receivers.size
          raise ArgumentError, 'receiver ids must be unique'
        end

        @receivers.each do |receiver|
          unless [1, 2].include?(receiver.max_boxes)
            raise ArgumentError, "receiver #{receiver.id} needs max_boxes 1 or 2"
          end
          if receiver.quota && receiver.quota < 0
            raise ArgumentError, "receiver #{receiver.id} has a negative quota"
          end
          next if receiver.grid.size >= 2
          if @items.any? { |item| item.interval.full? }
            next
          end
          raise ArgumentError, "receiver #{receiver.id} needs at least two grid points"
        end

        @items.each do |item|
          if !item.shared? && item.receiver_ids.nil? && @receivers.size > 1
            raise ArgumentError,
                  "item #{item.id} needs :receiver, :receivers, or :shared when two receivers are present"
          end
          unknown = Array(item.receiver_ids) - @receivers.map(&:id)
          unless unknown.empty?
            raise ArgumentError, "item #{item.id} names unknown receiver(s) #{unknown.inspect}"
          end
        end

        @items.select(&:shared?).group_by(&:shared_group).each do |group, members|
          next if group.nil?
          next if members.map(&:interval).uniq.size == 1
          raise ArgumentError, "shared group #{group.inspect} mixes different real longitudes"
        end

        return unless @total_quota && @total_quota < 0
        raise ArgumentError, 'total quota cannot be negative'
      end

      def delivered_to?(item, receiver)
        item.receiver_ids.nil? ? true : item.receiver_ids.include?(receiver.id)
      end

      def item_index(item)
        @items.index(item)
      end

      def mask_for(items)
        items.reduce(0) do |mask, item|
          index = item_index(item)
          index ? mask | (1 << index) : mask
        end
      end

      def mask_without(mask, other)
        mask & ~other
      end

      def bit(mask, index)
        (mask & (1 << index)) != 0
      end

      def items_at(mask)
        @items.each_with_index.select { |_item, index| bit(mask, index) }.map(&:first)
      end

      def plan_single
        receiver = @receivers.first
        needed = mask_for(@items)
        candidates = candidates_for(receiver, needed)
        options = cover_options(candidates, needed, receiver.max_boxes, receiver)
        if options.empty?
          return empty_receipt([uncoverable_failure(receiver, needed, candidates)])
        end

        ranked = options.sort_by { |option| ranking_key(option.boxes, option.order_key, receiver) }
        allowed = ranked.reject { |option| over_quota?(receiver, option.width) }
        allowed = allowed.reject { |option| total_over?(option.width) }

        if allowed.empty?
          cheapest = ranked.min_by(&:width)
          failures = []
          failures << quota_failure(receiver, cheapest.width) if over_quota?(receiver, cheapest.width)
          failures << total_quota_failure(cheapest.width) if total_over?(cheapest.width)
          return empty_receipt(failures)
        end

        choice = allowed.min_by { |option| ranking_key(option.boxes, option.order_key, receiver) }

        assignments = assignments_for_single(receiver, choice, @items)
        transport = transport_from(assignments)
        Receipt.new(
          policies: @receivers,
          items: @items,
          assignments: assignments,
          transport: transport,
          quota_used: {receiver.id => choice.width},
          total_quota: @total_quota,
          input: @options
        )
      end

      def plan_pair
        one, two = @receivers
        common_items = @items.select(&:shared?)
        private_one = @items.select { |item| !item.shared? && delivered_to?(item, one) }
        private_two = @items.select { |item| !item.shared? && delivered_to?(item, two) }
        common_mask = mask_for(common_items)

        common_sets =
          if common_items.empty?
            [CommonSet.new(boxes: [], mapping: {}, width: 0.0, order_key: [])]
          else
            common_sets_for(one, two, common_items, common_mask)
          end

        if common_items.any? && common_sets.empty?
          return empty_receipt([common_failure(one, two, common_items)])
        end

        best = nil
        common_sets.each do |common_set|
          next if common_set.boxes.size > one.max_boxes ||
                  common_set.boxes.size > two.max_boxes
          if over_quota?(one, common_set.width) || over_quota?(two, common_set.width)
            next
          end

          option_one = options_for_private(one, private_one, common_set)
          option_two = options_for_private(two, private_two, common_set)
          next if option_one.nil? || option_two.nil?

          option_one.each do |one_option|
            option_two.each do |two_option|
              boxes = unique_boxes(common_set.boxes + one_option.boxes + two_option.boxes)
              boxes_one = boxes_for_receiver(one, common_set, one_option)
              boxes_two = boxes_for_receiver(two, common_set, two_option)
              next if boxes_one.size > one.max_boxes ||
                      boxes_two.size > two.max_boxes
              quota_one = boxes_one.sum(&:width)
              quota_two = boxes_two.sum(&:width)
              next if over_quota?(one, quota_one) || over_quota?(two, quota_two)
              next if total_over?(boxes.sum(&:width))

              order_key = approved_order_key(boxes, one, two)
              key = [
                boxes.size,
                boxes.sum(&:width),
                order_key,
                quota_one + quota_two,
                one_option.order_key,
                two_option.order_key
              ]
              candidate = {
                common_set: common_set,
                option_one: one_option,
                option_two: two_option,
                boxes: boxes,
                quota_one: quota_one,
                quota_two: quota_two,
                order_key: order_key,
                key: key
              }
              best = candidate if best.nil? || (key <=> best[:key]) < 0
            end
          end
        end

        unless best
          return empty_receipt([common_failure(one, two, common_items) ||
                                'no legal pair of delivery sets fits both receivers'])
        end

        assignments = pair_assignments(one, two, best, common_items)
        transport = transport_from(assignments)
        Receipt.new(
          policies: @receivers,
          items: @items,
          assignments: assignments,
          transport: transport,
          quota_used: {one.id => best[:quota_one], two.id => best[:quota_two]},
          total_quota: @total_quota,
          input: @options
        )
      end

      # Boxes legal for both receivers, using the intersection of their
      # approved grid points.  Forbidden spans are checked on each real box,
      # never on the union of two boxes.
      def common_sets_for(one, two, items, needed_mask)
        points = one.grid.select do |point|
          two.grid.any? { |candidate| LongitudeInterval.longitude_equal?(candidate, point) }
        end
        candidates = candidate_boxes(points, one, needed_mask).select do |candidate|
          box_items = items.select { |item| candidate.box.covers?(item) }
          two.legal_box?(candidate.box) && !box_items.empty?
        end
        if items.any? { |item| item.interval.full? } &&
           one.forbidden.empty? && two.forbidden.empty?
          full = Candidate.new(box: Box.full, mask: needed_mask,
                               width: 360.0, order_key: [one.grid.size, one.grid.size])
          candidates << full
        end

        candidates = dedupe_candidates(candidates)
        cover_options(candidates, needed_mask, 2, one).map do |option|
          CommonSet.new(boxes: option.boxes, mapping: option.mapping,
                        width: option.width, order_key: option.order_key)
        end
      end

      def options_for_private(receiver, items, common_set)
        return [Option.new(boxes: [], mapping: {}, width: 0.0, order_key: [], mask: 0)] if items.empty?

        needed = mask_for(items)
        shared_relief = 0
        items.each do |item|
          shared_relief |= 1 << item_index(item) if common_set.boxes.any? { |box| box.covers?(item) }
        end
        remaining = mask_without(needed, shared_relief)
        return [Option.new(boxes: [], mapping: {}, width: 0.0, order_key: [], mask: shared_relief)] if remaining == 0

        candidates = candidates_for(receiver, remaining)
        common_set.boxes.each do |box|
          next unless receiver.legal_box?(box)
          next unless items.any? { |item| box.covers?(item) }
          candidates << candidate_for(box, receiver)
        end
        candidates = dedupe_candidates(candidates)

        cover_options(candidates, remaining, receiver.max_boxes, receiver).select do |option|
          boxes = boxes_for_receiver(receiver, common_set, option)
          boxes.size <= receiver.max_boxes
        end
      end

      def boxes_for_receiver(_receiver, common_set, option)
        unique_boxes(common_set.boxes + option.boxes)
      end

      # Candidate boxes generated from a point set.  For a fixed west point,
      # an item becomes covered exactly when the box's eastward offset reaches
      # the item's end offset, so coverage is monotone as east moves east.
      # Walking east in offset order lets us build every mask incrementally.
      def candidate_boxes(points, receiver, needed_mask)
        candidates = []
        points.each do |west|
          entries = []
          @items.each_with_index do |item, index|
            next if item.interval.full?
            start = LongitudeInterval.eastward_width(west, item.interval.west)
            start = 0.0 if start >= 360 - EPSILON
            finish = start + item.interval.width
            # An item that straddles this box's west meridian cannot be
            # contained by any non-full box starting here.
            next if finish >= 360 - EPSILON
            entries << [finish, index]
          end
          entries.sort_by!(&:first)

          cursor = 0
          mask = 0
          ordered = points.sort_by { |east| LongitudeInterval.eastward_width(west, east) }
          ordered.each do |east|
            offset = LongitudeInterval.eastward_width(west, east)
            while cursor < entries.size && entries[cursor][0] <= offset + EPSILON
              mask |= 1 << entries[cursor][1]
              cursor += 1
            end
            next if mask == 0
            box = LongitudeInterval.longitude_equal?(west, east) ?
              Box.point(west) : Box.arc(west, east)
            next unless receiver.legal_box?(box)
            next if (mask & needed_mask) == 0
            candidates << candidate_for(box, receiver, mask)
          end
        end
        candidates
      end

      def dedupe_candidates(candidates)
        best = {}
        candidates.each do |candidate|
          key = [candidate.mask, candidate.width.round(9)]
          existing = best[key]
          if existing.nil? || (candidate.order_key <=> existing.order_key) < 0
            best[key] = candidate
          end
        end
        best.values
      end

      def candidate_for(box, receiver, known_mask = nil)
        key = [receiver.id, box.key]
        if known_mask.nil?
          cached = @candidate_cache[key]
          return cached if cached
        end

        mask = known_mask || @items.each_with_index.reduce(0) do |memo, (item, index)|
          box.covers?(item) ? memo | (1 << index) : memo
        end
        order_key =
          if box.full?
            [receiver.grid.size, receiver.grid.size]
          else
            [receiver.order_rank(box.west), receiver.order_rank(box.east)]
          end
        @candidate_cache[key] =
          Candidate.new(box: box, mask: mask, width: box.width, order_key: order_key)
      end

      def candidates_for(receiver, needed_mask)
        candidates = candidate_boxes(receiver.grid, receiver, needed_mask)
        if receiver.forbidden.empty? && @items.any? { |item| item.interval.full? }
          full = candidate_for(Box.full, receiver)
          candidates << full if (full.mask & needed_mask) != 0
        end
        dedupe_candidates(candidates)
      end

      # Exact cover of +needed+ with at most +capacity+ boxes.  Returns
      # options carrying the chosen boxes, the item-to-box mapping, total
      # width and approved-order key.  The search is bounded by capacity
      # (1 or 2), so even a long item catalogue is handled without scanning
      # every pair of boxes.
      def cover_options(candidates, needed, capacity, receiver)
        return [Option.new(boxes: [], mapping: {}, width: 0.0, order_key: [], mask: 0)] if needed == 0
        return [] if capacity <= 0

        by_mask = prune_candidates(candidates)
        by_bit = Hash.new { |hash, key| hash[key] = [] }
        by_mask.each do |candidate|
          bits = candidate.mask & needed
          index = 0
          while bits != 0
            by_bit[index] << candidate if (bits & 1) != 0
            bits >>= 1
            index += 1
          end
        end

        results = []
        search_cover(by_bit, needed, capacity, [], {}, results)
        results
          .select { |option| option.boxes.size <= capacity }
          .map do |option|
            Option.new(
              boxes: option.boxes,
              mapping: option.mapping,
              width: option.boxes.sum(&:width),
              order_key: option.boxes.map { |box| order_key_for(box, receiver) },
              mask: option.mask
            )
          end
          .uniq { |option| option.boxes.map(&:key).sort }
          .sort_by { |option| [option.boxes.size, option.width, option.order_key] }
      end

      # Keep only the cheapest approved box for each distinct coverage mask.
      # Boxes with different masks are all retained so width and approved
      # order remain the deciding tie-breakers.
      def prune_candidates(candidates)
        by_mask = {}
        candidates.each do |candidate|
          existing = by_mask[candidate.mask]
          by_mask[candidate.mask] = candidate if existing.nil? || cheaper(candidate, existing)
        end
        by_mask.values.sort_by { |candidate| [candidate.width, candidate.order_key] }
      end

      def cheaper(candidate, existing)
        return true if candidate.width < existing.width - EPSILON
        return false if candidate.width > existing.width + EPSILON
        (candidate.order_key <=> existing.order_key) <= 0
      end

      def search_cover(by_bit, needed, capacity, chosen, mapping, results)
        if needed == 0
          results << Option.new(
            boxes: chosen.map(&:box),
            mapping: mapping.dup,
            width: chosen.sum(&:width),
            order_key: [],
            mask: 0
          )
          return
        end
        return if chosen.size >= capacity

        index = lowest_bit(needed)
        by_bit[index].each do |candidate|
          next if chosen.include?(candidate)
          missing = mask_without(needed, candidate.mask)
          new_mapping = mapping.dup
          new_mapping[index] = candidate.box
          search_cover(by_bit, missing, capacity, chosen + [candidate],
                       new_mapping, results)
        end
      end

      def lowest_bit(mask)
        index = 0
        while index < @items.size
          return index if bit(mask, index)
          index += 1
        end
        nil
      end

      def order_key_for(box, receiver)
        if box.full?
          [receiver.grid.size, receiver.grid.size]
        else
          [receiver.order_rank(box.west), receiver.order_rank(box.east)]
        end
      end

      def unique_boxes(boxes)
        boxes.uniq(&:key)
      end

      def ranking_key(boxes, order_key, receiver)
        [
          boxes.size,
          boxes.sum(&:width),
          order_key.map { |entry| entry || [receiver.grid.size, receiver.grid.size] }
        ]
      end

      def approved_order_key(boxes, one, two)
        boxes.map do |box|
          if box.full?
            [one.grid.size, one.grid.size, two.grid.size, two.grid.size]
          else
            [
              one.order_rank(box.west), one.order_rank(box.east),
              two.order_rank(box.west), two.order_rank(box.east)
            ]
          end
        end
      end

      def over_quota?(receiver, width)
        receiver.quota && width > receiver.quota + EPSILON
      end

      def total_over?(width)
        @total_quota && width > @total_quota + EPSILON
      end

      def quota_failure(receiver, width)
        "#{receiver.id} needs width #{width} but its quota is #{receiver.quota}"
      end

      def total_quota_failure(width)
        "the transport needs width #{width} but the total quota is #{@total_quota}"
      end

      def common_failure(one, two, items)
        return nil if items.empty?
        "no common box with endpoints in both #{one.id}'s and #{two.id}'s grids " \
          'covers every shared item without touching a forbidden span'
      end

      def uncoverable_failure(receiver, needed, _candidates)
        details = items_at(needed).map { |item| "#{item.id} (#{item.interval})" }
        "#{receiver.id} has no legal set of boxes covering #{details.join(', ')}"
      end

      def assignments_for_single(receiver, option, items)
        boxes = option.boxes
        assignment_map = map_items_to_boxes(items, boxes, option.mapping)
        rows = boxes.filter_map do |box|
          assigned = items.select do |item|
            assignment_map[item_index(item)] == box && box.covers?(item)
          end
          next if assigned.empty?
          Assignment.new(
            policy_id: receiver.id,
            box: box,
            item_ids: assigned.map(&:id),
            source: assigned.map(&:source).compact,
            width: box.width,
            shared: false
          )
        end
        rows
      end

      def pair_assignments(one, two, best, common_items)
        rows = []
        common = best[:common_set]
        common_mapping = map_items_to_boxes(common_items, common.boxes, common.mapping)
        common.boxes.each do |box|
          covered = common_items.select do |item|
            common_mapping[item_index(item)] == box && box.covers?(item)
          end
          next if covered.empty?
          [one.id, two.id].each do |policy_id|
            rows << Assignment.new(
              policy_id: policy_id,
              box: box,
              item_ids: covered.map(&:id),
              source: covered.map(&:source).compact,
              width: box.width,
              shared: true
            )
          end
        end

        [
          [one, best[:option_one], @items.select { |item| !item.shared? && delivered_to?(item, one) }],
          [two, best[:option_two], @items.select { |item| !item.shared? && delivered_to?(item, two) }]
        ].each do |receiver, option, items|
          # Private items already located inside a shared box ride that box;
          # they must appear on the receiver's own receipt under the same
          # physical box.
          relieved, remaining_items = items.partition do |item|
            common.boxes.any? { |candidate| candidate.covers?(item) }
          end
          relieved.each do |item|
            box = common.boxes.find { |candidate| candidate.covers?(item) }
            rows << Assignment.new(
              policy_id: receiver.id,
              box: box,
              item_ids: [item.id],
              source: [item.source].compact,
              width: 0.0,
              shared: false
            )
          end

          mapping = map_items_to_boxes(remaining_items, option.boxes, option.mapping)
          option.boxes.each do |box|
            covered = remaining_items.select do |item|
              mapping[item_index(item)] == box && box.covers?(item)
            end
            next if covered.empty?
            rows << Assignment.new(
              policy_id: receiver.id,
              box: box,
              item_ids: covered.map(&:id),
              source: covered.map(&:source).compact,
              width: box.width,
              shared: false
            )
          end
        end
        rows
      end

      def map_items_to_boxes(items, boxes, mapping)
        map = {}
        items.each do |item|
          index = item_index(item)
          next unless index
          if mapping && mapping[index] && boxes.include?(mapping[index])
            map[index] = mapping[index]
          else
            map[index] = boxes.find { |box| box.covers?(item) }
          end
        end
        map
      end

      def transport_from(assignments)
        boxes = assignments.map(&:box).uniq(&:key)
        boxes.map do |box|
          rows = assignments.select { |assignment| assignment.box == box }
          policies = rows.map(&:policy_id).uniq
          issued = rows.each_with_object({}) do |row, memo|
            memo[row.policy_id] = ((memo[row.policy_id] || []) + row.item_ids).uniq
          end
          TransportBox.new(
            box: box,
            policies: policies,
            item_ids: issued.values.flatten.uniq,
            issued: issued,
            shared: policies.size > 1
          )
        end
      end

      # Boxes already signed by both parties may be reused by a supplemental
      # order; report exactly which signed boxes still have room.
      def reused_entries(transport, previous_boxes = [])
        transport.select do |entry|
          previous_boxes.any? { |box| box == entry.box }
        end.map do |entry|
          {box: entry.box, policies: entry.policies, item_ids: entry.item_ids}
        end
      end

      def empty_receipt(failures)
        Receipt.new(
          policies: @receivers,
          items: @items,
          assignments: [],
          transport: [],
          quota_used: @receivers.each_with_object({}) { |receiver, memo| memo[receiver.id] = 0.0 },
          failures: failures.compact,
          total_quota: @total_quota,
          input: @options
        )
      end

      # ---- supplemental orders -------------------------------------------

      def previous_assignments
        return [] unless @previous
        @previous.assignments.map do |assignment|
          {
            policy_id: assignment.policy_id,
            box: assignment.box,
            item_ids: assignment.item_ids,
            source: assignment.source,
            width: assignment.width,
            shared: assignment.shared
          }
        end
      end

      def plan_pinned
        raise ArgumentError, 'pinned orders need the previous items in :items' if @items.empty?

        old_ids = @pinned.flat_map { |row| row[:item_ids] }.uniq
        new_items = @items.reject { |item| old_ids.include?(item.id) }

        rows = @pinned.map do |row|
          Assignment.new(
            policy_id: row[:policy_id],
            box: row[:box],
            item_ids: row[:item_ids],
            source: row[:source],
            width: row[:width],
            shared: row[:shared]
          )
        end

        unresolved = []
        new_items.each do |item|
          placements = reuse_placements(item, rows)
          if placements.empty?
            unresolved << item
          else
            placement = placements.min_by { |candidate| candidate[:key] }
            rows.concat(placement[:assignments])
          end
        end

        unresolved.each do |item|
          additions = fresh_placements(item, rows)
          if additions.empty?
            return signed_failure_receipt(rows, old_ids,
                                          "#{item.id} cannot be added within the signed boxes and quotas")
          end
          additions.each { |row| rows << row }
        end

        transport = transport_from(rows)
        quota_used = @receivers.each_with_object({}) do |receiver, memo|
          memo[receiver.id] = unique_boxes(
            rows.select { |row| row.policy_id == receiver.id }.map(&:box)
          ).sum(&:width)
        end
        failures = []
        @receivers.each do |receiver|
          next unless over_quota?(receiver, quota_used[receiver.id])
          failures << quota_failure(receiver, quota_used[receiver.id])
        end
        failures << total_quota_failure(transport.sum(&:width)) if total_over?(transport.sum(&:width))

        # Every previously signed box that is still in the supplemental
        # transport remains usable.  Report it, together with any new items
        # it took, so the counter desk can tell which signed boxes are still
        # shared and which ones kept their old identity.
        previous_boxes = @previous ? @previous.boxes : []
        reused = reused_entries(transport, previous_boxes).map do |entry|
          entry.merge(item_ids: entry[:item_ids] - old_ids)
        end

        Receipt.new(
          policies: @receivers,
          items: @items,
          assignments: rows,
          transport: transport,
          quota_used: quota_used,
          failures: failures,
          reused_boxes: reused,
          total_quota: @total_quota,
          input: @options
        )
      end

      # Placements that add an item to an already signed box.  No new width is
      # charged because the physical box is unchanged.
      # Build a failure receipt that still carries every box already signed;
      # a rejected supplement must not withdraw prior receipts.
      def signed_failure_receipt(rows, old_ids, message)
        transport = transport_from(rows)
        quota_used = @receivers.each_with_object({}) do |receiver, memo|
          memo[receiver.id] = unique_boxes(
            rows.select { |row| row.policy_id == receiver.id }.map(&:box)
          ).sum(&:width)
        end
        previous_boxes = @previous ? @previous.boxes : []
        reused = reused_entries(transport, previous_boxes).map do |entry|
          entry.merge(item_ids: entry[:item_ids] - old_ids)
        end
        Receipt.new(
          policies: @receivers,
          items: @items,
          assignments: rows,
          transport: transport,
          quota_used: quota_used,
          failures: [message],
          reused_boxes: reused,
          total_quota: @total_quota,
          input: @options
        )
      end
      def reuse_placements(item, rows)
        receivers = receivers_for_item(item)

        if item.shared? && @receivers.size > 1
          signed = rows.select { |row| row.box.covers?(item) }
          keys = signed.group_by { |row| row.box.key }.select do |_key, entries|
            entries.map(&:policy_id).uniq.sort == @receivers.map(&:id).sort
          end
          return keys.map do |_key, entries|
            box = entries.first.box
            {
              key: [box.width, entries.first.policy_id.to_s, 0],
              assignments: entries.map do |entry|
                Assignment.new(
                  policy_id: entry.policy_id,
                  box: box,
                  item_ids: [item.id],
                  source: [item.source].compact,
                  width: 0.0,
                  shared: true
                )
              end
            }
          end
        end

        receivers.flat_map do |policy_id|
          receiver = @receivers.find { |candidate| candidate.id == policy_id }
          next [] unless receiver
          rows.select do |row|
            row.policy_id == policy_id && receiver.legal_box?(row.box) && row.box.covers?(item)
          end.map do |row|
            {
              key: [row.box.width, receiver.order_rank(row.box.west), receiver.order_rank(row.box.east)],
              assignments: [
                Assignment.new(
                  policy_id: policy_id,
                  box: row.box,
                  item_ids: [item.id],
                  source: [item.source].compact,
                  width: 0.0,
                  shared: row.shared
                )
              ]
            }
          end
        end
      end

      def receivers_for_item(item)
        return @receivers.map(&:id) if item.shared?
        item.receiver_ids || @receivers.map(&:id)
      end

      def fresh_placements(item, rows)
        receivers = receivers_for_item(item)

        if item.shared? && @receivers.size > 1
          box = shared_fresh_box(item, rows)
          return [] unless box
          return @receivers.map do |receiver|
            Assignment.new(
              policy_id: receiver.id,
              box: box,
              item_ids: [item.id],
              source: [item.source].compact,
              width: box.width,
              shared: true
            )
          end
        end

        receivers.flat_map do |policy_id|
          receiver = @receivers.find { |candidate| candidate.id == policy_id }
          next [] unless receiver
          rows_for = rows.select { |row| row.policy_id == policy_id }
          next [] unless boxes_of(rows_for).size < receiver.max_boxes
          candidates = candidates_for(receiver, 1 << item_index(item))
          candidates = candidates.reject { |candidate| boxes_of(rows_for).include?(candidate.box) }
          next [] if candidates.empty?
          candidate = candidates.min_by { |entry| [entry.width, entry.order_key] }
          next [] if over_quota?(receiver, boxes_of(rows_for).sum(&:width) + candidate.width)
          next [] if total_over?(transport_width_with(rows, candidate.box))
          Assignment.new(
            policy_id: policy_id,
            box: candidate.box,
            item_ids: [item.id],
            source: [item.source].compact,
            width: candidate.width,
            shared: false
          )
        end.compact
      end

      def shared_fresh_box(item, rows)
        common = candidate_boxes(shared_points, @receivers.first, 1 << item_index(item))
        common = common.select do |candidate|
          @receivers.all? { |receiver| receiver.legal_box?(candidate.box) } &&
            @receivers.all? do |receiver|
              rows_for = rows.select { |row| row.policy_id == receiver.id }
              boxes_of(rows_for).size < receiver.max_boxes &&
                !boxes_of(rows_for).include?(candidate.box) &&
                !over_quota?(receiver, boxes_of(rows_for).sum(&:width) + candidate.width)
            end
        end
        candidate = common.min_by { |entry| [entry.width, entry.order_key] }
        return nil unless candidate
        return nil if total_over?(transport_width_with(rows, candidate.box))
        candidate.box
      end

      def shared_points
        @receivers.first.grid.select do |point|
          @receivers[1].grid.any? { |candidate| LongitudeInterval.longitude_equal?(candidate, point) }
        end
      end

      def boxes_of(rows)
        rows.map(&:box).uniq(&:key)
      end

      def transport_width_with(rows, box)
        unique_boxes(rows.map(&:box) + [box]).sum(&:width)
      end
    end
  end
end
