#!/usr/bin/env ruby
# Independent acceptance check for the GSB1109 intake delivery.
#
# Verifies the artifacts under intake/out/ against the two exact field
# contracts in intake/contracts.json using an ordinary XML reader (REXML) and
# the namespace-correct reader for the deliberately expanded-name-colliding
# Gyoku documents. Checks visible fields/values, pending columns and the
# preserved overridden evidence.
#
#   BUNDLE_GEMFILE=.gsb/Gemfile BUNDLE_PATH=.gems bundle exec ruby intake/verify.rb
require_relative "scenario"
require "rexml/document"

class IntakeVerifier
  attr_reader :checks, :failures

  def initialize(out_dir, contracts_path)
    @out = out_dir
    @contracts_path = contracts_path
    @report = File.join(out_dir, "verification-report.txt")
    @checks = []
    @failures = []
  end

  def run
    ensure_artifacts
    load_data
    run_checks
    write_report
    failures.empty? ? 0 : 1
  end

  private

  def ensure_artifacts
    return if File.file?(File.join(@out, "manifest.json"))
    puts "Artifacts missing; generating via intake/scenario.rb first."
    IntakeDelivery.generate!
  end

  def load_json(name)
    JSON.parse(File.read(File.join(@out, name)))
  end

  def load_data
    @contracts_data = IntakeDelivery.contracts_data
    @c1 = Gyoku::Intake::Contract.from_h(@contracts_data["contracts"][0])
    @c2 = Gyoku::Intake::Contract.from_h(@contracts_data["contracts"][1])
    @merged = Gyoku::Intake::Contract.from_h(@contracts_data["merged_contract"])

    @manifest_one = load_json("manifest_document-one.json")
    @manifest_two = load_json("manifest_document-two.json")
    @manifest_conflict = load_json("manifest_conflict.json")
    @manifest_dup_rejected = load_json("manifest_duplicate_rejected.json")
    @manifest_dup_approved = load_json("manifest_duplicate_approved.json")
    @batch_json = load_json("manifest.json")
  end

  def node_by_path(manifest, path)
    manifest["nodes"].find { |node| node["path"] == path } or raise "node #{path} not found"
  end

  def field(node, name)
    node["fields"].find { |field| field["name"] == name } or raise "field #{name} not found"
  end

  def evidence(node, qname)
    node["evidence"].find { |evidence| evidence["qname"] == qname } or raise "evidence #{qname} not found"
  end

  def check(description)
    yield
    @checks << [description, true, nil]
    puts "  PASS  #{description}"
  rescue StandardError => error
    @checks << [description, false, error.message]
    @failures << [description, error]
    puts "  FAIL  #{description}: #{error.message}"
  end

  def run_checks
    puts "== Artifact presence and identity with Gyoku =="
    check("all XML and manifest artifacts exist") do
      %w[doc_one.xml doc_two_prefix.xml doc_conflict.xml doc_duplicate.xml
         manifest.json manifest_document-one.json manifest_document-two.json
         manifest_conflict.json manifest_duplicate_rejected.json manifest_duplicate_approved.json].each do |name|
        raise "missing #{name}" unless File.file?(File.join(@out, name))
      end
      raise "missing contracts.json" unless File.file?(@contracts_path)
    end

    check("doc_one.xml is exactly the XML Gyoku produces for document_one") do
      expected = Gyoku.xml(IntakeDelivery.document_one)
      actual = File.read(File.join(@out, "doc_one.xml"))
      raise "XML mismatch\n#{actual}\n!=\n#{expected}" unless actual == expected
    end

    check("doc_two_prefix.xml is exactly the Gyoku output for the prefix-swap document") do
      expected = Gyoku.xml(IntakeDelivery.document_two_prefix)
      raise "XML mismatch" unless File.read(File.join(@out, "doc_two_prefix.xml")) == expected
    end

    check("doc_duplicate.xml is exactly the Gyoku output for the duplicate document") do
      expected = Gyoku.xml(IntakeDelivery.document_duplicate)
      raise "XML mismatch" unless File.read(File.join(@out, "doc_duplicate.xml")) == expected
    end

    puts "== The two exact field contracts =="
    check("contract v1 identifies urn:old/unit -> temperature_scale") do
      column = @c1.columns.first
      raise column.inspect unless column.namespace_uri == "urn:old" &&
                                  column.local_name == "unit" && column.field == "temperature_scale"
    end

    check("contract v2 identifies urn:new/unit -> temperature_scale_rebased") do
      column = @c2.columns.first
      raise column.inspect unless column.namespace_uri == "urn:new" &&
                                  column.local_name == "unit" && column.field == "temperature_scale_rebased"
    end

    puts "== Ordinary XML reader (REXML) on the prefix-literal document =="
    check("REXML resolves legacy:unit to urn:old K and bare unit to no namespace") do
      xml = File.read(File.join(@out, "doc_two_prefix.xml"))
      parsed = REXML::Document.new(xml)
      item = parsed.elements["//item"]
      legacy = item.attributes.each_attribute.find { |attr| attr.prefix == "legacy" }
      raise "legacy:unit missing" unless legacy && legacy.namespace == "urn:old" &&
                                           legacy.local_name == "unit" && legacy.value == "K"
      bare = item.attributes.each_attribute.find { |attr| attr.name == "unit" && attr.prefix == "" }
      raise "bare unit missing" unless bare && bare.namespace == "" && bare.value == "bare-two"
    end

    check("strict REXML rejects doc_one's deliberate expanded-name collision (甲)") do
      xml = File.read(File.join(@out, "doc_one.xml"))
      begin
        REXML::Document.new(xml)
        raise "expected REXML namespace conflict"
      rescue REXML::ParseException => error
        raise "unexpected error: #{error.message}" unless error.message.include?("Namespace conflict")
      end
    end

    puts "== Namespace-correct reader on the collision delivery =="
    check("reader resolves 甲 identities and the default-namespace non-inheritance rule") do
      doc = Gyoku::Intake::XmlReader.read(File.read(File.join(@out, "doc_one.xml")))
      jia = doc.node("/shipment[1]/line[1]")
      raise "jia node missing" unless jia
      p_unit = jia.data_attributes.find { |a| a.qname == "p:unit" }
      q_unit = jia.data_attributes.find { |a| a.qname == "q:unit" }
      bare = jia.data_attributes.find { |a| a.qname == "unit" }
      raise "p:unit identity wrong" unless p_unit.namespace_uri == "urn:old" && p_unit.value == "K"
      raise "q:unit identity wrong" unless q_unit.namespace_uri == "urn:old" && q_unit.value == "C"
      raise "bare unit must have nil namespace" unless bare.namespace_uri.nil? && bare.value == "bare"
      raise "default binding missing" unless jia.bindings[nil] == "urn:default"
    end

    check("reader resolves 乙's own q rebinding to urn:new") do
      doc = Gyoku::Intake::XmlReader.read(File.read(File.join(@out, "doc_one.xml")))
      yi = doc.node("/shipment[1]/line[2]")
      p_unit = yi.data_attributes.find { |a| a.qname == "p:unit" }
      q_unit = yi.data_attributes.find { |a| a.qname == "q:unit" }
      raise "p binding wrong" unless p_unit.namespace_uri == "urn:old" && p_unit.value == "K"
      raise "q rebind wrong" unless q_unit.namespace_uri == "urn:new" && q_unit.value == "C"
      raise "bindings q wrong" unless yi.bindings["q"] == "urn:new" && yi.bindings["p"] == "urn:old"
    end

    puts "== Manifest document-one: 甲 override and old column =="
    check("甲 publishes C to temperature_scale via @ over :attributes! precedence") do
      jia = node_by_path(@manifest_one, "/shipment[1]/line[1]")
      field_result = field(jia, "temperature_scale")
      raise field_result.inspect unless field_result["status"] == "published" &&
                                        field_result["value"] == "C" &&
                                        field_result["resolution"] == "layer_precedence"
      override = jia["overrides"].first
      raise override.inspect unless override["loser_qname"] == "p:unit" &&
                                     override["loser_value"] == "K" &&
                                     override["winner_qname"] == "q:unit" &&
                                     override["winner_value"] == "C"
      k = evidence(jia, "p:unit")
      c = evidence(jia, "q:unit")
      raise k.inspect unless k["raw_value"] == "K" && k["layer"] == "attributes_bang" &&
                              k["resolution"] == "overridden_by_layer" &&
                              k["overridden_by"] == c["id"]
      raise c.inspect unless c["raw_value"] == "C" && c["layer"] == "at" &&
                              c["resolution"] == "layer_precedence"
      raise "field must cite winner evidence" unless field_result["evidence_ids"] == [c["id"]]
      bare = evidence(jia, "unit")
      raise "bare evidence namespace" unless bare["namespace_uri"].nil? && bare["identity"] == [nil, "unit"]
      raise "new column must be absent on 甲" unless field(jia, "temperature_scale_rebased")["status"] == "not_present"
    end

    check("乙 emits both attributes and maps K/C to the two new columns") do
      yi = node_by_path(@manifest_one, "/shipment[1]/line[2]")
      old_field = field(yi, "temperature_scale")
      new_field = field(yi, "temperature_scale_rebased")
      p_ev = evidence(yi, "p:unit")
      q_ev = evidence(yi, "q:unit")
      raise old_field.inspect unless old_field["status"] == "published" && old_field["value"] == "K" &&
                                      old_field["evidence_ids"] == [p_ev["id"]]
      raise new_field.inspect unless new_field["status"] == "published" && new_field["value"] == "C" &&
                                      new_field["evidence_ids"] == [q_ev["id"]]
      raise "乙 should have no identity override" unless yi["overrides"].empty?
    end

    check("batch manifest.json is queryable by original version and node") do
      raise "batch documents" unless @batch_json["documents"].size == 2
      first = @batch_json["documents"].first
      raise "source version" unless first["source_version"] == "supplier-legacy-alpha"
      paths = first["nodes"].map { |node| node["path"] }
      raise paths.inspect unless paths.include?("/shipment[1]/line[1]") &&
                                  paths.include?("/shipment[1]/line[2]")
      rows = first["records"]
      raise rows.inspect unless rows.size == 2
      jia_row = rows.find { |row| row["path"] == "/shipment[1]/line[1]" }
      yi_row = rows.find { |row| row["path"] == "/shipment[1]/line[2]" }
      raise jia_row.inspect unless jia_row["temperature_scale"] == "C"
      raise yi_row.inspect unless yi_row["temperature_scale"] == "K" &&
                                    yi_row["temperature_scale_rebased"] == "C"
      second = @batch_json["documents"][1]
      raise "second version" unless second["source_version"] == "supplier-legacy-beta"
      raise "second record" unless second["records"].first["temperature_scale"] == "K"
    end

    puts "== Second upstream document: prefix literal change, same canonical field =="
    check("prefix-swapped document maps legacy:unit urn:old to temperature_scale K") do
      node = node_by_path(@manifest_two, "/advice[1]/item[1]")
      field_result = field(node, "temperature_scale")
      raise field_result.inspect unless field_result["status"] == "published" && field_result["value"] == "K"
      legacy = evidence(node, "legacy:unit")
      raise legacy.inspect unless legacy["namespace_uri"] == "urn:old" &&
                                   legacy["identity"] == ["urn:old", "unit"]
    end

    puts "== Conflict contract: one public column, two distinct valid attributes =="
    check("乙's temperature_unit is pending with K/C candidates, not published by order") do
      yi = node_by_path(@manifest_conflict, "/shipment[1]/line[2]")
      field_result = field(yi, "temperature_unit")
      raise field_result.inspect unless field_result["status"] == "pending" &&
                                         field_result["reason"] == "conflicting_mapped_attributes" &&
                                         field_result["value"].nil?
      values = field_result["candidates"].map { |candidate| candidate["raw_value"] }.sort
      identities = field_result["candidates"].map { |candidate| candidate["identity"] }.sort
      raise values.inspect unless values == %w[C K]
      raise identities.inspect unless identities == [["urn:new", "unit"], ["urn:old", "unit"]].sort
      pending_names = yi["fields"].select { |f| f["status"] == "pending" }.map { |f| f["name"] }
      raise pending_names.inspect unless pending_names == ["temperature_unit"]
      records = @manifest_conflict["records"]
      raise records.inspect unless records.map { |row| row["path"] } == ["/shipment[1]/line[1]"]
      jia = node_by_path(@manifest_conflict, "/shipment[1]/line[1]")
      jia_field = field(jia, "temperature_unit")
      raise jia_field.inspect unless jia_field["status"] == "published" && jia_field["value"] == "C"
    end

    puts "== Duplicate identity gate: reject without approval, accept with selection =="
    check("unapproved same-source same-identity repeat rejects the node") do
      node = node_by_path(@manifest_dup_rejected, "/bill[1]/reading[1]")
      raise node.inspect unless node["status"] == "rejected" &&
                                 node["reason"] == "duplicate_identity_without_approval"
      qnames = node["evidence"].select { |e| e["kind"] == "attribute" }.map { |e| e["qname"] }.sort
      raise qnames.inspect unless qnames == %w[p:unit q:unit]
      raise "no records" unless @manifest_dup_rejected["records"].empty?
    end

    check("explicit approved selection accepts the node and publishes D with K preserved") do
      node = node_by_path(@manifest_dup_approved, "/bill[1]/reading[1]")
      raise node.inspect unless node["status"] == "accepted"
      field_result = field(node, "temperature_scale")
      raise field_result.inspect unless field_result["status"] == "published" && field_result["value"] == "D"
      override = node["overrides"].first
      raise override.inspect unless override["resolution"] == "approved_selection" &&
                                     override["winner_qname"] == "q:unit" &&
                                     override["winner_value"] == "D" &&
                                     override["loser_qname"] == "p:unit" &&
                                     override["loser_value"] == "K"
    end

    puts "== Legacy Gyoku behavior without the contract =="
    check("the original Gyoku generation path still works") do
      actual_person = Gyoku.xml(person: "Eve", attributes!: { person: { id: 1 } })
      raise "person xml: #{actual_person}" unless actual_person == '<person id="1">Eve</person>'
      actual_langs = Gyoku.xml(languages: [{ language: "ruby" }, { language: "java" }])
      expected_langs = "<languages><language>ruby</language></languages>" \
                       "<languages><language>java</language></languages>"
      raise "languages xml: #{actual_langs}" unless actual_langs == expected_langs
    end
  end

  def write_report
    passed = @checks.count { |_, ok, _| ok }
    puts
    puts "== Summary =="
    puts "#{passed}/#{@checks.size} checks passed"
    report = [
      "GSB1109 Gyoku intake verification report",
      "generated_at=#{Time.now.utc.iso8601}",
      "",
      *@checks.map do |description, ok, error|
        "- [#{ok ? "PASS" : "FAIL"}] #{description}#{ok ? "" : " :: #{error}"}"
      end,
      "",
      "#{passed}/#{@checks.size} checks passed",
      @failures.empty? ? "RESULT: OK" : "RESULT: FAILED (#{@failures.size} failures)"
    ].join("\n")
    File.write(@report, report + "\n")
    puts "Report written to #{@report}"
  end
end

exit IntakeVerifier.new(IntakeDelivery::OUT_DIR, IntakeDelivery::CONTRACTS_PATH).run
