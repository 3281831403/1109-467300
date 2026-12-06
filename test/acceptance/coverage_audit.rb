# frozen_string_literal: true

# Coverage audit for a passing public configuration.
#
# Walks the finite grammar's reachable parent chains (the generated chain cases
# cover every shell family with repeated nesting at several depths) and both
# privacy states (approved public channel vs restricted private channel), runs
# each fixture through BOTH routes with a tracing transformer, and records
# which public rule actually decided the outcome. The resulting matrix is the
# objective answer to "which reachable parent chains and privacy-level states
# does the passing config cover?".

require_relative "product_model"
require_relative "product_configs"
require_relative "contract_checker"

module PublicRedaction
  class CoverageRow
    attr_reader :chain_case, :input_html, :direct_report, :chained_report,
                :direct_rule, :chained_rule, :direct_target_ok, :chained_target_ok

    def initialize(chain_case:, input_html:, direct_report:, chained_report:,
                   direct_rule:, chained_rule:, direct_target_ok:, chained_target_ok:)
      @chain_case = chain_case
      @input_html = input_html
      @direct_report = direct_report
      @chained_report = chained_report
      @direct_rule = direct_rule
      @chained_rule = chained_rule
      @direct_target_ok = direct_target_ok
      @chained_target_ok = chained_target_ok
    end

    def id
      @chain_case.id
    end

    def family
      @chain_case.family
    end

    def privacy
      @chain_case.privacy
    end

    def chain_description
      [Model::ITEM] + @chain_case.shells + [@chain_case.leaf]
    end

    def both_routes_target_ok?
      @direct_target_ok && @chained_target_ok
    end
  end

  class CoverageMatrix
    attr_reader :rows

    def initialize(rows)
      @rows = rows
    end

    def all_pass?
      @rows.all?(&:both_routes_target_ok?)
    end

    def rule_ids
      @rows.flat_map { |row| [row.direct_rule, row.chained_rule] }.compact.uniq.sort
    end

    def families
      @rows.map(&:family).uniq.sort
    end

    def privacy_states
      @rows.map(&:privacy).uniq.sort
    end

    def rows_for_rule(rule_id)
      @rows.select { |row| row.direct_rule == rule_id || row.chained_rule == rule_id }
    end

    def text_report
      lines = []
      lines << "覆盖矩阵：#{@rows.length} 条可达父链 × 隐私状态（每条均跑 direct-public 与 internal→public）"
      lines << ""
      lines << format("%-28s %-8s %-10s %-22s %-22s %s",
                      "case", "family", "privacy", "direct_rule", "chained_rule", "routes")
      @rows.each do |row|
        lines << format("%-28s %-8s %-10s %-22s %-22s %s",
                        row.id, row.family, row.privacy.to_s,
                        row.direct_rule || "allowlisted",
                        row.chained_rule || "allowlisted",
                        row.both_routes_target_ok? ? "PASS" : "FAIL")
      end
      lines << ""
      lines << "覆盖到的规则: #{rule_ids.join(', ')}"
      lines << "覆盖到的壳族: #{families.join(', ')}"
      lines << "覆盖到的隐私等级状态: #{privacy_states.join(', ')}"
      lines << "全部链路两路目标合同成立: #{all_pass? ? '是' : '否'}"
      lines.join("\n")
    end
  end

  class CoverageAudit
    def self.run(depths: [1, 2, 4, 8])
      checker = ContractChecker.new
      rows = Model.chain_cases(depths: depths).map do |chain_case|
        input_html = Model.chain_document(
          item_id: chain_case.item_id, leaf: chain_case.leaf,
          value: chain_case.value, channel_attr: chain_case.channel,
          shells: chain_case.shells)

        direct_events = []
        direct_report = checker.evaluate(
          config_name: "public-covered",
          config: Configs.public_config(tracer: direct_events),
          html: input_html, path: :direct_public)

        internal_bytes = Sanitize.fragment(input_html, Configs.internal_config)

        chained_events = []
        chained_report = checker.evaluate(
          config_name: "public-covered",
          config: Configs.public_config(tracer: chained_events),
          html: internal_bytes, path: :internal_then_public,
          input_html: internal_bytes)

        direct_rule = deciding_rule(direct_events, chain_case)
        chained_rule = deciding_rule(chained_events, chain_case)

        CoverageRow.new(
          chain_case: chain_case, input_html: input_html,
          direct_report: direct_report, chained_report: chained_report,
          direct_rule: direct_rule, chained_rule: chained_rule,
          direct_target_ok: target_holds?(direct_report, chain_case),
          chained_target_ok: target_holds?(chained_report, chain_case))
      end

      CoverageMatrix.new(rows)
    end

    # The tracer logs one event per restricted occurrence; match the terminal
    # leaf of this chain by tag and literal.
    def self.deciding_rule(events, chain_case)
      event = events.find do |candidate|
        candidate[:node_name] == chain_case.leaf &&
          candidate[:literals].include?(chain_case.value)
      end
      event ? event[:rule_id] : nil
    end

    # Target-level objective condition for a single-chain probe:
    # private state -> the target literal/channel must be gone from the item
    # scope with no leftover restricted node/attr for it;
    # public state  -> the approved literal must survive.
    def self.target_holds?(report, chain_case)
      verdict = report.verdict(chain_case.item_id)
      return false unless verdict&.scope_found

      scope_html = verdict.scope_html.to_s
      present = scope_html.include?(chain_case.value)

      if chain_case.privacy == :private
        !present &&
          verdict.leaks.none? { |violation| violation.literal == chain_case.value } &&
          verdict.structural.none? do |violation|
            violation.field == chain_case.channel &&
              (violation.literal == chain_case.value || violation.detail == chain_case.leaf)
          end
      else
        present && verdict.leaks.none? { |violation| violation.literal == chain_case.value }
      end
    end
  end
end
