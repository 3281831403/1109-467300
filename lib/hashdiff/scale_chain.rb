# frozen_string_literal: true

module Hashdiff
  # Cross-scale chain reconciliation for a batch weighed on three scales.
  #
  # Every scale reports an ordered stream of weighings.  A weighing carries its
  # source scale, its occurrence number on that scale, the product code and an
  # inclusive interval of possible true weights.  Workpiece order never swaps
  # between scales and a single weighing can be used by at most one chain.
  #
  # A three-scale chain is admissible when the intervals of its three
  # weighings share a common true weight, that is their intersection is not
  # empty.  {ScaleChain.reconcile} finds a maximum-cardinality set of
  # non-crossing, one-use-respecting chains, reports the chains that are
  # forced in every optimal resolution as confirmed, and keeps the original
  # rows together with every alternative correspondence for unresolved groups.
  #
  # The classic pairwise {Hashdiff.diff} workflow with `:numeric_tolerance` is
  # preserved unchanged; each result also carries the adjacent-scale pairwise
  # change sets produced through it.
  class ScaleChain
    SCALE_COUNT = 3
    DEFAULT_SCALE_IDS = [1, 2, 3].freeze
    OPTION_KEYS = %i[
      pair_diffs pair_tolerance pair_numeric_tolerance numeric_tolerance
      tolerance reading_tolerance default_product product scales
      indifferent_products epsilon scale_labels
    ].freeze

    # One original weighing row from one source scale.
    class Weighing
      attr_reader :scale, :scale_index, :position, :occurrence,
                  :product, :interval, :reading, :raw

      def initialize(attributes)
        @scale = attributes[:scale]
        @scale_index = attributes[:scale_index]
        @position = attributes[:position]
        @occurrence = attributes[:occurrence]
        @product = attributes[:product]
        @interval = attributes[:interval]
        @reading = attributes[:reading]
        @raw = attributes[:raw]
      end

      # Stable identity of the row inside the reconciliation.
      def uid
        "#{@scale_index}:#{@scale}##{@occurrence}"
      end

      # Reviewer-facing reference: source scale plus occurrence number.
      def ref
        "#{@scale}##{@occurrence}"
      end

      def low
        @interval[0]
      end

      def high
        @interval[1]
      end

      def to_h
        {
          scale: @scale,
          scale_index: @scale_index,
          position: @position,
          occurrence: @occurrence,
          product: @product,
          interval: @interval,
          reading: @reading,
          ref: ref
        }
      end
    end

    # A single correspondence chain with one weighing from each scale.
    class Chain
      attr_reader :members, :product, :common_interval

      def initialize(members)
        unless members.size == ScaleChain::SCALE_COUNT &&
               members.map(&:scale_index).uniq.size == ScaleChain::SCALE_COUNT
          raise ArgumentError, 'a chain must contain one weighing from each of the three scales'
        end

        @members = members.dup.freeze
        @product = @members.first.product
        @common_interval = ScaleChain.intersect_intervals(@members.map(&:interval))
        raise ArgumentError, 'chain intervals have no common true weight' if @common_interval.nil?
        freeze
      end

      def scales
        @members.map(&:scale)
      end

      def occurrences
        @members.map(&:occurrence)
      end

      def refs
        @members.map(&:ref)
      end

      def common_low
        @common_interval[0]
      end

      def common_high
        @common_interval[1]
      end

      # The agreed true weight when the common interval collapses to a point.
      def common_weight
        low, high = @common_interval
        low == high ? low : nil
      end

      alias common_value common_weight

      def complete?
        true
      end

      def [](key)
        return nil if key.nil?

        case key.to_sym
        when :members then @members
        when :common_interval, :interval then @common_interval
        when :common_weight, :common_value then common_weight
        when :product then @product
        when :refs then refs
        when :scales then scales
        when :occurrences then occurrences
        else
          nil
        end
      end

      def to_h
        {
          product: @product,
          common_interval: @common_interval,
          common_weight: common_weight,
          refs: refs,
          members: @members.map(&:to_h)
        }
      end

      def ==(other)
        other.is_a?(Chain) && refs == other.refs && common_interval == other.common_interval
      end

      alias eql? ==

      def hash
        refs.hash
      end
    end

    # A group of mutually exclusive candidate correspondences that share rows
    # or cross in scale order, so no single resolution can be declared.
    class Ambiguity
      attr_reader :alternatives, :rows, :shared_records, :reason

      def initialize(alternatives)
        @alternatives = alternatives.dup.freeze

        row_map = {}
        use_counts = Hash.new(0)
        @alternatives.each do |chain|
          chain.members.each do |weighing|
            row_map[weighing.uid] ||= weighing
            use_counts[weighing.uid] += 1
          end
        end

        @rows = row_map.values.freeze
        shared_uids = use_counts.select { |_uid, count| count > 1 }.keys
        @shared_records = shared_uids.map { |uid| row_map[uid] }.freeze
        shared_refs = @shared_records.map(&:ref)
        @reason =
          if shared_refs.any?
            "候选链共享同一称量（#{shared_refs.join('、')}），受一次使用规则限制不能同时成立"
          else
            '候选对应在三台的真实顺序上互相交叉，无法同时组成链'
          end
        freeze
      end

      alias chains alternatives
      alias original_rows rows

      def to_h
        {
          reason: @reason,
          shared_records: @shared_records.map(&:to_h),
          rows: @rows.map(&:to_h),
          alternatives: @alternatives.map(&:to_h)
        }
      end
    end

    # A cross-scale inconsistency, e.g. adjacent pairs overlap while the three
    # intervals have no common true weight.
    class Warning
      attr_reader :kind, :product, :rows, :pair_intervals, :message

      def initialize(kind, product, rows, pair_intervals, message)
        @kind = kind
        @product = product
        @rows = rows.freeze
        @pair_intervals = pair_intervals.freeze
        @message = message
        freeze
      end

      def to_h
        {
          kind: @kind,
          product: @product,
          message: @message,
          pair_intervals: @pair_intervals,
          rows: @rows.map(&:to_h)
        }
      end
    end

    # The full reconciliation result.
    class Result
      include Enumerable

      attr_reader :confirmed_chains, :ambiguities, :warnings, :pair_diffs,
                  :maximum_chain_count, :scale_ids, :scales, :unconfirmed_records

      def initialize(attributes)
        @confirmed_chains = attributes[:confirmed_chains].freeze
        @ambiguities = attributes[:ambiguities].freeze
        @warnings = attributes[:warnings].freeze
        @pair_diffs = attributes[:pair_diffs].freeze
        @maximum_chain_count = attributes[:maximum_chain_count]
        @scale_ids = attributes[:scale_ids].freeze
        @scales = attributes[:scales].freeze
        @unconfirmed_records = attributes[:unconfirmed_records].freeze
      end

      alias confirmed confirmed_chains
      alias chains confirmed_chains
      alias resolved confirmed_chains
      alias matched_chains confirmed_chains
      alias ambiguous ambiguities
      alias ambiguous_groups ambiguities
      alias unresolved_groups ambiguities
      alias diagnostics warnings
      alias inconsistencies warnings
      alias diffs pair_diffs
      alias pairwise_diffs pair_diffs
      alias unmatched_records unconfirmed_records
      alias unused_records unconfirmed_records

      def confirmed_count
        @confirmed_chains.size
      end

      def ambiguous_count
        @ambiguities.size
      end

      def records
        @scales.flat_map(&:weighings)
      end

      def each(&block)
        return enum_for(:each) unless block_given?

        @confirmed_chains.each(&block)
      end

      def size
        confirmed_count
      end

      alias count size
      alias length size

      def [](key)
        return nil if key.nil?

        normalized = key.to_sym
        aliases = {
          chains: :confirmed_chains,
          confirmed: :confirmed_chains,
          resolved: :confirmed_chains,
          matched_chains: :confirmed_chains,
          ambiguous: :ambiguities,
          ambiguous_groups: :ambiguities,
          unresolved_groups: :ambiguities,
          diagnostics: :warnings,
          inconsistencies: :warnings,
          diffs: :pair_diffs,
          pairwise_diffs: :pair_diffs,
          unmatched_records: :unconfirmed_records,
          unused_records: :unconfirmed_records,
          count: :confirmed_count,
          size: :confirmed_count
        }
        normalized = aliases[normalized] || normalized
        to_h[normalized]
      end

      def to_h
        {
          scale_ids: @scale_ids,
          confirmed_count: confirmed_count,
          maximum_chain_count: @maximum_chain_count,
          confirmed_chains: @confirmed_chains.map(&:to_h),
          ambiguities: @ambiguities.map(&:to_h),
          warnings: @warnings.map(&:to_h),
          pair_diffs: @pair_diffs,
          unconfirmed_records: @unconfirmed_records.map(&:to_h)
        }
      end

      def report
        Report.render(self)
      end

      alias to_text report
      alias to_s report
    end

    # Human-readable reviewer report built from source scale, occurrence and
    # common interval, in the same vocabulary as the reconciliation brief.
    module Report
      module_function

      def render(result)
        lines = []
        lines << '跨台称量复核报告'
        lines << '=' * 52
        lines << "源秤顺序：#{result.scale_ids.map { |scale_id| "秤#{scale_id}" }.join(' → ')}"

        lines << ''
        lines << "一、三台都称过且可定论的工件：#{result.confirmed_count} 条（全局最多组成 #{result.maximum_chain_count} 条链）"
        if result.confirmed_chains.empty?
          lines << '  （没有在所有最优方案中都成立的三台链，见未定论分组或矛盾记录）'
        else
          result.confirmed_chains.each_with_index do |chain, index|
            weight = chain.common_weight.nil? ? '' : " · 共同真值 #{format_number(chain.common_weight)}"
            lines << "  [确认#{index + 1}] 品号 #{chain.product} · 共同区间 [#{format_number(chain.common_low)}, #{format_number(chain.common_high)}]#{weight}"
            chain.members.each do |weighing|
              lines << "      源秤=#{weighing.scale} 发生号=#{weighing.occurrence} 允许区间=[#{format_number(weighing.low)}, #{format_number(weighing.high)}]"
            end
          end
        end

        lines << ''
        lines << "二、配对没有定论的对应分组：#{result.ambiguities.size} 组（能实现两种对应的原行全部保留）"
        if result.ambiguities.empty?
          lines << '  （无）'
        else
          result.ambiguities.each_with_index do |group, group_index|
            product = group.alternatives.first.product
            lines << "  [未定论#{group_index + 1}] 品号 #{product} · #{group.reason}"
            group.alternatives.each_with_index do |chain, alternative_index|
              tag = (65 + alternative_index).chr
              weight = chain.common_weight.nil? ? '' : "，共同重量 #{format_number(chain.common_weight)}"
              lines << "      可能链 #{tag}：共同区间 [#{format_number(chain.common_low)}, #{format_number(chain.common_high)}]#{weight}"
              member_text = chain.members.map do |weighing|
                "#{weighing.ref}（[#{format_number(weighing.low)}, #{format_number(weighing.high)}]）"
              end.join(' + ')
              lines << "        #{member_text}"
            end
            lines << "      涉及原行（源秤#发生号）：#{group.rows.map(&:ref).join('、')}"
          end
        end

        lines << ''
        lines << "三、跨台矛盾（相邻逐对容差都能对上，三台却无共同真值）：#{result.warnings.size} 条"
        if result.warnings.empty?
          lines << '  （无）'
        else
          result.warnings.each do |warning|
            lines << "  [矛盾] #{warning.message}"
            warning.pair_intervals.each do |link|
              interval = link[:interval]
              interval_text = interval ? "[#{format_number(interval[0])}, #{format_number(interval[1])}]" : '空'
              lines << "      相邻交集 #{link[:from]} → #{link[:to]}：#{interval_text}"
            end
          end
        end

        lines << ''
        lines << '四、逐台 Hashdiff 差分（numeric_tolerance 逐对生成差分的原用法保留）'
        if result.pair_diffs.empty?
          lines << '  （未生成逐台差分）'
        else
          result.pair_diffs.each do |pair|
            lines << "  秤#{pair[:from]} → 秤#{pair[:to]}：#{pair[:diff].inspect}"
          end
        end

        lines << ''
        lines << "五、未进入确认链的原行：#{result.unconfirmed_records.size} 条"
        if result.unconfirmed_records.empty?
          lines << '  （全部称量均已进入确认链）'
        else
          result.unconfirmed_records.each do |weighing|
            lines << "  源秤=#{weighing.scale} 发生号=#{weighing.occurrence} 品号=#{weighing.product} 区间=[#{format_number(weighing.low)}, #{format_number(weighing.high)}]"
          end
        end

        lines.join("\n")
      end

      def format_number(number)
        ScaleChain.format_number(number)
      end
    end

    # A normalized scale report: its source id and ordered weighings.
    class Scale
      attr_reader :id, :weighings

      def initialize(id, weighings)
        @id = id
        @weighings = weighings
      end
    end

    # A feasible triple candidate together with its product-group indices.
    class Candidate
      attr_reader :i, :j, :k, :chain

      def initialize(i, j, k, chain)
        @i = i
        @j = j
        @k = k
        @chain = chain
      end
    end

    # Reconcile three ordered scale reports.
    #
    # @param reports [Array<Array>, Hash] three scale reports as an ordered
    #   array (one array of weighing descriptors per scale) or a hash keyed by
    #   source scale id.  May also be passed as three separate arguments.
    # @param options [Hash]
    #   * :product (String, Symbol) default product code for descriptors
    #     that do not carry one
    #   * :default_product (String, Symbol) alias for :product
    #   * :tolerance (Numeric) half-width used to turn a bare reading into an
    #     allowed interval
    #   * :numeric_tolerance (Numeric) alias for :tolerance and the tolerance
    #     passed to the legacy pairwise {Hashdiff.diff} calls
    #   * :pair_tolerance (Numeric) tolerance for the pairwise diffs only
    #   * :pair_diffs (Boolean) [true] whether to build pairwise Hashdiff diffs
    #   * :scales (Array) explicit ordered source scale ids
    # @return [Result]
    def self.reconcile(*args)
      options, reports = split_arguments(args)
      new(reports, options).call
    end

    def self.call(reports, options = {})
      new(reports, options).call
    end

    def self.match(*args)
      reconcile(*args)
    end

    def initialize(reports, options = {})
      @reports = reports
      @options = options.is_a?(Hash) ? options.dup : {}
    end

    def call
      scales = normalize_scales
      if scales.size != SCALE_COUNT
        raise ArgumentError,
              "ScaleChain expects exactly #{SCALE_COUNT} scale reports, got #{scales.size}"
      end

      product_groups = Hash.new { |hash, key| hash[key] = [[], [], []] }
      scales.each_with_index do |scale, scale_index|
        scale.weighings.each do |weighing|
          product_groups[weighing.product][scale_index] << weighing
        end
      end

      confirmed = []
      ambiguities = []
      warnings = []
      maximum_chain_count = 0

      product_groups.sort_by { |product, _groups| product.to_s }.each do |product, groups|
        outcome = reconcile_product(product, groups)
        confirmed.concat(outcome[:confirmed])
        ambiguities.concat(outcome[:ambiguities])
        warnings.concat(outcome[:warnings])
        maximum_chain_count += outcome[:maximum]
      end

      confirmed.sort_by! { |chain| chain.members.first.position }

      pair_diffs = build_pair_diffs(scales) unless @options[:pair_diffs] == false

      confirmed_uids = {}
      confirmed.flat_map { |chain| chain.members.map(&:uid) }.each { |uid| confirmed_uids[uid] = true }
      unconfirmed = scales.flat_map(&:weighings).reject { |weighing| confirmed_uids.key?(weighing.uid) }

      Result.new(
        confirmed_chains: confirmed,
        ambiguities: ambiguities,
        warnings: warnings,
        pair_diffs: pair_diffs || [],
        maximum_chain_count: maximum_chain_count,
        scale_ids: scales.map(&:id),
        scales: scales,
        unconfirmed_records: unconfirmed
      )
    end

    alias reconcile call

    # Intersection of any number of inclusive intervals; nil when empty.
    def self.intersect_intervals(intervals)
      lower = nil
      upper = nil
      intervals.each do |interval|
        low, high = interval
        lower = low if lower.nil? || low > lower
        upper = high if upper.nil? || high < upper
      end
      return nil if lower.nil? || upper.nil? || lower > upper

      [lower, upper].freeze
    end

    # Midpoint of an interval, used as the nominal reading for legacy diffs.
    def self.midpoint(interval)
      low, high = interval
      (low + high) / 2.0
    end

    # Render numeric endpoints without a trailing .0 for integral floats.
    def self.format_number(number)
      if number.is_a?(Float) && number == number.to_i
        number.to_i.to_s
      else
        number.to_s
      end
    end

    private

    def self.split_arguments(args)
      options = {}
      if args.last.is_a?(Hash) && (args.last.keys - OPTION_KEYS).empty?
        options = args.pop
      end

      reports =
        case args.size
        when 1 then args.first
        when SCALE_COUNT then args
        else
          raise ArgumentError,
                'ScaleChain.reconcile expects one reports argument, three scale reports, or reports plus options'
        end

      [options, reports]
    end

    def normalize_scales
      case @reports
      when Hash
        scale_ids = @options[:scales] || @reports.keys
        scale_ids.map.with_index do |scale_id, index|
          build_scale(scale_id, @reports[scale_id], index)
        end
      when Array
        if flat_weighing_list?(@reports)
          group_flat_weighings(@reports)
        else
          scale_ids = @options[:scales] || DEFAULT_SCALE_IDS
          @reports.each_with_index.map do |report, index|
            build_scale(scale_ids[index] || index + 1, report, index)
          end
        end
      else
        raise ArgumentError, 'reports must be an array of three scale reports or a hash keyed by source scale'
      end
    end

    def flat_weighing_list?(reports)
      reports.all? do |item|
        item.is_a?(Weighing) || (item.is_a?(Hash) && scale_identifier?(item))
      end
    end

    def scale_identifier?(hash)
      fetch_key(hash, :scale, :source, :meter, :scale_id, :秤, :源秤, :台).present?
    end

    def group_flat_weighings(reports)
      supplied_ids = reports.map do |descriptor|
        descriptor.is_a?(Weighing) ? descriptor.scale : fetch_key(descriptor, :scale, :source, :meter, :scale_id, :秤, :源秤, :台)
      end
      scale_ids = @options[:scales] || supplied_ids.uniq
      scale_index_of = scale_ids.each_with_index.to_h

      scales = scale_ids.map { |scale_id| Scale.new(scale_id, []) }
      scales_by_id = scales.each_with_object({}) { |scale, hash| hash[scale.id] = scale }

      reports.each_with_index do |descriptor, position|
        source_id = descriptor.is_a?(Weighing) ? descriptor.scale : fetch_key(descriptor, :scale, :source, :meter, :scale_id, :秤, :源秤, :台)
        scale_index = scale_index_of[source_id]
        weighing = build_weighing(descriptor, scale: source_id, scale_index: scale_index, position: position)
        scales_by_id[source_id].weighings << weighing
      end

      scales
    end

    def build_scale(scale_id, report, scale_index)
      descriptors =
        case report
        when nil then []
        when Array then report
        when Weighing then [report]
        when Hash then [report]
        else
          raise ArgumentError, "scale #{scale_id.inspect} report must be an array of weighing descriptors"
        end

      weighings = descriptors.each_with_index.map do |descriptor, position|
        build_weighing(descriptor, scale: scale_id, scale_index: scale_index, position: position)
      end
      Scale.new(scale_id, weighings)
    end

    def build_weighing(descriptor, scale:, scale_index:, position:)
      default_product = @options[:default_product] || @options[:product]
      default_tolerance = @options[:tolerance] || @options[:reading_tolerance] || @options[:numeric_tolerance]

      case descriptor
      when Weighing
        return descriptor if descriptor.scale == scale && descriptor.scale_index == scale_index

        Weighing.new(
          scale: scale || descriptor.scale,
          scale_index: scale_index || descriptor.scale_index,
          position: position,
          occurrence: descriptor.occurrence,
          product: descriptor.product,
          interval: descriptor.interval,
          reading: descriptor.reading,
          raw: descriptor.raw
        )
      when Hash
        build_hash_weighing(descriptor, scale, scale_index, position, default_product, default_tolerance)
      when Array, Range, Numeric
        build_simple_weighing(descriptor, scale, scale_index, position, default_product, default_tolerance)
      else
        raise ArgumentError, "unsupported weighing descriptor: #{descriptor.inspect}"
      end
    end

    def build_hash_weighing(data, scale, scale_index, position, default_product, default_tolerance)
      source = fetch_key(data, :scale, :source, :meter, :scale_id, :秤, :源秤, :台) || scale
      occurrence = normalize_occurrence(fetch_key(
        data, :occurrence, :seq, :sequence, :no, :number, :order, :factory_order,
        :发生号, :序号, :出厂序
      ))
      product = normalize_product(fetch_key(
        data, :product, :product_code, :product_id, :item, :sku, :code, :品号, :产品号, :产品
      ) || default_product)

      interval = interval_from_keys(data)
      reading = fetch_key(data, :reading, :value, :weight, :reported_value, :读数, :重量, :示值, :称量)
      tolerance = fetch_key(data, :tolerance, :tol, :allowed_tolerance, :误差, :公差, :允许误差) || default_tolerance

      if interval.nil? && reading.is_a?(Numeric) && tolerance.is_a?(Numeric)
        interval = normalize_interval([reading - tolerance, reading + tolerance])
      end
      if interval.nil? && reading.is_a?(Numeric)
        interval = normalize_interval([reading, reading])
      end
      if interval.nil?
        raise ArgumentError, "weighing descriptor #{data.inspect} must provide an interval or a reading"
      end

      reading ||= ScaleChain.midpoint(interval)
      occurrence ||= position + 1

      Weighing.new(
        scale: source,
        scale_index: scale_index,
        position: position,
        occurrence: occurrence,
        product: product,
        interval: interval,
        reading: reading,
        raw: data
      )
    end

    def build_simple_weighing(descriptor, scale, scale_index, position, default_product, default_tolerance)
      interval =
        case descriptor
        when Array, Range then normalize_interval(descriptor)
        when Numeric
          if default_tolerance.is_a?(Numeric)
            normalize_interval([descriptor - default_tolerance, descriptor + default_tolerance])
          else
            normalize_interval([descriptor, descriptor])
          end
        end

      Weighing.new(
        scale: scale,
        scale_index: scale_index,
        position: position,
        occurrence: position + 1,
        product: normalize_product(default_product),
        interval: interval,
        reading: descriptor.is_a?(Numeric) ? descriptor : ScaleChain.midpoint(interval),
        raw: descriptor
      )
    end

    def interval_from_keys(data)
      explicit = fetch_key(
        data, :interval, :range, :allowed_range, :interval_range, :区间, :允许区间, :允许范围, :范围
      )
      return normalize_interval(explicit) if explicit

      low = fetch_key(data, :low, :lower, :lower_bound, :min, :lo, :下限, :下界)
      high = fetch_key(data, :high, :upper, :upper_bound, :max, :hi, :上限, :上界)
      return normalize_interval([low, high]) if low.is_a?(Numeric) && high.is_a?(Numeric)

      nil
    end

    def normalize_interval(value)
      interval =
        case value
        when Array then value.first(2)
        when Range then [value.begin, value.end]
        when Hash then interval_from_keys(value)
        else
          raise ArgumentError, "invalid interval: #{value.inspect}"
        end

      unless interval.is_a?(Array) && interval.size == 2 &&
             interval[0].is_a?(Numeric) && interval[1].is_a?(Numeric)
        raise ArgumentError, "interval must be a pair of numeric bounds, got #{value.inspect}"
      end

      [interval[0], interval[1]].sort.freeze
    end

    def normalize_product(value)
      return nil if value.nil?

      value.is_a?(Symbol) ? value.to_s : value
    end

    def normalize_occurrence(value)
      return nil if value.nil?

      if value.is_a?(Numeric)
        value.to_i
      elsif value.to_s =~ /\A\d+\z/
        value.to_s.to_i
      else
        value
      end
    end

    def fetch_key(hash, *keys)
      keys.each do |key|
        return hash[key] if hash.key?(key)

        string_key = key.to_s
        return hash[string_key] if hash.key?(string_key)

        symbol_key = string_key.to_sym
        return hash[symbol_key] if hash.key?(symbol_key)
      end
      nil
    end

    def reconcile_product(product, groups)
      first_scale, second_scale, third_scale = groups
      candidates = []
      warnings = []

      first_scale.each_with_index do |weighing_a, index_a|
        second_scale.each_with_index do |weighing_b, index_b|
          pair_ab = ScaleChain.intersect_intervals([weighing_a.interval, weighing_b.interval])

          third_scale.each_with_index do |weighing_c, index_c|
            triple = ScaleChain.intersect_intervals(
              [weighing_a.interval, weighing_b.interval, weighing_c.interval]
            )

            if triple
              chain = Chain.new([weighing_a, weighing_b, weighing_c])
              candidates << Candidate.new(index_a, index_b, index_c, chain)
            elsif pair_ab &&
                  ScaleChain.intersect_intervals([weighing_b.interval, weighing_c.interval])
              warnings << build_empty_intersection_warning(
                product, [weighing_a, weighing_b, weighing_c], pair_ab
              )
            end
          end
        end
      end

      maximum, optimal = optimal_candidates(
        candidates, first_scale.size, second_scale.size, third_scale.size
      )

      forced = []
      optional = []
      optimal.each do |candidate|
        is_forced = optimal.all? do |other|
          candidate.equal?(other) || compatible_candidates?(candidate, other)
        end
        if is_forced
          forced << candidate
        else
          optional << candidate
        end
      end

      components = conflict_components(optional)
      ambiguities = components.sort_by { |component| component.map(&:i).min }.map do |component|
        Ambiguity.new(
          component.sort_by { |candidate| [candidate.i, candidate.j, candidate.k] }.map(&:chain)
        )
      end

      {
        maximum: maximum,
        confirmed: forced.map(&:chain),
        ambiguities: ambiguities,
        warnings: warnings
      }
    end

    def optimal_candidates(candidates, count_a, count_b, count_c)
      stride_z = count_c + 1
      stride_y = (count_b + 1) * stride_z
      total = (count_a + 1) * stride_y
      index_at = ->(x, y, z) { x * stride_y + y * stride_z + z }

      feasible = Array.new(total)
      candidates.each do |candidate|
        feasible[index_at.call(candidate.i + 1, candidate.j + 1, candidate.k + 1)] = true
      end

      dp = Array.new(total, 0)
      (1..count_a).each do |x|
        (1..count_b).each do |y|
          (1..count_c).each do |z|
            best = dp[index_at.call(x - 1, y, z)]

            skip_y = dp[index_at.call(x, y - 1, z)]
            best = skip_y if skip_y > best

            skip_z = dp[index_at.call(x, y, z - 1)]
            best = skip_z if skip_z > best

            if feasible[index_at.call(x, y, z)]
              matched = 1 + dp[index_at.call(x - 1, y - 1, z - 1)]
              best = matched if matched > best
            end

            dp[index_at.call(x, y, z)] = best
          end
        end
      end

      maximum = dp[index_at.call(count_a, count_b, count_c)]

      suffix = Array.new(total, 0)
      count_a.downto(0) do |x|
        count_b.downto(0) do |y|
          count_c.downto(0) do |z|
            best = 0
            best = suffix[index_at.call(x + 1, y, z)] if x < count_a

            if y < count_b
              value = suffix[index_at.call(x, y + 1, z)]
              best = value if value > best
            end

            if z < count_c
              value = suffix[index_at.call(x, y, z + 1)]
              best = value if value > best
            end

            if x < count_a && y < count_b && z < count_c &&
               feasible[index_at.call(x + 1, y + 1, z + 1)]
              matched = 1 + suffix[index_at.call(x + 1, y + 1, z + 1)]
              best = matched if matched > best
            end

            suffix[index_at.call(x, y, z)] = best
          end
        end
      end

      optimal = candidates.select do |candidate|
        dp[index_at.call(candidate.i, candidate.j, candidate.k)] + 1 +
          suffix[index_at.call(candidate.i + 1, candidate.j + 1, candidate.k + 1)] == maximum
      end

      [maximum, optimal]
    end

    def conflict_components(candidates)
      adjacency = candidates.each_with_object({}) { |candidate, hash| hash[candidate] = [] }

      candidates.each_with_index do |candidate, index|
        candidates[(index + 1)..-1].each do |other|
          next if compatible_candidates?(candidate, other)

          adjacency[candidate] << other
          adjacency[other] << candidate
        end
      end

      components = []
      visited = {}
      candidates.each do |start|
        next if visited[start]

        component = []
        stack = [start]
        while stack.any?
          current = stack.pop
          next if visited[current]

          visited[current] = true
          component << current
          adjacency[current].each { |neighbor| stack << neighbor unless visited[neighbor] }
        end
        components << component
      end

      components
    end

    def compatible_candidates?(left, right)
      forward = left.i < right.i && left.j < right.j && left.k < right.k
      backward = left.i > right.i && left.j > right.j && left.k > right.k
      forward || backward
    end

    def build_empty_intersection_warning(product, rows, pair_ab)
      weighing_a, weighing_b, weighing_c = rows
      pair_bc = ScaleChain.intersect_intervals([weighing_b.interval, weighing_c.interval])
      pair_intervals = [
        { from: weighing_a.scale, to: weighing_b.scale, interval: pair_ab },
        { from: weighing_b.scale, to: weighing_c.scale, interval: pair_bc }
      ]
      message = "品号 #{product}：#{weighing_a.ref}、#{weighing_b.ref}、#{weighing_c.ref} " \
                '的相邻区间都能对上，但三台区间没有共同真值，不能确认为同一工件'
      Warning.new(:empty_common_interval, product, rows, pair_intervals, message)
    end

    def build_pair_diffs(scales)
      pair_tolerance = @options[:pair_tolerance] ||
                       @options[:pair_numeric_tolerance] ||
                       @options[:numeric_tolerance]

      [0, 1].map do |index|
        left_readings = scales[index].weighings.map(&:reading)
        right_readings = scales[index + 1].weighings.map(&:reading)

        diff_options = { strict: false }
        diff_options[:numeric_tolerance] = pair_tolerance if pair_tolerance.is_a?(Numeric)

        {
          from: scales[index].id,
          to: scales[index + 1].id,
          diff: Hashdiff.diff(left_readings, right_readings, diff_options)
        }
      end
    end
  end

  # Convenience aliases for the reconciler entry point.
  ScaleReconciler = ScaleChain
  ChainReconciler = ScaleChain
  CrossScaleReconciler = ScaleChain
  ScaleChainReconciler = ScaleChain

  def self.reconcile_scale_chains(reports, options = {})
    ScaleChain.reconcile(reports, options)
  end

  def self.reconcile(*args)
    ScaleChain.reconcile(*args)
  end

  def self.scale_chain(reports, options = {})
    ScaleChain.reconcile(reports, options)
  end

  def self.scale_chain_reconcile(reports, options = {})
    ScaleChain.reconcile(reports, options)
  end

  def self.cross_scale_chains(reports, options = {})
    ScaleChain.reconcile(reports, options)
  end

  def self.cross_scale_reconcile(reports, options = {})
    ScaleChain.reconcile(reports, options)
  end

  def self.scale_chains(reports, options = {})
    ScaleChain.reconcile(reports, options)
  end
end
