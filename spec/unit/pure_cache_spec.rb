# frozen_string_literal: true

require "dry/transformer/pure"
require "dry/transformer/hash_transformations"
require "dry/transformer/conditional"

# Spy standing in for the workstation's slow, fixed-version calibration parse.
class PureParseSpy
  attr_reader :calls

  def initialize
    @calls = []
  end

  def call(raw, params)
    @calls << [raw, params]
    {
      raw: raw,
      factor: params[:factor],
      readings: raw.split(",").map(&:to_f),
      series: [raw]
    }
  end

  def count
    @calls.size
  end
end

RSpec.describe Dry::Transformer::Pure do
  let(:container) do
    Module.new do
      extend Dry::Transformer::Registry
      import Dry::Transformer::HashTransformations
      import Dry::Transformer::Conditional
    end
  end

  let(:row) { { "08" => "12.5,13.5,14.5" } }
  let(:raw_cell) { "12.5,13.5,14.5" }

  after { described_class.reset! }

  describe "deduplication through the composition entry" do
    it "parses one source cell once when copy_keys feeds two columns with equal params" do
      spy = PureParseSpy.new
      described_class.register(:cell_parse, spy, version: "cal-v1", params: { factor: 1 })

      remark_calls = 0
      remark = lambda do |parsed|
        remark_calls += 1
        described_class.record_function(:add_display_remark)
        parsed.merge(remark: "展示备注")
      end

      cached_class = Class.new(Dry::Transformer[container]) do
        define! do
          copy_keys "08" => %i[warehouse_value display_value]
          map_value :warehouse_value, pure(:cell_parse)
          map_value :display_value, pure(:cell_parse)
          map_value :display_value, remark
        end
      end

      recorder = described_class::Recorder.new
      pipe = cached_class.new
      output = pipe.call(row, recorder: recorder)

      expect(spy.count).to eq(1)
      expect(remark_calls).to eq(1)

      expect(output[:warehouse_value]).to eq(
        raw: raw_cell, factor: 1, readings: [12.5, 13.5, 14.5], series: [raw_cell]
      )
      expect(output[:display_value]).to eq(
        raw: raw_cell, factor: 1, readings: [12.5, 13.5, 14.5],
        series: [raw_cell], remark: "展示备注"
      )

      pure_events = recorder.events.select { |event| event.kind == :pure }
      expect(pure_events.map(&:status)).to eq(%i[computed shared])
      computed = recorder.computed_pure_events.first
      shared = recorder.shared_pure_events.first

      expect(computed).to have_attributes(
        name: :cell_parse, version: "cal-v1", cell: "08", status: :computed
      )
      expect(computed.params).to eq(factor: 1)
      expect(shared).to have_attributes(
        name: :cell_parse, version: "cal-v1", cell: "08", status: :shared
      )
      expect(shared.params).to eq(factor: 1)

      expect(recorder.function_events.map(&:name)).to eq([:add_display_remark])
      expect(recorder.events.map(&:order)).to eq([1, 2, 3])
      expect(pipe.last_pure_run.events).to eq(recorder.events)
    end

    it "hands out independent deep copies so editing one column cannot pollute the other" do
      spy = PureParseSpy.new
      described_class.register(:cell_parse, spy, version: "cal-v1")

      klass = Class.new(Dry::Transformer[container]) do
        define! do
          copy_keys "08" => %i[warehouse_value display_value]
          map_value :warehouse_value, pure(:cell_parse)
          map_value :display_value, pure(:cell_parse)
        end
      end

      output = klass.new.call(row)
      warehouse = output[:warehouse_value]
      display = output[:display_value]

      expect(warehouse).not_to be(display)
      expect(warehouse[:readings]).not_to be(display[:readings])
      expect(warehouse[:series]).not_to be(display[:series])

      display[:readings] << 999
      display[:series] << "mutated"
      display[:extra] = true

      expect(warehouse[:readings]).to eq([12.5, 13.5, 14.5])
      expect(warehouse[:series]).to eq([raw_cell])
      expect(warehouse).not_to have_key(:extra)

      # The cached canonical result stays pristine for any later usage.
      again = klass.new.call(row)
      expect(again[:warehouse_value][:readings]).to eq([12.5, 13.5, 14.5])
      expect(again[:display_value][:readings]).to eq([12.5, 13.5, 14.5])
    end

    it "computes another source cell separately even when its text is identical" do
      spy = PureParseSpy.new
      described_class.register(:cell_parse, spy, version: "cal-v1")

      klass = Class.new(Dry::Transformer[container]) do
        define! do
          copy_keys "08" => %i[a_warehouse a_display]
          copy_keys "09" => %i[b_warehouse b_display]
          map_value :a_warehouse, pure(:cell_parse)
          map_value :a_display, pure(:cell_parse)
          map_value :b_warehouse, pure(:cell_parse)
          map_value :b_display, pure(:cell_parse)
        end
      end

      recorder = described_class::Recorder.new
      output = klass.new.call({ "08" => "SAME", "09" => "SAME" }, recorder: recorder)

      expect(spy.count).to eq(2)
      expect(recorder.computed_pure_events.map(&:cell).sort).to eq(%w[08 09])
      expect(recorder.shared_pure_events.count).to eq(2)
      expect(output[:a_warehouse][:raw]).to eq("SAME")
      expect(output[:b_warehouse][:raw]).to eq("SAME")
    end

    it "treats a corrected cell in a new run as a new source cell with a fresh computation" do
      spy = PureParseSpy.new
      described_class.register(:cell_parse, spy, version: "cal-v1")

      klass = Class.new(Dry::Transformer[container]) do
        define! do
          copy_keys "08" => %i[warehouse_value display_value]
          map_value :warehouse_value, pure(:cell_parse)
          map_value :display_value, pure(:cell_parse)
        end
      end

      pipe = klass.new
      corrected_same_text = { "08" => "12.5,13.5,14.5" }

      pipe.call(row)
      pipe.call(corrected_same_text)

      expect(spy.count).to eq(2)
      expect(pipe.last_pure_run.computed_pure_events.count).to eq(1)
      expect(pipe.last_pure_run.shared_pure_events.count).to eq(1)
    end

    it "keeps explicit correction cell identities distinct within one run" do
      spy = PureParseSpy.new
      described_class.register(:cell_parse, spy, version: "cal-v1")

      klass = Class.new(Dry::Transformer[container]) do
        define! do
          map_value :original, pure(:cell_parse, cell: "08")
          map_value :corrected, pure(:cell_parse, cell: "08#detail-correction-1")
        end
      end

      klass.new.call(original: raw_cell, corrected: raw_cell)

      expect(spy.count).to eq(2)
    end
  end

  describe "parameters and conditional bypass" do
    it "computes separately when one usage carries different parameters" do
      spy = PureParseSpy.new
      described_class.register(:cell_parse, spy, version: "cal-v1", params: { factor: 1 })

      klass = Class.new(Dry::Transformer[container]) do
        define! do
          copy_keys "09" => %i[warehouse_value display_value]
          map_value :warehouse_value, pure(:cell_parse)
          map_value :display_value, pure(:cell_parse, params: { factor: 2 })
        end
      end

      recorder = described_class::Recorder.new
      output = klass.new.call({ "09" => raw_cell }, recorder: recorder)

      expect(spy.count).to eq(2)
      expect(recorder.computed_pure_events.map { |event| event.params[:factor] }).to contain_exactly(1, 2)
      expect(recorder.shared_pure_events).to be_empty
      expect(output[:warehouse_value][:factor]).to eq(1)
      expect(output[:display_value][:factor]).to eq(2)
    end

    it "does not traverse or compute a branch whose condition is off" do
      spy = PureParseSpy.new
      described_class.register(:cell_parse, spy, version: "cal-v1", params: { factor: 1 })
      config = Struct.new(:display_enabled).new(true)

      remark = lambda do |parsed|
        described_class.record_function(:add_display_remark)
        parsed.merge(remark: "展示备注")
      end

      display_branch = Dry::Transformer::Conditional[:guard,
        ->(_value) { config.display_enabled },
        described_class.function(:cell_parse, params: { factor: 2 }) >> remark]

      klass = Class.new(Dry::Transformer[container]) do
        define! do
          copy_keys "09" => %i[warehouse_value display_value]
          map_value :warehouse_value, pure(:cell_parse)
          map_value :display_value, display_branch
        end
      end

      pipe = klass.new

      enabled_recorder = described_class::Recorder.new
      enabled = pipe.call({ "09" => raw_cell }, recorder: enabled_recorder)
      expect(spy.count).to eq(2)
      expect(enabled[:display_value][:factor]).to eq(2)
      expect(enabled[:display_value][:remark]).to eq("展示备注")
      expect(enabled_recorder.function_events.map(&:name)).to eq([:add_display_remark])

      config.display_enabled = false
      disabled_recorder = described_class::Recorder.new
      disabled = pipe.call({ "09" => raw_cell }, recorder: disabled_recorder)

      expect(spy.count).to eq(3)
      expect(disabled_recorder.computed_pure_events.map { |event| event.params[:factor] }).to eq([1])
      expect(disabled_recorder.shared_pure_events).to be_empty
      expect(disabled_recorder.function_events).to be_empty
      expect(disabled[:display_value]).to eq(raw_cell)
      expect(disabled[:warehouse_value][:factor]).to eq(1)
    end
  end

  describe "ordinary steps" do
    it "executes unregistered steps in order on every occurrence without deduplication" do
      order = []
      counting = lambda do |value|
        order << value
        value
      end

      klass = Class.new(Dry::Transformer[container]) do
        define! do
          map_value :a, counting
          map_value :a, counting
          map_value :b, counting
        end
      end

      output = klass.new.call(a: 1, b: 2)

      expect(order).to eq([1, 1, 2])
      expect(output).to eq(a: 1, b: 2)
    end

    it "keeps rename_keys working alongside cached pure steps" do
      spy = PureParseSpy.new
      described_class.register(:cell_parse, spy, version: "cal-v1")

      klass = Class.new(Dry::Transformer[container]) do
        define! do
          rename_keys "08" => :cell_08
          copy_keys :cell_08 => %i[warehouse_value display_value]
          map_value :warehouse_value, pure(:cell_parse)
          map_value :display_value, pure(:cell_parse)
          rename_keys warehouse_value: :仓用值, display_value: :展示值
        end
      end

      output = klass.new.call({ "08" => raw_cell })

      expect(spy.count).to eq(1)
      expect(output).to have_key(:仓用值)
      expect(output).to have_key(:展示值)
      expect(output[:仓用值][:readings]).to eq([12.5, 13.5, 14.5])
      expect(output[:展示值][:readings]).to eq([12.5, 13.5, 14.5])
    end
  end

  describe "annotation registry" do
    it "raises for an unknown pure conversion" do
      expect { described_class.function(:not_registered) }
        .to raise_error(described_class::DefinitionNotFoundError, /not_registered/)
    end

    it "requires a callable or block when registering" do
      expect { described_class.register(:bad, "not-callable") }
        .to raise_error(ArgumentError, /callable/)
    end
  end
end
