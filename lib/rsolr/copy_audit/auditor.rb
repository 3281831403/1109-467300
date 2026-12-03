require 'set'
require 'rsolr/copy_audit/rule'

module RSolr
  module CopyAudit
    # A single physical value landing in one output field. Direct
    # occurrences come straight from the original add document; copied
    # occurrences are produced by exactly one rule applied to one input
    # occurrence. Copied values never feed another rule, so there is no
    # source_occurrence_id chain longer than one hop.
    Occurrence = Struct.new(
      :id, :field, :value, :index, :origin, :rule_number,
      :source_occurrence_id, :source_field, :source_index, :source_value,
      keyword_init: true
    ) do
      def direct?
        origin == :direct
      end

      def copied?
        origin == :copy
      end

      def provenance
        if direct?
          {
            occurrence_id: id, field: field, value: value, index: index,
            origin: :direct
          }
        else
          {
            occurrence_id: id, field: field, value: value, index: index,
            origin: :copy, rule_number: rule_number,
            source_occurrence_id: source_occurrence_id,
            source_field: source_field, source_index: source_index,
            source_value: source_value
          }
        end
      end
    end

    # Count-level comparison between the reconstructed multiset and the
    # stored output for one field/value pair. It deliberately never maps
    # a stored duplicate back onto a specific source occurrence: exports
    # may group equal values together, so there is no positional
    # credential for an individual stored copy.
    Reconciliation = Struct.new(
      :field, :value, :expected_count, :actual_count,
      :direct_count, :copy_count, :status,
      keyword_init: true
    ) do
      def shortfall
        [expected_count - actual_count, 0].max
      end

      def surplus
        [actual_count - expected_count, 0].max
      end
    end

    class Report
      attr_reader :occurrences, :input_occurrences, :rules_used, :reconciliations

      def initialize(occurrences:, input_occurrences:, rules_used:)
        @occurrences = occurrences
        @input_occurrences = input_occurrences
        @rules_used = rules_used
        @reconciliations = []
      end

      def output_fields
        @occurrences.map(&:field).uniq
      end

      def occurrences_for(field, value)
        @occurrences.select { |occ| occ.field == field && occ.value == value }
      end

      # Provenance of every physical copy of one output value: which
      # input fields/indices fed it and, for copies, which rule number
      # produced each one.
      def provenance(field, value)
        occurrences_for(field, value).map(&:provenance)
      end

      def expected_multiset(field)
        @occurrences.select { |occ| occ.field == field }.map(&:value)
      end

      # Reconciles a stored document (field => array of values, order
      # irrelevant) against the reconstruction. Counts only; a shortfall
      # is reported without guessing which occurrence was lost. Fields
      # absent from the stored output are not treated as shortfalls,
      # since a retrieval may legitimately select only some fields.
      def reconcile!(stored)
        stored ||= {}
        @reconciliations = stored.keys.flat_map do |field|
          expected = tally(expected_multiset(field))
          actual = tally(Array(stored[field]))
          (expected.keys + actual.keys).uniq.sort.map do |value|
            expected_count = expected.fetch(value, 0)
            actual_count = actual.fetch(value, 0)
            direct_count, copy_count =
              occurrences_for(field, value).partition(&:direct?).map(&:length)
            status = if expected_count == actual_count
                       :match
                     elsif expected_count > actual_count
                       :short
                     else
                       :surplus
                     end
            Reconciliation.new(
              field: field, value: value,
              expected_count: expected_count, actual_count: actual_count,
              direct_count: direct_count, copy_count: copy_count,
              status: status
            )
          end
        end
        self
      end

      def shortfalls
        @reconciliations.select { |reconciliation| reconciliation.shortfall.positive? }
      end

      private

      def tally(values)
        values.each_with_object(Hash.new(0)) { |value, counts| counts[value] += 1 }
      end
    end

    # Offline reconstruction of what Solr's copyField processing would
    # have stored for one add document, given the rule version that was
    # in effect at indexing time.
    class Auditor
      attr_reader :rules

      def initialize(rules:)
        @rules = normalize_rules(rules || [])
      end

      # input is the original add document as a field => value(s) hash,
      # exactly the shape RSolr accepts. stored is the later retrieved
      # stored fields (optional).
      def audit(input, stored: nil)
        input_occurrences = build_input_occurrences(input)
        occurrences = input_occurrences.dup
        rules_used = Set.new
        next_index = count_by_field(occurrences)

        # One pass over the rules in their declared order. Only original
        # input occurrences are eligible sources, so values created here
        # can never trigger a later rule.
        @rules.each do |rule|
          sources = input_occurrences.select { |occ| rule.source_match?(occ.field) }
          next if sources.empty?

          rules_used << rule.number
          sources.each do |source|
            target = rule.target_for(source.field)
            occurrences << Occurrence.new(
              id: "copy:#{target}##{next_index[target]}",
              field: target,
              value: rule.apply_value(source.value),
              index: next_index[target],
              origin: :copy,
              rule_number: rule.number,
              source_occurrence_id: source.id,
              source_field: source.field,
              source_index: source.index,
              source_value: source.value
            )
            next_index[target] += 1
          end
        end

        Report.new(
          occurrences: occurrences,
          input_occurrences: input_occurrences,
          rules_used: rules_used.to_a.sort
        ).reconcile!(stored)
      end

      private

      def normalize_rules(rules)
        rules.each_with_index.map do |rule, position|
          next rule if rule.is_a?(Rule)

          options = rule.dup
          options[:number] ||= position + 1
          Rule.new(**options)
        end
      end

      def build_input_occurrences(input)
        input.flat_map do |field, values|
          Array(RSolr::Array.wrap(values)).each_with_index.map do |value, index|
            Occurrence.new(
              id: "input:#{field}##{index}",
              field: field.to_s,
              value: value.to_s,
              index: index,
              origin: :direct
            )
          end
        end
      end

      def count_by_field(occurrences)
        occurrences.each_with_object(Hash.new(0)) do |occ, counts|
          counts[occ.field] += 1
        end
      end
    end
  end
end
