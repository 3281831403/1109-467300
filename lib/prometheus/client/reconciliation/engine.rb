# encoding: UTF-8

module Prometheus
  module Client
    module Reconciliation
      # Result of asking whether one observation can be the final reading of a
      # label under one shared clock assignment.
      Candidate = Struct.new(:label, :observation, :possible, keyword_init: true) do
        def value
          observation.value
        end
      end

      # Result of asking whether a complete selection can coexist on one board.
      Verification = Struct.new(:feasible, :selection, :conflict, :witness, keyword_init: true) do
        def values
          selection.each_with_object({}) do |(label, observation), acc|
            acc[label] = observation.value
          end
        end
      end

      # Result of checking independent signature cards against the frozen batch.
      Audit = Struct.new(:base_feasible, :base_conflict, :cards_feasible, :card_conflict, :cards, keyword_init: true)

      CardAudit = Struct.new(:card, :feasible, :conflict, keyword_init: true)

      # Solves "which archived reading could be the one most_recent reported?"
      #
      # The model has one offset variable per worker, shared by every label
      # that worker reported. An observation's true time is
      #
      #   written_at - worker_offset
      #
      # and every clock offset is constrained once, for the whole batch.
      class Engine
        attr_reader :workers, :observations, :evidence

        def self.from_document(document)
          new(
            workers: document.workers.values,
            observations: document.observations,
            evidence: document.evidence,
          )
        end

        def initialize(workers:, observations:, evidence: [])
          @workers = workers.to_h { |worker| [worker.name, worker] }
          @observations = observations.dup
          @evidence = evidence.dup

          raise InputError, "at least one worker is required" if @workers.empty?

          @observations.each do |observation|
            raise UnknownReferenceError, "unknown worker #{observation.worker.inspect}" unless @workers.key?(observation.worker)
          end
          @evidence.each do |item|
            observation(item.before)
            observation(item.after)
          end
        end

        def labels
          @observations.map(&:label).uniq
        end

        def observations_for(label)
          @observations.select { |observation| observation.label == label.to_s }
        end

        def observation(id)
          @observation_index ||= @observations.to_h { |observation| [observation.id, observation] }
          @observation_index.fetch(id.to_s) do
            raise UnknownReferenceError, "unknown observation #{id.inspect}"
          end
        end

        # Every observation that could be the strictly latest one for `label`.
        def possible(label)
          rows = observations_for(label)
          if rows.empty?
            raise UnknownReferenceError, "unknown label #{label.inspect}"
          end

          rows.map do |candidate|
            constraints = constraints_for_last(candidate, rows)
            Candidate.new(label: candidate.label, observation: candidate, possible: constraints.feasible?)
          end
        end

        def possible_all(labels = self.labels)
          labels.each_with_object({}) do |label, acc|
            acc[label.to_s] = possible(label)
          end
        end

        # Verify that every `label => observation_id` choice can be the actual
        # latest reading in one single assignment of worker offsets.
        #
        # Returns the observation objects and their stored values. A confirmed
        # zero is returned as 0, not as a missing value.
        def verify(selection)
          normalized = normalize_selection(selection)
          constraints = base_constraints

          normalized.each do |label, candidate|
            rows = observations_for(label)
            if rows.empty?
              raise UnknownReferenceError, "unknown label #{label.inspect}"
            end
            unless rows.any? { |row| row.id == candidate.id }
              raise InputError, "observation #{candidate.id} does not belong to label #{label}"
            end

            add_last_constraints(
              constraints,
              candidate,
              rows,
              source: "candidate:#{label}:#{candidate.id}",
            )
          end

          if constraints.feasible?
            Verification.new(
              feasible: true,
              selection: normalized,
              conflict: [],
              witness: safe_witness(constraints),
            )
          else
            Verification.new(
              feasible: false,
              selection: normalized,
              conflict: constraints.minimal_conflict,
              witness: nil,
            )
          end
        end

        # Check that the frozen batch plus one or more independently signed
        # cards is jointly satisfiable. Nothing is written to disk here.
        def audit(cards, include_cards: true)
          base = base_constraints
          base_feasible = base.feasible?
          base_conflict = base_feasible ? [] : base.minimal_conflict

          card_audits = cards.map do |card|
            together = DifferenceConstraints.new(base.constraints)
            add_evidence_constraints(together, [card])
            feasible = together.feasible?
            CardAudit.new(
              card: card,
              feasible: feasible,
              conflict: feasible ? [] : together.minimal_conflict,
            )
          end

          all = base
          unless include_cards
            return Audit.new(
              base_feasible: base_feasible,
              base_conflict: base_conflict,
              cards_feasible: nil,
              card_conflict: [],
              cards: card_audits,
            )
          end

          add_evidence_constraints(all, cards)
          all_feasible = all.feasible?
          card_conflict = all_feasible ? [] : all.minimal_conflict

          Audit.new(
            base_feasible: base_feasible,
            base_conflict: base_conflict,
            cards_feasible: all_feasible,
            card_conflict: card_conflict,
            cards: card_audits,
          )
        end

        # The minimal set of constraints that makes the shared clock model
        # infeasible, with no cards applied. Empty when the batch is coherent.
        def conflict
          constraints = base_constraints
          constraints.feasible? ? [] : constraints.minimal_conflict
        end

        private

        def normalize_selection(selection)
          unless selection.respond_to?(:each_pair)
            raise InputError, "candidates must be a map of label => observation id"
          end

          selection.each_pair.each_with_object({}) do |(label, value), acc|
            label = label.to_s
            raise InputError, "duplicate candidate for label #{label}" if acc.key?(label)

            acc[label] = observation(value)
          end
        end

        def constraints_for_last(candidate, rows)
          constraints = base_constraints
          add_last_constraints(
            constraints,
            candidate,
            rows,
            source: "candidate:#{candidate.label}:#{candidate.id}",
          )
          constraints
        end

        def base_constraints
          constraints = DifferenceConstraints.new
          add_worker_constraints(constraints)
          add_evidence_constraints(constraints, @evidence)
          constraints
        end

        def add_worker_constraints(constraints)
          @workers.each_value do |worker|
            constraints.add(
              from: "__zero__",
              to: worker.name,
              bound: worker.offset_max,
              source: "worker:#{worker.name}:offset_max",
              kind: :clock_range,
            )
            constraints.add(
              from: worker.name,
              to: "__zero__",
              bound: -worker.offset_min,
              source: "worker:#{worker.name}:offset_min",
              kind: :clock_range,
            )
          end
        end

        def add_evidence_constraints(constraints, items)
          items.each do |item|
            before = observation(item.before)
            after = observation(item.after)
            # t_after > t_before
            # => offset_after_worker - offset_before_worker < written_after - written_before
            constraints.add(
              from: before.worker,
              to: after.worker,
              bound: after.written_at - before.written_at,
              strict: true,
              source: "#{item.kind == :signature_card ? "signature_card" : "evidence"}:#{item.id}",
              kind: item.kind == :signature_card ? :signature_card : :evidence,
            )
          end
        end

        def add_last_constraints(constraints, candidate, rows, source:)
          rows.each do |other|
            next if other.id == candidate.id

            # t_candidate > t_other
            # => offset_candidate - offset_other < written_candidate - written_other
            constraints.add(
              from: other.worker,
              to: candidate.worker,
              bound: candidate.written_at - other.written_at,
              strict: true,
              source: "#{source}:over:#{other.id}",
              kind: :candidate_order,
            )
          end
        end

        def safe_witness(constraints)
          constraints.witness
        rescue InconsistentEvidenceError
          nil
        end
      end
    end
  end
end
