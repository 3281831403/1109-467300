# frozen_string_literal: true

module CombinePDF
  # Permission-constrained PageLabels start planner for inspection scrolls.
  #
  # The physical page order is locked and the receiving end reads each page's
  # shift label (班标) from the PDF /PageLabels tree. The archive desk provides:
  #
  # * +acceptable+ - for every physical page (zero-based index), the list of
  #   literal labels that page is allowed to carry (two old handovers may have
  #   written the same appendix label in different forms);
  # * +permissions+ - the ordered list of approved start registrations from the
  #   handover sheet. Each permission is anchored at one physical page and
  #   declares one of the two rule styles used by this batch:
  #     - numeric:  { kind: :numeric, prefix: 'C-', start_number: 9 }
  #       emits prefix + (start_number + offset) per physical page;
  #     - constant: { kind: :constant, text: 'C-X' }
  #       emits the literal text verbatim on every page until the next start.
  #
  # A subset of the approved starts may be registered; mandatory (original)
  # starts must be kept. The planner minimizes the number of registered starts.
  # Among minimum solutions it picks the lexicographically earliest sequence of
  # handover permission orders (the handover's listed permission order). If the
  # old endpoint's +start_cap+ cannot be met (or no legal chain exists), the
  # result carries a diagnostic naming the blocking physical page and the rule
  # involved.
  #
  #   plan = CombinePDF::LabelPlanner.solve(spec)
  #   plan.start_count # => 2
  #   plan.labels      # => ['C-9', 'C-10', 'C-11', 'C-1']
  #   plan.segments    # => [PageLabelSegment, PageLabelSegment]
  class LabelPlanner
    # One normalized approved start rule.
    class StartPermission
      attr_reader :id, :order, :anchor, :mandatory, :rule

      def initialize(hash, index)
        data = hash.each_with_object({}) { |(key, value), out| out[key.to_sym] = value }
        @id = data[:id] || "permission-#{index + 1}"
        @order = data.key?(:order) ? Integer(data[:order]) : index
        @anchor = Integer(data[:anchor] || data[:start_index] || data[:at])
        @mandatory = data[:mandatory] == true || data[:required] == true || data[:keep] == true

        kind = (data[:kind] || data[:rule_kind] || :numeric).to_sym
        case kind
        when :numeric, :number, :decimal
          @rule = LabelRule.numeric(prefix: data[:prefix].to_s, start_number: data[:start_number] || data[:start])
        when :constant, :literal, :prefix
          text = data[:text] || data[:prefix] || data[:label]
          @rule = LabelRule.constant(text: text.to_s)
        else
          raise ArgumentError, "unknown label rule kind #{kind.inspect} for permission #{@id}"
        end
      end

      def describe
        "permission #{@id} (handover order #{@order}, start at physical page #{@anchor + 1}): #{@rule.describe}#{mandatory ? ', mandatory original start' : ''}"
      end

      def to_h
        {
          id: @id,
          order: @order,
          anchor_index: @anchor,
          start_page: @anchor + 1,
          mandatory: @mandatory,
          rule: @rule.to_h
        }
      end
    end

    # A label generation rule (the two batch rule styles).
    class LabelRule
      attr_reader :kind, :prefix, :start_number, :text

      def self.numeric(prefix:, start_number:)
        new(:numeric, prefix: prefix, start_number: Integer(start_number))
      end

      def self.constant(text:)
        new(:constant, text: text)
      end

      def initialize(kind, prefix: '', start_number: nil, text: nil)
        @kind = kind
        if @kind == :numeric
          raise ArgumentError, 'numeric rule requires a positive start_number' unless start_number.is_a?(Integer) && start_number.positive?

          @prefix = prefix.to_s
          @start_number = start_number
          @text = nil
        elsif @kind == :constant
          @text = text.to_s
          @prefix = @text
          @start_number = nil
        else
          raise ArgumentError, "unknown rule kind #{kind.inspect}"
        end
      end

      # Label emitted at +offset+ physical pages after the registered start.
      def label_at(offset)
        offset = Integer(offset)
        case @kind
        when :numeric then "#{@prefix}#{@start_number + offset}"
        when :constant then @text.dup
        end
      end

      # Convert the rule to a PDF PageLabels segment anchored at +anchor+.
      def to_segment(anchor)
        if @kind == :numeric
          PageLabelSegment.new(start_index: anchor, style: :D, prefix: @prefix, start_number: @start_number)
        else
          PageLabelSegment.new(start_index: anchor, style: nil, prefix: @text)
        end
      end

      def describe
        case @kind
        when :numeric then "numeric prefix #{@prefix.inspect} from positive integer #{@start_number} (increments per physical page)"
        when :constant then "constant prefix #{@text.inspect} applied verbatim until the next real start"
        end
      end

      def to_h
        case @kind
        when :numeric then { kind: 'numeric', prefix: @prefix, start_number: @start_number }
        when :constant then { kind: 'constant', text: @text, prefix: @text }
        end
      end
    end

    # The solved plan: chosen starts, resolved labels/ranges and diagnostics.
    class LabelPlan
      attr_reader :spec, :permissions, :path, :feasible, :reason, :diagnostics, :cap, :within_cap

      def initialize(spec:, permissions:, path:, feasible:, reason:, diagnostics:, cap:, within_cap:)
        @spec = spec
        @permissions = permissions
        @path = path || []
        @feasible = feasible
        @reason = reason
        @diagnostics = diagnostics || []
        @cap = cap
        @within_cap = within_cap
      end

      # Chosen permission indices in physical start order.
      def chosen_permissions
        @path.map { |index| @permissions[index] }
      end

      # Number of registered PageLabels starts in the minimum plan.
      def start_count
        @path.length
      end

      # PDF segments for the assigned PageLabels tree.
      def segments
        chosen_permissions.map { |permission| permission.rule.to_segment(permission.anchor) }
      end

      # Resolved literal label for every physical page in locked order.
      def labels
        PageLabels::Resolution.new(segments, page_count).labels
      end

      def page_count
        Integer(@spec[:page_count] || @spec['page_count'])
      end

      # Start ranges with covered pages and emitted labels.
      def start_ranges
        resolution = PageLabels::Resolution.new(segments, page_count)
        resolution.ranges.each_with_index.map do |range, index|
          permission = chosen_permissions[index]
          range.merge(
            permission_id: permission.id,
            permission_order: permission.order,
            mandatory: permission.mandatory,
            rule: permission.rule.to_h
          )
        end
      end

      # Per-physical-page mapping with the accepted list and the originating start.
      def page_mapping
        labels = self.labels
        starts = start_ranges
        Array(labels).each_with_index.map do |label, page_index|
          range = starts.find { |r| page_index >= r[:start_index] && page_index <= r[:end_index] }
          {
            physical_page: page_index + 1,
            index: page_index,
            label: label,
            accepted: (@spec[:acceptable] || @spec['acceptable'])[page_index],
            start_page: range ? range[:start_page] : nil,
            permission_id: range ? range[:permission_id] : nil
          }
        end
      end

      # Tie-break signature: handover order sequence of the chosen starts.
      def tie_break_order
        chosen_permissions.map(&:order)
      end

      def to_h
        {
          feasible: @feasible,
          reason: @reason,
          start_count: start_count,
          cap: @cap,
          within_cap: @within_cap,
          tie_break: 'minimum start count; ties resolved by the handover permission order (lexicographic order sequence)',
          tie_break_order: tie_break_order,
          page_count: page_count,
          labels: labels,
          page_mapping: page_mapping,
          start_ranges: start_ranges,
          diagnostics: @diagnostics
        }
      end
    end

    class << self
      def solve(spec)
        new(spec).solve
      end
    end

    def initialize(spec)
      @spec = normalize_keys(spec)
      @page_count = Integer(@spec[:page_count] || (@spec.key?(:pages) ? @spec[:pages] : nil))
      raise ArgumentError, 'spec.page_count is required' unless @page_count.positive?

      acceptable_raw = @spec[:acceptable] || @spec[:accepted_labels] || @spec[:allowed]
      raise ArgumentError, 'spec.acceptable (per-page label lists) is required' unless acceptable_raw.is_a?(Array)

      @acceptable = acceptable_raw.map { |list| Array(list).map(&:to_s) }
      unless @acceptable.length == @page_count
        raise ArgumentError, "acceptable lists count (#{@acceptable.length}) must match page_count (#{@page_count})"
      end
      @acceptable.each_with_index do |list, index|
        raise ArgumentError, "acceptable[#{index}] (physical page #{index + 1}) must be a non-empty label list" if list.empty?
      end

      permissions_raw = @spec[:permissions] || @spec[:start_rules] || @spec[:starts] || []
      raise ArgumentError, 'spec.permissions is required' unless permissions_raw.is_a?(Array)

      @permissions = permissions_raw.each_with_index.map { |hash, index| StartPermission.new(hash, index) }
      @permissions.each do |permission|
        unless permission.anchor.between?(0, @page_count - 1)
          raise ArgumentError, "permission #{permission.id} anchor #{permission.anchor} is outside 1..#{@page_count} physical pages"
        end
      end

      @cap = @spec[:start_cap] || @spec[:max_starts] || @spec[:cap]
      @cap = Integer(@cap) if @cap
    end

    def solve
      mandatory = @permissions.each_with_index.select { |permission, _index| permission.mandatory }.map(&:last)
      mandatory_anchors = mandatory.map { |index| @permissions[index].anchor }
      if mandatory_anchors.uniq.length != mandatory_anchors.length
        diagnostic = [mandatory_conflict_diagnostic(mandatory)]
        return LabelPlan.new(spec: @spec, permissions: @permissions, path: [], feasible: false,
                             reason: 'duplicate_mandatory_start_at_same_page', diagnostics: diagnostic,
                             cap: @cap, within_cap: false)
      end

      required = mandatory.sort_by { |index| [@permissions[index].anchor, @permissions[index].order] }
      boundaries = [:start] + required + [:end]

      interval_paths = []
      boundaries.each_cons(2) do |left, right|
        path = best_interval(left, right)
        if path.nil?
          diagnostics = [failure_diagnostic(left, right)]
          return LabelPlan.new(spec: @spec, permissions: @permissions, path: [], feasible: false,
                               reason: 'no_legal_start_chain', diagnostics: diagnostics,
                               cap: @cap, within_cap: false)
        end
        interval_paths << path
      end

      path = interval_paths.first.dup
      interval_paths[1..].each { |interval_path| path.concat(interval_path[1..]) }

      within_cap = @cap.nil? || path.length <= @cap
      diagnostics = []
      unless within_cap
        diagnostics << cap_diagnostic(path)
      end

      LabelPlan.new(spec: @spec, permissions: @permissions, path: path, feasible: true,
                    reason: within_cap ? 'optimal' : 'minimum_plan_exceeds_start_cap',
                    diagnostics: diagnostics, cap: @cap, within_cap: within_cap)
    end

    private

    def normalize_keys(hash)
      hash.each_with_object({}) { |(key, value), out| out[key.to_sym] = value }
    end

    # True when +permission_index+'s rule legally labels every physical page in
    # the half-open range [anchor, boundary).
    def segment_covers?(permission_index, boundary)
      permission = @permissions[permission_index]
      anchor = permission.anchor
      return false if boundary <= anchor
      return false if boundary > @page_count

      (anchor...boundary).each do |page_index|
        emitted = permission.rule.label_at(page_index - anchor)
        return false unless @acceptable[page_index].include?(emitted)
      end
      true
    end

    def path_key(path)
      [path.length, path.map { |index| @permissions[index].order }, path.map { |index| @permissions[index].id }]
    end

    def better_path?(candidate, current)
      return true if current.nil?
      (path_key(candidate) <=> path_key(current)) < 0
    end

    # Shortest (then handover-order-lexicographic) permission chain between two
    # fixed boundaries. +left+ is :start or a mandatory permission index; +right+
    # is :end or a mandatory permission index. The returned array includes the
    # fixed permission endpoints when they are permissions.
    def best_interval(left, right)
      best_to = {}
      if left == :start
        @permissions.each_with_index { |permission, index| best_to[index] = [index] if permission.anchor.zero? }
      else
        best_to[left] = [left]
      end

      best_terminal = nil
      topological = @permissions.each_with_index.sort_by { |permission, index| [permission.anchor, index] }.map(&:last)

      topological.each do |current_index|
        path = best_to[current_index]
        next unless path

        current = @permissions[current_index]

        if right == :end && segment_covers?(current_index, @page_count)
          best_terminal = path if better_path?(path, best_terminal)
        end

        @permissions.each_with_index do |candidate, candidate_index|
          next if candidate.anchor <= current.anchor
          next unless segment_covers?(current_index, candidate.anchor)

          candidate_path = path + [candidate_index]
          best_to[candidate_index] = candidate_path if better_path?(candidate_path, best_to[candidate_index])
        end
      end

      if right.is_a?(Integer)
        best_to[right]
      else
        best_terminal
      end
    end

    # First page where a reachable chain breaks, plus the rules involved.
    def failure_diagnostic(left, right)
      region_start = left == :start ? 0 : @permissions[left].anchor
      region_end = right == :end ? @page_count : @permissions[right].anchor

      reachable = reachable_permissions(left)
      legal_until = {}
      reachable.each do |index|
        permission = @permissions[index]
        stop = @page_count
        (permission.anchor...@page_count).each do |page_index|
          emitted = permission.rule.label_at(page_index - permission.anchor)
          unless @acceptable[page_index].include?(emitted)
            stop = page_index
            break
          end
        end
        legal_until[index] = stop
      end

      blocking_page = nil
      blocking_reasons = []
      (region_start...region_end).each do |page_index|
        covering = reachable.select do |index|
          permission = @permissions[index]
          permission.anchor <= page_index && page_index < legal_until[index]
        end
        if covering.empty?
          blocking_page = page_index
          active = reachable.select { |index| @permissions[index].anchor <= page_index }
          blocking_reasons = active.map do |index|
            permission = @permissions[index]
            emitted = permission.rule.label_at(page_index - permission.anchor)
            {
              permission_id: permission.id,
              permission_order: permission.order,
              start_page: permission.anchor + 1,
              rule: permission.rule.to_h,
              emitted_label_at_blocking_page: emitted,
              acceptable_labels: @acceptable[page_index],
              conflict: !@acceptable[page_index].include?(emitted)
            }
          end
          break
        end
      end

      blocking_page ||= region_end - 1

      page_permissions = @permissions.each_with_index.select { |permission, _| permission.anchor == blocking_page }
      candidate_rules = page_permissions.map do |permission, index|
        emitted = permission.rule.label_at(0)
        {
          permission_id: permission.id,
          permission_order: permission.order,
          start_page: permission.anchor + 1,
          mandatory: permission.mandatory,
          rule: permission.rule.to_h,
          label_if_registered_here: emitted,
          acceptable_labels: @acceptable[blocking_page],
          matches_page_acceptance: @acceptable[blocking_page].include?(emitted)
        }.merge(permission_index: index)
      end

      {
        reason: 'page_cannot_be_labeled_under_permissions',
        blocking_physical_page: blocking_page + 1,
        blocking_page_index: blocking_page,
        acceptable_labels: @acceptable[blocking_page],
        region: { from_page: region_start + 1, to_page: region_end },
        reachable_rules_that_fail_at_page: blocking_reasons,
        permitted_starts_at_blocking_page: candidate_rules,
        message: build_failure_message(blocking_page + 1, @acceptable[blocking_page], candidate_rules, blocking_reasons)
      }
    end

    def reachable_permissions(left)
      seeds = if left == :start
                @permissions.each_with_index.select { |permission, _| permission.anchor.zero? }.map(&:last)
              else
                [left]
              end
      seen = Set.new(seeds)
      queue = seeds.dup
      while queue.any?
        current = queue.shift
        current_permission = @permissions[current]
        @permissions.each_with_index do |candidate, index|
          next if seen.include?(index)
          next if candidate.anchor <= current_permission.anchor
          next unless segment_covers?(current, candidate.anchor)

          seen << index
          queue << index
        end
      end
      seen
    end

    def mandatory_conflict_diagnostic(mandatory_indices)
      conflicts = mandatory_indices.map { |index| @permissions[index].to_h }
      {
        reason: 'two_mandatory_starts_share_one_physical_page',
        mandatory_permissions: conflicts,
        message: '两个必须保留的原起点登记在同一物理页，PDF PageLabels 每个页索引只允许一个起点，无法同时登记。'
      }
    end

    # Explain why a feasible minimum plan still exceeds the old endpoint cap.
    def cap_diagnostic(path)
      forced_cuts = []
      path.each_with_index do |permission_index, position|
        permission = @permissions[permission_index]
        if position.zero?
          forced_cuts << {
            physical_page: permission.anchor + 1,
            permission_id: permission.id,
            rule: permission.rule.to_h,
            mandatory: permission.mandatory,
            reason: 'first physical page requires the opening start'
          }
          next
        end

        previous_index = path[position - 1]
        previous = @permissions[previous_index]
        continued_label = previous.rule.label_at(permission.anchor - previous.anchor)
        forced_by_acceptance = !@acceptable[permission.anchor].include?(continued_label)
        forced_cuts << {
          physical_page: permission.anchor + 1,
          permission_id: permission.id,
          rule: permission.rule.to_h,
          mandatory: permission.mandatory,
          predecessor_permission_id: previous.id,
          predecessor_continued_label_at_this_page: continued_label,
          forced_by_page_acceptance: forced_by_acceptance,
          reason: if forced_by_acceptance
                    "前一起点规则若延续到本页会产生 #{continued_label.inspect}，不在本页许可名单 #{@acceptable[permission.anchor].inspect} 内，必须在此另开真实起点"
                  else
                    '该起点位于最少链上，用于衔接后续页的许可规则'
                  end
        }
      end

      mandatory_count = path.count { |index| @permissions[index].mandatory }
      {
        reason: 'minimum_start_count_exceeds_old_endpoint_cap',
        minimum_start_count: path.length,
        start_cap: @cap,
        mandatory_start_count: mandatory_count,
        forced_starts: forced_cuts,
        blocking_page: forced_cuts.find { |cut| cut[:mandatory] }&.dig(:physical_page) || forced_cuts.last&.dig(:physical_page),
        blocking_rule: (forced_cuts.find { |cut| cut[:mandatory] } || forced_cuts.last)&.dig(:rule),
        message: "最少需要 #{path.length} 个起点，超过旧端起点上限 #{@cap}；造成限制的关键页与规则见 forced_starts（必须保留的原起点优先）。"
      }
    end

    def build_failure_message(page_number, accepted, candidate_rules, failing_rules)
      parts = ["第 #{page_number} 物理页只接受标签 #{accepted.inspect}，但按交接许可规则无法在锁定页序内为该页发证。"]
      candidate_rules.each do |candidate|
        parts << "本页获准起点 #{candidate[:permission_id]} 登记后产生 #{candidate[:label_if_registered_here].inspect}（匹配=#{candidate[:matches_page_acceptance]}）。"
      end
      failing_rules.each do |failing|
        parts << "上游规则 #{failing[:permission_id]} 延续到本页产生 #{failing[:emitted_label_at_blocking_page].inspect}，与许可名单冲突。"
      end
      parts.join(' ')
    end
  end
end
