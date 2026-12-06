# frozen_string_literal: true

# Objective redaction contract checker.
#
# The checker never inspects the Sanitize configuration's intentions. It runs
# real Sanitize on a fixture, parses the actual bytes it produced, and evaluates
# every labeled goods scope (data-item) against the independent source registry:
#
#   * every approved public field of that item must still be present,
#   * every registered private literal of that item must be gone,
#   * restricted tags / data-contact / data-note nodes must not survive,
#   * the item's data-item scope must remain valid.
#
# Violations carry evidence taken from the actual Sanitize output (the offending
# node as serialized by Nokogiri from those bytes), plus the full output, so a
# failing configuration can be pointed at the original item and affected field.

require "nokogiri"
require "sanitize"
require_relative "product_model"

module PublicRedaction
  class Violation
    attr_reader :kind, :item_id, :field, :literal, :evidence, :detail

    def initialize(kind:, item_id:, field:, evidence:, literal: nil, detail: nil)
      @kind = kind
      @item_id = item_id
      @field = field
      @literal = literal
      @evidence = evidence
      @detail = detail
    end

    def signature
      [@kind, @item_id, @field, @literal, @detail]
    end

    def to_diagnostic_line
      parts = ["- [#{@kind}] 货品 #{@item_id} | 受影响字段 #{@field}"]
      parts << " | 字面量 #{@literal.inspect}" if @literal
      parts << " | 节点 #{@detail}" if @detail
      parts << "\n    实际 Sanitize 输出证据: #{@evidence}"
      parts.join
    end
  end

  class ItemVerdict
    # public_missing: SourceRecord entries whose approved value did not survive.
    # leaks: Violation entries for private literals found in the output scope.
    # structural: Violation entries for leftover restricted nodes/attributes.
    attr_reader :item_id, :scope_found, :public_missing, :leaks, :structural, :scope_html

    def initialize(item_id:, scope_found:, public_missing:, leaks:, structural:, scope_html: nil)
      @item_id = item_id
      @scope_found = scope_found
      @public_missing = public_missing
      @leaks = leaks
      @structural = structural
      @scope_html = scope_html
    end

    def violations
      missing_scope = if @scope_found
        []
      else
        [Violation.new(kind: :item_scope_missing, item_id: @item_id,
                       field: Model::ITEM_SCOPE_ATTR,
                       evidence: "(Sanitize 输出中没有 [#{Model::ITEM_SCOPE_ATTR}=#{@item_id}])")]
      end

      missing_fields = @public_missing.map do |record|
        Violation.new(kind: :approved_field_missing, item_id: @item_id,
                      field: record.channel, literal: record.value,
                      evidence: @scope_html || "(货品作用域缺失)")
      end

      missing_scope + missing_fields + @leaks + @structural
    end

    def ok?
      @scope_found && @public_missing.empty? && @leaks.empty? && @structural.empty?
    end

    # Path-independent objective contract signature used to compare the
    # direct-public and internal-then-public routes.
    def contract_signature
      [
        @scope_found,
        @public_missing.map { |record| [record.channel, record.value] }.sort,
        @leaks.map(&:signature).sort,
        @structural.map(&:signature).sort
      ]
    end
  end

  class Report
    attr_reader :config_name, :path, :output_html, :input_html, :verdicts, :unknown_item_ids

    def initialize(config_name:, path:, output_html:, input_html:, verdicts:, unknown_item_ids: [])
      @config_name = config_name
      @path = path
      @output_html = output_html
      @input_html = input_html
      @verdicts = verdicts
      @unknown_item_ids = unknown_item_ids
    end

    def verdict(item_id)
      @verdicts.find { |verdict| verdict.item_id == item_id }
    end

    def violations
      @verdicts.flat_map(&:violations) +
        @unknown_item_ids.map { |item_id|
          Violation.new(kind: :unregistered_item_scope, item_id: item_id,
                       field: Model::ITEM_SCOPE_ATTR, evidence: @output_html)
        }
    end

    def ok?
      violations.empty?
    end

    def violation_signatures
      violations.map(&:signature).sort
    end

    def diagnostic_text
      lines = []
      lines << "=" * 72
      lines << "脱敏合同违约诊断 (redaction contract diagnostic)"
      lines << "配置 config=#{@config_name} | 路径 path=#{@path}"
      lines << "输入字节数 input_bytes=#{@input_html&.bytesize} | Sanitize 输出字节数 output_bytes=#{@output_html.bytesize}"
      lines << ""
      lines << "实际 Sanitize 输出（原样字节 / actual Sanitize output）:"
      lines << @output_html
      lines << ""
      if violations.empty?
        lines << "合同通过：全部登记货品的批准字段保留，受限字段与备注消失。"
      else
        lines << "违约明细（按原货品归因 / attributed to source item）:"
        violations.each { |violation| lines << violation.to_diagnostic_line }
      end
      lines << "=" * 72
      lines.join("\n")
    end
  end

  # Result of comparing the two required routes for one configuration.
  class RoutePair
    attr_reader :direct, :chained, :internal_bytes, :source_html

    def initialize(direct:, chained:, internal_bytes:, source_html:)
      @direct = direct
      @chained = chained
      @internal_bytes = internal_bytes
      @source_html = source_html
    end

    def both_satisfy_contract?
      @direct.ok? && @chained.ok?
    end

    # Every registry item reaches the same objective verdict on both routes.
    def same_objective_contract?
      @direct.verdicts.all? do |direct_verdict|
        chained_verdict = @chained.verdict(direct_verdict.item_id)
        chained_verdict && direct_verdict.contract_signature == chained_verdict.contract_signature
      end
    end
  end

  class ContractChecker
    def initialize(registry = Model::SOURCE_REGISTRY)
      @registry = registry
    end

    attr_reader :registry

    # Runs one Sanitize configuration over `html` and evaluates the contract.
    def evaluate(config_name:, config:, html:, path:, input_html: html)
      output_html = Sanitize.fragment(html, config)
      analyze(config_name: config_name, path: path, input_html: input_html, output_html: output_html)
    end

    # Route comparison: direct public cleaning of the original source versus
    # public cleaning of the ACTUAL bytes produced by the internal configuration.
    def evaluate_routes(config_name:, public_config:, internal_config:, source_html:)
      internal_bytes = Sanitize.fragment(source_html, internal_config)

      direct = evaluate(config_name: config_name, config: public_config,
                        html: source_html, path: :direct_public, input_html: source_html)
      chained = evaluate(config_name: config_name, config: public_config,
                         html: internal_bytes, path: :internal_then_public,
                         input_html: internal_bytes)

      RoutePair.new(direct: direct, chained: chained,
                    internal_bytes: internal_bytes, source_html: source_html)
    end

    private

    def analyze(config_name:, path:, input_html:, output_html:)
      document = Nokogiri::HTML5.fragment(output_html)
      scopes = document.css("[#{Model::ITEM_SCOPE_ATTR}]")
      scopes_by_id = scopes.group_by { |node| node[Model::ITEM_SCOPE_ATTR].to_s }

      verdicts = @registry.item_ids.map do |item_id|
        scope = scopes_by_id[item_id]&.first
        analyze_item(item_id, scope, output_html)
      end

      unknown = scopes_by_id.keys - @registry.item_ids
      Report.new(config_name: config_name, path: path, output_html: output_html,
                 input_html: input_html, verdicts: verdicts, unknown_item_ids: unknown)
    end

    def analyze_item(item_id, scope, full_output)
      public_records = @registry.for_item(item_id).select(&:public?)

      if scope.nil?
        return ItemVerdict.new(item_id: item_id, scope_found: false,
                               public_missing: public_records, leaks: [], structural: [])
      end

      scope_html = scope.to_html

      public_missing = public_records.reject do |record|
        literal_present?(scope_html, record.value)
      end

      leaks = @registry.private_records(item_id).filter_map do |record|
        next unless literal_present?(scope_html, record.value)

        Violation.new(kind: :restricted_value_leak, item_id: item_id,
                      field: record.channel, literal: record.value,
                      evidence: evidence_node(scope, record.value, full_output))
      end

      structural = collect_structural_violations(item_id, scope)

      ItemVerdict.new(item_id: item_id, scope_found: true,
                      public_missing: public_missing, leaks: leaks,
                      structural: structural, scope_html: scope_html)
    end

    def collect_structural_violations(item_id, scope)
      violations = []

      scope.css(Model::RESTRICTED_TAGS.join(",")).each do |node|
        violations << Violation.new(
          kind: :restricted_node_remaining, item_id: item_id,
          field: tag_channel(node.name.downcase), detail: node.name.downcase,
          evidence: node.to_html)
      end

      Model::RESTRICTED_ATTRS.each do |attr_name|
        scope.css("[#{attr_name}]").each do |node|
          node.attribute_nodes.each do |attr|
            next unless attr.name.downcase == attr_name

            violations << Violation.new(
              kind: :restricted_attribute_remaining, item_id: item_id,
              field: attr_name, literal: attr.value, detail: node.name.downcase,
              evidence: node.to_html)
          end
        end
      end

      violations
    end

    # Boundary-aware literal containment so token prefixes cannot cross-match.
    def literal_present?(haystack, literal)
      pattern = /(?<![A-Za-z0-9_-])#{Regexp.escape(literal)}(?![A-Za-z0-9_-])/
      haystack.match?(pattern)
    end

    # Picks the smallest serialized element inside the actual output scope that
    # carries the leaked literal (the precise evidence node, not the whole page).
    def evidence_node(scope, literal, full_output)
      candidates = [scope] + scope.css("*").to_a
      matching = candidates.select { |node| literal_present?(node.to_html, literal) }
      smallest = matching.min_by { |node| node.css("*").size + 1 }
      return smallest.to_html if smallest

      index = full_output.index(literal)
      return full_output unless index

      start_index = [index - 80, 0].max
      stop_index = [index + literal.length + 80, full_output.length].min
      "…#{full_output[start_index..stop_index]}…"
    end

    def tag_channel(tag)
      case tag
      when Model::CONTACT then Model::CONTACT_ATTR
      when Model::NOTE, Model::REMARK then Model::NOTE_ATTR
      else tag
      end
    end
  end
end
