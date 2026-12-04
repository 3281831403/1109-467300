# encoding: utf-8

require_relative '../hocon'
require_relative 'quota/size'
require_relative 'quota/sheet'
require_relative 'quota/calculator'

module Hocon::Quota
  # Computes a quota sheet from an HOCON Config whose substitutions and
  # fallback layers have already been merged.  The returned Sheet can be
  # handed to a host allocator; it does not mutate the Config.
  def self.calculate(config, options = {})
    Calculator.new(config, options).calculate
  end

  def self.from(config, options = {})
    calculate(config, options)
  end

  def self.sheet(config, options = {})
    calculate(config, options)
  end
end
