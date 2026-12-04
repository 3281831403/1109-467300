require "spec_helper"
require "rexml/document"
require "json"

describe Gyoku::Intake do
  # The canonical scenario from the intake contract: one parent binds p and q
  # to urn:old; the very same Ruby hash object is reused for two array items,
  # each carrying p:unit=K through :attributes! and @q:unit=C. The first item
  # (甲) inherits the parent bindings; the second (乙) rebinds q to urn:new on
  # its own node. A prefix-less unit is also present and must not inherit the
  # default namespace.
  def shared_item
    @shared_item ||= { "@q:unit" => "C", "@unit" => "bare" }
  end

  def document_one
    @document_one ||= begin
      item = shared_item
      {
        "shipment" => {
          "line" => [item, item],
          :attributes! => {
            "line" => {
              "p:unit" => ["K", "K"],
              "xmlns:q" => [nil, "urn:new"]
            }
          }
        },
        :attributes! => {
          "shipment" => {
            "xmlns" => "urn:default",
            "xmlns:p" => "urn:old",
            "xmlns:q" => "urn:old"
          }
        }
      }
    end
  end

  def contract_old
    Gyoku::Intake::Contract.new(
      version: "contract-old",
      columns: [
        Gyoku::Intake::Column.new(
          field: "temperature_scale", namespace_uri: "urn:old", local_name: "unit",
          type: :enum, values: %w[K C F]
        )
      ]
    )
  end

  def contract_new
    Gyoku::Intake::Contract.new(
      version: "contract-new",
      columns: [
        Gyoku::Intake::Column.new(
          field: "temperature_scale_rebased", namespace_uri: "urn:new", local_name: "unit",
          type: :enum, values: %w[K C F]
        )
      ]
    )
  end

  def run_document_one(contracts = [contract_old, contract_new], options = {})
    Gyoku::Intake.run(document_one, contracts, version: "supplier-a", **options)
  end

  def jia(result)
    result.manifest.node("/shipment[1]/line[1]")
  end

  def yi(result)
    result.manifest.node("/shipment[1]/line[2]")
  end

  describe "the Gyoku XML delivery" do
    it "is exactly the XML Gyoku produces from the original Ruby document" do
      result = run_document_one
      expect(result.xml).to eq(Gyoku.xml(document_one))
      expect(result.xml).to eq(
        '<shipment xmlns="urn:default" xmlns:p="urn:old" xmlns:q="urn:old">' \
        '<line p:unit="K" q:unit="C" unit="bare"></line>' \
        '<line p:unit="K" xmlns:q="urn:new" q:unit="C" unit="bare"></line>' \
        "</shipment>"
      )
    end

    it "really reuses the same Ruby hash object for both array items" do
      lines = document_one["shipment"]["line"]
      expect(lines[0]).to be(lines[1])
      expect(lines[0]).to be(shared_item)
    end

    it "keeps the original contract-free Gyoku generation working" do
      expect(Gyoku.xml(:person => { content!: "Adam", "@lang" => "en" }))
        .to eq('<person lang="en">Adam</person>')
      expect(Gyoku.xml(:person => "Eve", :attributes! => { person: { id: 1 } }))
        .to eq('<person id="1">Eve</person>')
    end
  end

  describe "namespace identity from the node's actual bindings" do
    it "resolves p:unit and inherited q:unit to urn:old on 甲" do
      node = jia(run_document_one)
      by_qname = node.evidence.to_h { |evidence| [evidence.qname, evidence] }

      expect(by_qname["p:unit"].namespace_uri).to eq("urn:old")
      expect(by_qname["p:unit"].identity).to eq(["urn:old", "unit"])
      expect(by_qname["q:unit"].namespace_uri).to eq("urn:old")
      expect(by_qname["q:unit"].identity).to eq(["urn:old", "unit"])
      expect(node.namespace_bindings["p"]).to eq("urn:old")
      expect(node.namespace_bindings["q"]).to eq("urn:old")
    end

    it "resolves the prefix-less unit to no namespace and ignores the default xmlns" do
      node = jia(run_document_one)
      bare = node.evidence.find { |evidence| evidence.qname == "unit" }
      expect(bare.namespace_uri).to be_nil
      expect(bare.identity).to eq([nil, "unit"])
      expect(node.namespace_bindings[""]).to eq("urn:default")
    end

    it "resolves the own-node q rebinding to urn:new on 乙 while p stays urn:old" do
      node = yi(run_document_one)
      by_qname = node.evidence.to_h { |evidence| [evidence.qname, evidence] }

      expect(node.namespace_bindings["p"]).to eq("urn:old")
      expect(node.namespace_bindings["q"]).to eq("urn:new")
      expect(by_qname["p:unit"].identity).to eq(["urn:old", "unit"])
      expect(by_qname["q:unit"].identity).to eq(["urn:new", "unit"])
    end

    it "is independently confirmed by the ordinary REXML reader on a readable prefix document" do
      doc2 = {
        "note" => { "row" => { "@legacy:unit" => "K" } },
        :attributes! => { "note" => { "xmlns:legacy" => "urn:old" } }
      }
      xml = Gyoku.xml(doc2)
      parsed = REXML::Document.new(xml)
      attr = parsed.elements["//row"].attributes.each_attribute
                   .find { |attribute| attribute.prefix == "legacy" }
      expect(attr.namespace).to eq("urn:old")
      expect(attr.local_name).to eq("unit")
      expect(attr.value).to eq("K")

      result = Gyoku::Intake.run(doc2, contract_old, version: "supplier-b")
      node = result.manifest.node("/note[1]/row[1]")
      expect(node.field("temperature_scale").value).to eq("K")
    end

    it "documents that strict REXML rejects the deliberate expanded-name collision" do
      collision = '<a xmlns:p="urn:old" xmlns:q="urn:old"><l p:unit="K" q:unit="C"/></a>'
      expect { REXML::Document.new(collision) }.to raise_error(REXML::ParseException)
    end
  end

  describe ":attributes! versus @ override with preserved evidence" do
    it "lets the @ q:unit=C override the :attributes! p:unit=K after identity resolution on 甲" do
      result = run_document_one
      node = jia(result)
      field = node.field("temperature_scale")

      expect(field.status).to eq(:published)
      expect(field.value).to eq("C")
      expect(field.resolution).to eq(:layer_precedence)

      override = node.overrides.first
      expect(override[:identity]).to eq(["urn:old", "unit"])
      expect(override[:winner_qname]).to eq("q:unit")
      expect(override[:winner_value]).to eq("C")
      expect(override[:loser_qname]).to eq("p:unit")
      expect(override[:loser_value]).to eq("K")

      evidence = node.evidence
      k = evidence.find { |item| item.qname == "p:unit" }
      c = evidence.find { |item| item.qname == "q:unit" }
      expect(k.raw_value).to eq("K")
      expect(k.layer).to eq(:attributes_bang)
      expect(k.resolution).to eq(:overridden_by_layer)
      expect(k.overridden_by).to eq(c.id)
      expect(c.layer).to eq(:at)
      expect(c.raw_value).to eq("C")
      expect(field.evidence_ids).to eq([c.id])
    end

    it "keeps both physical attributes on 乙 and maps them to the two new columns" do
      node = yi(run_document_one)
      expect(node.field("temperature_scale").value).to eq("K")
      expect(node.field("temperature_scale").evidence_ids).to eq(
        [node.evidence.find { |e| e.qname == "p:unit" }.id]
      )
      expect(node.field("temperature_scale_rebased").value).to eq("C")
      expect(node.field("temperature_scale_rebased").evidence_ids).to eq(
        [node.evidence.find { |e| e.qname == "q:unit" }.id]
      )
      expect(node.overrides).to be_empty
    end

    it "retains a same-qname :attributes! original that Gyoku suppressed before serialization" do
      document = {
        "subtitle" => { "@lang" => "en", :content! => "Hi" },
        :attributes! => { "subtitle" => { "lang" => "jp" } }
      }
      contract = Gyoku::Intake::Contract.new(
        version: "lang",
        columns: [Gyoku::Intake::Column.new(field: "language", namespace_uri: nil, local_name: "lang")]
      )
      result = Gyoku::Intake.run(document, contract, version: "supplier-d")
      node = result.manifest.node("/subtitle[1]")

      expect(result.xml).to eq('<subtitle lang="en">Hi</subtitle>')
      winner = node.evidence.find { |e| e.kind == :attribute && e.qname == "lang" }
      loser = node.evidence.find { |e| e.kind == :suppressed_attribute }
      expect(winner.raw_value).to eq("en")
      expect(winner.layer).to eq(:at)
      expect(loser.raw_value).to eq("jp")
      expect(loser.emitted).to be(false)
      expect(loser.layer).to eq(:attributes_bang)
      expect(loser.overridden_by).to eq(winner.id)
      expect(node.field("language").value).to eq("en")
    end
  end

  describe "field mapping and type permission" do
    it "maps 甲 only to the old temperature column and leaves the new column absent" do
      result = run_document_one
      node = jia(result)
      expect(node.field("temperature_scale").status).to eq(:published)
      expect(node.field("temperature_scale_rebased").status).to eq(:not_present)
      expect(result.records).to include(
        a_hash_including("path" => "/shipment[1]/line[1]", "temperature_scale" => "C")
      )
    end

    it "admits enum values against the declared allowed set" do
      contract = Gyoku::Intake::Contract.new(
        version: "enum",
        columns: [Gyoku::Intake::Column.new(
          field: "scale", namespace_uri: "urn:old", local_name: "unit",
          type: :enum, values: %w[K C]
        )]
      )
      document = { "r" => { "n" => { "@p:unit" => "F" } },
                   :attributes! => { "r" => { "xmlns:p" => "urn:old" } } }
      result = Gyoku::Intake.run(document, contract, version: "s")
      field = result.manifest.node("/r[1]/n[1]").field("scale")
      expect(field.status).to eq(:invalid)
      expect(field.reason).to eq(:type_mismatch)
      expect(result.records).to be_empty
    end

    it "coerces integer and boolean columns and rejects non-numeric values" do
      contract = Gyoku::Intake::Contract.new(
        version: "types",
        columns: [
          Gyoku::Intake::Column.new(field: "count", namespace_uri: "urn:t", local_name: "n", type: :integer),
          Gyoku::Intake::Column.new(field: "active", namespace_uri: "urn:t", local_name: "a", type: :boolean)
        ]
      )
      good = { "r" => { "n" => { "@p:n" => "42", "@p:a" => "true" } },
               :attributes! => { "r" => { "xmlns:p" => "urn:t" } } }
      result = Gyoku::Intake.run(good, contract, version: "s")
      node = result.manifest.node("/r[1]/n[1]")
      expect(node.field("count").value).to eq(42)
      expect(node.field("active").value).to eq(true)

      bad = { "r" => { "n" => { "@p:n" => "many" } },
              :attributes! => { "r" => { "xmlns:p" => "urn:t" } } }
      bad_result = Gyoku::Intake.run(bad, contract, version: "s")
      expect(bad_result.manifest.node("/r[1]/n[1]").field("count").status).to eq(:invalid)
    end

    it "accepts plain Hash/JSON-style contracts" do
      hash_contract = {
        "version" => "json-contract",
        "columns" => [
          { "field" => "temperature_scale", "namespace_uri" => "urn:old", "local_name" => "unit" }
        ]
      }
      result = Gyoku::Intake.run(document_one, hash_contract, version: "supplier-a")
      expect(jia(result).field("temperature_scale").value).to eq("C")
    end
  end

  describe "prefix-literal variation across upstream documents" do
    it "continues to the same canonical field when prefixes change but the URI is identical" do
      swapped = {
        "advice" => {
          "item" => [{ "@sys2:unit" => "C" }],
          :attributes! => { "item" => { "sys1:unit" => "K" } }
        },
        :attributes! => { "advice" => { "xmlns:sys1" => "urn:old", "xmlns:sys2" => "urn:old" } }
      }
      result = Gyoku::Intake.run(swapped, contract_old, version: "supplier-b")
      node = result.manifest.node("/advice[1]/item[1]")
      expect(node.field("temperature_scale").value).to eq("C")
      expect(node.overrides.first[:loser_qname]).to eq("sys1:unit")
      expect(node.overrides.first[:winner_qname]).to eq("sys2:unit")
      expect(node.evidence.find { |e| e.qname == "sys1:unit" }.identity).to eq(["urn:old", "unit"])
      expect(node.evidence.find { |e| e.qname == "sys2:unit" }.identity).to eq(["urn:old", "unit"])
    end
  end

  describe "conflicting attributes mapped to one public column" do
    let(:merged_contract) do
      Gyoku::Intake::Contract.new(
        version: "contract-merged",
        columns: [
          Gyoku::Intake::Column.new(field: "temperature_unit", namespace_uri: "urn:old", local_name: "unit"),
          Gyoku::Intake::Column.new(field: "temperature_unit", namespace_uri: "urn:new", local_name: "unit")
        ]
      )
    end

    it "parks the column as pending on 乙 instead of publishing in traversal order" do
      result = Gyoku::Intake.run(document_one, merged_contract, version: "supplier-a")
      yi_node = yi(result)
      field = yi_node.field("temperature_unit")

      expect(field.status).to eq(:pending)
      expect(field.reason).to eq(:conflicting_mapped_attributes)
      expect(field.value).to be_nil
      expect(field.candidates.map { |c| c[:raw_value] }).to contain_exactly("K", "C")
      expect(field.candidates.map { |c| c[:identity] }).to contain_exactly(
        ["urn:old", "unit"], ["urn:new", "unit"]
      )
      expect(yi_node.pending_fields).to eq(["temperature_unit"])
      expect(result.records.map { |row| row["path"] }).to eq(["/shipment[1]/line[1]"])
      expect(jia(result).field("temperature_unit").value).to eq("C")
    end

    it "publishes the explicitly approved candidate" do
      selections = {
        "/shipment[1]/line[2]" => { "temperature_unit" => "q:unit" }
      }
      result = Gyoku::Intake.run(document_one, merged_contract, version: "supplier-a", selections: selections)
      field = yi(result).field("temperature_unit")
      expect(field.status).to eq(:published)
      expect(field.value).to eq("C")
      expect(field.resolution).to eq(:approved_selection)
    end
  end

  describe "same source identity repeated without approval" do
    let(:duplicate_document) do
      {
        "bill" => {
          "reading" => [{}],
          :attributes! => { "reading" => { "p:unit" => "K", "q:unit" => "D" } }
        },
        :attributes! => { "bill" => { "xmlns:p" => "urn:old", "xmlns:q" => "urn:old" } }
      }
    end
    let(:single_identity_contract) do
      Gyoku::Intake::Contract.new(
        version: "c",
        columns: [Gyoku::Intake::Column.new(field: "scale", namespace_uri: "urn:old", local_name: "unit")]
      )
    end

    it "returns (rejects) the node and keeps every occurrence as evidence" do
      result = Gyoku::Intake.run(duplicate_document, single_identity_contract, version: "supplier-c")
      node = result.manifest.node("/bill[1]/reading[1]")
      expect(node.status).to eq(:rejected)
      expect(node.reason).to eq(:duplicate_identity_without_approval)
      expect(node.evidence.map(&:qname)).to contain_exactly("p:unit", "q:unit")
      expect(result.records).to be_empty
    end

    it "accepts the node when an approved selection names the winner" do
      selections = { "/bill[1]/reading[1]" => { ["urn:old", "unit"] => "q:unit" } }
      result = Gyoku::Intake.run(
        duplicate_document, single_identity_contract, version: "supplier-c", selections: selections
      )
      node = result.manifest.node("/bill[1]/reading[1]")
      expect(node.status).to eq(:accepted)
      expect(node.field("scale").value).to eq("D")
      override = node.overrides.first
      expect(override[:resolution]).to eq(:approved_selection)
      expect(override[:winner_value]).to eq("D")
      expect(override[:loser_value]).to eq("K")
    end
  end

  describe "manifest queryability and serialization" do
    it "queries nodes by path, trailing label and node id" do
      result = run_document_one
      expect(result.manifest.node("/shipment[1]/line[1]").element).to eq("line")
      expect(result.manifest.node("line[2]").path).to eq("/shipment[1]/line[2]")
      expect(result.manifest.node("supplier-a/shipment[1]/line[1]")).to eq(jia(result))
    end

    it "builds a batch across the two upstream versions queryable by version and node" do
      doc_b = {
        "note" => { "row" => { "@legacy:unit" => "K" } },
        :attributes! => { "note" => { "xmlns:legacy" => "urn:old" } }
      }
      batch = Gyoku::Intake.batch([
        { hash: document_one, contract: [contract_old, contract_new], version: "supplier-a" },
        { hash: doc_b, contract: contract_old, version: "supplier-b" }
      ])

      expect(batch.by_version("supplier-a").map(&:path)).to include(
        "/shipment[1]/line[1]", "/shipment[1]/line[2]"
      )
      expect(batch.by_version("supplier-b").map(&:path)).to eq(["/note[1]", "/note[1]/row[1]"])
      expect(batch.node("supplier-b/note[1]/row[1]").field("temperature_scale").value).to eq("K")
      expect(batch.records.size).to eq(3)

      parsed = JSON.parse(batch.to_json)
      expect(parsed["documents"].size).to eq(2)
      first_manifest = parsed["documents"].first
      expect(first_manifest["source_version"]).to eq("supplier-a")
      expect(first_manifest["node_count"]).to eq(3)
    end

    it "serializes evidence identities and pending candidates as plain JSON data" do
      merged = Gyoku::Intake::Contract.new(
        version: "m",
        columns: [
          Gyoku::Intake::Column.new(field: "u", namespace_uri: "urn:old", local_name: "unit"),
          Gyoku::Intake::Column.new(field: "u", namespace_uri: "urn:new", local_name: "unit")
        ]
      )
      json = JSON.parse(Gyoku::Intake.run(document_one, merged, version: "a").manifest.to_json)
      yi_json = json["nodes"].find { |node| node["path"] == "/shipment[1]/line[2]" }
      pending = yi_json["fields"].find { |field| field["name"] == "u" }
      expect(pending["status"]).to eq("pending")
      expect(pending["candidates"].map { |c| c["raw_value"] }).to eq(%w[K C])
      evidence = yi_json["evidence"].find { |e| e["qname"] == "q:unit" }
      expect(evidence["identity"]).to eq(["urn:new", "unit"])
    end
  end
end
