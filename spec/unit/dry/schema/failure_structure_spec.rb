# frozen_string_literal: true

require "dry/schema/failure_structure"

RSpec.describe Dry::Schema::FailureStructure do
  def predicate(name, input:, **args)
    arg_nodes = args.map { |key, value| [key, value] }
    arg_nodes << [:input, input]
    [:predicate, [name, arg_nodes]]
  end

  def key(name, other)
    [:key, [name, other]]
  end

  describe ".call" do
    it "turns a predicate into a countable leaf" do
      ast = [key(:qty, predicate(:gt?, num: 10, input: 5))]

      expect(described_class.call(ast)).to eql(
        qty: {
          predicate: :gt?,
          path: [:qty],
          args: {num: 10},
          input: 5
        }
      )
    end

    it "keeps the concrete threshold in the predicate args" do
      structure = described_class.call(
        [key(:qty, predicate(:gt?, num: 10, input: 5))]
      )

      expect(structure.dig(:qty, :args)).to eql(num: 10)
    end

    it "groups OR alternatives and keeps each branch conjunction together" do
      ast = [
        key(
          :delivery,
          [:or, [
            [:set, [
              key(:qty, predicate(:gt?, num: 10, input: 5)),
              key(:unit, predicate(:included_in?, list: %w[box], input: "tray"))
            ]],
            [:set, [
              key(:qty, predicate(:gt?, num: 20, input: 5)),
              key(:unit, predicate(:included_in?, list: %w[piece], input: "tray"))
            ]]
          ]]
        )
      ]

      expect(described_class.call(ast)).to eql(
        delivery: {
          or: [
            {and: {
              qty: {predicate: :gt?, path: [:delivery, :qty], args: {num: 10}, input: 5},
              unit: {
                predicate: :included_in?,
                path: [:delivery, :unit],
                args: {list: %w[box]},
                input: "tray"
              }
            }},
            {and: {
              qty: {predicate: :gt?, path: [:delivery, :qty], args: {num: 20}, input: 5},
              unit: {
                predicate: :included_in?,
                path: [:delivery, :unit],
                args: {list: %w[piece]},
                input: "tray"
              }
            }}
          ]
        }
      )
    end

    it "only keeps predicates that actually failed within a branch" do
      ast = [
        key(
          :delivery,
          [:or, [
            [:set, [
              key(:unit, predicate(:included_in?, list: %w[box], input: "tray"))
            ]],
            [:set, [
              key(:qty, predicate(:gt?, num: 20, input: 15)),
              key(:unit, predicate(:included_in?, list: %w[piece], input: "tray"))
            ]]
          ]]
        )
      ]

      structure = described_class.call(ast)
      left_branch, right_branch = structure.dig(:delivery, :or)

      expect(left_branch).to eql(
        and: {
          unit: {
            predicate: :included_in?,
            path: [:delivery, :unit],
            args: {list: %w[box]},
            input: "tray"
          }
        }
      )
      expect(right_branch[:and].keys).to eql(%i[qty unit])
    end

    it "counts identical array rows separately via their indexed paths" do
      ast = [
        key(:arrivals, [:set, [
          key(0, key(:qty, predicate(:gt?, num: 10, input: 5))),
          key(1, key(:qty, predicate(:gt?, num: 10, input: 5)))
        ]])
      ]

      entries = described_class.failures(ast)

      expect(entries.size).to be(2)
      expect(entries.map { |entry| entry[:path] }).to eql(
        [[:arrivals, 0, :qty], [:arrivals, 1, :qty]]
      )
    end

    it "ignores hint nodes unless hints are requested" do
      ast = [
        key(:age, [:and, [
          predicate(:int?, input: "12"),
          [:hint, predicate(:filled?, input: "12")]
        ]])
      ]

      expect(described_class.call(ast)).to eql(
        age: {predicate: :int?, path: [:age], args: {}, input: "12"}
      )

      with_hints = described_class.call(ast, include_hints: true)
      expect(with_hints[:age].map { |leaf| leaf[:predicate] }).to eql(%i[int? filled?])
      expect(with_hints[:age].last[:hint]).to be(true)
    end

    it "marks negated predicates" do
      ast = [key(:name, [:not, predicate(:none?, input: "x")])]

      expect(described_class.call(ast).dig(:name, :negated)).to be(true)
    end

    it "wraps a missing key under its field name" do
      ast = [predicate(:key?, name: :qty, input: {})]

      expect(described_class.call(ast)).to eql(
        qty: {predicate: :key?, path: [:qty], args: {name: :qty}, input: {}}
      )
    end

    it "represents unexpected keys under their field name" do
      ast = [[:unexpected_key, [:extra, {qty: 1}]]]

      expect(described_class.call(ast)).to eql(
        extra: {
          predicate: :unexpected_key,
          path: [:extra],
          args: {name: :extra},
          input: {qty: 1}
        }
      )
    end

    it "unwraps failure rule wrappers" do
      ast = [
        [:failure, [
          :custom,
          key(:qty, predicate(:gt?, num: 3, input: 1))
        ]]
      ]

      expect(described_class.call(ast)).to eql(
        qty: {predicate: :gt?, path: [:qty], args: {num: 3}, input: 1}
      )
    end

    it "returns an empty structure for an empty AST" do
      expect(described_class.call([])).to eql({})
      expect(described_class.failures([])).to eql([])
    end
  end

  describe "#entries" do
    it "flattens OR branches while preserving every leaf" do
      ast = [
        key(:delivery, [:or, [
          [:set, [key(:qty, predicate(:gt?, num: 10, input: 5))]],
          [:set, [key(:qty, predicate(:gt?, num: 20, input: 5))]]
        ]])
      ]

      expect(described_class.failures(ast)).to eql([
        {predicate: :gt?, path: [:delivery, :qty], args: {num: 10}, input: 5},
        {predicate: :gt?, path: [:delivery, :qty], args: {num: 20}, input: 5}
      ])
    end
  end
end
