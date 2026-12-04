require "json"
require "fileutils"

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__))
require "gyoku"

# Builds the exact legacy Ruby documents from the GSB1109 scenario, runs the
# optional contract-aware intake and writes the Gyoku XML deliveries plus the
# queryable intake manifests under intake/out/.
module IntakeDelivery
  module_function

  INTAKE_DIR = __dir__
  OUT_DIR = File.join(INTAKE_DIR, "out")
  CONTRACTS_PATH = File.join(INTAKE_DIR, "contracts.json")

  def contracts_data
    @contracts_data ||= JSON.parse(File.read(CONTRACTS_PATH))
  end

  def contract_v1
    @contract_v1 ||= Gyoku::Intake::Contract.from_h(contracts_data["contracts"][0])
  end

  def contract_v2
    @contract_v2 ||= Gyoku::Intake::Contract.from_h(contracts_data["contracts"][1])
  end

  def merged_contract
    @merged_contract ||= Gyoku::Intake::Contract.from_h(contracts_data["merged_contract"])
  end

  def duplicate_contract
    @duplicate_contract ||= Gyoku::Intake::Contract.from_h(contracts_data["duplicate_contract"])
  end

  # The very same Ruby hash object is reused for both array items. Each item
  # carries the :attributes!-sourced p:unit=K (per-index) and the explicit
  # @q:unit=C plus a prefix-less unit that must stay in no namespace.
  def shared_unit_hash
    @shared_unit_hash ||= { "@q:unit" => "C", "@unit" => "bare" }
  end

  # Document one: the parent element binds p and q to urn:old; item 甲 inherits
  # that binding; item 乙 rebinds q to urn:new on its own node.
  def document_one
    @document_one ||= begin
      item = shared_unit_hash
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

  # Second upstream document: different prefix literals (legacy) but the same
  # namespace URI urn:old, so the attribute lands in the same canonical field.
  # This document is also ordinary-XML-reader clean (no expanded-name collision).
  def document_two_prefix
    {
      "advice" => {
        "item" => { "@legacy:unit" => "K", "@unit" => "bare-two" }
      },
      :attributes! => {
        "advice" => { "xmlns:legacy" => "urn:old" }
      }
    }
  end

  # Same source/identity repeated at one node with equal layer rank and no
  # approved selection: the node must be returned (rejected).
  def document_duplicate
    {
      "bill" => {
        "reading" => [{}],
        :attributes! => { "reading" => { "p:unit" => "K", "q:unit" => "D" } }
      },
      :attributes! => { "bill" => { "xmlns:p" => "urn:old", "xmlns:q" => "urn:old" } }
    }
  end

  def duplicate_approval_selections
    { "/bill[1]/reading[1]" => { ["urn:old", "unit"] => "q:unit" } }
  end

  # Runs every delivery and writes all artifacts. Returns the named results so
  # the independent verifier can assert on the same in-memory objects.
  def generate!
    FileUtils.mkdir_p(OUT_DIR)

    r1 = Gyoku::Intake.run(
      document_one, [contract_v1, contract_v2], version: "supplier-legacy-alpha"
    )
    r2 = Gyoku::Intake.run(
      document_two_prefix, contract_v1, version: "supplier-legacy-beta"
    )
    r3 = Gyoku::Intake.run(
      document_one, merged_contract, version: "supplier-legacy-alpha"
    )
    r4 = Gyoku::Intake.run(
      document_duplicate, duplicate_contract, version: "supplier-legacy-gamma"
    )
    r5 = Gyoku::Intake.run(
      document_duplicate, duplicate_contract, version: "supplier-legacy-gamma",
      selections: duplicate_approval_selections
    )

    batch = Gyoku::Intake::Batch.new([r1, r2])

    write_file("doc_one.xml", r1.xml)
    write_file("doc_two_prefix.xml", r2.xml)
    write_file("doc_conflict.xml", r3.xml)
    write_file("doc_duplicate.xml", r4.xml)

    write_json("manifest.json", batch.to_h)
    write_json("manifest_document-one.json", r1.manifest.to_h)
    write_json("manifest_document-two.json", r2.manifest.to_h)
    write_json("manifest_conflict.json", r3.manifest.to_h)
    write_json("manifest_duplicate_rejected.json", r4.manifest.to_h)
    write_json("manifest_duplicate_approved.json", r5.manifest.to_h)

    {
      batch: batch,
      document_one_result: r1,
      document_two_result: r2,
      conflict_result: r3,
      duplicate_rejected_result: r4,
      duplicate_approved_result: r5
    }
  end

  def write_file(name, content)
    File.write(File.join(OUT_DIR, name), content)
    File.join(OUT_DIR, name)
  end

  def write_json(name, data)
    path = File.join(OUT_DIR, name)
    File.write(path, JSON.pretty_generate(data))
    path
  end
end
