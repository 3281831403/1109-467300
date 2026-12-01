require_relative "order_key"
require_relative "records"

module Kiba
  module Ledger
    # Selects the optimal alignment inside one mutually-influencing range.
    #
    # The selection rules, in priority order:
    #   1. pair as many arrivals with signatures as possible;
    #   2. among maximum-cardinality matchings, keep as many original
    #      (registered-work-order) pairs as possible;
    #   3. among those, walk arrivals in their original order and give the
    #      earliest available signature (original occurrence order) priority.
    #
    # The whole lexicographic objective is encoded into one big-integer cost
    # matrix and solved with the O(n^3) Hungarian algorithm, so the result is
    # globally optimal rather than a greedy approximation.
    module Optimizer
      module_function

      Assignment = Struct.new(:pairs, :arrival_for, :signature_for,
                              :unmatched_arrivals, :unmatched_signatures,
                              keyword_init: true)

      def solve(arrivals, signatures, adjacency_limit: 1)
        arrivals = arrivals.to_a
        signatures = signatures.to_a
        arrival_for = Array.new(arrivals.size)
        signature_for = Array.new(signatures.size)

        if arrivals.empty? || signatures.empty?
          return Assignment.new(
            pairs: [],
            arrival_for: arrival_for,
            signature_for: signature_for,
            unmatched_arrivals: arrivals.map.with_index { |arrival, index| [arrival, index] },
            unmatched_signatures: signatures.map.with_index { |signature, index| [signature, index] }
          )
        end

        chosen = best_indices(arrivals, signatures, adjacency_limit)

        pairs = []
        chosen.each_with_index do |signature_index, arrival_index|
          next if signature_index.nil?

          arrival_for[arrival_index] = signature_index
          signature_for[signature_index] = arrival_index
          pairs << [arrivals[arrival_index], signatures[signature_index]]
        end

        Assignment.new(
          pairs: pairs,
          arrival_for: arrival_for,
          signature_for: signature_for,
          unmatched_arrivals: arrivals.each_with_index
            .reject { |_, index| arrival_for[index].nil? }
            .map { |arrival, index| [arrival, index] },
          unmatched_signatures: signatures.each_with_index
            .reject { |_, index| signature_for[index].nil? }
            .map { |signature, index| [signature, index] }
        )
      end

      def eligible?(arrival, signature, adjacency_limit)
        return false unless arrival.same_vehicle?(signature)

        signature.allowed_work_orders(adjacency_limit).any? do |work_order|
          OrderKey.equal?(work_order, arrival.order_key)
        end
      end

      # Returns an array mapping each matched arrival index to its signature
      # index; unmatched arrivals map to nil.
      def best_indices(arrivals, signatures, adjacency_limit)
        m = arrivals.size
        n = signatures.size
        base = n + 2
        original_scale = base**m
        card_scale = (m + 1) * original_scale
        lex_bound = base**m

        size = m + n
        matrix = Array.new(size) { Array.new(size, 0) }

        m.times do |i|
          power = base**(m - 1 - i)
          unmatched_digit = (n + 1) * power
          matrix[i] = Array.new(size, 0)

          n.times do |j|
            if eligible?(arrivals[i], signatures[j], adjacency_limit)
              original_bonus = signatures[j].original_pair_for?(arrivals[i]) ? original_scale : 0
              lex_term = (j + 1) * power
              matrix[i][j] = -card_scale - original_bonus + lex_term
            else
              matrix[i][j] = nil # filled below as forbidden
            end
          end

          (n...size).each do |dummy_column|
            matrix[i][dummy_column] = unmatched_digit
          end
        end

        n.times do |j|
          (m...size).each do |dummy_row|
            matrix[dummy_row][j] = 0
          end
        end
        (m...size).each do |row|
          (n...size).each do |column|
            matrix[row][column] = 0
          end
        end

        forbidden = size * (card_scale + original_scale) + lex_bound + 1
        m.times do |i|
          n.times do |j|
            matrix[i][j] = forbidden if matrix[i][j].nil?
          end
        end

        shift = -matrix.flatten.min
        matrix.each { |row| row.map! { |cost| cost + shift } }

        assignment = hungarian_min(matrix)

        arrival_to_signature = Array.new(m)
        assignment.each do |row_index, column_index|
          next unless row_index < m && column_index < n

          # Defensive: never accept a forbidden cell if the solver ever returns
          # one (a feasible padded assignment always exists).
          next if matrix[row_index][column_index] - shift >= forbidden

          arrival_to_signature[row_index] = column_index
        end

        arrival_to_signature
      end

      # Minimum-weight perfect assignment for a square matrix using the
      # O(n^3) Hungarian algorithm (1-indexed e-maxx formulation).
      def hungarian_min(cost)
        n = cost.size
        u = Array.new(n + 1, 0)
        v = Array.new(n + 1, 0)
        match_row = Array.new(n + 1, 0)   # match_row[column] = assigned row
        way = Array.new(n + 1, 0)

        (1..n).each do |row|
          match_row[0] = row
          column = 0
          min_reduced = Array.new(n + 1) { nil }
          used = Array.new(n + 1, false)

          loop do
            used[column] = true
            current_row = match_row[column]
            delta = nil
            next_column = 0

            (1..n).each do |candidate|
              next if used[candidate]

              reduced = cost[current_row - 1][candidate - 1] - u[current_row] - v[candidate]
              if min_reduced[candidate].nil? || reduced < min_reduced[candidate]
                min_reduced[candidate] = reduced
                way[candidate] = column
              end

              if delta.nil? || min_reduced[candidate] < delta
                delta = min_reduced[candidate]
                next_column = candidate
              end
            end

            (0..n).each do |candidate|
              if used[candidate]
                u[match_row[candidate]] += delta
                v[candidate] -= delta
              else
                min_reduced[candidate] -= delta if min_reduced[candidate]
              end
            end

            column = next_column
            break if match_row[column].zero?
          end

          loop do
            previous = way[column]
            match_row[column] = match_row[previous]
            column = previous
            break if column.zero?
          end
        end

        assignment = {}
        (1..n).each do |column|
          assignment[match_row[column] - 1] = column - 1
        end
        assignment
      end
    end
  end
end
