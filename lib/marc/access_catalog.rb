# frozen_string_literal: true

require "marc"
require "json"
require "digest"
require "time"

require_relative "access_catalog/identity"
require_relative "access_catalog/provenance"
require_relative "access_catalog/occurrence"
require_relative "access_catalog/license_ledger"
require_relative "access_catalog/corpus"
require_relative "access_catalog/occurrence_registry"
require_relative "access_catalog/heading"
require_relative "access_catalog/snapshot"
require_relative "access_catalog/withdrawal_receipt"
require_relative "access_catalog/artifact_withdrawn"
require_relative "access_catalog/publication"
require_relative "access_catalog/public_catalog"

module MARC
  # Identity-aware, license-controlled Dublin Core catalogs built on top
  # of MARC records serialized as marc-in-json (JSONL).
  module AccessCatalog
    SUBJECT_TAGS = %w[600 610 611 630 650 651 653].freeze
    TITLE_TAG = "245"

    def self.normalize_subject(text)
      text.gsub(/\s+/, "").downcase
    end
  end
end
