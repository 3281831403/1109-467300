require_relative "order_key"

module Kiba
  module Ledger
    DEFAULT_VEHICLE = :default_vehicle

    # A correction sheet attached to a signature slip.
    #
    # * +:extend+  - the slip keeps its registered work order and additionally
    #                 allows one explicitly named adjacent work order to claim
    #                 it (S1: written 14, "14 or 15 both usable").
    # * +:redirect+ - after correction the slip may only be claimed by the
    #                 corrected work order (S2: registered at 15, corrected so
    #                 it may only go back to 14).
    class Correction
      MODES = {
        extend: [:extend, "extend", "extension", "allow", "allows", "allow_adjacent",
                 "adjacent", "adjacent_allowed", "extend_adjacent", "add", "added",
                 "add_adjacent", "broaden", "expand", "include", "includes",
                 "include_adjacent", "cross", "cross_order", "both", "also",
                 "兼领", "扩展", "拓展", "追加", "另准", "兼用", "通用",
                 "都可用", "均可", "相邻领用", "允许相邻", "另可领用"],
        redirect: [:redirect, "redirect", "restrict", "restricted", "restrict_to",
                   "only", "only_corrected", "corrected_only", "correct", "corrected",
                   "replace", "replacement", "change_to", "move_to", "reassign",
                   "limit", "limited", "更正", "改登", "订正", "修订", "仅限",
                   "只准", "仅准", "只可", "仅可", "回到", "更正后", "更正为"]
      }.freeze

      attr_reader :mode, :target, :raw

      def initialize(mode:, target:, raw: nil)
        @mode = self.class.normalize_mode(mode)
        @target = OrderKey.normalize(target)
        @raw = raw
        raise ArgumentError, "correction target is required" if @target.nil?
      end

      def extend?
        mode == :extend
      end

      def redirect?
        mode == :redirect
      end

      # The association range of a correction is measured from the original
      # registered slip number and may not exceed one work-order number.
      def within_range?(registered_work_order, limit: 1)
        OrderKey.adjacent?(registered_work_order, target, limit: limit)
      end

      def self.normalize_mode(value)
        key = value.to_s.strip.downcase
        MODES.each do |mode, synonyms|
          return mode if synonyms.any? { |synonym| synonym.to_s.downcase == key }
        end
        raise ArgumentError, "unknown correction mode: #{value.inspect}"
      end
    end

    # Common attributes of a row read from one of the two ledgers.
    class Record
      attr_reader :id, :work_order, :order_key, :vehicle, :vehicle_key,
                  :page, :sequence, :raw

      def initialize(work_order, id: nil, vehicle: nil, page: nil,
                     sequence: nil, raw: nil)
        raise ArgumentError, "work_order is required" if work_order.nil?

        @work_order = work_order
        @order_key = OrderKey.normalize(work_order)
        @id = id || default_id
        @vehicle = vehicle
        @vehicle_key = vehicle.nil? ? DEFAULT_VEHICLE : OrderKey.normalize(vehicle)
        @page = page
        @sequence = sequence
        @raw = raw
      end

      def same_vehicle?(other)
        OrderKey.equal?(vehicle_key, other.vehicle_key)
      end

      def to_h
        {
          id: id,
          work_order: work_order,
          order_key: order_key,
          vehicle: vehicle,
          vehicle_key: vehicle_key,
          page: page,
          sequence: sequence
        }
      end

      private

      def default_id
        "#{self.class.name.split("::").last.downcase}-#{object_id}"
      end
    end

    # One row of the arrival (goods-receipt) ledger, e.g. A1 sitting at order 14.
    class Arrival < Record
      def book
        :arrival
      end
    end

    # One signature/receipt slip from the signature ledger, e.g. S1 written 14.
    class Signature < Record
      attr_reader :correction, :explicit_allowed_orders

      def initialize(work_order, correction: nil, allowed_orders: nil, **options)
        super(work_order, **options)
        @correction = correction.is_a?(Correction) ? correction : coerce_correction(correction)
        @explicit_allowed_orders = coerce_allowed_orders(allowed_orders)
      end

      def book
        :signature
      end

      # Work orders that may claim this slip.  Ordinary slips only match their
      # registered order; corrections broaden (+:extend+) or replace
      # (+:redirect+) that set, always inside the one-number association scope.
      def allowed_work_orders(adjacency_limit = 1)
        return explicit_allowed_orders if explicit_allowed_orders

        registered = order_key
        return [registered] unless correction

        unless correction.within_range?(work_order, limit: adjacency_limit)
          return [registered]
        end

        target = correction.target
        case correction.mode
        when :extend
          [registered, target].uniq
        when :redirect
          [target]
        end
      end

      # An "original work-order pair" pairs a slip with the arrival sitting at
      # the number the slip was originally registered under.
      def original_pair_for?(arrival)
        OrderKey.equal?(order_key, arrival.order_key)
      end

      def to_h
        super.merge(
          correction: correction&.mode,
          correction_target: correction&.target,
          allowed_work_orders: allowed_work_orders
        )
      end

      private

      def coerce_correction(value)
        return nil if value.nil?

        if value.is_a?(Hash) || value.respond_to?(:to_h)
          hash = value.is_a?(Hash) ? value : value.to_h
          mode = fetch_any(hash, :mode, :type, :kind, :correction_mode,
                           "mode", "type", "kind", "correction_mode", "更正方式",
                           "更正类型", "方式")
          target = fetch_any(hash, :target, :correction_target, :adjacent_target,
                             :work_order, :order, "target", "correction_target",
                             "更正目标", "更正后工单", "相邻工单", "目标工单")
          return nil if mode.nil? && target.nil?

          return Correction.new(mode: mode || :extend, target: target)
        end

        raise ArgumentError, "unsupported correction: #{value.inspect}"
      end

      def coerce_allowed_orders(value)
        return nil if value.nil?

        Array(value).map { |order| OrderKey.normalize(order) }.compact
      end

      def fetch_any(hash, *keys)
        keys.each do |key|
          return hash[key] if hash.key?(key) && !hash[key].nil?
          string_key = key.to_s
          return hash[string_key] if hash.key?(string_key) && !hash[string_key].nil?
        end
        nil
      end
    end

    # The outcome of pairing one arrival with at most one signature.
    # +signature+ is nil for a 缺签回执 (missing-signature receipt).
    class MatchResult
      attr_reader :arrival, :signature, :group_id, :group_work_orders, :position

      def initialize(arrival:, signature:, group_id:, group_work_orders:, position: nil)
        @arrival = arrival
        @signature = signature
        @group_id = group_id
        @group_work_orders = group_work_orders.freeze
        @position = position
      end

      def matched?
        !signature.nil?
      end

      def status
        matched? ? :matched : :missing_signature
      end

      def missing_signature?
        signature.nil?
      end

      def original_pair?
        matched? && signature.original_pair_for?(arrival)
      end

      def work_order
        arrival.work_order
      end

      def vehicle_key
        arrival.vehicle_key
      end

      def to_h
        {
          status: matched? ? :matched : :missing_signature,
          position: position,
          group_id: group_id,
          group_work_orders: group_work_orders,
          work_order: arrival.work_order,
          vehicle: arrival.vehicle,
          arrival_id: arrival.id,
          arrival_page: arrival.page,
          signature_id: signature&.id,
          signature_page: signature&.page,
          signature_registered_work_order: signature&.work_order,
          original_pair: original_pair?,
          correction_mode: signature&.correction&.mode,
          correction_target: signature&.correction&.target
        }
      end
    end

    # A not-yet-collected adjacent order that keeps an early-end result pending.
    class PendingInfluence
      attr_reader :work_order, :vehicle_key, :distance_from_query, :reason,
                  :detail, :arrival_count, :signature_count, :collected

      def initialize(work_order:, vehicle_key:, distance_from_query:, reason:,
                     detail:, arrival_count:, signature_count:, collected:)
        @work_order = work_order
        @vehicle_key = vehicle_key
        @distance_from_query = distance_from_query
        @reason = reason
        @detail = detail
        @arrival_count = arrival_count
        @signature_count = signature_count
        @collected = collected
      end

      def to_h
        {
          work_order: work_order,
          vehicle: vehicle_key,
          distance_from_query: distance_from_query,
          reason: reason,
          detail: detail,
          arrival_count: arrival_count,
          signature_count: signature_count,
          collected: collected
        }
      end
    end

    # Current state of one work-order query, including the adjacent orders that
    # are still influencing an early-end result.
    class GroupStatus
      attr_reader :work_order, :vehicle_key, :state, :group_id,
                  :group_work_orders, :results, :blockers

      def initialize(work_order:, vehicle_key:, state:, group_id:,
                     group_work_orders:, results: [], blockers: [])
        @work_order = work_order
        @vehicle_key = vehicle_key
        @state = state
        @group_id = group_id
        @group_work_orders = group_work_orders
        @results = results
        @blockers = blockers
      end

      def pending?
        state == :pending
      end

      def emitted?
        state == :emitted
      end

      def blocker_work_orders
        blockers.map(&:work_order)
      end

      def primary_blocker
        blockers.min_by(&:distance_from_query)
      end

      def to_h
        {
          work_order: work_order,
          vehicle: vehicle_key,
          state: state,
          group_id: group_id,
          group_work_orders: group_work_orders,
          results: results.map(&:to_h),
          blockers: blockers.map(&:to_h)
        }
      end
    end

    # Builds record objects from either record instances or arbitrary hash rows
    # (for example CSV rows carrying Chinese column headers).
    module RecordCoercion
      ARRIVAL_ORDER_KEYS = %i[
        work_order work_order_no work_order_number order_no order_number order_id
        wo wo_no
        workOrder workOrderNo orderNo orderNumber
        工单号 工单编号 工单号码 订单号 订单编号
      ].freeze

      SIGNATURE_ORDER_KEYS = ARRIVAL_ORDER_KEYS + %i[
        registered_work_order registered_order registration_order
        登记工单号 登记单号 登记号
      ].freeze

      ID_KEYS = %i[
        id record_id arrival_id signature_id receipt_id slip_id
        number no code
        编号 单号 到货编号 签收编号 签收单号 回执编号 单据编号
      ].freeze

      VEHICLE_KEYS = %i[
        vehicle vehicle_no vehicle_id train train_no trip trip_no
        vehicle_number car_no wagon
        vehicleName
        车次 车号 车辆号 班次 列车号
      ].freeze

      PAGE_KEYS = %i[page page_no page_number source_page sheet
                     页码 页 第几页 原页].freeze

      module_function

      def arrival(row, sequence: nil)
        return row if row.is_a?(Arrival)

        hash = to_hash(row)
        Arrival.new(
          fetch(hash, ARRIVAL_ORDER_KEYS),
          id: fetch(hash, ID_KEYS),
          vehicle: fetch(hash, VEHICLE_KEYS),
          page: fetch(hash, PAGE_KEYS),
          sequence: sequence,
          raw: hash
        )
      end

      def signature(row, sequence: nil)
        return row if row.is_a?(Signature)

        hash = to_hash(row)
        correction = extract_correction(hash)
        allowed = fetch(hash, %i[allowed_work_orders allowed_orders allowed
                                 usable_work_orders claimable_work_orders
                                 可用工单 允许工单 可领工单 可领用工单])
        Signature.new(
          fetch(hash, SIGNATURE_ORDER_KEYS),
          id: fetch(hash, ID_KEYS),
          vehicle: fetch(hash, VEHICLE_KEYS),
          page: fetch(hash, PAGE_KEYS),
          sequence: sequence,
          correction: correction,
          allowed_orders: allowed
        )
      end

      def to_hash(row)
        return row if row.is_a?(Hash)
        return row.to_h if row.respond_to?(:to_h)

        raise ArgumentError, "cannot coerce #{row.inspect} into a ledger record"
      end

      def fetch(hash, keys)
        keys.each do |key|
          value = hash[key]
          value = hash[key.to_s] if value.nil? && key.is_a?(Symbol)
          return value unless value.nil? || (value.is_a?(String) && value.strip.empty?)
        end
        nil
      end

      def extract_correction(hash)
        nested = fetch(hash, %i[correction correction_sheet correction_info
                               更正纸 更正])
        return nested unless nested.nil?

        mode = fetch(hash, %i[correction_mode correction_type correction_kind
                              更正方式 更正类型 更正动作])
        target = fetch(hash, %i[correction_target correction_work_order
                                adjacent_work_order adjacent_order
                                corrected_work_order corrected_order
                                更正目标 更正后工单 更正后单号 相邻工单 目标工单])
        return nil if mode.nil? && target.nil?

        Correction.new(mode: mode || :extend, target: target)
      end
    end
  end
end
