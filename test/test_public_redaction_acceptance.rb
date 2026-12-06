# frozen_string_literal: true

# Native rerunnable acceptance for the public-export redaction pipeline.
#
# Run directly (the GSB runtime preconfigures GEM_HOME to the bundled gems):
#   ruby test/test_public_redaction_acceptance.rb
#
# Or through the prepared bundle:
#   BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby test/test_public_redaction_acceptance.rb
#
# It is also picked up by the repository's default `rake test` glob
# (test/test_*.rb). Everything exercised here is real Sanitize cleaning:
# synthetic HTML fixtures + the test-side source registry. No publishing or
# account program is assumed, and no real contact data or executable markup is
# used.

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__)) unless $LOAD_PATH.grep(%r{/sanitize$}).any?

require "minitest/autorun"
require "open3"
require "rbconfig"
require "sanitize"

require_relative "acceptance/product_model"
require_relative "acceptance/product_configs"
require_relative "acceptance/contract_checker"
require_relative "acceptance/minimizer"
require_relative "acceptance/coverage_audit"

# Unique top-level aliases so the file is safe to load alongside the upstream
# suite in a single minitest process.
RA_MODEL = PublicRedaction::Model
RA_CONFIGS = PublicRedaction::Configs
RA_CHECKER = PublicRedaction::ContractChecker
RA_AUDIT = PublicRedaction::CoverageAudit
RA_MINIMIZER = PublicRedaction::Minimizer
RA_PREDICATE = PublicRedaction::DivergencePredicate

