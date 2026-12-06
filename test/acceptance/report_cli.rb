#!/usr/bin/env ruby
# frozen_string_literal: true

# Standalone, rerunnable diagnostic entry point for the public-redaction
# acceptance harness. It uses only the real Sanitize gem and the same support
# code as the minitest acceptance file.
#
# Usage (from the repository root):
#   ruby test/acceptance/report_cli.rb good        # verify the public config on both routes + coverage
#   ruby test/acceptance/report_cli audit          # print the reachable-chain coverage matrix
#   ruby test/acceptance/report_cli naive          # diagnose the unsafe candidate with real output
#   ruby test/acceptance/report_cli minimize       # minimize the path-flip fixture
#   ruby test/acceptance/report_cli all            # run every report
#
# Under the prepared GSB bundle you can also run:
#   BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby test/acceptance/report_cli.rb good

$LOAD_PATH.unshift(File.expand_path("../../lib", __dir__))

require "sanitize"
require_relative "product_model"
require_relative "product_configs"
require_relative "contract_checker"
require_relative "minimizer"
require_relative "coverage_audit"

module PublicRedaction
  module Cli
    module_function

    def run(argv)
      mode = (argv.first || "good").to_s.downcase

      case mode
      when "good"
        run_good
      when "audit"
        run_audit
      when "naive"
        run_naive
      when "minimize"
        run_minimize
      when "all"
        run_good
        run_audit
        run_naive
        run_minimize
        0
      when "-h", "--help", "help"
        puts "usage: report_cli.rb [good|audit|naive|minimize|all]"
        0
      else
        warn "unknown mode #{mode.inspect}; expected good|audit|naive|minimize|all"
        64
      end
    end

    def run_good
      checker = ContractChecker.new
      html = Model.master_document
      pair = checker.evaluate_routes(
        config_name: "PUBLIC_VERIFIED",
        public_config: Configs.public_config,
        internal_config: Configs.internal_config,
        source_html: html)

      puts "## 正确公开配置（PUBLIC_CONFIG）全量货品两路核对"
      puts "direct-public 合同通过: #{pair.direct.ok?}"
      puts "internal->public 合同通过: #{pair.chained.ok?}"
      puts "两路客观合同逐货品一致: #{pair.same_objective_contract?}"
      Model::SOURCE_REGISTRY.item_ids.each do |item_id|
        direct = pair.direct.verdict(item_id)
        chained = pair.chained.verdict(item_id)
        puts "  - #{item_id}: direct(scope=#{direct.scope_found}, " \
             "missing=#{direct.public_missing.size}, leaks=#{direct.leaks.size}, " \
             "structural=#{direct.structural.size}) | chained(" \
             "missing=#{chained.public_missing.size}, leaks=#{chained.leaks.size}, " \
             "structural=#{chained.structural.size})"
      end

      unless pair.both_satisfy_contract? && pair.same_objective_contract?
        puts pair.direct.diagnostic_text
        puts pair.chained.diagnostic_text
        return 1
      end

      matrix = CoverageAudit.run(depths: [1, 2, 4, 8])
      puts
      puts matrix.text_report
      return 1 unless matrix.all_pass?

      puts
      puts "GOOD: 公开配置在主夹具与全部可达父链矩阵上满足同一客观脱敏合同。"
      0
    end

    def run_audit
      matrix = CoverageAudit.run(depths: [1, 2, 4, 8, 16])
      puts matrix.text_report
      matrix.all_pass? ? 0 : 1
    end

    def run_naive
      checker = ContractChecker.new
      html = Model.master_document
      pair = checker.evaluate_routes(
        config_name: "PUBLIC_NAIVE_CANDIDATE",
        public_config: Configs.naive_config,
        internal_config: Configs.internal_config,
        source_html: html)

      puts "## 违约候选配置（NAIVE_CONFIG）核对 —— 预期被验收套件判定为违约"
      puts "direct-public 合同通过: #{pair.direct.ok?} (violations=#{pair.direct.violations.count})"
      puts "internal->public 合同通过: #{pair.chained.ok?} (violations=#{pair.chained.violations.count})"
      puts
      puts "内部输出是否已移掉 <fold> 壳: #{pair.internal_bytes.include?("<fold") ? "否(异常)" : "是"}"
      flip = pair.chained.violations.find do |violation|
        violation.item_id == Model::A_ITEM &&
          violation.field == Model::CONTACT_ATTR &&
          violation.literal == Model::A_CONTACT_FOLD
      end
      if flip
        direct_had_flip = pair.direct.violations.any? do |violation|
          violation.literal == Model::A_CONTACT_FOLD
        end
        puts "移壳改变判断的证据: 主夹具 fold 深链字段 #{Model::A_CONTACT_FOLD} " \
             "direct 泄漏=#{direct_had_flip} ; internal->public 泄漏=true"
      end

      puts
      puts pair.chained.diagnostic_text
      puts
      run_minimize
      # Exit 2 signals "a violating configuration was demonstrated" to wrappers.
      2
    end

    def run_minimize
      predicate = DivergencePredicate.new.call(
        item_id: Model::A_ITEM,
        field: Model::CONTACT_ATTR,
        literal: Model::SHARED_LITERAL)

      seed = Model.divergence_seed_node
      minimized = Minimizer.minimize(seed, &predicate)
      minimal = Minimizer.minimal?(minimized, &predicate)

      puts "## 最小违约夹具（惰性标签规则下的 delta 最小化）"
      puts "seed bytes=#{seed.to_html.bytesize} -> minimized bytes=#{minimized.to_html.bytesize}"
      puts "最小夹具 HTML:"
      puts minimized.to_html
      puts "单步归约已无法再缩小: #{minimal}"

      checker = ContractChecker.new
      pair = checker.evaluate_routes(
        config_name: "NAIVE_MINIMAL",
        public_config: Configs.naive_config,
        internal_config: Configs.internal_config,
        source_html: minimized.to_html)
      puts
      puts "direct-public 实际 Sanitize 输出:"
      puts pair.direct.output_html
      puts "internal 实际输出字节（第二条路径输入）:"
      puts pair.internal_bytes
      puts "internal->public 实际 Sanitize 输出:"
      puts pair.chained.output_html
      puts
      puts pair.chained.diagnostic_text
      minimal ? 0 : 1
    end
  end
end

if __FILE__ == $PROGRAM_NAME
  exit(PublicRedaction::Cli.run(ARGV))
end
