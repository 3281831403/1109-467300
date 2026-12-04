# frozen_string_literal: true

module RDF
  module Reconciliation
    ##
    # Minimal dependency-free text rendering of {ReconciliationResult} and
    # {Report} for CLI and verification output.
    class Renderer
      def self.result_text(result, title: "Reconciliation")
        lines = []
        lines << "== #{title} =="
        lines << "groups=#{result.group_count} included=#{result.included_count} excluded=#{result.excluded_count} " \
                 "scope=#{result.scope_graphs.join(', ')}"
        lines << ""
        lines << "[included value groups by exact common basis]"
        if result.groups.empty?
          lines << "  (none)"
        else
          result.groups.each_with_index do |group, index|
            lines << format("  #%02d key=%s count=%d datatypes=%s",
                            index + 1, group.key.label, group.count, group.datatypes.join("+"))
            group.members.each do |occurrence|
              datatype_name = occurrence.term.datatype ? occurrence.term.datatype.to_s.split(%r{[#/]}).last : "string"
              lines << format("       - %-10s source=%-12s graph=%s term=%s^^%s rev=%d",
                              occurrence.id, occurrence.source, occurrence.graph,
                              occurrence.term.value, datatype_name,
                              occurrence.revision)
            end
          end
        end
        lines << ""
        lines << "[excluded reconciliation]"
        if result.excluded.empty?
          lines << "  (none)"
        else
          result.excluded.each do |entry|
            datatype_name = entry.term.datatype ? entry.term.datatype.to_s.split(%r{[#/]}).last : "string"
            lines << format("  - %-10s reason=%-24s graph=%s term=%s^^%s",
                            entry.id, entry.reason, entry.graph,
                            entry.term.value, datatype_name)
            lines << format("      detail=%s", entry.detail) if entry.detail
          end
        end
        if result.cross_check
          check = result.cross_check.to_h
          lines << ""
          lines << "[repository cross-check]"
          lines << "  occurrences=#{check[:occurrence_count]} physical statements in scope=#{check[:physical_statement_count]} " \
                   "matched=#{check[:matched_occurrences]}"
          check[:shared_statements].each do |shared|
            lines << "  shared statement #{shared[:statement]} in #{shared[:graph]}: " \
                     "physical=#{shared[:physical_statements]} occurrence_ids=#{shared[:occurrence_ids].join(',')}"
          end
          check[:revoked_still_present].each do |revoked|
            lines << "  revoked but literal still present: #{revoked[:occurrence_id]} in #{revoked[:graph]}"
          end
        end
        lines.join("\n")
      end

      def self.report_text(report)
        result_text(report.result,
                    title: "Report #{report.id} v#{report.version} (#{report.kind}) groups=#{report.graph_groups.join('+')}")
      end
    end
  end
end

