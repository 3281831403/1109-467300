# encoding: UTF-8

module Prometheus
  module Client
    module Reconciliation
      class Error < StandardError; end
      class InputError < Error; end
      class UnknownReferenceError < InputError; end
      class InconsistentEvidenceError < Error; end
    end
  end
end
