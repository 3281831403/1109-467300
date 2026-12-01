# frozen_string_literal: true

$LOAD_PATH.unshift File.expand_path('lib', __dir__)
require 'compatibility_check'

module CompatibilityCheck
  class CheckHarness
    def initialize
      @failures = []
      @checks = 0
    end

    def assert(condition, message)
      @checks += 1
      @failures << message unless condition
      puts "  #{condition ? 'PASS' : 'FAIL'}: #{message}"
    end

    def assert_equal(expected, actual, message)
      assert(expected == actual, "#{message} (expected #{expected.inspect}, got #{actual.inspect})")
    end

    def report
      puts
      if @failures.empty?
        puts "ALL #{@checks} CHECKS PASSED"
        true
      else
        puts "#{@failures.size} OF #{@checks} CHECKS FAILED:"
        @failures.each { |message| puts "  - #{message}" }
        false
      end
    end
  end

  class CheckRun
    def self.run
      new.run
    end

    def run
      @harness = CheckHarness.new
      puts '== AASM rule compatibility checks =='
      check_directed_transitions
      check_rejected_events_keep_quota
      check_shortest_counterexample
      check_unreachable_state_is_not_a_divergence
      @harness.report
    end

    private

    def start(state, slots)
      Start.new(state, slots)
    end

    def action(event, kwargs = {})
      Action.new(event, kwargs)
    end

    # Both versions permit each target state on its own when both guards hold.
    def check_directed_transitions
      puts
      puts '-- isolated directed transitions at pending / 1 slot left --'
      %i[v1_accepted_first v2_held_first].each do |version|
        runner = Runner.new(version)
        point = start(:pending, 1)
        probe = action(:approve, priority: true)
        snapshot = runner.start_snapshot(point)
        %i[accepted held].each do |target|
          permitted = runner.may_transition_to?(snapshot, probe, target)
          @harness.assert(permitted == true,
                          "#{version}: may approve to #{target.inspect} in isolation")
        end
      end

      %i[v1_accepted_first v2_held_first].each do |version|
        runner = Runner.new(version)
        %i[accepted held].each do |target|
          snapshot = runner.start_snapshot(start(:pending, 1))
          object = runner.restore(snapshot)
          result = object.approve(target, priority: true)
          observation = Observation.new(nil, result == true, object.aasm.current_state,
                                        object.slots_left, object.receipts.dup, nil)
          @harness.assert(observation.accepted && observation.state == target,
                          "#{version}: directed approve(#{target.inspect}) lands on #{target.inspect}")
        end
      end
    end

    # A rejected event must leave state, quota and receipts untouched, as
    # reported by the real (non-whiny) AASM event method.
    def check_rejected_events_keep_quota
      puts
      puts '-- rejected events keep the real, unconsumed state --'
      %i[v1_accepted_first v2_held_first].each do |version|
        runner = Runner.new(version)

        blocked = runner.step(runner.start_snapshot(start(:received, 0)), action(:register))
        @harness.assert(blocked.accepted == false,
                        "#{version}: register with zero slots is rejected")
        @harness.assert_equal(:received, blocked.state,
                              "#{version}: rejected register keeps received state")
        @harness.assert_equal(0, blocked.slots_left,
                              "#{version}: rejected register consumes no slot")
        @harness.assert_equal([], blocked.receipts,
                              "#{version}: rejected register issues no receipt")

        refused = runner.step(runner.start_snapshot(start(:pending, 1)),
                              action(:approve, priority: false))
        @harness.assert(refused.accepted == false,
                        "#{version}: non-priority approve is rejected")
        @harness.assert_equal(:pending, refused.state,
                              "#{version}: rejected approve keeps pending state")
        @harness.assert_equal(1, refused.slots_left,
                              "#{version}: rejected approve consumes no slot")
        @harness.assert_equal([], refused.receipts,
                              "#{version}: rejected approve issues no receipt")
      end
    end

    def check_shortest_counterexample
      puts
      puts '-- v1 vs v2: shortest real counterexample over all old-archive starts --'
      start_points = IntakeRules.start_points
      explorer = PairExplorer.new(:v1_accepted_first, :v2_held_first)

      counterexample = explorer.find_counterexample(start_points)
      @harness.assert(!counterexample.nil?,
                      'a counterexample exists between the two rule versions')
      return if counterexample.nil?

      @harness.assert_equal(start(:pending, 1).inspect, counterexample.start_point.inspect,
                            'shortest counterexample starts from a real old-archive pending record')
      @harness.assert_equal(1, counterexample.length,
                            'shortest counterexample is a single approve')
      @harness.assert_equal([action(:approve, priority: true)].map(&:inspect),
                            counterexample.actions.map(&:inspect),
                            'counterexample replay sequence')
      verify_no_shorter(counterexample)

      observations_a, observations_b = explorer.replay(counterexample)
      assert_final_divergence(observations_a.last, observations_b.last)
      puts
      puts counterexample.describe
      print_observation('v1_accepted_first', observations_a)
      print_observation('v2_held_first', observations_b)

      puts
      puts '-- full business chain from a fresh received record at the quota cap --'
      fresh_start = start(:received, IntakeRules::QUOTA_CAP)
      chain_explorer = PairExplorer.new(:v1_accepted_first, :v2_held_first)
      chain = chain_explorer.find_counterexample([fresh_start])
      @harness.assert(!chain.nil?,
                      'the register-then-approve chain also diverges from received')
      @harness.assert_equal(2, chain.length,
                            'from received the shortest chain is register then approve')
      verify_no_shorter(chain)
      chain_a, chain_b = chain_explorer.replay(chain)
      assert_observation(chain_a.first, chain_b.first,
                         true, :pending, IntakeRules::QUOTA_CAP - 1, :registered,
                         'register consumes exactly one slot and behaves identically')
      assert_final_divergence(chain_a.last, chain_b.last)
      puts
      puts chain.describe
      print_observation('v1_accepted_first', chain_a)
      print_observation('v2_held_first', chain_b)
      puts "  explored paired transitions (all starts): #{explorer.explored_pairs}"
    end

    def check_unreachable_state_is_not_a_divergence
      puts
      puts '-- v1 vs v3: unreachable extra state must not be reported --'
      v3 = Runner.new(:v3_unreachable_state)
      v1 = Runner.new(:v1_accepted_first)
      start_points = IntakeRules.start_points

      @harness.assert(v3.states.include?(:quarantined),
                      'v3 really declares the extra quarantined state')
      @harness.assert(v3.defined_events.include?(:dismiss),
                      'v3 really declares the dismiss event leaving quarantined')
      @harness.assert(!v1.states.include?(:quarantined),
                      'v1 has no quarantined state')

      reachable = Reachability.new(:v3_unreachable_state).reachable_states(start_points)
      @harness.assert(!reachable.include?(:quarantined),
                      'quarantined is unreachable from every old-archive start point')
      @harness.assert(reachable.sort == %i[accepted held pending received].sort,
                      "reachable v3 states stay inside the shared four states (#{reachable.to_a.sort.inspect})")

      explorer = PairExplorer.new(:v1_accepted_first, :v3_unreachable_state)
      counterexample = explorer.find_counterexample(start_points)
      @harness.assert(counterexample.nil?,
                      'no counterexample exists over the finite starts and allowed inputs')
      puts "  exhausted paired transitions with no divergence: #{explorer.explored_pairs}"
      puts "  start points: #{start_points.size}, shared inputs: #{explorer.alphabet.size}"
    end

    # Independent brute-force proof: enumerate every action sequence up to
    # (but not including) the reported length and confirm none diverges. This
    # does not reuse the BFS, so the shortest-length claim is checked twice.
    def verify_no_shorter(counterexample)
      runner_a = Runner.new(:v1_accepted_first)
      runner_b = Runner.new(:v2_held_first)
      alphabet = IntakeRules.alphabet_for(runner_a.defined_events & runner_b.defined_events)
      point = counterexample.start_point
      max_depth = counterexample.length - 1

      snapshot_a = runner_a.start_snapshot(point)
      snapshot_b = runner_b.start_snapshot(point)
      @harness.assert(snapshot_a.key == snapshot_b.key,
                      "both versions start from the identical snapshot at #{point.inspect}")

      shorter = shortest_diverging_path(snapshot_a, snapshot_b, alphabet,
                                        runner_a, runner_b, max_depth)
      @harness.assert(shorter.nil?,
                      "no sequence shorter than #{counterexample.length} action(s) diverges " \
                      "from #{point.inspect}#{shorter ? " (found #{shorter.map(&:inspect)})" : ''}")
    end

    def shortest_diverging_path(snapshot_a, snapshot_b, alphabet, runner_a, runner_b, max_depth)
      return nil if max_depth.zero?

      queue = [[snapshot_a, snapshot_b, []]]
      visited = Set[[snapshot_a.key, snapshot_b.key]]
      until queue.empty?
        current_a, current_b, path = queue.shift
        next if path.length >= max_depth

        alphabet.each do |probe|
          observation_a = runner_a.step(current_a, probe)
          observation_b = runner_b.step(current_b, probe)
          return path + [probe] unless observation_a.compatible?(observation_b)

          pair_key = [observation_a.snapshot.key, observation_b.snapshot.key]
          next if visited.include?(pair_key)

          visited << pair_key
          queue << [observation_a.snapshot, observation_b.snapshot, path + [probe]]
        end
      end
      nil
    end

    def assert_observation(observation_a, observation_b, accepted, state, slots, receipt, message)
      [observation_a, observation_b].each do |observation|
        @harness.assert(observation.accepted == accepted &&
                        observation.state == state &&
                        observation.slots_left == slots &&
                        observation.receipts.last == receipt,
                        "#{message}: #{observation.inspect}")
      end
    end

    def assert_final_divergence(observation_a, observation_b)
      @harness.assert(!observation_a.compatible?(observation_b),
                      'final approve observations genuinely diverge')
      @harness.assert_equal(:accepted, observation_a.state,
                            'v1 lands on accepted')
      @harness.assert_equal(0, observation_a.slots_left,
                            'v1 consumes the last slot')
      @harness.assert_equal(:acceptance, observation_a.receipts.last,
                            'v1 issues an acceptance receipt')
      @harness.assert_equal(:held, observation_b.state,
                            'v2 lands on held')
      @harness.assert_equal(1, observation_b.slots_left,
                            'v2 keeps the last slot reserved')
      @harness.assert_equal(:hold_notice, observation_b.receipts.last,
                            'v2 issues a hold notice receipt')
    end

    def print_observation(version, observations)
      puts "  #{version}:"
      observations.each do |observation|
        puts "    #{observation.action.inspect} -> accepted=#{observation.accepted} " \
             "state=#{observation.state.inspect} slots_left=#{observation.slots_left} " \
             "receipts=#{observation.receipts.inspect}"
      end
    end
  end
end

exit(CompatibilityCheck::CheckRun.run ? 0 : 1)
