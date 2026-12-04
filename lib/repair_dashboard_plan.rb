# frozen_string_literal: true

# 返修率看板「日班 [9,11)」与「全班 [9,13)」双窗共同取数计划的领域模型。
#
# 本文件只编码题目约定的取数规则，不依赖 ActiveRecord / 数据库：
#   1. 时间窗一律半开 [start, end)：起点时刻计入，终点时刻不计入；
#   2. Ruby Rollup 汇总桶必须整桶采用，不得把一个计数桶拆成几段；
#      原明细只按被许可的时间区间切分；
#   3. 同一只读源第一次打开付统一费用，已取来源在不同报表间复用不再收费；
#   4. 同一看板发布的两个窗必须落在同一份经批准的数据修订上；
#   5. 单个窗内同一物理批次（batch_id）只能计一次。
module RepairDashboard
  REVISION_APPROVED_R1 = "approved-rev-20261204-r1"
  REVISION_ALT_R2 = "revision-20261204-r2"

  module Clock
    def self.utc(year, month, day, hour, minute = 0, second = 0)
      Time.utc(year, month, day, hour, minute, second)
    end
  end

  # 半开时间窗 [start_at, end_at)
  class Window
    attr_reader :label, :start_at, :end_at

    def initialize(label, start_at, end_at)
      raise ArgumentError, "window start #{start_at} must be before end #{end_at}" unless start_at < end_at
      @label = label
      @start_at = start_at
      @end_at = end_at
    end

    def include?(time)
      start_at <= time && time < end_at
    end

    def notation
      "[#{clock(start_at)}, #{clock(end_at)})"
    end

    def hour_label
      "#{start_at.strftime("%H:%M")}-#{end_at.strftime("%H:%M")}"
    end

    def ==(other)
      other.is_a?(Window) && start_at == other.start_at && end_at == other.end_at
    end
    alias eql? ==

    def hash
      [start_at, end_at].hash
    end

    def inspect
      "#<RepairDashboard::Window #{label} #{notation}>"
    end

    private

    def clock(time)
      time.utc.strftime("%H:%M:%S")
    end
  end

  # 可核计数对：repair = 返修数（分子），inspected = 实检数（分母）。
  class CountPair
    attr_reader :repair, :inspected

    def initialize(repair, inspected)
      unless repair.is_a?(Integer) && inspected.is_a?(Integer) && repair >= 0 && inspected >= 0
        raise ArgumentError, "count pair must be non-negative integers, got #{repair.inspect}, #{inspected.inspect}"
      end
      @repair = repair
      @inspected = inspected
    end

    def +(other)
      CountPair.new(repair + other.repair, inspected + other.inspected)
    end

    def rate
      return nil if inspected.zero?
      repair.to_f / inspected
    end

    def rate_percent(decimals = 2)
      rate ? (rate * 100).round(decimals) : nil
    end

    def verifiable?
      inspected.positive?
    end

    def to_s
      "#{repair}/#{inspected}"
    end

    def ==(other)
      other.is_a?(CountPair) && repair == other.repair && inspected == other.inspected
    end
    alias eql? ==

    def hash
      [repair, inspected].hash
    end

    def to_h
      { repair: repair, inspected: inspected, rate: rate, rate_percent: rate_percent }
    end
  end

  # 只读数据源。open_fee 为该源第一次打开时的统一费用（以“读”为单位计价）。
  class Source
    attr_reader :id, :open_fee, :kind

    def initialize(id, open_fee:, kind: :detail)
      raise ArgumentError, "open_fee must be non-negative" if open_fee.negative?
      @id = id
      @open_fee = open_fee
      @kind = kind
    end
  end

  # 取数费用台账：同一源只在首次 open 计费；之后跨报表复用记 0。
  class Ledger
    Entry = Struct.new(:source_id, :action, :units, :detail, keyword_init: true) do
      def to_h
        { source_id: source_id, action: action, units: units, detail: detail }
      end
    end

    def initialize
      @opened = {}
      @entries = []
    end

    def open(source)
      if @opened[source.id]
        @entries << Entry.new(source_id: source.id, action: :reuse, units: 0,
                              detail: "已取来源在不同报表复用，不再收费")
        0
      else
        @opened[source.id] = true
        @entries << Entry.new(source_id: source.id, action: :open, units: source.open_fee,
                              detail: "第一次打开只读源 #{source.id}，付统一费用 #{source.open_fee}")
        source.open_fee
      end
    end

    def reads(source, count, unit_cost: 1)
      raise ArgumentError, "read count must be non-negative" if count.negative?
      units = count * unit_cost
      @entries << Entry.new(source_id: source.id, action: :read, units: units,
                            detail: "#{count} 次读 × 每次 #{unit_cost} 读单位（独立汇总）")
      units
    end

    def total
      @entries.sum(&:units)
    end

    def entries
      @entries.dup
    end

    def to_h
      { total_cost: total, entries: entries.map(&:to_h) }
    end
  end

  # Rollup 桶入口。paired 桶同时保存返修数/实检数（新桶）；
  # percent_only 桶只保存百分比（旧桶），没有可核分子分母。
  class Bucket
    attr_reader :id, :name, :interval, :start_at, :end_at, :revision, :source_id,
                :pair, :rate_percent

    def initialize(id:, start_at:, end_at:, revision:, source_id:,
                   name: "repair_bucket", interval: "120m", pair: nil, rate_percent: nil)
      raise ArgumentError, "bucket #{id} must carry a count pair or a percent value" if pair.nil? && rate_percent.nil?
      raise ArgumentError, "bucket #{id} cannot carry both pair and percent" if !pair.nil? && !rate_percent.nil?
      @id = id
      @name = name
      @interval = interval
      @start_at = start_at
      @end_at = end_at
      @revision = revision
      @source_id = source_id
      @pair = pair
      @rate_percent = rate_percent
    end

    def paired?
      !@pair.nil?
    end

    def percent_only?
      @pair.nil?
    end

    def window(label = name)
      Window.new(label, @start_at, @end_at)
    end

    def aligns?(window)
      @start_at == window.start_at && @end_at == window.end_at
    end

    def to_h
      {
        id: id, name: name, interval: interval,
        bucket: "[#{@start_at.utc.strftime("%H:%M")}, #{@end_at.utc.strftime("%H:%M")})",
        revision: revision, source_id: source_id, kind: paired? ? "paired_counts" : "percent_only",
        pair: pair&.to_s, rate_percent: rate_percent
      }
    end
  end

  # 原明细事件：一行 = 一次实物扫描/到货记录；同一 batch_id 可能有多行（重复扫描）。
  Event = Struct.new(:batch_id, :arrived_at, :inspected, :repaired, :revision, :segment,
                     keyword_init: true) do
    def inspected?
      inspected == true || inspected == 1
    end

    def repaired?
      repaired == true || repaired == 1
    end

    def to_h
      {
        batch_id: batch_id,
        arrived_at: arrived_at.utc.strftime("%Y-%m-%d %H:%M:%S"),
        inspected: inspected, repaired: repaired,
        revision: revision, segment: segment
      }
    end
  end

  # 原明细只读源的内存实现：按半开许可区间切分，并按物理批次去重。
  class DetailArchive
    attr_reader :source, :events

    def initialize(source, events)
      @source = source
      @events = events
    end

    def events_in(window, revision: nil)
      @events.select do |event|
        window.include?(event.arrived_at) && (revision.nil? || event.revision == revision)
      end
    end

    # 窗内同批实物不重复计：每个 batch_id 只算一个被检/返修批次。
    def counts_for(window, revision: nil)
      grouped = events_in(window, revision:).group_by(&:batch_id)
      inspected_batches = grouped.count { |_batch_id, rows| rows.any?(&:inspected?) }
      repaired_batches = grouped.count { |_batch_id, rows| rows.any?(&:repaired?) }
      CountPair.new(repaired_batches, inspected_batches)
    end

    # 对照口径：不去重的事件行数（仅用于验证去重规则确实改变结果）。
    def raw_row_counts_for(window, revision: nil)
      rows = events_in(window, revision:)
      CountPair.new(rows.count(&:repaired?), rows.count(&:inspected?))
    end

    def revisions_in(window)
      events_in(window).map(&:revision).uniq.sort
    end
  end

  # 一个看板发布所需的全部取数素材。
  Catalog = Struct.new(:day_window, :full_window, :segments, :buckets, :detail,
                        :summary_source, :summary_reads, :summary_pair,
                        keyword_init: true)

  SegmentTrace = Struct.new(:segment, :bucket, :adopted_pair, :detail_pair, :status,
                             :revision, :note, keyword_init: true) do
    def verified?
      status == :verified
    end

    def to_h
      {
        segment: segment.notation, label: segment.label, status: status, revision: revision,
        adopted_pair: adopted_pair&.to_s, detail_pair: detail_pair&.to_s, note: note
      }
    end
  end

  WindowAnalysis = Struct.new(:window, :traces, :pair, :verifiable, :missing_segments,
                              :revision_ids, :warnings, keyword_init: true) do
    def to_h
      {
        window: window.inspect, pair: pair&.to_s, rate_percent: pair&.rate_percent,
        verifiable: verifiable, missing_segments: missing_segments.map(&:notation),
        revision_ids: revision_ids, warnings: warnings, traces: traces.map(&:to_h)
      }
    end
  end

  # 逐段核对「整桶入口 vs 明细切片」，给出每窗的已核覆盖与半开缺段。
  class CoverageAnalyzer
    def initialize(catalog)
      @catalog = catalog
    end

    def analyze(window)
      segments = @catalog.segments
                        .select { |seg| window.start_at <= seg.start_at && seg.end_at <= window.end_at }
                        .sort_by(&:start_at)

      traces = segments.map { |segment| trace_segment(segment) }
      verified_pairs = traces.select(&:verified?).map(&:adopted_pair)
      pair = verified_pairs.reduce(CountPair.new(0, 0)) { |acc, candidate| acc + candidate }

      missing = traces.reject(&:verified?).map(&:segment)
      warnings = traces.flat_map { |trace| trace.note ? [trace.note] : [] }
      revisions = traces.map(&:revision).compact.uniq

      WindowAnalysis.new(
        window: window,
        traces: traces,
        pair: missing.empty? ? pair : (verified_pairs.any? ? pair : nil),
        verifiable: missing.empty?,
        missing_segments: missing,
        revision_ids: revisions,
        warnings: warnings
      )
    end

    private

    def trace_segment(segment)
      bucket = @catalog.buckets.find { |candidate| candidate.aligns?(segment) }
      detail_pair = @catalog.detail.counts_for(segment, revision: bucket&.revision)
      detail_has_rows = @catalog.detail.events_in(segment).any?

      if bucket.nil?
        if detail_has_rows
          return SegmentTrace.new(segment: segment, bucket: nil, adopted_pair: detail_pair,
                                  detail_pair: detail_pair, status: :detail_sliced,
                                  revision: @catalog.detail.revisions_in(segment).first,
                                  note: "无桶入口，按许可区间切原明细得到计数对")
        end
        return SegmentTrace.new(segment: segment, bucket: nil, adopted_pair: nil,
                                detail_pair: nil, status: :missing, revision: nil,
                                note: "该半开段既无计数桶也无明细，覆盖缺失")
      end

      if bucket.percent_only?
        return SegmentTrace.new(segment: segment, bucket: bucket, adopted_pair: nil,
                                detail_pair: detail_has_rows ? detail_pair : nil,
                                status: :percent_only, revision: bucket.revision,
                                note: "旧桶 #{bucket.id} 只存百分比 #{bucket.rate_percent}%，" \
                                      "缺实检数（分母），返修数（分子）同样不可核；整桶采用率值但不得合成计数对")
      end

      adopted = bucket.pair
      if detail_has_rows && detail_pair != adopted
        return SegmentTrace.new(segment: segment, bucket: bucket, adopted_pair: adopted,
                                detail_pair: detail_pair, status: :conflict, revision: bucket.revision,
                                note: "桶对 #{adopted} 与明细切片 #{detail_pair} 不一致，需人工裁决")
      end

      SegmentTrace.new(segment: segment, bucket: bucket, adopted_pair: adopted,
                       detail_pair: detail_has_rows ? detail_pair : nil, status: :verified,
                       revision: bucket.revision,
                       note: "新计数桶整桶采用 #{adopted}，与半开明细切片（同批去重）一致")
    end
  end

  # 联合发布修订闸门：两个窗用到的全部段必须指向同一份经批准修订。
  class RevisionGate
    Decision = Struct.new(:publishable, :decision, :reason, :revisions, keyword_init: true)

    def self.evaluate(analyses, approved_revision: nil)
      revisions = analyses.flat_map(&:revision_ids).uniq.sort
      expected = approved_revision || (revisions.size == 1 ? revisions.first : nil)

      if revisions.empty?
        return Decision.new(publishable: false, decision: :blocked, revisions: revisions,
                            reason: "两个窗都没有可追溯的修订标记，不能联合签发给同一看板")
      end

      if revisions.size == 1 && (approved_revision.nil? || revisions.first == approved_revision)
        return Decision.new(publishable: true, decision: :signed, revisions: revisions,
                            reason: "两个窗的全部段同属经批准修订 #{revisions.first}，可联合签发")
      end

      Decision.new(publishable: false, decision: :blocked, revisions: revisions,
                   reason: "修订不一致：两窗要求同一份经批准修订，实际出现 #{revisions.join(", ")}；" \
                           "各窗数字虽可各自拼出，也不能一起签给同一看板发布")
    end
  end

  # 取数方案对比：分开采购（不共享已取来源） vs 共同计划（明细源打开一次、两窗复用）。
  class PlanComparison
    ModeResult = Struct.new(:mode, :total_cost, :ledger, :day_pair, :full_pair,
                             :day_route, :full_route, keyword_init: true)

    # 各报表独立选自己最便宜的可行路线：
    #   日班：独立汇总 2 读（3/20）vs 明细首开 3 -> 选汇总，花 2；
    #   全班：独立汇总不覆盖 [11,13)，只能打开明细源，花 3。
    # 两个报表用的是不同源，费用相加 = 5。
    def self.separate(catalog)
      ledger = Ledger.new
      summary = catalog.summary_source

      day_cost = ledger.reads(summary, catalog.summary_reads)
      day_pair = catalog.summary_pair

      detail = catalog.detail.source
      full_cost = ledger.open(detail)
      full_pair = catalog.detail.counts_for(catalog.day_window) +
                  catalog.detail.counts_for(Scenario::LATE_WINDOW)

      ModeResult.new(
        mode: :separate_without_sharing,
        total_cost: ledger.total,
        ledger: ledger,
        day_pair: day_pair,
        full_pair: full_pair,
        day_route: "独立汇总 #{summary.id}：#{catalog.summary_reads} 读，费用 #{day_cost}，整桶采用 #{day_pair}",
        full_route: "原明细源 #{detail.id}：首次打开费 #{full_cost}，切片 [9,11)+[11,13) 去重汇总 #{full_pair}"
      )
    end

    # 共同取数计划：只打开明细源一次（费用 3），日班与全班复用已取来源，边际费用 0。
    def self.shared(catalog)
      ledger = Ledger.new
      detail = catalog.detail.source
      open_cost = ledger.open(detail)

      day_pair = catalog.detail.counts_for(catalog.day_window)
      late_pair = catalog.detail.counts_for(Scenario::LATE_WINDOW)
      full_pair = day_pair + late_pair

      ledger.open(detail) # 第二个报表再次使用同一已取源 -> reuse 0（台账留痕）

      ModeResult.new(
        mode: :shared_detail_source,
        total_cost: ledger.total,
        ledger: ledger,
        day_pair: day_pair,
        full_pair: full_pair,
        day_route: "复用已打开的 #{detail.id}，按 [9,11) 半开切片并按 batch_id 去重 -> #{day_pair}（边际 0）",
        full_route: "同一来源按 [9,11) 与 [11,13) 两段切分后相加 -> #{day_pair} + #{late_pair} = #{full_pair}（打开费仅 #{open_cost} 一次）"
      )
    end
  end

  # 题目固定场景的数据工厂：两对分开存的计数桶 + 边界时刻到货的原明细。
  module Scenario
    T09 = Clock.utc(2026, 12, 4, 9, 0, 0)
    T11 = Clock.utc(2026, 12, 4, 11, 0, 0)
    T13 = Clock.utc(2026, 12, 4, 13, 0, 0)
    T085959 = Clock.utc(2026, 12, 4, 8, 59, 59)

    DAY_WINDOW = Window.new("日班", T09, T11)
    LATE_WINDOW = Window.new("晚段", T11, T13)
    FULL_WINDOW = Window.new("全班", T09, T13)

    DAY_PAIR = CountPair.new(3, 20)
    LATE_PAIR = CountPair.new(1, 10)
    FULL_PAIR = DAY_PAIR + LATE_PAIR # 4/30

    DETAIL_SOURCE = Source.new("repair_detail_archive", open_fee: 3, kind: :detail)
    SUMMARY_SOURCE = Source.new("day_shift_independent_summary", open_fee: 0, kind: :summary)

    # 边界与去重陷阱都在这张事件清单里：
    #   09:00:00 整到货计入日班起点；11:00:00 整到货归晚段桶；13:00:00 整到货被全班终点排除；
    #   B-D1-R-1020 与 B-D1-N-1000 各有两行同批扫描，去重后各只计一次。
    def self.events(day_revision: REVISION_APPROVED_R1, late_revision: REVISION_APPROVED_R1)
      rows = [
        # 日班 [09,11)：20 个不同实物批次，其中 3 批返修（含 09:00 整点边界批）
        ["B-D1-R-0900", T09,        1, 1, "day"],
        ["B-D1-R-0930", Clock.utc(2026, 12, 4, 9, 30), 1, 1, "day"],
        ["B-D1-R-1020", Clock.utc(2026, 12, 4, 10, 20), 1, 1, "day"],
        ["B-D1-R-1020", Clock.utc(2026, 12, 4, 10, 20, 9), 1, 1, "day"],
        ["B-D1-N-0905", Clock.utc(2026, 12, 4, 9, 5),  1, 0, "day"],
        ["B-D1-N-0910", Clock.utc(2026, 12, 4, 9, 10), 1, 0, "day"],
        ["B-D1-N-0915", Clock.utc(2026, 12, 4, 9, 15), 1, 0, "day"],
        ["B-D1-N-0920", Clock.utc(2026, 12, 4, 9, 20), 1, 0, "day"],
        ["B-D1-N-0925", Clock.utc(2026, 12, 4, 9, 25), 1, 0, "day"],
        ["B-D1-N-0940", Clock.utc(2026, 12, 4, 9, 40), 1, 0, "day"],
        ["B-D1-N-0945", Clock.utc(2026, 12, 4, 9, 45), 1, 0, "day"],
        ["B-D1-N-0950", Clock.utc(2026, 12, 4, 9, 50), 1, 0, "day"],
        ["B-D1-N-1000", Clock.utc(2026, 12, 4, 10, 0),  1, 0, "day"],
        ["B-D1-N-1000", Clock.utc(2026, 12, 4, 10, 0, 30), 1, 0, "day"],
        ["B-D1-N-1005", Clock.utc(2026, 12, 4, 10, 5),  1, 0, "day"],
        ["B-D1-N-1010", Clock.utc(2026, 12, 4, 10, 10), 1, 0, "day"],
        ["B-D1-N-1015", Clock.utc(2026, 12, 4, 10, 15), 1, 0, "day"],
        ["B-D1-N-1030", Clock.utc(2026, 12, 4, 10, 30), 1, 0, "day"],
        ["B-D1-N-1040", Clock.utc(2026, 12, 4, 10, 40), 1, 0, "day"],
        ["B-D1-N-1045", Clock.utc(2026, 12, 4, 10, 45), 1, 0, "day"],
        ["B-D1-N-1050", Clock.utc(2026, 12, 4, 10, 50), 1, 0, "day"],
        ["B-D1-N-1055", Clock.utc(2026, 12, 4, 10, 55), 1, 0, "day"],
        # 晚段 [11,13)：10 个不同批次，1 批返修；11:00:00 整点有 3 批到货（含返修批）
        ["B-D2-R-1100", T11,                  1, 1, "late"],
        ["B-D2-N-1100A", T11,                 1, 0, "late"],
        ["B-D2-N-1100B", T11,                 1, 0, "late"],
        ["B-D2-N-1115", Clock.utc(2026, 12, 4, 11, 15), 1, 0, "late"],
        ["B-D2-N-1130", Clock.utc(2026, 12, 4, 11, 30), 1, 0, "late"],
        ["B-D2-N-1200", Clock.utc(2026, 12, 4, 12, 0),  1, 0, "late"],
        ["B-D2-N-1215", Clock.utc(2026, 12, 4, 12, 15), 1, 0, "late"],
        ["B-D2-N-1230", Clock.utc(2026, 12, 4, 12, 30), 1, 0, "late"],
        ["B-D2-N-1245", Clock.utc(2026, 12, 4, 12, 45), 1, 0, "late"],
        ["B-D2-N-1255", Clock.utc(2026, 12, 4, 12, 55), 1, 0, "late"],
        # 窗外边界到货：08:59:59（起点前）与 13:00:00 整点（终点，半开排除）/13:05
        ["B-X-PRE-0859", T085959,             1, 1, "outside"],
        ["B-X-POST-1300-R", T13,               1, 1, "outside"],
        ["B-X-POST-1300-N", T13,               1, 0, "outside"],
        ["B-X-POST-1305", Clock.utc(2026, 12, 4, 13, 5), 1, 0, "outside"]
      ]

      rows.map do |batch_id, arrived_at, inspected, repaired, segment|
        revision =
          case segment
          when "day" then day_revision
          when "late" then late_revision
          else REVISION_APPROVED_R1
          end
        Event.new(batch_id: batch_id, arrived_at: arrived_at, inspected: inspected,
                  repaired: repaired, revision: revision, segment: segment)
      end
    end

    # 新桶入口：两对计数分开存（每个半开桶一行，分子分母齐全）。
    def self.paired_buckets(day_revision: REVISION_APPROVED_R1,
                            late_revision: REVISION_APPROVED_R1)
      [
        Bucket.new(id: "bucket-day-[09,11)", name: "repair_count_pair", interval: "120m",
                   start_at: T09, end_at: T11, revision: day_revision,
                   source_id: DETAIL_SOURCE.id, pair: DAY_PAIR),
        Bucket.new(id: "bucket-late-[11,13)", name: "repair_count_pair", interval: "120m",
                   start_at: T11, end_at: T13, revision: late_revision,
                   source_id: DETAIL_SOURCE.id, pair: LATE_PAIR)
      ]
    end

    # 旧桶入口：晚段只剩百分比（10%），无分子分母。
    def self.legacy_late_bucket(revision: REVISION_APPROVED_R1, rate_percent: 10.0)
      Bucket.new(id: "legacy-rate-[11,13)", name: "repair_rate_percent_legacy",
                 interval: "120m", start_at: T11, end_at: T13, revision: revision,
                 source_id: "legacy_rollup_percent_bucket", rate_percent: rate_percent)
    end

    # 基线目录：两对新计数桶 + 完整边界明细，修订全部一致。
    def self.baseline_catalog
      Catalog.new(
        day_window: DAY_WINDOW,
        full_window: FULL_WINDOW,
        segments: [DAY_WINDOW, LATE_WINDOW],
        buckets: paired_buckets,
        detail: DetailArchive.new(DETAIL_SOURCE, events),
        summary_source: SUMMARY_SOURCE,
        summary_reads: 2,
        summary_pair: DAY_PAIR
      )
    end

    # 修订冲突目录：明细档 [9,11) 的桶标记与明细段标记改成另一修订，[11,13) 仍是批准修订 R1。
    def self.revision_conflict_catalog
      Catalog.new(
        day_window: DAY_WINDOW,
        full_window: FULL_WINDOW,
        segments: [DAY_WINDOW, LATE_WINDOW],
        buckets: paired_buckets(day_revision: REVISION_ALT_R2),
        detail: DetailArchive.new(DETAIL_SOURCE, events(day_revision: REVISION_ALT_R2)),
        summary_source: SUMMARY_SOURCE,
        summary_reads: 2,
        summary_pair: DAY_PAIR
      )
    end

    # 晚段退化目录：[11,13) 只剩百分比旧桶，晚段原明细不存在；日班一对计数与明细完整。
    def self.percent_only_late_catalog
      day_events = events.select { |event| event.segment == "day" || event.segment == "outside" }
      Catalog.new(
        day_window: DAY_WINDOW,
        full_window: FULL_WINDOW,
        segments: [DAY_WINDOW, LATE_WINDOW],
        buckets: [paired_buckets.first, legacy_late_bucket],
        detail: DetailArchive.new(DETAIL_SOURCE, day_events),
        summary_source: SUMMARY_SOURCE,
        summary_reads: 2,
        summary_pair: DAY_PAIR
      )
    end
  end
end
