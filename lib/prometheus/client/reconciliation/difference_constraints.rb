# encoding: UTF-8

module Prometheus
  module Client
    module Reconciliation
      # Exact difference constraints.
      #
      # Every constraint has the form `x[to] - x[from] <= bound`, with `strict`
      # changing it to `< bound`. Bounds are rationals; strictness is carried as
      # a negative infinitesimal coefficient so that a cycle whose rational sum
      # is zero but which contains a strict edge is still rejected.
      class DifferenceConstraints
        # A rational plus a coefficient of an infinitesimal epsilon.
        Weight = Struct.new(:rational, :epsilon) do
          def +(other)
            Weight.new(rational + other.rational, epsilon + other.epsilon)
          end

          def <=>(other)
            comparison = rational <=> other.rational
            return comparison unless comparison.zero?

            epsilon <=> other.epsilon
          end

          def negative?
            (self <=> Weight.new(Rational(0), 0)).negative?
          end
        end

        # `source` is metadata used only for reporting conflicting constraints.
        Constraint = Struct.new(:from, :to, :bound, :strict, :source, :kind, keyword_init: true) do
          def weight
            Weight.new(Number.parse(bound, "constraint bound"), strict ? -1 : 0)
          end

          def to_s
            operator = strict ? "<" : "<="
            "x[#{to}] - x[#{from}] #{operator} #{Number.format(bound)}"
          end
        end

        attr_reader :constraints

        def initialize(constraints = [])
          @constraints = constraints.dup
        end

        def add(from:, to:, bound:, strict: false, source: nil, kind: :constraint)
          @constraints << Constraint.new(
            from: from.to_s,
            to: to.to_s,
            bound: Number.parse(bound, "constraint bound"),
            strict: strict,
            source: source,
            kind: kind,
          )
          @analysis = nil
          self
        end

        def feasible?
          analysis.fetch(:feasible)
        end

        # Inclusion-minimal set of constraints that cannot hold together.
        # Returns an empty array when the full set is feasible.
        def minimal_conflict
          return [] if feasible?

          core = @constraints.dup
          loop do
            removed = false
            core.each do |constraint|
              break if core.size <= 1

              trial = core.reject { |item| item.equal?(constraint) }
              next if trial.empty?

              unless self.class.new(trial).feasible?
                core = trial
                removed = true
                break
              end
            end
            break unless removed
          end
          core
        end

        # One concrete rational assignment satisfying the whole system.
        #
        # Bellman-Ford runs over weights of the form `rational + epsilon`, where
        # a strict edge contributes an epsilon of -1. Substituting a small
        # positive rational for epsilon yields an exact witness. The bound on
        # that rational comes from the lexicographic slack of every constraint,
        # so no iterative approximation is needed.
        def witness
          result = analysis
          unless result[:feasible]
            raise InconsistentEvidenceError, "constraints are infeasible"
          end

          distances = result[:distances]
          delta = witness_delta(distances)
          candidate = distances.transform_values do |weight|
            weight.rational + weight.epsilon * delta
          end

          if satisfies?(candidate)
            return candidate.reject { |node, _value| node == "__zero__" }
          end

          # Defensive fallback: shrink the rational margin until every original
          # constraint (including strictness) holds exactly.
          delta /= 2
          5000.times do
            candidate = distances.transform_values do |weight|
              weight.rational + weight.epsilon * delta
            end
            return candidate.reject { |node, _value| node == "__zero__" } if satisfies?(candidate)

            delta /= 2
          end

          raise InconsistentEvidenceError, "unable to construct a witness"
        end

        private

        def nodes
          names = ["__zero__"]
          @constraints.each do |constraint|
            names << constraint.from
            names << constraint.to
          end
          names.uniq
        end

        def analysis
          return @analysis if defined?(@analysis) && @analysis

          graph = Hash.new { |hash, key| hash[key] = {} }
          nodes.each { |node| graph[node] }

          @constraints.each do |constraint|
            current = graph[constraint.from][constraint.to]
            weight = constraint.weight
            graph[constraint.from][constraint.to] = weight if current.nil? || (weight <=> current).negative?
          end

          zero = "__zero__"
          nodes.each do |node|
            next if node == zero
            # The reference node is zero, and every variable is reachable from it.
            graph[zero][node] ||= Weight.new(Rational(0), 0)
          end

          distances = {}
          predecessors = {}
          nodes.each { |node| distances[node] = Weight.new(Rational(0), 0) }

          last_changed = nil
          nodes.size.times do
            changed = nil
            graph.each do |from, targets|
              from_distance = distances[from]
              targets.each do |to, weight|
                candidate = from_distance + weight
                next unless (candidate <=> distances[to]).negative?

                distances[to] = candidate
                predecessors[to] = from
                changed = to
              end
            end
            last_changed = changed
            break unless changed
          end

          if last_changed
            cycle = extract_cycle(predecessors, last_changed)
            @analysis = { feasible: false, cycle: cycle, distances: distances }
          else
            @analysis = { feasible: true, distances: distances }
          end
        end

        def extract_cycle(predecessors, node)
          seen = {}
          current = node
          while current && !seen.key?(current)
            seen[current] = true
            current = predecessors[current]
          end
          return [] unless current

          cycle = [current]
          cursor = predecessors[current]
          while cursor && cursor != current
            cycle << cursor
            cursor = predecessors[cursor]
          end
          (cycle << current).reverse
        end

        # A positive rational small enough that substituting epsilon = delta
        # into the Bellman-Ford distances satisfies every original constraint.
        #
        # For each edge, f(delta) = x[to] - x[from] - bound is linear. The
        # lexicographic slack says f(0) <= 0 (or < 0 for strict edges), so an
        # upper bound on delta only comes from edges with f(0) < 0 and a
        # positive slope.
        def witness_delta(distances)
          bound = nil
          @constraints.each do |constraint|
            from = distances[constraint.from]
            to = distances[constraint.to]

            f0 = to.rational - from.rational - constraint.bound
            slope = to.epsilon - from.epsilon
            next unless f0.negative? && slope.positive?

            limit = -f0 / slope
            bound = limit if bound.nil? || limit < bound
          end

          bound ? bound / 2 : Rational(1)
        end

        def satisfies?(candidate)
          @constraints.all? do |constraint|
            lhs = candidate[constraint.from]
            rhs = candidate[constraint.to]
            lhs = lhs.nil? ? Rational(0) : lhs
            rhs = rhs.nil? ? Rational(0) : rhs
            difference = rhs - lhs
            if constraint.strict
              difference < constraint.bound
            else
              difference <= constraint.bound
            end
          end
        end
      end
    end
  end
end
