# frozen_string_literal: true

require "minitest/autorun"
require "json"
require "fileutils"
require "nokogiri"
require_relative "../lib/reindex/runner"

class ReindexScenarioTest < Minitest::Test
  ROOT = File.expand_path("..", __dir__)

  def self.build_result
    @build_result ||= Reindex::Runner.new(ROOT).build_all
  end

  def result
    self.class.build_result
  end

  def plan
    result[:plan]
  end

  def published
    result[:published_index]
  end

  def new_index
    result[:new_index]
  end

  def decision_for(source_node_id)
    plan["decisions"].find { |decision| decision["source_node_id"] == source_node_id }
  end

  def entries_for(index, source_node_id)
    index["entries"].select { |entry| entry["source_node_id"] == source_node_id }
  end

  def test_runtime_uses_the_real_local_html_pipeline
    assert_equal "html-pipeline 3.2.4", new_index["html_pipeline_gem"]
    assert_equal "index-pipeline-v2", new_index["pipeline_id"]
    assert_equal "2026-12-07T00:40:00Z", new_index["filter_run_at"]

    v2_kappa = result[:v2_documents].find { |doc| doc.manual_id == "kap-deploy" }
    assert_includes v2_kappa.output_html, 'class="inline-annotation-link"'
    assert_includes v2_kappa.output_html, 'aria-hidden="true" class="anchor"'
  end

  def test_annotation_edit_forks_one_source_into_two_real_links
    v1_links = entries_for(published, "kap-annot-fork")
    v2_links = entries_for(new_index, "kap-annot-fork")

    assert_equal 1, v1_links.size
    assert_equal "https://annot.gsb-example.test/kappa/fork-alpha.html", v1_links.first["href"]

    assert_equal 2, v2_links.size
    assert_equal [0, 1], v2_links.map { |entry| entry["link_ordinal"] }
    assert_equal [
      "https://annot.gsb-example.test/kappa/fork-alpha.html",
      "https://annot.gsb-example.test/kappa/fork-beta.html"
    ], v2_links.map { |entry| entry["href"] }

    assert_equal "kap-annot-fork", v2_links.first["receipt"]["source_node_id"]
    assert_equal "kap-deploy", v2_links.first["receipt"]["manual_id"]

    output = result[:v2_documents].find { |doc| doc.manual_id == "kap-deploy" }.output_html
    annotation_span = Nokogiri::HTML(output).css("span.inline-annotation").find do |span|
      span["data-source-id"] == "kap-annot-fork"
    end
    refute_nil annotation_span
    generated = annotation_span.css("a.inline-annotation-link")
    assert_equal 2, generated.size
    assert generated.all? { |anchor| anchor["data-index-source"] == "kap-annot-fork" }
  end

  def test_toc_copy_is_collapsed_into_body_canonical_source
    groups = plan["same_source_duplicate_groups_v2"]
    mappings = groups.map { |group| [group["toc_source_node_id"], group["canonical_source_node_id"]] }
    assert_includes mappings, ["kap-toc-install", "kap-body-install"]
    assert_includes mappings, ["kap-toc-migrate", "kap-body-migrate"]
    assert_includes mappings, ["kap-toc-restart", "kap-body-restart"]
    assert_includes mappings, ["lam-toc-restart", "lam-body-restart"]
    assert_equal 4, groups.size

    toc_ids = %w[kap-toc-install kap-toc-migrate kap-toc-restart lam-toc-restart]
    toc_ids.each do |toc_id|
      assert_empty entries_for(new_index, toc_id), "目录复制件 #{toc_id} 不得成为入仓条目"
      decision = decision_for(toc_id)
      assert_equal "toc-copy-collapsed", decision["status"]
      group = groups.find { |item| item["toc_source_node_id"] == toc_id }
      assert_equal group["canonical_source_node_id"], decision["collapsed_into"]
      refute_nil decision["collapsed_into"]
    end

    v2_kappa_html = result[:v2_documents].find { |doc| doc.manual_id == "kap-deploy" }.output_html
    assert_includes v2_kappa_html,
                    "href=\"https://manual.gsb-example.test/kappa/editions/2025q4/deploy.html#migrate-base\""
    body_migrate = entries_for(new_index, "kap-body-migrate").first
    assert_includes body_migrate["href"], "/2026q4/deploy.html#migrate-base"
  end

  def test_approved_base_change_moves_body_relative_link_but_keeps_toc_absolute_old
    decision = decision_for("kap-body-migrate")
    assert_equal "reindex", decision["status"]
    assert_includes decision["reason_codes"], "context-base-url"
    assert_includes decision["change_ids"], "CTX-KAP-BASE-2026-001"
    assert_includes decision["v1_links"].first["href"], "/2025q4/deploy.html#migrate-base"
    assert_includes decision["v2_links"].first["href"], "/2026q4/deploy.html#migrate-base"

    assert_equal "unchanged", decision_for("kap-body-install")["status"]
    assert_equal "unchanged", decision_for("lam-body-health")["status"]
    health = entries_for(new_index, "lam-body-health").first
    assert_equal "https://manual.gsb-example.test/lambda/current/health.html#check", health["href"]
  end

  def test_same_explicit_id_in_two_documents_is_namespaced_by_manual
    v2_kappa_source = File.read(File.join(ROOT, "sources/v2/kappa/deploy.html"))
    v2_lambda_source = File.read(File.join(ROOT, "sources/v2/lambda/runbook.html"))
    assert_includes v2_kappa_source, 'id="restart"'
    assert_includes v2_lambda_source, 'id="restart"'

    shared = plan["cross_document_shared_fragments"]
    restart = shared.find { |item| item["fragment"] == "restart" }
    refute_nil restart
    assert_equal 2, restart["manual_count"]
    assert_equal ["kap-deploy", "lam-runbook"], restart["manuals"].map { |item| item["manual_id"] }.sort

    kap = entries_for(new_index, "kap-body-restart").first
    lam = entries_for(new_index, "lam-body-restart").first
    assert_equal "#restart", kap["href"]
    assert_equal "#restart", lam["href"]
    refute_equal kap["receipt_id"], lam["receipt_id"]
    assert_equal "kap-deploy", kap["manual_id"]
    assert_equal "lam-runbook", lam["manual_id"]
  end

  def test_two_distinct_sources_sharing_href_keep_separate_signatures_and_only_one_changes
    v1_group = plan["href_signing_groups_v1"].find do |group|
      group["href"] == "https://shared.gsb-example.test/refs/quorum.html#status"
    end
    refute_nil v1_group
    assert_equal 2, v1_group["signing_count"]
    signing_ids = v1_group["signings"].map { |signing| signing["source_node_id"] }.sort
    assert_equal %w[kap-shared-quorum lam-shared-quorum], signing_ids
    receipts = v1_group["signings"].map { |signing| signing["receipt_id"] }
    assert_equal receipts.uniq.size, 2

    v2_shared_entries = new_index["entries"].select do |entry|
      entry["href"] == "https://shared.gsb-example.test/refs/quorum.html#status"
    end
    assert_equal 1, v2_shared_entries.size
    assert_equal ["kap-shared-quorum"], v2_shared_entries.map { |entry| entry["source_node_id"] }

    lam_decision = decision_for("lam-shared-quorum")
    assert_equal "reindex", lam_decision["status"]
    assert_equal [
      "https://shared.gsb-example.test/refs/quorum.html#status"
    ], lam_decision["v1_links"].map { |link| link["href"] }
    assert_equal [
      "https://manual.gsb-example.test/lambda/current/runbook.html#quorum-local"
    ], lam_decision["v2_links"].map { |link| link["href"] }
    assert_includes lam_decision["change_ids"], "EDIT-LAM-SHARED-2026-12-05"

    kap_decision = decision_for("kap-shared-quorum")
    assert_equal "unchanged", kap_decision["status"]
    assert_equal "https://shared.gsb-example.test/refs/quorum.html#status",
                 entries_for(new_index, "kap-shared-quorum").first["href"]
  end

  def test_reindex_set_is_exactly_the_three_approved_sources
    assert_equal [
      "kap-body-migrate",
      "kap-annot-fork",
      "lam-shared-quorum"
    ], plan["summary"]["reindex_source_ids"]
    assert_equal 3, plan["summary"]["reindex_count"]
    assert_equal 7, plan["summary"]["unchanged_count"]
    assert_equal 4, plan["summary"]["toc_copy_collapsed_count"]
    assert_equal 14, plan["summary"]["selected_sources"]
    assert_equal({ "unexplained_drifts" => [], "approved_without_diff" => [] },
                 plan["ledger_cross_check"])
  end

  def test_only_selected_nodes_enter_the_index
    selected_ids = Reindex::Config.new(ROOT).selection_nodes.map { |node| node["source_node_id"] }
    new_index["entries"].each do |entry|
      assert_includes selected_ids, entry["source_node_id"]
    end
    all_hrefs = new_index["entries"].map { |entry| entry["href"] } +
                new_index["toc_occurrences"].map { |occurrence| occurrence["href"] }
    refute(all_hrefs.any? { |href| href.include?("footer.gsb-example.test") })
    assert_empty entries_for(new_index, "kap-body-install-inline")
  end

  def test_published_receipts_remain_tied_to_original_manual_and_filter_time
    assert_equal "index-pipeline-v1", published["pipeline_id"]
    assert_equal "2026-11-30T09:30:00Z", published["filter_run_at"]

    published["entries"].each do |entry|
      receipt = entry["receipt"]
      assert_equal "index-pipeline-v1", receipt["filter_pipeline"]["pipeline_id"]
      assert_equal "2026-11-30T09:30:00Z", receipt["filter_pipeline"]["filter_run_at"]
      assert_includes %w[kap-deploy lam-runbook], receipt["manual_id"]
      assert_equal receipt["manual_id"], entry["manual_id"]
      assert_match(/^rcpt-v1-/, receipt["receipt_id"])
    end

    lam_old = entries_for(published, "lam-shared-quorum").first["receipt"]
    assert_equal "doc-lam-runbook", lam_old["doc_id"]
    assert_equal "2026-11-30T09:30:00Z", lam_old["issued_at"]
  end

  def test_artifacts_are_written_and_v1_ledger_is_reproducible
    runner = Reindex::Runner.new(ROOT)
    runner.run!

    state_index = JSON.parse(File.read(File.join(ROOT, "state/published_index.json")))
    receipts_v1 = JSON.parse(File.read(File.join(ROOT, "state/receipts_v1.json")))
    new_index_file = JSON.parse(File.read(File.join(ROOT, "out/link_index.json")))
    report = File.read(File.join(ROOT, "out/reindex_report.md"))

    assert_equal "index-pipeline-v1", state_index["pipeline_id"]
    assert_equal 10, state_index["entries"].size
    assert_equal state_index["entries"].size, receipts_v1.size
    assert_equal "index-pipeline-v2", new_index_file["pipeline_id"]
    assert_equal 11, new_index_file["entries"].size

    first_ledger = File.read(File.join(ROOT, "state/published_index.json"))
    runner.run!
    second_ledger = File.read(File.join(ROOT, "state/published_index.json"))
    assert_equal first_ledger, second_ledger, "v1 原管线复跑必须确定性地重现已上架台账"

    %w[kap-body-migrate kap-annot-fork lam-shared-quorum 真实同源双现 分别签收 2025q4 2026q4].each do |token|
      assert_includes report, token, "报告应包含关键判定要素：#{token}"
    end
  end
end
