# frozen_string_literal: true

require 'set'

module CompatibilityCheck
  # A shortest, replayable divergence: the old-archive start point, the action
  # sequence found by breadth-first search, and the two conflicting
  # observations produced by the real AASM callbacks.
  Counterexample = Struct.new(:start_point, :actions, :observation_a, :observation_b) do
    def length
      actions.length
    end

    def describe
      lines = []
      lines << "  start:        #{start_point.inspect}"
      lines << "  replay (#{length} action#{'s' unless length == 1}):"
      actions.each_with_index { |action, index| lines << "    #{index + 1}. #{action.inspect}" }
      lines
    end
  end

  # Breadth-first exploration of two rule versions running in lockstep over
  # one shared, finite alphabet. Edges all cost one action, so the first
  # divergence found is a minimum-length counterexample.
  class PairExplorer
    attr_reader :explored_pairs, :alphabet

    def initialize(version_a, version_b)
      @runner_a = Runner.new(version_a)
      @runner_b = Runner.new(version_b)
      # Only events defined by both versions are allowed inputs for a pair.
      # Version-only events are evaluated separately through reachability.
      shared_events = @runner_a.defined_events & @runner_b.defined_events
      @alphabet = IntakeRules.alphabet_for(shared_events)
      @explored_pairs = 0
    end

    def find_counterexample(start_points)
      queue = []
      visited = Set.new
      start_points.each do |start_point|
        snapshot_a = @runner_a.start_snapshot(start_point)
        snapshot_b = @runner_b.start_snapshot(start_point)
        pair_key = [snapshot_a.key, snapshot_b.key]
        next if visited.include?(pair_key)

        visited << pair_key
        queue << [start_point, snapshot_a, snapshot_b, []]
      end

      until queue.empty?
        start_point, current_a, current_b, path = queue.shift
        @alphabet.each do |action|
          observation_a = @runner_a.step(current_a, action)
          observation_b = @runner_b.step(current_b, action)
          @explored_pairs += 1

          unless observation_a.compatible?(observation_b)
            return Counterexample.new(
              start_point,
              path + [action],
              observation_a,
              observation_b
            )
          end

          next_a = observation_a.snapshot
          next_b = observation_b.snapshot
          pair_key = [next_a.key, next_b.key]
          next if visited.include?(pair_key)

          visited << pair_key
          queue << [start_point, next_a, next_b, path + [action]]
        end
      end
      nil
    end

    def replay(counterexample)
      [
        @runner_a.replay(counterexample.start_point, counterexample.actions),
        @runner_b.replay(counterexample.start_point, counterexample.actions)
      ]
    end

    def runner(version)
      version == @runner_a.version ? @runner_a : @runner_b
    end
  end

  # Single-version reachability over the finite starts and alphabet. Used to
  # prove that a state only present in one rule version is unreachable from
  # any visible old-archive starting point.
  class Reachability
    def initialize(version)
      @runner = Runner.new(version)
      @alphabet = IntakeRules.alphabet_for(@runner.defined_events)
    end

    def reachable_states(start_points)
      reachable = Set.new
      start_points.each do |start_point|
        collect(@runner.start_snapshot(start_point), reachable, Set.new)
      end
      reachable
    end

    private

    def collect(snapshot, reachable, visited)
      return if visited.include?(snapshot.key)

      visited << snapshot.key
      reachable << snapshot.state
      @alphabet.each do |action|
        observation = @runner.step(snapshot, action)
        collect(observation.snapshot, reachable, visited)
      end
    end
  end
end
