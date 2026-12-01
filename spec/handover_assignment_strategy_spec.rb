# frozen_string_literal: true

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__))

require "stringio"
require "logger"
require "rspec"
require "kafka"
require "kafka/handover_assignment_strategy"
require "kafka/consumer_group/assignor"
require "kafka/round_robin_assignment_strategy"
require "kafka/protocol/member_assignment"
require "kafka/protocol/encoder"
require "kafka/protocol/decoder"

RSpec.describe Kafka::HandoverAssignmentStrategy do
  let(:work_order_attributes) do
    {
      partition_order: %w[A B C D],
      station_order: %w[X Y],
      member_stations: {
        "member-x-new" => "X",
        "member-y" => "Y"
      },
      member_capacities: {
        "member-x-new" => 2,
        "member-y" => 2
      },
      previous_stations: { "A" => "X", "B" => "X", "C" => "X", "D" => "Y" },
      move_bytes: { "A" => 9, "B" => 1, "C" => 3, "D" => 1 },
      paired_partitions: [["A", "C"]]
    }
  end

  def build_work_order(capacity: 2)
    attributes = work_order_attributes.dup
    attributes[:member_capacities] = {
      "member-x-new" => capacity,
      "member-y" => capacity
    }
    Kafka::HandoverWorkOrder.new(attributes)
  end

  def build_members(y_topics = %w[A B C D])
    {
      "member-x-new" => double("x-member-metadata", topics: %w[A B C D]),
      "member-y" => double("y-member-metadata", topics: y_topics)
    }
  end

  def build_partition_doubles
    [
      double(:partition_a, topic: "A", partition_id: 0),
      double(:partition_b, topic: "B", partition_id: 0),
      double(:partition_c, topic: "C", partition_id: 0),
      double(:partition_d, topic: "D", partition_id: 0)
    ]
  end

  def topics_for(assignment, member_id)
    Array(assignment[member_id]).map(&:topic)
  end

  describe "#protocol_name" do
    it "advertises the handover protocol" do
      expect(described_class.new(build_work_order).protocol_name).to eq("handover")
    end
  end

  describe "the first shift table" do
    it "reuses the X cache for the reconnecting member and moves only B" do
      strategy = described_class.new(build_work_order)

      assignment = strategy.call(
        cluster: nil,
        members: build_members,
        partitions: build_partition_doubles
      )
      plan = strategy.last_plan

      # X reconnects with a brand new member id but is still the same machine:
      # A and C (the paired index partitions) stay at X, D stays at Y.
      expect(topics_for(assignment, "member-x-new")).to eq(%w[A C])
      expect(topics_for(assignment, "member-y")).to eq(%w[B D])

      # Only B crosses stations, costing its real 1 byte of re-read.
      expect(plan.total_move_bytes).to eq(1)
      expect(plan.moved_keys).to eq(%w[B])
      expect(plan.moves.map { |move| [move.key, move.from_station, move.to_station, move.bytes] })
        .to eq([["B", "X", "Y", 1]])
    end

    it "exposes the same result through the functional planner" do
      plan = Kafka::HandoverPlanner.plan(
        build_work_order,
        members: build_members,
        partitions: build_partition_doubles
      )

      expect(plan).to be_a(Kafka::HandoverPlan)
      expect(plan.total_move_bytes).to eq(1)
      expect(plan.station_assignments.fetch("X").map(&:topic)).to eq(%w[A C])
      expect(plan.station_assignments.fetch("Y").map(&:topic)).to eq(%w[B D])
    end
  end

  describe "the second shift table (Y stops subscribing to B's topic)" do
    it "finds the new complete assignment and moves A, C and D" do
      strategy = described_class.new(build_work_order)
      members = build_members(%w[A C D])

      assignment = strategy.call(
        cluster: nil,
        members: members,
        partitions: build_partition_doubles
      )
      plan = strategy.last_plan

      # B is now only eligible at X. The A/C pair cannot fit at X together
      # with B (three partitions against two slots), so the pair moves to Y
      # and D leaves Y for the spare X slot. Keeping D at Y would overload Y.
      expect(topics_for(assignment, "member-x-new")).to eq(%w[B D])
      expect(topics_for(assignment, "member-y")).to eq(%w[A C])

      expect(plan.total_move_bytes).to eq(13)
      expect(plan.moved_keys).to eq(%w[A C D])
      expect(plan.moves.map { |move| [move.key, move.from_station, move.to_station, move.bytes] })
        .to eq([
          ["A", "X", "Y", 9],
          ["C", "X", "Y", 3],
          ["D", "Y", "X", 1]
        ])
      expect(plan.moved_partitions.map(&:topic)).to eq(%w[A C D])
    end
  end

  describe "tie breaking" do
    it "prefers the earlier station in work-order partition order" do
      work_order = Kafka::HandoverWorkOrder.new(
        partition_order: %w[A B],
        station_order: %w[X Y],
        member_stations: { "member-x" => "X", "member-y" => "Y" },
        member_capacities: { "member-x" => 1, "member-y" => 1 },
        previous_stations: { "A" => "X", "B" => "X" },
        move_bytes: { "A" => 1, "B" => 1 }
      )
      members = {
        "member-x" => double("x", topics: %w[A B]),
        "member-y" => double("y", topics: %w[A B])
      }
      partitions = [
        double(:a, topic: "A", partition_id: 0),
        double(:b, topic: "B", partition_id: 0)
      ]

      assignment = described_class.new(work_order).call(
        cluster: nil,
        members: members,
        partitions: partitions
      )

      # Both splits cost one moved byte; the lexicographic work-order/station
      # order puts the first partition A on the earlier station X.
      expect(topics_for(assignment, "member-x")).to eq(%w[A])
      expect(topics_for(assignment, "member-y")).to eq(%w[B])
    end
  end

  describe "double-derived work order data" do
    it "solves the first shift when stations and capacities live on member doubles" do
      member_x = double("member-x-new", topics: %w[A B C D], station: "X", capacity: 2)
      member_y = double("member-y", topics: %w[A B C D], station: "Y", capacity: 2)
      partition_a = double(:a, topic: "A", partition_id: 0, previous_station: "X", move_bytes: 9)
      partition_b = double(:b, topic: "B", partition_id: 0, previous_station: "X", move_bytes: 1)
      partition_c = double(:c, topic: "C", partition_id: 0, previous_station: "X", move_bytes: 3, paired_with: partition_a)
      partition_d = double(:d, topic: "D", partition_id: 0, previous_station: "Y", move_bytes: 1)

      strategy = described_class.new
      assignment = strategy.call(
        cluster: nil,
        members: { "member-x-new" => member_x, "member-y" => member_y },
        partitions: [partition_a, partition_b, partition_c, partition_d]
      )

      expect(topics_for(assignment, "member-x-new")).to eq(%w[A C])
      expect(topics_for(assignment, "member-y")).to eq(%w[B D])
      expect(strategy.last_plan.total_move_bytes).to eq(1)
      expect(strategy.last_plan.moved_partitions).to eq([partition_b])
    end
  end

  describe "an infeasible work order" do
    it "raises with the conflicting capacity and co-station limits" do
      strategy = described_class.new(build_work_order(capacity: 1))

      expect {
        strategy.call(cluster: nil, members: build_members, partitions: build_partition_doubles)
      }.to raise_error(Kafka::HandoverAssignmentError)

      begin
        strategy.call(cluster: nil, members: build_members, partitions: build_partition_doubles)
      rescue Kafka::HandoverAssignmentError => error
        expect(error).to be_a(Kafka::Error)
        expect(error.conflicts).not_to be_empty
        expect(error.message).to include("4 partitions", "2 partitions", '"A" and "C"')
      end
    end

    it "does not treat assigning fewer partitions as success when a topic has no subscriber" do
      members = {
        "member-x-new" => double("x", topics: %w[A C D]),
        "member-y" => double("y", topics: %w[A C D])
      }

      expect {
        described_class.new(build_work_order).call(
          cluster: nil,
          members: members,
          partitions: build_partition_doubles
        )
      }.to raise_error(Kafka::HandoverAssignmentError, /B/)
    end
  end

  describe "alternative entry shapes" do
    it "accepts the work order as a keyword argument and the #assign alias" do
      work_order = build_work_order
      strategy = described_class.new(work_order: work_order)

      assignment = strategy.assign(
        members: build_members,
        partitions: build_partition_doubles
      )

      expect(topics_for(assignment, "member-x-new")).to eq(%w[A C])
      expect(strategy.last_plan.total_move_bytes).to eq(1)
    end

    it "accepts work-order attributes directly as constructor keywords with station-keyed capacities" do
      strategy = described_class.new(
        partition_order: %w[A B C D],
        station_order: %w[X Y],
        member_stations: { "member-x-new" => "X", "member-y" => "Y" },
        capacities: { "X" => 2, "Y" => 2 },
        previous_stations: { "A" => "X", "B" => "X", "C" => "X", "D" => "Y" },
        move_bytes: { "A" => 9, "B" => 1, "C" => 3, "D" => 1 },
        paired_partitions: [["A", "C"]]
      )

      assignment = strategy.call(
        cluster: nil,
        members: build_members,
        partitions: build_partition_doubles
      )

      expect(topics_for(assignment, "member-x-new")).to eq(%w[A C])
      expect(topics_for(assignment, "member-y")).to eq(%w[B D])
    end

    it "exposes the infeasible error through the Kafka error hierarchy and aliases" do
      expect(Kafka::HandoverAssignmentError.new("boom")).to be_a(Kafka::Error)
      expect(Kafka::HandoverInfeasibleError).to eq(Kafka::HandoverAssignmentError)
      expect(Kafka::HandoverAssignmentStrategy::InfeasibleError).to eq(Kafka::HandoverAssignmentError)
      expect(Kafka::HandoverStrategy).to eq(Kafka::HandoverAssignmentStrategy)
      expect(Kafka::ShiftHandoverAssignmentStrategy).to eq(Kafka::HandoverAssignmentStrategy)
    end
  end

  describe "native Assignor readback" do
    let(:cluster) { double(:cluster) }

    before do
      allow(cluster).to receive(:partitions_for) do |topic|
        [double(:"partition_info_#{topic}", partition_id: 0)]
      end
    end

    it "reads the first schedule back as MemberAssignment and round-trips the protocol encoding" do
      assignor = Kafka::ConsumerGroup::Assignor.new(
        cluster: cluster,
        strategy: described_class.new(build_work_order)
      )

      assignments = assignor.assign(members: build_members, topics: %w[A B C D])

      x_assignment = assignments["member-x-new"]
      y_assignment = assignments["member-y"]
      expect(x_assignment).to be_a(Kafka::Protocol::MemberAssignment)
      expect(y_assignment).to be_a(Kafka::Protocol::MemberAssignment)
      expect(x_assignment.topics).to eq("A" => [0], "C" => [0])
      expect(y_assignment.topics).to eq("B" => [0], "D" => [0])

      io = StringIO.new
      x_assignment.encode(Kafka::Protocol::Encoder.new(io))
      decoded = Kafka::Protocol::MemberAssignment.decode(
        Kafka::Protocol::Decoder.from_string(io.string)
      )
      expect(decoded.topics).to eq(x_assignment.topics)
    end

    it "reads the second schedule back through the same Assignor entry" do
      assignor = Kafka::ConsumerGroup::Assignor.new(
        cluster: cluster,
        strategy: described_class.new(build_work_order)
      )

      assignments = assignor.assign(
        members: build_members(%w[A C D]),
        topics: %w[A B C D]
      )

      expect(assignments["member-x-new"].topics).to eq("B" => [0], "D" => [0])
      expect(assignments["member-y"].topics).to eq("A" => [0], "C" => [0])
    end

    it "still runs the current round robin entry through the Assignor" do
      allow(cluster).to receive(:partitions_for) do |topic|
        (0...3).map { |partition_id| double(:"#{topic}_partition_#{partition_id}", partition_id: partition_id) }
      end

      assignor = Kafka::ConsumerGroup::Assignor.new(
        cluster: cluster,
        strategy: Kafka::RoundRobinAssignmentStrategy.new
      )
      members = {
        "member0" => double("member0", topics: ["greetings"]),
        "member1" => double("member1", topics: ["greetings"])
      }

      assignments = assignor.assign(members: members, topics: ["greetings"])
      read_back_ids = assignments.values.flat_map { |assignment| assignment.topics.fetch("greetings") }

      expect(read_back_ids.sort).to eq([0, 1, 2])
      expect(assignments.values).to all(be_a(Kafka::Protocol::MemberAssignment))
    end

    it "keeps RoundRobinAssignmentStrategy as the ConsumerGroup default" do
      group = Kafka::ConsumerGroup.new(
        cluster: double(:cluster),
        logger: Logger.new(File::NULL),
        group_id: "handover-test-group",
        session_timeout: 1,
        rebalance_timeout: 1,
        retention_time: -1,
        instrumenter: double(:instrumenter),
        assignment_strategy: nil
      )

      assignor = group.instance_variable_get(:@assignor)
      expect(assignor).to be_a(Kafka::ConsumerGroup::Assignor)
      expect(assignor.protocol_name).to eq("roundrobin")
    end
  end
end
