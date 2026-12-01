# frozen_string_literal: true

# Convenience entry point for callers that require the errata reconciliation
# feature as a top-level library instead of through +rover-df+.
#
# The implementation lives in +Rover::Errata+ (see lib/rover/errata.rb); this
# shim exposes the same module as the top-level +Errata+ constant.
require_relative "rover/errata"

Errata = Rover::Errata
