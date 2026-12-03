require 'set'
require 'rsolr/copy_audit/rule'
require 'rsolr/copy_audit/auditor'

module RSolr
  module CopyAudit
    # A candidate rule version shipped in the archive directory.
    RuleVersion = Struct.new(:id, :rules, keyword_init: true)

    # One sampling export. It declares the output field range it
    # actually observed; fields outside that range carry no constraint.
    #
    #   name         export identifier
    #   fields       declared scope (selected output field names)
    #   multisets    field => complete value multiset (exact counts)
    #   lower_bounds field => value => minimum count
    #   evidence     trustworthy occurrence credentials
    #                [{id:, field:, value:}]
    #   input        original add document for this batch, when it was
    #                retained; enables deterministic reconstruction
    #   known_fields extra concrete field names that may exist in the
    #                batch even though no output value was sampled
    class Export
      attr_reader :name, :fields, :multisets, :lower_bounds, :evidence, :input, :known_fields

      attr_writer :evidence

      def initialize(name:, fields: [], multisets: {}, lower_bounds: {}, evidence: [], input: nil, known_fields: [])
        @name = name
        @fields = fields.map(&:to_s)
        @multisets = normalize_multisets(multisets)
        @lower_bounds = normalize_bounds(lower_bounds)
        @evidence = evidence.map { |entry| entry.transform_keys(&:to_sym) }
        @input = input
        @known_fields = known_fields.map(&:to_s)
        validate!
      end

      def scoped?(field)
        @fields.include?(field.to_s)
      end

      def exact?(field)
        @multisets.key?(field.to_s)
      end

      def observed_count(field, value)
        field = field.to_s
        if @multisets.key?(field)
          @multisets[field].count(value.to_s)
        elsif @lower_bounds.key?(field)
          @lower_bounds[field].fetch(value.to_s, 0)
        end
      end

      def observed_values(field)
        field = field.to_s
        if @multisets.key?(field)
          @multisets[field].uniq
        elsif @lower_bounds.key?(field)
          @lower_bounds[field].keys
        else
          []
        end
      end

      def field_universe
        (@fields + @known_fields + @evidence.map { |entry| entry[:field].to_s }).uniq
      end

      private

      def normalize_multisets(hash)
        hash.each_with_object({}) do |(field, values), result|
          result[field.to_s] = Array(values).map(&:to_s)
        end
      end

      def normalize_bounds(hash)
        hash.each_with_object({}) do |(field, per_value), result|
          result[field.to_s] = per_value.each_with_object({}) do |(value, bound), inner|
            inner[value.to_s] = bound
          end
        end
      end

      def validate!
        overlap = @multisets.keys & @lower_bounds.keys
        raise ArgumentError, "export #{@name} mixes multiset and lower bound on #{overlap.join(', ')}" unless overlap.empty?

        unknown = (@multisets.keys + @lower_bounds.keys).reject { |field| scoped?(field) }
        raise ArgumentError, "export #{@name} observes undeclared field #{unknown.join(', ')}" unless unknown.empty?
      end
    end

    # One way a physical output copy can come to exist.
    Producer = Struct.new(:origin, :field, :rule_number, :source_field, keyword_init: true) do
      def label
        if origin == :direct
          "direct:#{field}"
        else
          "copy:rule#{rule_number}:#{source_field}->#{field}"
        end
      end

      def self.label_for(occurrence)
        if occurrence.direct?
          "direct:#{occurrence.field}"
        else
          "copy:rule#{occurrence.rule_number}:#{occurrence.source_field}->#{occurrence.field}"
        end
      end
    end

    SourceExplanation = Struct.new(
      :export, :field, :value, :observed_count, :exact,
      :necessary, :possible, :indistinguishable_candidates,
      keyword_init: true
    )

    Conflict = Struct.new(:kind, :detail, keyword_init: true)

    class Solution
      attr_reader :feasible_versions, :per_export, :conflicts, :explanations, :reconstructions

      def initialize(feasible_versions:, per_export:, conflicts:, explanations:, reconstructions:)
        @feasible_versions = feasible_versions
        @per_export = per_export
        @conflicts = conflicts
        @explanations = explanations
        @reconstructions = reconstructions
      end

      def feasible?
        @feasible_versions.any? && @conflicts.empty?
      end
    end

    # Finds the rule versions (and occurrence assignments) that can
    # satisfy every partial export at once, and derives the necessary
    # and possible sources of each observed value.
    class Solver
      def initialize(versions:)
        @versions = versions
      end

      def solve(exports)
        evidence_conflicts = check_evidence_claims(exports)
        reconstructions = {}
        per_export = exports.each_with_object({}) do |export, result|
          result[export.name] = @versions.each_with_object({}) do |version, verdict|
            report = reconstruct(version, export)
            reconstructions[[export.name, version.id]] = report
            verdict[version.id] = evaluate(version, export, report)
          end
        end

        feasible_versions = @versions.select do |version|
          exports.all? { |export| per_export[export.name][version.id][:feasible] }
        end.map(&:id)

        conflicts = evidence_conflicts.dup
        if feasible_versions.empty? && evidence_conflicts.empty?
          passing = exports.map do |export|
            ids = per_export[export.name].select { |_, verdict| verdict[:feasible] }.keys
            "#{export.name}: #{ids.empty? ? 'none' : ids.join(', ')}"
          end
          conflicts << Conflict.new(
            kind: :no_shared_version,
            detail: "no single version satisfies every export; individually passing versions -> #{passing.join(' | ')}"
          )
        end

        Solution.new(
          feasible_versions: feasible_versions,
          per_export: per_export,
          conflicts: conflicts,
          explanations: build_explanations(exports, per_export, reconstructions),
          reconstructions: reconstructions
        )
      end

      private

      def reconstruct(version, export)
        return nil unless export.input

        Auditor.new(rules: version.rules).audit(export.input)
      end

      def evaluate(version, export, report)
        reasons = []
        reasons.concat(check_observations(version, export, report))
        reasons.concat(check_evidence(version, export, report))
        { feasible: reasons.empty?, reasons: reasons }
      end

      def check_observations(version, export, report)
        export.fields.flat_map do |field|
          if export.exact?(field)
            expected = report ? report.expected_multiset(field).sort : nil
            observed = export.multisets[field].sort
            if report && expected != observed
              ["field #{field} multiset mismatch: observed #{observed.inspect} vs reconstructed #{expected.inspect}"]
            elsif report.nil? && symbolic_producers(version, export, field).empty? && observed.any?
              ["no producer can fill observed field #{field} under version #{version.id}"]
            else
              []
            end
          else
            export.lower_bounds[field].flat_map do |value, bound|
              available = report ? report.occurrences_for(field, value).length :
                                   symbolic_capacity(version, export, field, value)
              if available < bound
                ["field #{field} value #{value} needs >= #{bound}, only #{available} producer(s) possible under version #{version.id}"]
              else
                []
              end
            end
          end
        end
      end

      def check_evidence(version, export, report)
        export.evidence.filter_map do |entry|
          ok = if report
                 evidenced_in_report?(report, entry)
               else
                 symbolic_evidence_possible?(version, export, entry)
               end
          "evidence #{entry[:id]} (#{entry[:field]}=#{entry[:value]}) cannot occur under version #{version.id}" unless ok
        end
      end

      def evidenced_in_report?(report, entry)
        id = entry[:id].to_s
        occurrence = report.occurrences.detect { |candidate| candidate.id == id }
        return false unless occurrence
        return false unless occurrence.field == entry[:field].to_s
        return false unless occurrence.value == entry[:value].to_s

        if occurrence.copied?
          in_scope = report.reconciliations.detect do |reconciliation|
            reconciliation.field == occurrence.field && reconciliation.value == occurrence.value
          end
          in_scope.nil? || in_scope.actual_count.nil? || in_scope.actual_count.positive?
        else
          true
        end
      end

      def symbolic_evidence_possible?(version, export, entry)
        id = entry[:id].to_s
        field = entry[:field].to_s
        value = entry[:value].to_s
        return false if id.start_with?('input:') && export.scoped?(field) &&
                        export.observed_count(field, value).to_i.zero?
        return false unless id.start_with?('input:') || id.start_with?('copy:')

        if id.start_with?('copy:')
          symbolic_producers(version, export, field).any? do |producer|
            producer.origin == :copy && producer_source_fits?(version, export, producer, value)
          end
        else
          true
        end
      end

      # Producer labels available for a field without a retained input
      # document. Unscoped input fields are unconstrained, so direct
      # inputs and unscoped copy sources always remain possible.
      def symbolic_producers(version, export, field)
        producers = [Producer.new(origin: :direct, field: field)]
        version.rules.each do |rule|
          concrete_sources(rule, export).each do |source_field|
            next unless rule.target_for(source_field) == field

            producers << Producer.new(
              origin: :copy, field: field,
              rule_number: rule.number, source_field: source_field
            )
          end
        end
        producers
      end

      def concrete_sources(rule, export)
        universe = export.field_universe
        if rule.exact?
          [rule.source]
        else
          universe.select { |candidate| rule.source_match?(candidate) }
        end
      end

      # Without the retained document, multiplicities are mostly free:
      # a direct input (or a copy from an unscoped source) can repeat as
      # often as needed. Only copies sourced from a scoped, fully
      # observed field have a finite capacity.
      def symbolic_capacity(version, export, field, value)
        symbolic_producers(version, export, field).sum do |producer|
          if producer.origin == :direct || !export.scoped?(producer.source_field)
            Float::INFINITY
          else
            rule = version.rules.detect { |candidate| candidate.number == producer.rule_number }
            export.multisets.fetch(producer.source_field, []).count do |source_value|
              rule.apply_value(source_value) == value
            end
          end
        end
      end

      def producer_source_fits?(version, export, producer, value)
        rule = version.rules.detect { |candidate| candidate.number == producer.rule_number }
        source_field = producer.source_field
        # Unscoped source fields were not sampled at all, so their input
        # values are free variables and any copy remains possible.
        return true unless export.scoped?(source_field)

        export.observed_values(source_field).any? do |source_value|
          rule.apply_value(source_value) == value
        end
      end

      def check_evidence_claims(exports)
        seen = {}
        exports.flat_map do |export|
          export.evidence.filter_map do |entry|
            key = entry[:id]
            claim = entry.slice(:field, :value)
            if seen.key?(key) && seen[key][:claim] != claim
              Conflict.new(
                kind: :evidence_conflict,
                detail: "occurrence #{key} claimed as #{seen[key][:claim]} by #{seen[key][:export]} " \
                        "and as #{claim} by #{export.name}"
              )
            else
              seen[key] = { claim: claim, export: export.name }
              nil
            end
          end
        end
      end

      def build_explanations(exports, per_export, reconstructions)
        exports.flat_map do |export|
          export.fields.flat_map do |field|
            export.observed_values(field).map do |value|
              explain(export, field, value, per_export, reconstructions)
            end
          end
        end
      end

      def explain(export, field, value, per_export, reconstructions)
        feasible = @versions.select do |version|
          per_export[export.name][version.id][:feasible]
        end

        producer_sets = feasible.map do |version|
          report = reconstructions[[export.name, version.id]]
          labels = if report
                     report.occurrences_for(field, value).map { |occurrence| Producer.label_for(occurrence) }
                   else
                     symbolic_producers(version, export, field)
                       .select { |producer| producer.origin == :direct || producer_source_fits?(version, export, producer, value) }
                       .map(&:label)
                   end
          labels.uniq
        end

        possible = producer_sets.flatten.uniq
        necessary = producer_sets.empty? ? [] : producer_sets.reduce(:&)
        observed_count = export.observed_count(field, value).to_i

        # Duplicate slots without positional credentials stay ambiguous:
        # never promote one candidate into a missing occurrence.
        indistinguishable = if possible.size > 1 && (observed_count.zero? || observed_count < possible.size)
                              possible
                            else
                              []
                            end

        SourceExplanation.new(
          export: export.name, field: field, value: value,
          observed_count: observed_count, exact: export.exact?(field),
          necessary: necessary, possible: possible,
          indistinguishable_candidates: indistinguishable
        )
      end
    end
  end
end
