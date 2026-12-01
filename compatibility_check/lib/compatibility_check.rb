# frozen_string_literal: true

require_relative 'compatibility_check/intake_rules'
require_relative 'compatibility_check/runner'
require_relative 'compatibility_check/pair_explorer'

module CompatibilityCheck
  def self.root
    File.expand_path('..', __dir__)
  end
end
