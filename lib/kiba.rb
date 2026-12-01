require "kiba/version"

require "kiba/control"
require "kiba/context"
require "kiba/parser"
require "kiba/streaming_runner"
require "kiba/acceptance_runner"
require "kiba/dsl_extensions/config"

Kiba.extend(Kiba::Parser)

module Kiba
  def self.run(job = nil, &block)
    unless job.nil? ^ block.nil?
      fail ArgumentError.new("Kiba.run takes either one argument (the job) or a block (defining the job)")
    end

    job ||= Kiba.parse { instance_exec(&block) }

    runner = job.config.fetch(:kiba, {})[:runner]
    runner ||= Kiba::Acceptance::Runner if acceptance?(job)
    runner ||= Kiba::StreamingRunner
    runner.run(job)
  end

  def self.acceptance?(job)
    return false unless job.respond_to?(:acceptance) && job.acceptance
    configuration = Kiba::Acceptance::Configuration.for(job)
    configuration.enabled?
  end
end
