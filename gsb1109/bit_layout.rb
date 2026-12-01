# frozen_string_literal: true

require "json"
require "digest"
require "csv"
require "rover"

# GSB1109-PERSONAL-41881
# 一张共用 Rover 独热位列表的布局求解、核验、审查区分与签封回放。
#
# 身份主键始终是 (原栏 field, 真实类别 category)；Rover 拼出的列名
# "#{field}_#{category}" 只作派生别名，绝不用作主键（分隔线拼接可能撞名）。
module BitLayout
  VERSION = "1.0.0"
  MANIFEST_SCHEMA = "gsb-bit-layout-manifest/1"

  # 原列身份：原栏 + 真实类别
  class ColumnId
    attr_reader :field, :category

    def initialize(field, category)
      @field = field.to_s
      @category = category.to_s
      @key = "#{@field}\u001F#{@category}"
    end

    def key = @key
    def rover_name = "#{field}_#{category}"
    def label = "#{field}/#{category}"

    def ==(other)
      other.is_a?(ColumnId) && other.key == key
    end
    alias eql? ==

    def hash = @key.hash
    def to_s = label
    def inspect = "#<BitLayout::ColumnId #{label} rover=#{rover_name}>"

    def to_h
      { "field" => field, "category" => category, "rover_name" => rover_name }
    end

    def self.from_key(key)
      field, category = key.split("\u001F", 2)
      new(field, category)
    end
  end

  # 一条模型登记：某模型在其原始特征向量的 position 位置使用某原列；
  # scope_regions 是该登记“真正读到”的业务行所在区段（模型声明范围 ∩ 信号使用区段）。
  Registration = Struct.new(
    :model_id, :model_label, :position, :column,
    :baseline, :trained_categories, :scope_regions, keyword_init: true
  ) do
    def rover_name = column.rover_name
    def key = column.key
  end

  # 一条批准的合法明细组合（批准的类别组合是交付出依据，不限于历史实测样本）
  LegalRow = Struct.new(:id, :region, :values, :tags, keyword_init: true) do
    def initialize(id:, region:, values:, tags: [])
      super(id: id.to_s, region: region.to_s, values: values.transform_keys(&:to_s), tags: tags.map(&:to_s))
    end

    def tag?(tag) = tags.include?(tag.to_s)

    def raw(field) = values[field.to_s]

    # 该原列在本行的原始独热位；缺报（nil/空串）返回 nil，交由审查口处理
    def bit_for(column)
      raw_value = values[column.field]
      return nil if raw_value.nil? || raw_value.to_s.strip.empty?

      raw_value.to_s == column.category ? 1 : 0
    end

    def canonical
      [id, region, values.keys.sort.map { |k| [k, values[k]] }]
    end
  end

  # 共享槽冲突：哪两条原信号列、在哪条合法输入上被挡住
  Conflict = Struct.new(
    :slot_no, :column_a, :column_b, :row, :bit_a, :bit_b, :kind, :message,
    keyword_init: true
  )

  class CheckResult
    attr_reader :assignment, :conflicts, :slot_bits, :slot_projection

    def initialize(assignment, conflicts, slot_bits, slot_projection)
      @assignment = assignment
      @conflicts = conflicts
      @slot_bits = slot_bits        # slot_idx -> { row_id => bit }
      @slot_projection = slot_projection # slot_idx -> { region => [ColumnId,...] }
    end

    def valid? = conflicts.empty?
    def blocked? = !valid?
  end

  # 任务规格：原列、模型登记、批准合法组合、槽位上限与每列许可位置（1 基槽号）
  class Spec
    attr_reader :task_id, :title, :max_slots, :field_order, :field_labels,
                :columns, :registrations, :rows, :permissions, :models

    def initialize(task_id:, title:, max_slots:, field_order:, field_labels: {},
                   columns:, registrations:, rows:, permissions:, models:)
      @task_id = task_id
      @title = title
      @max_slots = max_slots
      @field_order = field_order.map(&:to_s)
      @field_labels = field_labels.transform_keys(&:to_s)
      @columns = columns # Array<ColumnId>
      @registrations = registrations
      @rows = rows
      @permissions = permissions # Hash<ColumnId, Array<Integer 1基槽号>>
      @models = models            # Array<Hash(id:, label:, range:)>
    end

    def column_by_key(key) = columns.find { |c| c.key == key }

    def distinct_columns
      @distinct_columns ||= registrations.map(&:column).uniq
    end

    def registrations_for(column)
      registrations.select { |r| r.column == column }
    end

    # 许可位置转 0 基下标，并按给定槽位宽度裁剪
    def permission_indices(column, width)
      (permissions[column] || []).map { |slot_no| slot_no - 1 }.select { |idx| idx < width }
    end

    def historical_rows
      rows.reject { |r| r.tag?("added_unmeasured") }
    end

    def legal_digest
      payload = rows.map(&:canonical)
      Digest::SHA256.hexdigest(JSON.generate(payload, sort_keys: true))
    end

    def model(id) = models.find { |m| m[:id] == id }
  end

  class Solver
    def initialize(spec)
      @spec = spec
    end

    # 从最少槽位宽度开始求最优布局；返回每个宽度的尝试与最优候选
    def solve(universe: @spec.rows)
      attempts = []
      chosen = nil

      (1..@spec.max_slots).each do |width|
        outcome = solve_width(width, universe)
        attempts << outcome
        if outcome[:valid_candidates].any? && chosen.nil?
          chosen = { width: width, candidates: outcome[:valid_candidates] }
        end
      end

      SolveReport.new(spec: @spec, attempts: attempts, chosen: chosen, universe: universe)
    end

    def solve_width(width, universe)
      columns = @spec.distinct_columns
      option_sets = {}
      permission_blockers = []

      columns.each do |col|
        opts = @spec.permission_indices(col, width)
        if opts.empty?
          allowed = (@spec.permissions[col] || []).map { |n| "槽#{n}" }.join("/") || "未登记"
          permission_blockers << "原列 #{col.rover_name}（#{col.label}）许可位置为 #{allowed}，" \
                                  "但位列表只开了 #{width} 个槽（槽1..槽#{width}），无合法落点"
        end
        option_sets[col] = opts
      end

      candidates = []
      if permission_blockers.empty?
        enumerate(columns, option_sets).each do |assignment|
          check = check_assignment(assignment, universe, width)
          candidates << { assignment: assignment, check: check } if check.valid?
        end
      end

      { width: width, permission_blockers: permission_blockers, valid_candidates: candidates }
    end

    # 直接核验某个指定分配（用于反事实/朴素方案诊断），不做许可裁剪
    def evaluate(assignment, universe = @spec.rows, width: @spec.max_slots)
      check_assignment(assignment, universe, width)
    end

    # 所有列挤同一槽的朴素合并，用于证明两两可共用不能推出三项可共用
    def evaluate_all_in_one(slot_idx: 0, universe: @spec.rows)
      assignment = @spec.distinct_columns.to_h { |col| [col, slot_idx] }
      evaluate(assignment, universe, width: slot_idx + 1)
    end

    private

    def enumerate(columns, option_sets)
      return [{}] if columns.empty?

      first = columns.first
      rest = enumerate(columns[1..], option_sets)
      result = []
      option_sets[first].each do |slot_idx|
        rest.each { |tail| result << tail.merge(first => slot_idx) }
      end
      result
    end

    def check_assignment(assignment, universe, width)
      conflicts = []
      slot_regs = Hash.new { |h, k| h[k] = [] }

      @spec.registrations.each do |reg|
        slot_idx = assignment[reg.column]
        next if slot_idx.nil?

        slot_regs[slot_idx] << reg
      end

      slot_bits = {}
      slot_projection = {}
      (0...width).each { |s| slot_bits[s] = {} }

      universe.each do |row|
        slot_regs.each do |slot_idx, regs|
          active = regs.select { |reg| reg.scope_regions.include?(row.region) }
          next if active.empty?

          slot_projection[slot_idx] ||= {}
          slot_projection[slot_idx][row.region] ||= active.map(&:column).uniq

          observed = active.map { |reg| [reg, row.bit_for(reg.column)] }
          missing = observed.select { |_, bit| bit.nil? }
          if missing.any?
            # 批准组合表里受 scope 约束的字段必须有值；缺报走审查口，不参与布局兼容判定
            reg = missing.first[0]
            conflicts << Conflict.new(
              slot_no: slot_idx + 1, column_a: reg.column, column_b: reg.column,
              row: row, bit_a: nil, bit_b: nil, kind: "missing_in_scope",
              message: "合法行 #{row.id}（#{row.region}）在 #{reg.column.field} 上缺报，" \
                       "无法在布局核验中保持原编码（转审查口区分）"
            )
            next
          end

          bits = observed.map(&:last)
          if bits.uniq.size > 1
            pair = observed.each_cons(2).find { |(_, ba), (_, bb)| ba != bb } ||
                   [observed.first, observed.find { |_, b| b != observed.first.last }]
            reg_a, bit_a = pair[0]
            reg_b, bit_b = pair[1]
            conflicts << Conflict.new(
              slot_no: slot_idx + 1,
              column_a: reg_a.column, column_b: reg_b.column,
              row: row, bit_a: bit_a, bit_b: bit_b,
              kind: "encoding_mismatch",
              message: "槽#{slot_idx + 1} 不能同时承载原列 #{reg_a.column.rover_name} 与 " \
                       "#{reg_b.column.rover_name}：合法输入 #{row.id}（#{row.region}）上 " \
                       "#{reg_a.column.field}=#{row.raw(reg_a.column.field).inspect}（原位 #{bit_a}）" \
                       "而 #{reg_b.column.field}=#{row.raw(reg_b.column.field).inspect}（原位 #{bit_b}）"
            )
          else
            slot_bits[slot_idx][row.id] = bits.first
          end
        end
      end

      CheckResult.new(assignment, conflicts, slot_bits, slot_projection)
    end
  end

  class SolveReport
    attr_reader :spec, :attempts, :chosen, :universe

    def initialize(spec:, attempts:, chosen:, universe:)
      @spec = spec
      @attempts = attempts
      @chosen = chosen
      @universe = universe
    end

    def feasible? = !chosen.nil?
    def min_width = chosen&.dig(:width)
    def best_candidates = chosen ? chosen[:candidates] : []
    def best_assignment = best_candidates.first&.dig(:assignment)
  end

  # 用真实 Rover one_hot 复核：登记列在其实际读取行范围内的 Rover 原编码
  module RoverBridge
    def self.verify_registration(spec, reg, rows)
      scope_rows = rows.select { |r| reg.scope_regions.include?(r.region) }
      values = scope_rows.map { |r| r.raw(reg.column.field) }
      raise "登记字段 #{reg.column.field} 在 scope 行内存在缺报" if values.any?(&:nil?) || values.any? { |v| v.to_s.empty? }

      vector = Rover::Vector.new(values.map(&:to_s))
      first_unique = vector.uniq.to_a.first
      raise "基准类不符：#{reg.model_id} 的 #{reg.column.rover_name} 登记基准=#{reg.baseline.inspect}，" \
            "Rover 首现唯一值=#{first_unique.inspect}" unless first_unique.to_s == reg.baseline.to_s

      oh = Rover::DataFrame.new({ reg.column.field => values.map(&:to_s) }).one_hot(drop: true)
      unless oh.keys.include?(reg.column.rover_name)
        raise "Rover 未生成登记列 #{reg.column.rover_name}；实际列=#{oh.keys.inspect}"
      end

      rover_bits = oh[reg.column.rover_name].to_a.map(&:to_i)
      expected_bits = scope_rows.map { |r| r.bit_for(reg.column) }
      [scope_rows, rover_bits, expected_bits]
    end

    # 演示分隔线拼名撞车：Rover 静默覆盖，身份台账仍能区分
    def self.collision_demo
      df = Rover::DataFrame.new(
        "f_a_b" => %w[z z],
        "f_a" => %w[b_z q]
      )
      oh = df.one_hot
      {
        rover_keys: oh.keys,
        overwritten_column: oh["f_a_b_z"].to_a,
        identities: [
          ColumnId.new("f_a_b", "z"),
          ColumnId.new("f_a", "b_z")
        ],
        note: "两个不同原列身份拼出同一个 Rover 列名 f_a_b_z；merge! 静默以后者覆盖前者（Rover 源码 TODO raise error when collision）"
      }
    end

    # 演示批次出现训练未见新类时 Rover 会多出列、破坏冻结列序
    def self.unseen_category_demo(field: "sig_yi", values: %w[0 1 9 0])
      oh = Rover::DataFrame.new({ field => values }).one_hot(drop: true)
      { rover_keys: oh.keys, values: values }
    end
  end

  # 审查口：全零列三种成因必须凭原栏真值与各版冻结词表区分
  class ReviewGate
    CAUSE_LABELS = {
      baseline_dropped: "已省的基准类（drop:true 丢掉的首类）",
      missing: "缺报（采集端未上报/空值）",
      unseen_new: "该版训练未见的新类（冻结词表外）",
      encoded_kept: "命中已登记类别（对应保留独热位为 1）",
      known_other: "词表内但非本登记类别（该列位为 0）"
    }.freeze

    def initialize(spec)
      @spec = spec
    end

    # 返回 [cause, frozen_registered_bit]
    def classify(reg, raw)
      if raw.nil? || raw.to_s.strip.empty?
        return [:missing, 0]
      end

      text = raw.to_s
      if text == reg.baseline.to_s
        return [:baseline_dropped, 0]
      end

      trained = reg.trained_categories.map(&:to_s)
      unless trained.include?(text)
        return [:unseen_new, 0]
      end

      bit = text == reg.column.category ? 1 : 0
      [bit == 1 ? :encoded_kept : :known_other, bit]
    end

    # 对一条审查用例逐模型、逐登记列给出判定
    def review_case(case_row)
      findings = []
      @spec.models.each do |model|
        regs = @spec.registrations.select { |r| r.model_id == model[:id] }
        regs.each do |reg|
          raw = case_row.raw(reg.column.field)
          cause, bit = classify(reg, raw)
          findings << {
            model: model[:id],
            model_label: model[:label],
            original_position: reg.position,
            column_key: reg.column.key,
            rover_name: reg.rover_name,
            field: reg.column.field,
            true_category: reg.column.category,
            dropped_baseline: reg.baseline,
            trained_categories: reg.trained_categories,
            raw_value: raw.nil? ? nil : raw.to_s,
            zero_cause: cause,
            zero_cause_label: CAUSE_LABELS[cause],
            registered_bit: bit,
            all_zero_signature: bit == 0
          }
        end
      end
      { case_id: case_row.id, region: case_row.region, tags: case_row.tags, findings: findings }
    end
  end

  # 签封布局清单：可落盘、验封、原样回放批处理（不重新求解）
  class LayoutManifest
    def initialize(payload)
      @payload = payload
    end

    attr_reader :payload

    def self.build(spec, report, chosen_candidate, created_at: Time.now.utc.iso8601)
      assignment = chosen_candidate[:assignment]
      check = chosen_candidate[:check]
      width = report.min_width

      assignment_json = assignment.to_h { |col, slot_idx| [col.key, slot_idx + 1] }.sort.to_h
      permissions_json = spec.permissions.to_h { |col, slots| [col.key, slots] }.sort.to_h

      slots_json = (0...width).map do |idx|
        cols = spec.distinct_columns.select { |c| assignment[c] == idx }
        projection = (check.slot_projection[idx] || {}).to_h do |region, ids|
          [region, ids.map(&:key)]
        end
        {
          "slot_no" => idx + 1,
          "assigned_columns" => cols.map(&:key),
          "rover_names" => cols.map(&:rover_name),
          "projection_by_region" => projection
        }
      end

      models_json = spec.models.map do |model|
        regs = spec.registrations.select { |r| r.model_id == model[:id] }
        {
          "id" => model[:id],
          "label" => model[:label],
          "declared_range_regions" => model[:range],
          "columns" => regs.sort_by(&:position).map do |reg|
            {
              "original_position" => reg.position,
              "column_key" => reg.column.key,
              "rover_name" => reg.rover_name,
              "source_field" => reg.column.field,
              "true_category" => reg.column.category,
              "dropped_baseline" => reg.baseline,
              "trained_categories" => reg.trained_categories,
              "read_scope_regions" => reg.scope_regions,
              "registered_slot_no" => assignment[reg.column] ? assignment[reg.column] + 1 : nil
            }
          end
        }
      end

      payload = {
        "schema" => MANIFEST_SCHEMA,
        "task_id" => spec.task_id,
        "title" => spec.title,
        "signer" => "gsb1109-layout-planner",
        "solver_version" => VERSION,
        "created_at" => created_at,
        "slot_count" => width,
        "permission_contract" => permissions_json,
        "assignment" => assignment_json,
        "slots" => slots_json,
        "models" => models_json,
        "legal_universe_digest" => spec.legal_digest,
        "legal_row_count" => spec.rows.size,
        "seal_algorithm" => "SHA-256 over canonical JSON (sort_keys)"
      }
      new(payload.merge("seal" => seal_payload(payload)))
    end

    def seal
      @payload["seal"]
    end

    def self.seal_payload(payload_without_seal)
      Digest::SHA256.hexdigest(JSON.generate(payload_without_seal, sort_keys: true))
    end

    def verify_seal!
      body = @payload.reject { |k, _| k == "seal" }
      expected = self.class.seal_payload(body)
      raise "布局封签校验失败：manifest 已被改动" unless seal == expected

      true
    end

    def write(path)
      File.open(path, "w:utf-8") do |io|
        io.write(JSON.pretty_generate(@payload))
        io.write("\n")
      end
      path
    end

    def self.read(path)
      hash = JSON.parse(File.read(path, encoding: "utf-8"))
      new(hash)
    end

    # 从签封清单重建可执行的登记视图（回放用，不触碰求解器）
    def registrations
      @registrations ||= @payload["models"].flat_map do |model|
        model["columns"].map do |c|
          ColumnRegistrationShim.new(
            model_id: model["id"],
            model_label: model["label"],
            position: c["original_position"],
            column: ColumnId.new(c["source_field"], c["true_category"]),
            baseline: c["dropped_baseline"],
            trained_categories: c["trained_categories"],
            scope_regions: c["read_scope_regions"],
            slot_no: c["registered_slot_no"]
          )
        end
      end
    end

    def assignment_map
      @assignment_map ||= @payload["assignment"].to_h do |key, slot_no|
        [ColumnId.from_key(key), slot_no - 1]
      end
    end
  end

  # 回放用的轻量登记对象，接口对齐 Registration
  class ColumnRegistrationShim
    attr_reader :model_id, :model_label, :position, :column, :baseline,
                :trained_categories, :scope_regions, :slot_no

    def initialize(model_id:, model_label:, position:, column:, baseline:,
                   trained_categories:, scope_regions:, slot_no:)
      @model_id = model_id
      @model_label = model_label
      @position = position
      @column = column
      @baseline = baseline
      @trained_categories = trained_categories
      @scope_regions = scope_regions
      @slot_no = slot_no
    end
  end

  # 签封布局原样读批：物化位列表、模型视图并做兼容核验
  module Replay
    module_function

    def read_batch(manifest, rows)
      manifest.verify_seal!
      regs = manifest.registrations
      assignment = manifest.assignment_map
      width = manifest.payload["slot_count"]

      slot_regs = Hash.new { |h, k| h[k] = [] }
      regs.each { |reg| slot_regs[assignment[reg.column]] << reg }

      bit_list = rows.map do |row|
        bits = {}
        (0...width).each do |idx|
          active = slot_regs[idx].select { |reg| reg.scope_regions.include?(row.region) }
          if active.empty?
            anchor = slot_regs[idx].first&.column
            bits[idx] = anchor ? row.bit_for(anchor) || 0 : 0
          else
            values = active.map { |reg| row.bit_for(reg.column) }
            raise "回放批次 #{row.id} 存在 scope 内缺报" if values.any?(&:nil?)
            raise "回放批次 #{row.id} 与签封布局不兼容：#{values.inspect}" if values.uniq.size > 1

            bits[idx] = values.first
          end
        end
        { row: row, bits: bits }
      end

      conflicts = []
      rows.each do |row|
        slot_regs.each do |idx, active_regs|
          active = active_regs.select { |reg| reg.scope_regions.include?(row.region) }
          next if active.empty?

          pairs = active.combination(2)
          pairs.each do |a, b|
            ba = row.bit_for(a.column)
            bb = row.bit_for(b.column)
            next if ba == bb

            conflicts << Conflict.new(
              slot_no: idx + 1, column_a: a.column, column_b: b.column, row: row,
              bit_a: ba, bit_b: bb, kind: "replay_mismatch",
              message: "回放拦截：#{row.id}（#{row.region}）上 #{a.column.rover_name}=#{ba} 与 " \
                       "#{b.column.rover_name}=#{bb} 落入同一槽#{idx + 1}"
            )
          end
        end
      end

      views = ModelViews.build(manifest, regs, bit_list)
      { bit_list: bit_list, conflicts: conflicts, manifest: manifest, views: views }
    end
  end

  # 按各模型原始列序生成模型侧视图（列名仍是 Rover 拼名、顺序照旧）
  module ModelViews
    module_function

    def build(manifest, regs, bit_list)
      rows_by_id = bit_list.to_h { |entry| [entry[:row].id, entry] }
      manifest.payload["models"].map do |model|
        cols = model["columns"].sort_by { |c| c["original_position"] }
        header = cols.map { |c| c["rover_name"] }
        view_rows = bit_list.map do |entry|
          row = entry[:row]
          next nil unless model["declared_range_regions"].include?(row.region)

          cols.map do |c|
            slot_idx = c["registered_slot_no"] - 1
            entry[:bits][slot_idx]
          end
        end.compact

        { model_id: model["id"], label: model["label"], header: header, rows: view_rows }
      end
    end

    def write_csv(path, header, rows)
      File.open(path, "w:utf-8") do |io|
        io << CSV.generate_line(header)
        rows.each { |r| io << CSV.generate_line(r) }
      end
      path
    end
  end

  # 明细 CSV 读写（保留空串为缺报，不做数值转换）
  module BatchCsv
    module_function

    def write_detail(path, spec, rows)
      header = %w[row_id region] + spec.field_order
      File.open(path, "w:utf-8") do |io|
        io << CSV.generate_line(header)
        rows.each do |row|
          io << CSV.generate_line([row.id, row.region] + spec.field_order.map { |f| row.raw(f) || "" })
        end
      end
      path
    end

    def read_detail(path, field_order)
      table = CSV.read(path, headers: true, encoding: "utf-8")
      table.map do |row|
        values = {}
        field_order.each { |f| values[f] = row[f].nil? ? nil : row[f] }
        tags = []
        if row.headers.include?("tags") && row["tags"] && !row["tags"].empty?
          tags = row["tags"].split("|")
        end
        LegalRow.new(id: row["row_id"], region: row["region"], values: values, tags: tags)
      end
    end

    def write_bit_list(path, bit_entries, width)
      header = %w[row_id region] + (1..width).map { |n| "bit_slot_#{n}" }
      ModelViews.write_csv(path, header, bit_entries.map do |entry|
        [entry[:row].id, entry[:row].region] + (0...width).map { |i| entry[:bits][i] }
      end)
    end
  end
end
