#!/usr/bin/env ruby
# frozen_string_literal: true

# 供货清洗样本：同一仪表格经 copy_keys 进入仓用值 / 展示值两列时，
# 标注为纯换算的校准解析在一次组合运行中只实际执行一次。
#
# 运行方式（在仓库根目录）：
#   BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby examples/supply_cleaning_demo.rb
#
# 脚本内含断言：任何一项核对失败都会以非零状态退出。

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__))

require "dry/transformer"
require "dry/transformer/pure"
require "dry/transformer/hash_transformations"
require "dry/transformer/conditional"

module SupplyCleaningDemo
  RAW_CELL = "12.5,13.5,14.5".freeze
  REMARK_TEXT = "展示备注".freeze

  # 费时的校准解析：用调用记录代替真实耗时，每次真实执行都留痕。
  class CalibrationSpy
    attr_reader :executions

    def initialize
      @executions = []
    end

    def call(raw, params)
      @executions << { raw: raw, params: params.dup }
      numbers = raw.split(",").map(&:to_f)
      {
        scale: params[:scale],
        readings: numbers,
        series: [raw, raw]
      }
    end

    def count
      @executions.size
    end
  end

  def self.print_events(recorder)
    recorder.events.each do |event|
      label =
        case event.status
        when :computed then "COMPUTED"
        when :shared then "SHARED  "
        else "EXECUTED"
        end

      if event.kind == :pure
        puts format(
          "    #%<order>2d %<status>s 纯换算 %<name>s 版本=%<version>s 原格=%<cell>s 参数=%<params>s",
          order: event.order,
          status: label,
          name: event.name,
          version: event.version.inspect,
          cell: event.cell.inspect,
          params: event.params.inspect
        )
      else
        puts format("    #%<order>2d %<status>s 后续函数 %<name>s", order: event.order, status: label, name: event.name)
      end
    end
  end

  def self.run
    Dry::Transformer::Pure.reset!
    failures = []

    check = lambda do |condition, message|
      if condition
        puts "    [PASS] #{message}"
      else
        puts "    [FAIL] #{message}"
        failures << message
      end
    end

    container = Module.new do
      extend Dry::Transformer::Registry
      import Dry::Transformer::HashTransformations
      import Dry::Transformer::Conditional
    end

    remark_step = lambda do |parsed|
      Dry::Transformer::Pure.record_function(:add_display_remark)
      parsed.merge(remark: REMARK_TEXT)
    end

    # ------------------------------------------------------------------
    # 阶段一：一行的原格 08 同时生成仓用值与展示值，换算参数相同
    # ------------------------------------------------------------------
    puts "=" * 72
    puts "阶段一：原格 08 → 仓用值 + 展示值（同一原格、相同参数）"
    puts "=" * 72

    new_spy = CalibrationSpy.new
    old_spy = CalibrationSpy.new
    Dry::Transformer::Pure.register(
      :calibrate_cell_p1, new_spy,
      version: "calibration-v2026.11", params: { scale: 1 }
    )

    new_pipeline = Class.new(Dry::Transformer[container]) do
      define! do
        copy_keys "08" => %i[warehouse_value display_value]
        map_value :warehouse_value, pure(:calibrate_cell_p1)
        map_value :display_value, pure(:calibrate_cell_p1)
        map_value :display_value, remark_step
      end
    end

    original_pipeline = Class.new(Dry::Transformer[container]) do
      define! do
        copy_keys "08" => %i[warehouse_value display_value]
        map_value :warehouse_value, ->(raw) { old_spy.call(raw, scale: 1) }
        map_value :display_value, ->(raw) { old_spy.call(raw, scale: 1) }
        map_value :display_value, remark_step
      end
    end

    row = { "08" => RAW_CELL }
    recorder = Dry::Transformer::Pure::Recorder.new
    new_output = new_pipeline.new.call(row, recorder: recorder)
    original_output = original_pipeline.new.call(row)

    puts "  新入口执行记录："
    print_events(recorder)
    puts "  实际校准解析次数：新入口 #{new_spy.count} 次；原组合 #{old_spy.count} 次"

    expected_warehouse = { scale: 1, readings: [12.5, 13.5, 14.5], series: [RAW_CELL, RAW_CELL] }
    expected_display = expected_warehouse.merge(remark: REMARK_TEXT)

    puts "  接货核回："
    puts "    仓用值 => #{new_output[:warehouse_value].inspect}"
    puts "    展示值 => #{new_output[:display_value].inspect}"
    check.call(new_output[:warehouse_value] == expected_warehouse, "仓用接货结果与校准预期一致")
    check.call(new_output[:display_value] == expected_display, "展示接货结果含备注且与校准预期一致")
    check.call(new_spy.count == 1, "同一原格 08 的费时解析在新入口只实际执行一次")
    check.call(old_spy.count == 2, "原组合对同一格解析两次（对照基线）")
    check.call(recorder.computed_pure_events.map { |e| [e.cell, e.params] } ==
      [["08", { scale: 1 }]], "记录中仅一条 computed，且标明原格 08 与参数")
    check.call(recorder.shared_pure_events.count == 1, "第二条用法记录为 shared（共用一次换算）")
    check.call(recorder.function_events.map(&:name) == [:add_display_remark],
      "备注后续函数按原次序仅在展示支执行一次")

    check.call(new_output == original_output, "新入口与原组合跑同一份小表，出件完全一致")

    # 带数组的 Hash 结果各自编辑、互不污染（在对照出件之后再做破坏性编辑）
    warehouse = new_output[:warehouse_value]
    display = new_output[:display_value]
    display[:readings] << 999
    display[:series] << "edited"
    display[:independent_note] = true
    check.call(warehouse[:readings] == [12.5, 13.5, 14.5], "展示列数组追加不污染仓用列数组")
    check.call(warehouse[:series] == [RAW_CELL, RAW_CELL], "展示列数组追加不污染仓用列 series")
    check.call(!warehouse.key?(:independent_note), "展示列新增键不污染仓用列 Hash")

    # ------------------------------------------------------------------
    # 阶段二：08 改来自另外一格 09；仅展示份使用不同参数；展示支路条件关闭
    # ------------------------------------------------------------------
    puts
    puts "=" * 72
    puts "阶段二：换算来源换成另外一格 09；展示份参数不同；随后关闭展示条件"
    puts "=" * 72

    p2_new_spy = CalibrationSpy.new
    p2_old_spy = CalibrationSpy.new
    config = Struct.new(:display_enabled).new(true)
    Dry::Transformer::Pure.register(
      :calibrate_cell_p2, p2_new_spy,
      version: "calibration-v2026.11", params: { scale: 1 }
    )

    cached_display_branch = Dry::Transformer::Conditional[:guard,
      ->(_value) { config.display_enabled },
      Dry::Transformer::Pure.function(:calibrate_cell_p2, params: { scale: 2 }) >> remark_step]

    original_display_branch = Dry::Transformer::Conditional[:guard,
      ->(_value) { config.display_enabled },
      lambda do |raw|
        parsed = p2_old_spy.call(raw, scale: 2)
        remark_step.call(parsed)
      end]

    phase2_new = Class.new(Dry::Transformer[container]) do
      define! do
        copy_keys "09" => %i[warehouse_value display_value]
        map_value :warehouse_value, pure(:calibrate_cell_p2)
        map_value :display_value, cached_display_branch
      end
    end

    phase2_original = Class.new(Dry::Transformer[container]) do
      define! do
        copy_keys "09" => %i[warehouse_value display_value]
        map_value :warehouse_value, ->(raw) { p2_old_spy.call(raw, scale: 1) }
        map_value :display_value, original_display_branch
      end
    end

    routing_row = { "09" => RAW_CELL }
    p2_recorder = Dry::Transformer::Pure::Recorder.new
    phase2_pipe = phase2_new.new
    p2_enabled = phase2_pipe.call(routing_row, recorder: p2_recorder)
    p2_original_enabled = phase2_original.new.call(routing_row)

    puts "  展示条件开启时，新入口记录："
    print_events(p2_recorder)
    puts "  实际校准解析次数：新入口 #{p2_new_spy.count} 次；原组合 #{p2_old_spy.count} 次"

    check.call(p2_new_spy.count == 2, "参数不同的两份用法分别实际换算（共 2 次，不错误合并）")
    check.call(p2_recorder.computed_pure_events.map { |e| [e.cell, e.params[:scale]] }
      .sort == [["09", 1], ["09", 2]], "记录可辨出原格为 09 且参数 scale=1/2 各算一次")
    check.call(p2_recorder.shared_pure_events.empty?, "参数不同时没有 shared 记录")
    check.call(p2_enabled[:warehouse_value][:scale] == 1, "仓用份使用固定参数 scale=1")
    check.call(p2_enabled[:display_value][:scale] == 2, "展示份使用不同参数 scale=2")
    check.call(p2_enabled[:display_value][:remark] == REMARK_TEXT, "展示份仍只追加备注")
    check.call(p2_enabled == p2_original_enabled, "参数不同的开启态与原组合出件一致")

    # 关闭展示这支的条件：未走到的支路不提前换算
    config.display_enabled = false
    p2_off_recorder = Dry::Transformer::Pure::Recorder.new
    p2_disabled = phase2_pipe.call(routing_row, recorder: p2_off_recorder)
    p2_original_disabled = phase2_original.new.call(routing_row)

    puts "  展示条件关闭后，新入口记录："
    print_events(p2_off_recorder)
    puts "  本运行实际校准解析次数：#{p2_off_recorder.computed_pure_events.count} 次（仅仓用支路）"

    check.call(p2_off_recorder.computed_pure_events.map { |e| e.params[:scale] } == [1],
      "展示支路关闭后只执行仓用格 scale=1 的换算")
    check.call(p2_off_recorder.function_events.empty?, "展示备注函数随支路一并旁路、未执行")
    check.call(p2_disabled[:display_value] == RAW_CELL, "条件旁路时展示列保留原格文本")
    check.call(p2_disabled[:warehouse_value][:scale] == 1, "仓用支路不受展示条件影响")
    check.call(p2_disabled == p2_original_disabled, "条件关闭态与原组合出件一致")

    # ------------------------------------------------------------------
    # 附加核对：另一原格即便文本相同也另算；明细更正同字按新原格重算
    # ------------------------------------------------------------------
    puts
    puts "=" * 72
    puts "附加核对：同文本不同原格 / 明细更正"
    puts "=" * 72

    cells_spy = CalibrationSpy.new
    Dry::Transformer::Pure.register(:calibrate_cell_cells, cells_spy, version: "cal-v1")
    cells_pipeline = Class.new(Dry::Transformer[container]) do
      define! do
        copy_keys "08" => %i[w8 d8]
        copy_keys "09" => %i[w9 d9]
        map_value :w8, pure(:calibrate_cell_cells)
        map_value :d8, pure(:calibrate_cell_cells)
        map_value :w9, pure(:calibrate_cell_cells)
        map_value :d9, pure(:calibrate_cell_cells)
      end
    end

    cells_recorder = Dry::Transformer::Pure::Recorder.new
    cells_output = cells_pipeline.new.call({ "08" => "SAME-TEXT", "09" => "SAME-TEXT" },
                                           recorder: cells_recorder)
    puts "  同文本两格记录："
    print_events(cells_recorder)
    check.call(cells_spy.count == 2, "文本相同的另一原格 09 仍单独换算（按原格身份而非文本合并）")
    check.call(cells_recorder.computed_pure_events.map(&:cell).sort == %w[08 09],
      "两条 computed 分别标注原格 08 与 09")
    check.call(cells_output[:w8][:readings] == [0.0] && cells_output[:w9][:readings] == [0.0],
      "两格各自拿到独立换算结果")

    correction_spy = CalibrationSpy.new
    Dry::Transformer::Pure.register(:calibrate_cell_correction, correction_spy, version: "cal-v1")
    correction_pipeline = Class.new(Dry::Transformer[container]) do
      define! do
        copy_keys "08" => %i[warehouse_value display_value]
        map_value :warehouse_value, pure(:calibrate_cell_correction)
        map_value :display_value, pure(:calibrate_cell_correction)
      end
    end

    correction_pipe = correction_pipeline.new
    correction_pipe.call({ "08" => RAW_CELL })
    correction_recorder = Dry::Transformer::Pure::Recorder.new
    correction_pipe.call({ "08" => RAW_CELL }, recorder: correction_recorder)

    check.call(correction_spy.count == 2, "明细更正覆盖后即使新内容同字，也按新的原格处理并重新换算")
    check.call(correction_recorder.computed_pure_events.count == 1, "更正后的新一轮运行重新解析一次")
    check.call(correction_recorder.shared_pure_events.count == 1, "同一更正行内两份用法仍共用一次")

    puts
    puts "=" * 72
    if failures.empty?
      puts "全部核对通过：合并计算、隔离、旁路、参数区分、原格身份与原组合对照均符合预期。"
      puts "ALL CHECKS PASSED"
      true
    else
      puts "有 #{failures.size} 项核对失败："
      failures.each { |message| puts "  - #{message}" }
      puts "CHECKS FAILED"
      false
    end
  end
end

if __FILE__ == $PROGRAM_NAME
  exit(SupplyCleaningDemo.run ? 0 : 1)
end
