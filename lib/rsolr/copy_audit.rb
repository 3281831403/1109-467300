require 'rsolr/copy_audit/rule'
require 'rsolr/copy_audit/auditor'
require 'rsolr/copy_audit/solver'

module RSolr
  # Offline provenance audit for archived Solr documents.
  #
  # Given the original add document RSolr actually sent, the copyField
  # rules that were in effect at indexing time and the stored fields
  # retrieved later, CopyAudit reconstructs every physical occurrence of
  # each output value, names the input fields and indices that produced
  # it and records which rule number did the copying. Copies never
  # trigger further rules, and rules that do not participate in the
  # document are left out of the report.
  module CopyAudit
    class << self
      # One-shot convenience wrapper around Auditor#audit.
      def audit(input, rules:, stored: nil)
        Auditor.new(rules: rules).audit(input, stored: stored)
      end

      # One-shot convenience wrapper around Solver#solve.
      def solve(exports, versions:)
        Solver.new(versions: versions).solve(exports)
      end
    end
  end
end
