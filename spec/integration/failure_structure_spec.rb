# frozen_string_literal: true

RSpec.describe Dry::Schema::Result, "failure structure and report" do
  subject(:result) { schema.(input) }

  let(:box_branch) do
    Dry::Schema.define do
      required(:qty).filled(:integer, gt?: 10)
      required(:unit).filled(:string, included_in?: %w[box])
    end
  end

  let(:piece_branch) do
    Dry::Schema.define do
      required(:qty).filled(:integer, gt?: 20)
      required(:unit).filled(:string, included_in?: %w[piece])
    end
  end

  let(:schema) do
    left = box_branch
    right = piece_branch

    Dry::Schema.define do
      required(:arrivals).each do
        hash(left | right)
      end
    end
  end

  context "with two failing OR branches" do
    let(:input) { {arrivals: [{qty: 5, unit: "tray"}]} }

    it "keeps one rejection record but separates the two thresholds" do
      structure = result.failure_structure

      branches = structure.dig(:arrivals, 0, :or)
      expect(branches.size).to be(2)

      left_qty, right_qty = branches.map { |branch| branch[:and].dig(:qty, :args, :num) }
      expect(left_qty).to be(10)
      expect(right_qty).to be(20)
    end

    it "keeps the actually failing unit rule of each branch" do
      branches = result.failure_structure.dig(:arrivals, 0, :or)

      left_unit, right_unit = branches.map { |branch| branch[:and].dig(:unit, :args, :list) }
      expect(left_unit).to eql(%w[box])
      expect(right_unit).to eql(%w[piece])
    end

    it "groups the predicates each branch requires together under :and" do
      branches = result.failure_structure.dig(:arrivals, 0, :or)

      expect(branches.map { |branch| branch[:and].keys }).to all(eql(%i[qty unit]))
    end

    it "counts every failing predicate instead of counting sentences" do
      expect(result.failure_entries.size).to be(4)
      expect(result.failure_report.count).to be(4)
    end

    it "does not change the existing supplier-facing error interface" do
      expect(result.errors.to_h).to eql(
        arrivals: {
          0 => {
            or: [
              {qty: ["must be greater than 10"], unit: ["must be one of: box"]},
              {qty: ["must be greater than 20"], unit: ["must be one of: piece"]}
            ]
          }
        }
      )
    end
  end

  context "when the left branch quantity already passes" do
    let(:input) { {arrivals: [{qty: 15, unit: "tray"}]} }

    it "keeps only the unit failure in the left branch" do
      left_branch = result.failure_structure.dig(:arrivals, 0, :or).first

      expect(left_branch[:and]).to eql(
        unit: {
          predicate: :included_in?,
          path: [:arrivals, 0, :unit],
          args: {list: %w[box]},
          input: "tray"
        }
      )
    end

    it "does not borrow the right branch quantity failure" do
      left_branch = result.failure_structure.dig(:arrivals, 0, :or).first

      expect(left_branch[:and]).not_to have_key(:qty)
    end

    it "counts the three remaining failing predicates" do
      expect(result.failure_entries.size).to be(3)
    end
  end

  context "with two identical inbound rows" do
    let(:input) { {arrivals: [{qty: 5, unit: "tray"}, {qty: 5, unit: "tray"}]} }

    it "counts each source row separately through its indexed path" do
      paths = result.failure_entries.map { |entry| entry[:path] }

      expect(paths).to include(
        [:arrivals, 0, :qty], [:arrivals, 0, :unit],
        [:arrivals, 1, :qty], [:arrivals, 1, :unit]
      )
      expect(result.failure_entries.size).to be(8)
    end
  end

  context "with a Chinese locale collapsing the wording" do
    let(:schema) do
      left = box_branch
      right = piece_branch
      locale = SPEC_ROOT.join("fixtures/locales/zh.yml").to_s

      Dry::Schema.define do
        config.messages.load_paths << locale

        required(:arrivals).each do
          hash(left | right)
        end
      end
    end

    let(:input) { {arrivals: [{qty: 5, unit: "tray"}]} }

    it "exports English and Chinese text for the same leaves" do
      expect(result.failure_report(locale: :en).texts).to eql(
        [
          "must be greater than 10", "must be one of: box",
          "must be greater than 20", "must be one of: piece"
        ]
      )

      expect(result.failure_report(locale: :zh).texts).to eql(
        ["数不对", "单位不对", "数不对", "单位不对"]
      )
    end

    it "prefixes field names in full Chinese messages" do
      expect(result.failure_report(locale: :zh, full: true).texts).to eql(
        ["数量数不对", "单位单位不对", "数量数不对", "单位单位不对"]
      )
    end

    it "keeps the machine structure and counts independent of the display options" do
      machine = result.failure_structure

      [:en, :zh].each do |locale|
        report = result.failure_report(locale: locale, full: true)

        expect(report.structure.to_h).to eql(machine)
        expect(report.count).to be(4)
      end
    end

    it "is built once from the captured AST and memoized on the result" do
      expect(result.failure_structure).to equal(result.failure_structure)
    end
  end

  context "with hints enabled" do
    let(:schema) do
      Dry::Schema.define do
        required(:age).filled(:integer, gt?: 18)
      end
    end

    let(:input) { {age: "12"} }

    it "excludes hints from the countable structure by default" do
      expect(result.failure_structure).to eql(
        age: {predicate: :int?, path: [:age], args: {}, input: "12"}
      )
      expect(result.failure_entries.size).to be(1)
    end

    it "includes hint leaves when requested" do
      predicates = result.failure_structure(include_hints: true)[:age].map { |leaf|
        leaf[:predicate]
      }

      expect(predicates).to eql(%i[int? filled? gt?])
      expect(result.failure_report(hints: true).texts).to eql(
        ["must be an integer", "must be filled", "must be greater than 18"]
      )
    end
  end
end
