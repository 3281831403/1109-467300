# frozen_string_literal: true

module Feedjira
  class AttachmentLedger
    # Enumerates every globally consistent assignment of observations to
    # releases, then reports only the parts every assignment agrees on.
    #
    # Solving is deliberately global: withdrawing one signed claim can reopen
    # unrelated occurrences of the same media, so per-observation guessing is
    # never allowed to produce a half-committed answer. Releases and evidence
    # are verified when the ledger is loaded, so this class works only with
    # material that already passed signature checks.
    class Solver
      # One complete global solution: every observation mapped to a release.
      class Assignment
        attr_reader :mapping

        def initialize(mapping)
          @mapping = mapping
        end

        def release_for(observation)
          @mapping[observation]
        end
      end

      COMPARABLE_FIELDS = %w[length duration language mime_type].freeze

      attr_reader :evidence

      def initialize(releases:, pages:, evidence:, handoffs:, candidates:)
        @releases = releases.values
        @pages = pages
        @evidence = evidence
        @handoffs = handoffs
        @candidates = candidates
        @observations = pages.flat_map(&:observations)
        @solvable = @observations.select { |observation| in_scope?(observation) }
      end

      def assignments
        @assignments ||= enumerate({})
      end

      def observations
        @observations
      end

      def solvable?(observation)
        in_scope?(observation)
      end

      def solutions?
        !assignments.empty?
      end

      def agreed_release(observation)
        found = assignments.filter_map { |assignment| assignment.release_for(observation) }.uniq
        found.one? ? found.first : nil
      end

      def candidates_for(observation)
        found = assignments.filter_map { |assignment| assignment.release_for(observation) }.uniq
        found.sort_by(&:id)
      end

      private

      def enumerate(assigned)
        return [] if conflict?(assigned)
        return [Assignment.new(assigned.dup)] if assigned.size == @solvable.size

        observation = @solvable[assigned.size]
        allowed_releases(observation).flat_map do |release|
          assigned[observation] = release
          result = enumerate(assigned)
          assigned.delete(observation)
          result
        end
      end

      def conflict?(assigned)
        assigned.any? do |observation, release|
          !compatible?(observation, release) ||
            distinct_conflict?(observation, release, assigned)
        end || coupled_conflict?(assigned)
      end

      def in_scope?(observation)
        page_for(observation).in_scope?(observation)
      end

      def page_for(observation)
        @pages.find { |candidate| candidate.id == observation.page_id }
      end

      def distinct_conflict?(observation, release, assigned)
        page = page_for(observation)
        return false unless page.distinct.include?(observation.key)

        assigned.any? do |other, other_release|
          !other.equal?(observation) &&
            other.page_id == observation.page_id &&
            page.distinct.include?(other.key) &&
            release.equal?(other_release)
        end
      end

      def coupled_conflict?(assigned)
        assignment = assigned.to_h
        coupled_groups.any? do |group|
          picked = group.filter_map { |observation| assignment[observation] }
          picked.uniq.size > 1
        end
      end

      def coupled_groups
        @coupled_groups ||= begin
          parents = @solvable.to_h { |observation| [observation, observation] }
          @handoffs.each do |handoff|
            members = handoff.occurrences.filter_map do |ref|
              find_observation(ref.page_id, ref.key)
            end
            members.combination(2) { |left, right| union(parents, left, right) }
          end
          @solvable.group_by { |observation| root(parents, observation) }
                   .values.select { |group| group.size > 1 }
        end
      end

      def union(parents, left, right)
        parents[root(parents, left)] = root(parents, right)
      end

      def root(parents, node)
        return node if parents[node].equal?(node)

        parents[node] = root(parents, parents[node])
      end

      def find_observation(page_id, key)
        @observations.find do |observation|
          observation.page_id == page_id.to_s && observation.key == key.to_s
        end
      end

      def allowed_releases(observation)
        pinned = pinned_release(observation)
        return [pinned] if pinned

        declared_releases(observation)
      end

      def declared_releases(observation)
        pool = @releases
        if @candidates.declared?(observation.page_id, observation.key)
          ids = @candidates.release_ids(observation.page_id, observation.key)
          pool = @releases.select { |release| ids.include?(release.id.to_s) }
        end

        pool.select { |release| compatible?(observation, release) }
      end

      def pinned_release(observation)
        entry = @evidence.find do |candidate|
          candidate.page_id == observation.page_id && candidate.key == observation.key
        end

        entry && @releases.find { |release| release.id == entry.release_id }
      end

      def compatible?(observation, release)
        COMPARABLE_FIELDS.all? do |field|
          value = observation[field]
          expected = release.attributes[field]
          value.nil? || expected.nil? || value.to_s == expected.to_s
        end
      end
    end
  end
end