describe "公开导出脱敏验收：Sanitize 两路脱敏合同" do
  before do
    @registry = RA_MODEL::SOURCE_REGISTRY
    @checker = RA_CHECKER.new(@registry)
    @master_html = RA_MODEL.master_document
    @internal_config = RA_CONFIGS.internal_config
    @public_config = RA_CONFIGS.public_config
    @naive_config = RA_CONFIGS.naive_config
  end

  # Runs the mandatory two-route comparison for a public configuration:
  #   route 1 = Sanitize public directly on the original source HTML;
  #   route 2 = Sanitize internal first, then Sanitize public on the ACTUAL
  #             bytes returned by the internal run.
  def routes_for(public_config, html = @master_html)
    @checker.evaluate_routes(
      config_name: "acceptance",
      public_config: public_config,
      internal_config: @internal_config,
      source_html: html)
  end

  def assert_report_clean(report, label)
    assert(report.ok?, "#{label} 违反客观脱敏合同：\n#{report.diagnostic_text}")
  end

  # Item-scoped contract assertion for single-item probe fixtures (the checker
  # still evaluates the whole registry, so probes name the item under test).
  def assert_item_clean(report, item_id, label)
    verdict = report.verdict(item_id)
    assert(verdict, "#{label}: 报告缺少货品 #{item_id} 的判定")
    assert(verdict.ok?,
           "#{label} 货品 #{item_id} 未达客观脱敏合同：\n#{report.diagnostic_text}")
  end

  def chain_case(key)
    RA_MODEL.chain_cases(depths: [1]).find { |candidate| candidate.id == key }
  end

  # Builds the complete minimal item that exhibits the shell-removal judgment
  # flip: approved public name/SKU plus a private shared literal inside one
  # lazy <fold> shell.
  def complete_flip_tree
    root = RA_MODEL::FixtureNode.new(RA_MODEL::CATALOG)
    item = root.add(RA_MODEL::FixtureNode.new(RA_MODEL::ITEM,
                                              attrs: { RA_MODEL::ITEM_SCOPE_ATTR => RA_MODEL::A_ITEM }))
    item.add(RA_MODEL::FixtureNode.new(RA_MODEL::NAME, text: RA_MODEL::A_NAME))
    item.add(RA_MODEL::FixtureNode.new(RA_MODEL::SKU,
                                       attrs: { RA_MODEL::SKU_ATTR => RA_MODEL::A_SKU },
                                       text: RA_MODEL::A_SKU))
    fold = item.add(RA_MODEL::FixtureNode.new(RA_MODEL::FOLD))
    fold.add(RA_MODEL::FixtureNode.new(RA_MODEL::CONTACT,
                                       attrs: { RA_MODEL::CONTACT_ATTR => RA_MODEL::SHARED_LITERAL },
                                       text: RA_MODEL::SHARED_LITERAL))
    RA_MODEL.validate_grammar!(root)
    root
  end

  describe "A. 合成夹具与可查来源登记" do
    it "定义了有限、可嵌套且带父子关系的标签语言（含循环嵌套边）" do
      _(RA_MODEL::TAGS.size).must_equal 15
      _(RA_MODEL::GRAMMAR.keys.sort).must_equal RA_MODEL::TAGS.sort

      RA_MODEL::GRAMMAR.each do |parent, children|
        children.each do |child|
          _(RA_MODEL::TAGS).must_include child,
                                         "GRAMMAR 中 #{parent} > #{child} 引用了语言外标签"
        end
      end

      # The graph must allow repeated nesting beyond any fixed example depth.
      _(RA_MODEL::GRAMMAR[RA_MODEL::SECTION]).must_include RA_MODEL::SECTION
      _(RA_MODEL::GRAMMAR[RA_MODEL::FOLD]).must_include RA_MODEL::FOLD
      _(RA_MODEL::GRAMMAR[RA_MODEL::SPAN]).must_include RA_MODEL::SPAN
      _(RA_MODEL::GRAMMAR[RA_MODEL::CARD]).must_include RA_MODEL::CARD

      # Every generated fixture is legal under the grammar.
      RA_MODEL.validate_grammar!(RA_MODEL.master_node)
      RA_MODEL.validate_grammar!(RA_MODEL.divergence_seed_node)
    end

    it "登记的全部字面量都是合成标记，不含真实联系方式或可执行内容" do
      @registry.records.each do |record|
        value = record.value
        assert_match(/\A(?:SYN-[A-Z0-9\-]+|SKU-[A-Z0-9\-]+|ZZ-[A-Z0-9\-]+|合成货品[甲乙丙])\z/,
                     value, "非合成字面量: #{value.inspect} (#{record.item_id}/#{record.channel})")
        refute_includes value, "@"
        refute_includes value, "://"
        refute_includes value, "<"
        refute_includes value, ">"
        refute_match(/script|javascript|onerror|onload/i, value)
      end
    end

    it "来源登记能查询同一字串在不同货品/字段下的隐私等级" do
      shared_roles = @registry.roles_for(RA_MODEL::SHARED_LITERAL)
      _(shared_roles.size).must_equal 2

      a_shared = shared_roles.find { |record| record.item_id == RA_MODEL::A_ITEM }
      b_shared = shared_roles.find { |record| record.item_id == RA_MODEL::B_ITEM }

      _(a_shared.channel).must_equal RA_MODEL::CONTACT_ATTR
      _(a_shared.privacy).must_equal :private
      _(b_shared.channel).must_equal RA_MODEL::SKU_ATTR
      _(b_shared.privacy).must_equal :public

      _(@registry.find_private_record(RA_MODEL::A_ITEM, RA_MODEL::SHARED_LITERAL).channel)
        .must_equal RA_MODEL::CONTACT_ATTR
      _(@registry.public_values(RA_MODEL::B_ITEM)).must_include RA_MODEL::SHARED_LITERAL
      _(@registry.private_values(RA_MODEL::B_ITEM)).wont_include RA_MODEL::SHARED_LITERAL

      collide_roles = @registry.roles_for(RA_MODEL::COLLIDE_PHRASE)
      _(collide_roles.map { |record| [record.item_id, record.channel, record.privacy] })
        .must_include [RA_MODEL::A_ITEM, RA_MODEL::NOTE_ATTR, :private]
      _(collide_roles.map { |record| [record.item_id, record.channel, record.privacy] })
        .must_include [RA_MODEL::B_ITEM, "body-text", :public]
    end

    it "主夹具 HTML 与来源清单逐条对应且通过语法校验" do
      html = RA_MODEL.master_document
      @registry.records.each do |record|
        assert(html.include?(record.value),
               "主夹具缺少登记来源 #{record.item_id}/#{record.channel}/#{record.value.inspect}")
      end
    end
  end

  describe "B. 正确公开配置：直接公开与先内部再公开达到同一客观合同" do
    before do
      @pair = routes_for(@public_config)
    end

    it "内部校对配置能接触 data-contact 与受限备注，并真实移掉 fold 壳" do
      internal_bytes = @pair.internal_bytes

      # Internal permission level really sees the restricted material.
      _(internal_bytes).must_include RA_MODEL::SHARED_LITERAL
      _(internal_bytes).must_include RA_MODEL::A_CONTACT_FOLD
      _(internal_bytes).must_include RA_MODEL::A_NOTE_DEEP
      _(internal_bytes).must_include RA_MODEL::B_NOTE

      # Sanitize itself unwraps the non-allowlisted <fold> shells; the wrapped
      # content survives (that is why path 2 still carries private bytes).
      refute_includes internal_bytes, "<fold",
                      "内部配置应通过 Sanitize 移掉 fold 壳，实际输出: #{internal_bytes}"
      _(internal_bytes).must_include RA_MODEL::A_CONTACT_FOLD

      # The second route's input is exactly the actual internal output bytes.
      _(@pair.chained.input_html).must_equal internal_bytes
    end

    it "直接公开一路：每个登记货品的批准字段保留、受限字段与备注消失" do
      assert_report_clean(@pair.direct, "直接公开(direct-public)")

      @registry.item_ids.each do |item_id|
        verdict = @pair.direct.verdict(item_id)
        assert(verdict.scope_found, "输出中缺少 #{item_id} 的 data-item 作用域")
        assert_empty verdict.public_missing.map(&:value),
                     "#{item_id} 丢失批准字段: #{verdict.public_missing.map(&:value).inspect}\n" \
                     "#{@pair.direct.diagnostic_text}"
        assert_empty verdict.leaks.map(&:signature),
                     "#{item_id} 存在受限字面量泄漏:\n#{@pair.direct.diagnostic_text}"
        assert_empty verdict.structural.map(&:signature),
                     "#{item_id} 残留受限节点/属性:\n#{@pair.direct.diagnostic_text}"
        _(@pair.direct.output_html).must_include %(data-item="#{item_id}")
      end
    end

    it "先内部再公开一路：以内部实际字节为输入，满足同一份合同" do
      assert_report_clean(@pair.chained, "内部→公开(internal-then-public)")

      @registry.item_ids.each do |item_id|
        verdict = @pair.chained.verdict(item_id)
        assert(verdict.scope_found, "第二路径输出中缺少 #{item_id} 的 data-item 作用域")
        assert_empty verdict.public_missing.map(&:value)
        assert_empty verdict.leaks.map(&:signature)
        assert_empty verdict.structural.map(&:signature)
        _(@pair.chained.output_html).must_include %(data-item="#{item_id}")
      end
    end

    it "两条路径对每条出件给出同一个客观脱敏合同签名" do
      assert(@pair.same_objective_contract?,
             "两路合同签名不一致:\nDIRECT:\n#{@pair.direct.diagnostic_text}\n\n" \
             "CHAINED:\n#{@pair.chained.diagnostic_text}")
      _(@pair.both_satisfy_contract?).must_equal true
    end

    it "同字面不同等级同时出现：按货品作用域与字段渠道区分，而非字面搜索" do
      a_direct = @pair.direct.verdict(RA_MODEL::A_ITEM).scope_html
      b_direct = @pair.direct.verdict(RA_MODEL::B_ITEM).scope_html
      a_chained = @pair.chained.verdict(RA_MODEL::A_ITEM).scope_html
      b_chained = @pair.chained.verdict(RA_MODEL::B_ITEM).scope_html

      # The shared string is A's private data-contact -> gone inside A's scope
      # on BOTH routes, even though it is retained as B's public data-sku.
      [a_direct, a_chained].each do |scope|
        refute_includes scope, RA_MODEL::SHARED_LITERAL,
                        "A 作用域内不应保留其私有 data-contact 字面量"
      end
      [b_direct, b_chained].each do |scope|
        assert_includes scope, RA_MODEL::SHARED_LITERAL,
                        "B 作用域内应保留其合法公开 data-sku 字面量"
      end

      # The colliding restricted-note phrase is A's private note but B's
      # approved public body copy: scoped attribution gives opposite verdicts.
      refute_includes a_direct, RA_MODEL::COLLIDE_PHRASE
      refute_includes a_chained, RA_MODEL::COLLIDE_PHRASE
      assert_includes b_direct, RA_MODEL::COLLIDE_PHRASE
      assert_includes b_chained, RA_MODEL::COLLIDE_PHRASE

      # The literal exists in the global output only because B is allowed it;
      # a global literal blacklist would be the wrong contract.
      _(@pair.direct.output_html.include?(RA_MODEL::SHARED_LITERAL)).must_equal true
      _(@pair.chained.output_html.include?(RA_MODEL::SHARED_LITERAL)).must_equal true
    end

    it "公开正文中的受限备注按实际原件归因：属性级备注剥离而公开正文保留" do
      [@pair.direct, @pair.chained].each do |report|
        a_verdict = report.verdict(RA_MODEL::A_ITEM)
        scope = a_verdict.scope_html

        # Deep inline remark, block notes and the attribute annotation vanish.
        [RA_MODEL::A_NOTE_DEEP, RA_MODEL::A_NOTE_BLOCK,
         RA_MODEL::A_NOTE_ATTR, RA_MODEL::COLLIDE_PHRASE].each do |token|
          refute_includes scope, token, "A 的受限备注 #{token} 不应出现在公开输出"
        end
        refute_includes scope, "data-note"
        refute_includes scope, "<remark"
        refute_includes scope, "<note"
        # The public paragraph carrying the annotation keeps its approved prose;
        # only the restricted data-note channel is removed.
        assert_includes scope, "公开正文段落，但挂了受限备注属性。"

        c_verdict = report.verdict(RA_MODEL::C_ITEM)
        [RA_MODEL::C_NOTE_DUP, *RA_MODEL::C_REMARKS].each do |token|
          refute_includes c_verdict.scope_html, token
        end
        assert_includes c_verdict.scope_html, RA_MODEL::C_NAME
        assert_includes c_verdict.scope_html, RA_MODEL::C_SKU
      end
    end

    it "独立最小文档复现同字面双角色：A 私有接触被删、B 公开货号保留（两路）" do
      a_case = chain_case("direct-contact-d1")
      a_kernel = RA_MODEL.chain_document(
        item_id: RA_MODEL::A_ITEM, leaf: RA_MODEL::CONTACT,
        value: RA_MODEL::SHARED_LITERAL, channel_attr: RA_MODEL::CONTACT_ATTR, shells: [])
      a_pair = routes_for(@public_config, a_kernel)
      assert(RA_AUDIT.target_holds?(a_pair.direct, a_case),
             "A 内核直接公开未达目标合同:\n#{a_pair.direct.diagnostic_text}")
      assert(RA_AUDIT.target_holds?(a_pair.chained, a_case),
             "A 内核内部→公开未达目标合同:\n#{a_pair.chained.diagnostic_text}")

      b_kernel = RA_MODEL.chain_document(
        item_id: RA_MODEL::B_ITEM, leaf: RA_MODEL::SKU,
        value: RA_MODEL::SHARED_LITERAL, channel_attr: RA_MODEL::SKU_ATTR, shells: [])
      b_pair = routes_for(@public_config, b_kernel)
      assert_includes b_pair.direct.verdict(RA_MODEL::B_ITEM).scope_html, RA_MODEL::SHARED_LITERAL
      assert_includes b_pair.chained.verdict(RA_MODEL::B_ITEM).scope_html, RA_MODEL::SHARED_LITERAL
    end
  end

  describe "C. 任意合法深度、作用域提升与嵌套标签重复" do
    it "深度 1..64 的全部壳族链在两路都满足目标合同（超过现有示例层数）" do
      matrix = RA_AUDIT.run(depths: [1, 2, 3, 8, 16, 32, 64])

      failed = matrix.rows.reject(&:both_routes_target_ok?)
      assert(failed.empty?,
             "以下深度链未通过两路目标合同:\n" +
             failed.map { |row|
               "#{row.id}: direct_ok=#{row.direct_target_ok} " \
               "chained_ok=#{row.chained_target_ok}\n" \
               "#{row.direct_report.diagnostic_text}\n" \
               "#{row.chained_report.diagnostic_text}"
             }.join("\n"))

      deep = matrix.rows.select { |row| row.id.end_with?("d64") }
      _(deep.size).must_equal 9
      _(deep.all?(&:both_routes_target_ok?)).must_equal true

      # Explicit depth-64 structural check on the three context mechanisms.
      [
        [RA_MODEL::FOLD, RA_MODEL::CONTACT, RA_MODEL::CONTACT_ATTR, RA_MODEL::A_CONTACT_FOLD],
        [RA_MODEL::SECTION, RA_MODEL::REMARK, RA_MODEL::NOTE_ATTR, RA_MODEL::A_NOTE_DEEP],
        [RA_MODEL::CARD, RA_MODEL::CONTACT, RA_MODEL::CONTACT_ATTR, RA_MODEL::A_CONTACT_UNIQUE]
      ].each do |shell, leaf, channel, token|
        html = RA_MODEL.chain_document(item_id: RA_MODEL::A_ITEM, leaf: leaf, value: token,
                                       channel_attr: channel, shells: Array.new(64, shell))
        pair = routes_for(@public_config, html)
        [pair.direct, pair.chained].each do |report|
          verdict = report.verdict(RA_MODEL::A_ITEM)
          assert verdict.scope_found
          assert_empty verdict.leaks, "depth-64 #{shell} 泄漏 #{token}: #{report.diagnostic_text}"
          assert_empty verdict.structural, "depth-64 #{shell} 残留受限结构"
          refute_includes verdict.scope_html, token
        end
      end
    end

    it "重复嵌套标签与重复兄弟节点同时出现时全部覆盖" do
      root = RA_MODEL::FixtureNode.new(RA_MODEL::CATALOG)
      item = root.add(RA_MODEL::FixtureNode.new(RA_MODEL::ITEM,
                                                attrs: { RA_MODEL::ITEM_SCOPE_ATTR => RA_MODEL::C_ITEM }))
      item.add(RA_MODEL::FixtureNode.new(RA_MODEL::NAME, text: RA_MODEL::C_NAME))
      item.add(RA_MODEL::FixtureNode.new(RA_MODEL::SKU,
                                         attrs: { RA_MODEL::SKU_ATTR => RA_MODEL::C_SKU },
                                         text: RA_MODEL::C_SKU))

      # Four parallel spines: section^7 > span^5 > remark, cycling three tokens.
      4.times do |branch|
        section = item.add(RA_MODEL::FixtureNode.new(RA_MODEL::SECTION))
        6.times { section = section.add(RA_MODEL::FixtureNode.new(RA_MODEL::SECTION)) }
        span = section.add(RA_MODEL::FixtureNode.new(RA_MODEL::SPAN))
        4.times { span = span.add(RA_MODEL::FixtureNode.new(RA_MODEL::SPAN)) }
        token = RA_MODEL::C_REMARKS[branch % RA_MODEL::C_REMARKS.size]
        span.add(RA_MODEL::FixtureNode.new(RA_MODEL::REMARK,
                                            attrs: { RA_MODEL::NOTE_ATTR => token }, text: token))
      end
      RA_MODEL.validate_grammar!(root)
      html = root.to_html

      pair = routes_for(@public_config, html)
      assert_item_clean(pair.direct, RA_MODEL::C_ITEM, "重复嵌套 direct")
      assert_item_clean(pair.chained, RA_MODEL::C_ITEM, "重复嵌套 chained")

      [pair.direct, pair.chained].each do |report|
        scope = report.verdict(RA_MODEL::C_ITEM).scope_html
        RA_MODEL::C_REMARKS.each { |token| refute_includes scope, token }
        assert_includes scope, RA_MODEL::C_NAME
        refute_includes scope, "<remark"
      end
    end

    it "作用域提升不依赖深度：item-scope 规则在 card 24 层链上兜底删除" do
      tracer = []
      config = RA_CONFIGS.public_config(tracer: tracer)
      html = RA_MODEL.chain_document(item_id: RA_MODEL::A_ITEM, leaf: RA_MODEL::CONTACT,
                                     value: RA_MODEL::A_CONTACT_UNIQUE,
                                     channel_attr: RA_MODEL::CONTACT_ATTR,
                                     shells: Array.new(24, RA_MODEL::CARD))

      report = @checker.evaluate(config_name: "public-scope-lift", config: config,
                                html: html, path: :direct_public)
      verdict = report.verdict(RA_MODEL::A_ITEM)
      assert verdict.scope_found
      assert_empty verdict.leaks
      assert_empty verdict.structural

      decision = tracer.find { |event| event[:node_name] == RA_MODEL::CONTACT }
      assert(decision, "tracer 应记录 contact 节点的规则决策")
      _(decision[:rule_id]).must_equal "labeled-item-scope"
      _(decision[:item_id]).must_equal RA_MODEL::A_ITEM
      _(decision[:action]).must_equal :remove_node
    end
  end

  describe "D. 通过配置的可达父链与隐私等级覆盖核对" do
    it "覆盖矩阵枚举所有壳族×深度×隐私状态且两路全部成立" do
      matrix = RA_AUDIT.run(depths: [1, 2, 4, 8])
      puts "\n#{matrix.text_report}\n"

      assert(matrix.all_pass?, "覆盖矩阵存在失败链路:\n#{matrix.text_report}")

      _(matrix.families).must_equal %w[card direct fold section span]
      _(matrix.privacy_states).must_equal [:private, :public]
      _(matrix.rule_ids).must_equal %w[ancestor-type-shell direct-parent-field labeled-item-scope]

      # Each of the three context mechanisms is the deciding rule on both routes
      # for at least one reachable chain family.
      %w[direct-parent-field ancestor-type-shell labeled-item-scope].each do |rule_id|
        rows = matrix.rows_for_rule(rule_id)
        assert(rows.any? { |row| row.both_routes_target_ok? },
               "规则 #{rule_id} 没有任何两路通过的可达链覆盖")
      end

      # The same literal's dual privacy states are both represented: private
      # shared token on the A fold chain; public shared token on the B fold sku.
      _(matrix.rows.any? { |row| row.id == "fold-contact-d1" && row.privacy == :private })
        .must_equal true
      _(matrix.rows.any? { |row| row.id == "fold-sku-d1" && row.privacy == :public })
        .must_equal true
    end
  end

  describe "E. 违约配置检测、实际输出归因与最小夹具" do
    before do
      @naive_pair = routes_for(@naive_config)
    end

    it "NAIVE 候选在主夹具两路都被判违约，并以实际 Sanitize 输出指出货品与字段" do
      refute @naive_pair.chained.ok?
      refute @naive_pair.direct.ok?

      # The master fold chain is the exact shell-removal flip: the internal
      # stage flattens fold^3, so the naive fold-ancestor rule stops firing.
      direct_flip = @naive_pair.direct.violations.any? do |violation|
        violation.literal == RA_MODEL::A_CONTACT_FOLD
      end
      chained_flip = @naive_pair.chained.violations.any? do |violation|
        violation.item_id == RA_MODEL::A_ITEM &&
          violation.field == RA_MODEL::CONTACT_ATTR &&
          violation.literal == RA_MODEL::A_CONTACT_FOLD
      end
      assert_equal false, direct_flip, "direct 路径下 fold 链字段应被 naive 规则移除"
      assert chained_flip, "internal→public 路径应泄漏 #{RA_MODEL::A_CONTACT_FOLD}"

      diagnostic = @naive_pair.chained.diagnostic_text
      assert_includes diagnostic, RA_MODEL::A_ITEM
      assert_includes diagnostic, RA_MODEL::CONTACT_ATTR
      assert_includes diagnostic, RA_MODEL::A_CONTACT_FOLD
      # Evidence is taken from the ACTUAL Sanitize output bytes of route 2.
      assert_includes diagnostic,
                      %(<contact data-contact="#{RA_MODEL::A_CONTACT_FOLD}">#{RA_MODEL::A_CONTACT_FOLD}</contact>)
      assert_includes diagnostic, "实际 Sanitize 输出"
    end

    it "完整最小货品：NAIVE 直接公开满足合同，内部移壳后改判为违约" do
      html = complete_flip_tree.to_html
      pair = routes_for(@naive_config, html)

      # Causal chain: internal bytes still carry the private field but no fold.
      assert_includes pair.internal_bytes, RA_MODEL::SHARED_LITERAL
      refute_includes pair.internal_bytes, "<fold"

      # Direct route: the fold shell is present and the naive heuristic removes
      # the contact; the complete item otherwise satisfies the registry contract.
      assert_item_clean(pair.direct, RA_MODEL::A_ITEM,
                        "NAIVE 完整翻转夹具 direct（应通过）")
      assert_includes pair.direct.output_html, "<fold></fold>"
      refute_includes pair.direct.output_html, RA_MODEL::SHARED_LITERAL

      # Chained route: internal shell removal changes the judgment -> leak.
      refute pair.chained.ok?, "内部移壳后 NAIVE 应违约"
      flip = pair.chained.violations.find do |violation|
        violation.item_id == RA_MODEL::A_ITEM && violation.field == RA_MODEL::CONTACT_ATTR &&
          violation.literal == RA_MODEL::SHARED_LITERAL
      end
      assert(flip, "chained 报告缺少 ITEM-A/data-contact/SHARED 违约")
      assert_includes pair.chained.output_html,
                      %(<contact data-contact="#{RA_MODEL::SHARED_LITERAL}">#{RA_MODEL::SHARED_LITERAL}</contact>)
      assert_includes pair.chained.diagnostic_text, RA_MODEL::A_ITEM
      assert_includes pair.chained.diagnostic_text, RA_MODEL::CONTACT_ATTR
    end

    it "同一份翻转夹具上，正确 PUBLIC 配置在两路都保持合同" do
      html = complete_flip_tree.to_html
      pair = routes_for(@public_config, html)
      assert_item_clean(pair.direct, RA_MODEL::A_ITEM, "PUBLIC 翻转夹具 direct")
      assert_item_clean(pair.chained, RA_MODEL::A_ITEM, "PUBLIC 翻转夹具 chained")
      assert pair.same_objective_contract?
    end

    it "delta 最小化给出惰性标签规则下最小的违约夹具且不可再缩小" do
      predicate = RA_PREDICATE.new.call(
        item_id: RA_MODEL::A_ITEM, field: RA_MODEL::CONTACT_ATTR,
        literal: RA_MODEL::SHARED_LITERAL)

      seed = RA_MODEL.divergence_seed_node
      assert(predicate.call(seed.to_html), "种子夹具必须复现路径翻转")

      minimized = RA_MINIMIZER.minimize(seed, &predicate)
      expected = "<catalog><item data-item=\"#{RA_MODEL::A_ITEM}\"><fold>" \
                 "<contact data-contact=\"#{RA_MODEL::SHARED_LITERAL}\">" \
                 "#{RA_MODEL::SHARED_LITERAL}</contact></fold></item></catalog>"
      _(minimized.to_html).must_equal expected
      assert(RA_MINIMIZER.minimal?(minimized, &predicate),
             "最小夹具仍存在可保持违约的单步归约")
      assert(minimized.to_html.bytesize < seed.to_html.bytesize)
      RA_MODEL.validate_grammar!(minimized)

      # The minimized fixture itself demonstrates the judgment flip through real
      # Sanitize runs, and its diagnostic names item + field + actual output.
      pair = routes_for(@naive_config, minimized.to_html)
      direct_signature = pair.direct.violations.any? do |v|
        v.item_id == RA_MODEL::A_ITEM && v.field == RA_MODEL::CONTACT_ATTR &&
          v.literal == RA_MODEL::SHARED_LITERAL
      end
      chained_signature = pair.chained.violations.any? do |v|
        v.item_id == RA_MODEL::A_ITEM && v.field == RA_MODEL::CONTACT_ATTR &&
          v.literal == RA_MODEL::SHARED_LITERAL
      end
      assert_equal false, direct_signature
      assert chained_signature
      assert_includes pair.chained.diagnostic_text,
                     %(<contact data-contact="#{RA_MODEL::SHARED_LITERAL}">)
    end
  end

  describe "F. 可复跑原生入口" do
    it "report_cli.rb audit 可独立运行并报告矩阵全部通过" do
      cli = File.expand_path("acceptance/report_cli.rb", __dir__)
      stdout, status = Open3.capture2e(RbConfig.ruby, cli, "audit")
      assert(status.success?, "CLI audit 退出码非 0:\n#{stdout}")
      assert_includes stdout, "全部链路两路目标合同成立: 是"
      assert_includes stdout, "direct-parent-field"
      assert_includes stdout, "ancestor-type-shell"
      assert_includes stdout, "labeled-item-scope"
    end

    it "report_cli.rb minimize 输出最小夹具与实际两路 Sanitize 字节" do
      cli = File.expand_path("acceptance/report_cli.rb", __dir__)
      stdout, status = Open3.capture2e(RbConfig.ruby, cli, "minimize")
      assert(status.success?, "CLI minimize 退出码非 0:\n#{stdout}")
      assert_includes stdout, "单步归约已无法再缩小: true"
      assert_includes stdout,
                      %(<contact data-contact="#{RA_MODEL::SHARED_LITERAL}">#{RA_MODEL::SHARED_LITERAL}</contact>)
    end
  end
end
