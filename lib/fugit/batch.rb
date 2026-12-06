# frozen_string_literal: true

module Fugit

  # Re-checks a batch of work orders that reference the same downtime
  # registry. A downtime may have two candidates around a DST fall-back;
  # the batch enumerates the possible interpretations and keeps the
  # same downtime pointing at the same real interval in every ticket.
  #
  #   batch = Fugit::Batch.new(
  #     downtimes: [ downtime ],
  #     tickets: [ work_order_1, work_order_2 ])
  #
  #   batch.candidates          # all possible assignments
  #   batch.ticket_results      # per ticket candidates / conflicts
  #   batch.conflicts           # tickets that cannot share an interpretation
  #
  class Batch

    attr_reader :tickets, :downtimes, :registry, :zone

    class << self

      def parse(h, opts={})

        return h if h.is_a?(self)

        h = (opts || {}).merge(h) if h.is_a?(Hash)

        return new(**h) if h.is_a?(Hash)

        fail(ArgumentError.new("cannot parse batch #{h.inspect}"))
      end

      def do_parse(h, opts={})

        parse(h, opts)
      end
    end

    def initialize(
      tickets: nil,
      downtimes: nil,
      stops: nil,
      outages: nil,
      downtime_registry: nil,
      registry: nil,
      zone: nil,
      **opts
    )

      @zone = zone || opts[:timezone] || opts[:tz]

      @tickets =
        (tickets || opts[:orders] || opts[:work_orders] || [])
          .collect { |t|
            t.is_a?(WorkOrder) ? t :
            t.is_a?(Hash) ? WorkOrder.parse(t.merge(zone: t[:zone] || @zone)) :
            WorkOrder.parse(t) }

      @downtimes =
        build_registry(
          downtime_registry || registry || downtimes || stops || outages ||
          opts[:downtime])

      @assignments = nil
      @ticket_results = nil
      @conflicts = nil
    end

    def references

      @tickets
        .flat_map(&:downtime_refs)
        .compact
        .collect { |r| key_for(r) }
        .compact
        .uniq
    end

    # Returns a hash:
    #
    #   { downtime_key => [
    #       { occurrence: :first,  from: ..., to: ..., from_utc:, to_utc: },
    #       { occurrence: :second, from: ..., to: ..., from_utc:, to_utc: } ] }
    #
    def downtime_candidates

      @downtime_candidates ||=
        @downtimes.inject({}) { |h, (k, d)|
          h[k] = d.candidates.each_with_index.collect { |(s, e), i|
            {
              occurrence: occurrence_label(i, d.candidates.size),
              index: i,
              from: s,
              to: e,
              from_utc: utc_s(s),
              to_utc: utc_s(e),
              seconds: (e.to_f - s.to_f).round(3) }
          }
          h }
    end

    # All combinations of candidate occurrences for the downtimes referenced
    # by at least one ticket.
    #
    def assignments

      return @assignments if @assignments

      keys = references

      return @assignments = [ {} ] if keys.empty?

      opts = keys.collect { |k|
        d = @downtimes[k]
        d ? d.candidates.each_index.collect { |i| i } : []
      }

      combo = opts.inject([ [] ]) { |acc, a|
        acc.collect_concat { |prefix| a.collect { |i| prefix + [ i ] } } }

      @assignments =
        combo.collect { |is|
          keys.each_with_index.inject({}) { |h, (k, i)| h[k] = is[i]; h } }
    end

    def ticket_results

      @ticket_results ||= compute_ticket_results
    end

    def conflicts

      @conflicts ||= compute_conflicts
    end

    def consistent?

      allowed_assignments.any?
    end

    def allowed_assignments

      relevant = ticket_results.select { |r| r[:constrained] }

      return assignments if relevant.empty?

      is = relevant
        .collect { |r| r[:supported_assignment_indexes] }
        .inject { |a, b| a & b }

      (is || []).collect { |i| assignments[i] }
    end

    # Per-ticket candidates and the single UTC due when it is determinable.
    #
    def report

      h = to_h

      lines = []
      lines << "zone: #{h[:zone] || '(ticket zones)'}"

      h[:downtimes].each do |id, cs|
        lines << "downtime #{id.inspect}:"
        cs.each do |c|
          lines << "  #{c[:occurrence]}: #{c[:from_utc]} -> #{c[:to_utc]} " +
                   "(#{c[:seconds]}s)"
        end
      end

      h[:tickets].each do |t|
        lines << "ticket #{t[:id].inspect}:"
        lines << "  landing: #{t[:landing].join(', ')}" if t[:landing].any?
        lines << "  landing_missing: true" if t[:landing_missing]
        lines << "  candidates: #{t[:candidates].join(', ')}"
        if t[:expected_due].any?
          lines << "  expected_due: #{t[:expected_due].join(', ')}"
        end
        lines << "  deterministic_due: #{t[:deterministic_due]}" \
          if t[:deterministic_due]
        lines << "  supported_occurrences: #{t[:supported].inspect}" \
          if t[:supported].any?
        lines << "  status: #{t[:status]}"
      end

      h[:conflicts].each do |c|
        lines << "conflict: #{c[:tickets].inspect} #{c[:reason]}"
      end

      lines.join("\n")
    end

    def to_h

      {
        zone: zone_name,
        downtimes: downtime_candidates.inject({}) { |h, (k, cs)|
          h[label_for(k)] = cs.collect { |c| c.reject { |kk, _| kk == :from || kk == :to } }
          h },
        assignments: assignments,
        allowed_assignments: allowed_assignments,
        consistent: consistent?,
        tickets: ticket_results.collect { |r| result_to_h(r) },
        conflicts: conflicts
      }
    end

    protected

    def zone_name

      z = @zone || (@tickets.first && @tickets.first.send(:zone_name))
      z.respond_to?(:name) ? z.name : z
    end

    def build_registry(input)

      h = {}

      case input
      when nil
        h
      when Hash
        input.each { |k, v|
          d = normalize_downtime(v)
          next unless d
          d = d.with_id(k) if k
          h[d.key] = d }
      when Array
        input.each { |v| d = normalize_downtime(v); h[d.key] = d if d }
      else
        d = normalize_downtime(input)
        h[d.key] = d if d
      end

      h
    end

    def normalize_downtime(v, key=nil)

      case v
      when Downtime then v
      when Hash
        h = v.dup
        h[:id] ||= key
        Downtime.new(**h)
      when String
        Downtime.new(v, nil, id: key)
      else
        nil
      end
    end

    def key_for(ref)

      case ref
      when Downtime then ref.key
      when String, Symbol then ref.to_s
      when Hash then key_for(Downtime.parse(ref))
      else nil
      end
    end

    def label_for(k)

      d = @downtimes[k] || @downtimes[k.to_s] || @downtimes[k.to_sym]
      d && d.id ? d.id : k
    end

    def occurrence_label(i, size)

      return :first if i == 0
      return :last if i == size - 1
      i + 1
    end

    def compute_ticket_results

      results = @tickets.each_with_index.collect { |ticket, ti|

        per = assignments.each_with_index.collect { |a, ai|
          cs = ticket.candidates(assignment: a, registry: @downtimes)
          ex = ticket.expected_due_times
          matches =
            if ex.empty?
              cs
            else
              cs.select { |c|
                ex.any? { |e| (c.to_f - e.to_f).abs < 0.000_001 } }
            end

          [ ai, cs, matches, ex ]
        }

        constrained =
          ticket.expected_due_times.any? ||
          !ticket.expected_due.nil?

        missing = ticket.landing_missing?

        supported =
          if missing
            []
          elsif constrained
            per.select { |_, _, m, _| m.any? }.collect(&:first)
          else
            per.select { |_, cs, _, _| cs.any? }.collect(&:first)
          end

        candidate_times = per.flat_map { |_, cs, _, _| cs }.uniq { |t| t.to_f }
        supported_candidate_times =
          per
            .select { |ai, _, _, _| supported.include?(ai) }
            .flat_map { |_, cs, _, _| cs }
            .uniq { |t| t.to_f }

        expected = ticket.expected_due_times

        {
          ticket: ticket,
          index: ti,
          constrained: constrained,
          missing: missing,
          per_assignment: per,
          candidate_times: candidate_times,
          supported_candidate_times: supported_candidate_times,
          expected: expected,
          supported_assignment_indexes: supported,
          supported_occurrences:
            supported.each_with_index.inject({}) { |h, (ai, _)| h }.tap { |h|
              supported.each { |ai| assignments[ai].each { |k, i| (h[k] ||= []) << i } }
              h.each_value(&:uniq!)
            },
          status: ticket_status(missing, constrained, expected, supported)
        }
      }

      results
    end

    def ticket_status(missing, constrained, expected, supported)

      return :no_landing if missing
      return :no_valid_occurrence if supported.empty? && constrained && expected.any?
      return :expected_mismatch if supported.empty? && constrained
      return :ambiguous if supported.size > 1 && constrained
      return :ok
    end

    def result_to_h(r)

      ticket = r[:ticket]
      supported = r[:supported_assignment_indexes]

      det = deterministic_due_for(r)

      {
        id: ticket.id,
        landing: ticket.intermediate_times.collect { |t| utc_s(t) },
        landing_missing: r[:missing],
        candidates: r[:candidate_times].sort_by(&:to_f).collect { |t| utc_s(t) },
        supported_candidates:
          r[:supported_candidate_times].sort_by(&:to_f).collect { |t| utc_s(t) },
        expected_due: r[:expected].collect { |t| utc_s(t) },
        deterministic_due: det && utc_s(det),
        supported: r[:supported_occurrences].inject({}) { |h, (k, is)|
          h[label_for(k)] = is.collect { |i| occurrence_label(i, candidate_count(k)) }
          h },
        supported_occurrence_indexes: r[:supported_occurrences],
        supported_assignments: supported,
        status: r[:status]
      }
    end

    def candidate_count(key)

      d = @downtimes[key]
      d ? d.candidates.size : 0
    end

    def deterministic_due_for(r)

      return nil if r[:missing]

      pool =
        r[:per_assignment].select { |ai, _, _, _|
          r[:supported_assignment_indexes].include?(ai) }

      pool = r[:per_assignment] if pool.empty?

      ts =
        if r[:expected].any?
          pool.flat_map { |_, _, m, _| m }.uniq { |t| t.to_f }
        else
          pool.flat_map { |_, cs, _, _| cs }.uniq { |t| t.to_f }
        end

      ts.size == 1 ? ts.first : nil
    end

    def compute_conflicts

      out = []

      results = ticket_results

      results.each do |r|
        next unless r[:status] == :no_landing || r[:status] == :expected_mismatch
        out << {
          type: :ticket,
          tickets: [ r[:ticket].id ],
          reason:
            r[:status] == :no_landing ?
              'no valid landing for the calendar intermediate local time' :
              'expected due does not match any candidate' }
      end

      constrained = results.select { |r| r[:constrained] }

      constrained.each_with_index do |a, i|
        ((i + 1)..(constrained.size - 1)).each do |j|

          b = constrained[j]
          ia = a[:supported_assignment_indexes]
          ib = b[:supported_assignment_indexes]

          next if (ia & ib).any?

          out << {
            type: :conflicting_tickets,
            tickets: [ a[:ticket].id, b[:ticket].id ],
            reason: 'no common downtime interpretation' }
        end
      end

      unless allowed_assignments.any?

        unless out.any? { |c| c[:type] == :batch }
          out << {
            type: :batch,
            tickets: constrained.collect { |r| r[:ticket].id },
            reason: 'no downtime interpretation satisfies the whole batch' }
        end
      end

      out
    end

    def format_occurrences(h)

      h.inject({}) { |hh, (k, is)|
        hh[label_for(k)] = is.collect { |i| occurrence_label(i, candidate_count(k)) }
        hh }.inspect
    end

    def utc_s(t)

      t.utc.strftime('%Y-%m-%d %H:%M:%S UTC')
    end
  end

  BatchAudit = Batch
  Audit = Batch
end
