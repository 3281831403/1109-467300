require "gyoku/version"
require "gyoku/hash"
require "gyoku/intake"

module Gyoku
  # Converts a given Hash +key+ with +options+ into an XML tag.
  def self.xml_tag(key, options = {})
    XMLKey.create(key, options)
  end

  # Translates a given +hash+ with +options+ to XML.
  def self.xml(hash, options = {})
    Hash.to_xml hash.dup, options
  end

  # Optional contract-aware intake/export. Generates the exact Gyoku XML for
  # the legacy Ruby document and returns a Gyoku::Intake::Result carrying the
  # queryable intake manifest (resolved canonical fields, pending columns,
  # rejection decisions and per-occurrence evidence).
  #
  #   result = Gyoku.intake(document, contract, version: "supplier-a")
  #   result.xml        # the actual XML Gyoku emitted
  #   result.manifest  # nodes/fields/evidence queryable by node and version
  def self.intake(hash, contracts, options = {})
    Gyoku::Intake.run(
      hash,
      contracts,
      version: options[:version] || options[:source],
      xml_options: options[:xml_options] || options[:gyoku_options] || {},
      selections: options[:selections]
    )
  end

  # Aliases for the optional intake entry point.
  def self.ingest(hash, contracts, options = {})
    intake(hash, contracts, options)
  end

  def self.export_intake(hash, contracts, options = {})
    intake(hash, contracts, options)
  end
end
