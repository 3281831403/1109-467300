# frozen_string_literal: true

require "rdf"

require_relative "reconciliation/value_key"
require_relative "reconciliation/occurrence"
require_relative "reconciliation/ledger"
require_relative "reconciliation/graph_registry"
require_relative "reconciliation/group"
require_relative "reconciliation/result"
require_relative "reconciliation/cross_check"
require_relative "reconciliation/reconciler"
require_relative "reconciliation/report"
require_relative "reconciliation/batch"
require_relative "reconciliation/sync"
require_relative "reconciliation/renderer"

##
# Exact-value reconciliation for site readings stored in an RDF
# {RDF::Repository Repository}.
#
# The subsystem merges readings by their exact quantity value on a common
# basis ({ValueKey}): integer and decimal fixed-point literals by exact
# mathematical rational value, `xsd:double`/`xsd:float` by the exact value of
# their binary representation. `+0` and `-0` share a group. Original RDF terms,
# named graphs and original occurrence numbers are preserved on every group
# member and on every published report version.
#
# The audit {Ledger} is the billing source of truth: identical statements
# from multiple sources in one named graph collapse to a single RDF
# declaration but keep distinct occurrence numbers, and revocation does not
# remove the physical literal. {ReportService} publishes immutable report
# versions with included/excluded graph-group query views and incremental new
# versions driven by tiny delta batches.
module RDF
  module Reconciliation
    ##
    # Builds a wired report service.
    #
    # @param ledger [Ledger, nil]
    # @param registry [GraphRegistry, nil]
    # @param repository [RDF::Repository, nil]
    # @param policy [SelectionPolicy]
    # @return [ReportService]
    def self.service(ledger: nil, registry: nil, repository: nil, policy: SelectionPolicy.default)
      ledger ||= Ledger.new
      registry ||= GraphRegistry.new
      reconciler = Reconciler.new(registry: registry, policy: policy)
      ReportService.new(ledger: ledger, reconciler: reconciler,
                        registry: registry, repository: repository)
    end

    ##
    # Convenience exact key for a literal.
    #
    # @param term [RDF::Literal]
    # @return [ValueKey]
    def self.exact_key(term)
      ValueKey.for_term(term)
    end
  end
end
