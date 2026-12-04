#!/usr/bin/env ruby
# Convenience entry point for the GSB1109 contract-aware intake acceptance
# check. The full verifier lives in intake/verify.rb and writes
# intake/out/verification-report.txt.
#
#   BUNDLE_GEMFILE=.gsb/Gemfile BUNDLE_PATH=.gems bundle exec ruby verify_intake.rb
require_relative "intake/verify"
