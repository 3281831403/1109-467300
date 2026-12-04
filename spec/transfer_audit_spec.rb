require "spec_helper"

RSpec.describe MARC::TransferAudit do
  # Opening state shared by the headline scenarios:
  # jia and yi both start at the east library, both carry barcode K
  # (one barcode stuck on two physical copies), but have distinct
  # original copy numbers and distinct original field provenances.
  def build_audit(jia_number: "K-1", yi_number: "K-2")
    MARC::TransferAudit.new
      .add_copy("jia", origin_library: "east",
        origin_copy_number: jia_number, barcodes: ["K"], origins: ["L1"])
      .add_copy("yi", origin_library: "east",
        origin_copy_number: yi_number, barcodes: ["K"], origins: ["L2"])
  end

  def move_sequence(result)
    result.trajectories.map { |trajectory| trajectory.moves.map(&:copy_id) }
  end

  it "reconstructs a unique trajectory and flags the re-numbered link" do
    audit = build_audit
    audit.add_event(1, from: "east", to: "west", barcode: "K",
      allowed_origins: ["L1", "L2"])
    audit.add_event(2, from: "east", to: "north", barcode: "K",
      copy_number: "K-1")
    audit.add_event(3, from: "west", to: "east", links: ["L1"])

    result = audit.solve

    expect(result).to be_confirmed
    expect(result.trajectories.size).to eq(1)
    moves = result.trajectories.first.moves
    expect(moves.map(&:copy_id)).to eq(["yi", "jia", "yi"])
    expect(moves.map { |move| [move.from, move.to] }).to eq(
      [["east", "west"], ["east", "north"], ["west", "east"]]
    )
    # The third slip carries jia's old link number, but the physical copy
    # moving west->east is yi: the link was re-issued at another library.
    expect(moves.last.renumbered_links).to eq(["L1"])
    expect(result.final_locations).to eq(
      "jia" => "north", "yi" => "east"
    )
    expect(result.orphan_links).to be_empty
  end

  it "lets the next transfer immediately move the copy just received" do
    audit = MARC::TransferAudit.new
      .add_copy("jia", origin_library: "east", origins: ["L1"])
    audit.add_event(1, from: "east", to: "west", allowed_origins: ["L1"])
    audit.add_event(2, from: "west", to: "north", allowed_origins: ["L1"])

    result = audit.solve

    expect(result).to be_confirmed
    expect(result.trajectories.first.moves.map(&:copy_id)).to eq(%w[jia jia])
    expect(result.final_locations).to eq("jia" => "north")
  end

  it "keeps two full trajectories open when only a partial number is known" do
    # Event 2 now names only "K", the shared prefix of K-1 and K-2,
    # instead of jia's full original copy number.
    audit = build_audit
    audit.add_event(1, from: "east", to: "west", barcode: "K",
      allowed_origins: ["L1", "L2"])
    audit.add_event(2, from: "east", to: "north", barcode: "K",
      copy_number: "K", partial: true)
    audit.add_event(3, from: "west", to: "east", links: ["L1"])

    result = audit.solve

    expect(result).to be_ambiguous
    expect(result.trajectories.size).to eq(2)
    expect(move_sequence(result)).to contain_exactly(
      %w[yi jia yi], %w[jia yi jia]
    )

    # Both explanations end with one copy east and one north, yet the
    # identities are swapped; equal final headcount must not fix identity.
    finals = result.trajectories.map do |trajectory|
      trajectory.final_locations(result.copies)
    end
    expect(finals.map { |locations| locations.values.sort }).to all(
      eq(%w[east north])
    )
    expect(finals.uniq.size).to eq(2)
    expect(result.trajectories.first).to respond_to(:copy_trace)
  end

  it "reports the interlocking original transfers when nothing solves" do
    audit = MARC::TransferAudit.new
      .add_copy("jia", origin_library: "east",
        origin_copy_number: "J1", barcodes: ["BJ"], origins: ["LA"])
      .add_copy("yi", origin_library: "east",
        origin_copy_number: "Y1", barcodes: ["BY"], origins: ["LB"])
    audit.add_event(1, from: "east", to: "west", allowed_origins: ["LA"])
    audit.add_event(2, from: "east", to: "north", copy_number: "J1")

    result = audit.solve

    expect(result).to be_unsolvable
    expect(result.trajectories).to be_empty
    conflict = result.conflicts.find { |entry| entry.event_seq == 2 }
    expect(conflict).not_to be_nil
    expect(conflict.blocked_by).to eq([1])
    expect(conflict.reasons.join).to include("yi")
    expect(conflict.reasons.join).to include("J1")
  end

  it "names every blocking reason when no copy matches the barcode" do
    audit = MARC::TransferAudit.new
      .add_copy("jia", origin_library: "east", barcodes: ["BJ"])
    audit.add_event(1, from: "east", to: "west", barcode: "ZZ")

    result = audit.solve

    expect(result).to be_unsolvable
    expect(result.conflicts.map(&:event_seq)).to eq([1])
    expect(result.conflicts.first.reasons.join).to include("ZZ")
  end

  it "treats a foreign-only link number as an orphan, never as a new copy" do
    audit = build_audit
    audit.add_event(1, from: "east", to: "west", barcode: "K",
      allowed_origins: ["L1", "L2"])
    audit.add_event(2, from: "east", to: "north", copy_number: "K-1")
    audit.add_event(3, from: "west", to: "east", links: ["L1"])
    audit.add_event(4, from: "north", to: "west", links: ["L9"])

    result = audit.solve

    expect(result).to be_confirmed
    expect(result.copies.size).to eq(2)
    ids = result.copies.keys
    result.trajectories.first.moves.each do |move|
      expect(ids).to include(move.copy_id)
    end
    orphan = result.orphan_links.find { |entry| entry.link == "L9" }
    expect(orphan).not_to be_nil
    expect(orphan.libraries).to eq(%w[north west])
  end

  it "excludes a copy when the partial number is not its prefix" do
    audit = MARC::TransferAudit.new
      .add_copy("jia", origin_library: "east", origin_copy_number: "K-1")
    audit.add_event(1, from: "east", to: "west",
      copy_number: "X", partial: true)

    result = audit.solve

    expect(result).to be_unsolvable
    expect(result.conflicts.first.reasons.join).to include("copy number")
  end

  it "does not exclude a copy whose provenance was never recorded" do
    audit = MARC::TransferAudit.new
      .add_copy("jia", origin_library: "east")
    audit.add_event(1, from: "east", to: "west", allowed_origins: ["L9"])

    expect(audit.solve).to be_confirmed
  end

  def holding_record(library, link, copy_number: nil, barcode: nil)
    record = MARC::Record.new
    record.append(MARC::DataField.new("852", " ", " ",
      ["a", library], ["8", link]))
    subfields = []
    subfields << ["a", copy_number] if copy_number
    subfields << ["p", barcode] if barcode
    subfields << ["8", link]
    record.append(MARC::DataField.new("876", " ", " ", *subfields))
    record
  end

  it "audits a batch of MARC records through from_marc" do
    records = [
      holding_record("east", "L1", copy_number: "K-1", barcode: "K"),
      holding_record("east", "L2", copy_number: "K-2", barcode: "K"),
      MARC::Record.new.tap do |record|
        record.append(MARC::DataField.new("852", " ", " ", ["a", "west"]))
        record.append(MARC::DataField.new("876", " ", " ", ["p", "K"]))
      end,
      holding_record("north", "L3", copy_number: "K-1", barcode: "K"),
      holding_record("east", "L1")
    ]

    audit = MARC::TransferAudit.from_marc(records, opening_count: 2,
      from_by_index: {0 => "east", 1 => "east", 2 => "west"},
      origins_by_index: {0 => %w[L1 L2]})
    result = audit.solve

    expect(result).to be_confirmed
    expect(result.trajectories.first.moves.map(&:copy_id)).to eq(
      %w[copy-2 copy-1 copy-2]
    )
    expect(result.trajectories.first.moves.last.renumbered_links).to eq(["L1"])
  end

  it "stays ambiguous through from_marc with a flagged partial number" do
    records = [
      holding_record("east", "L1", copy_number: "K-1", barcode: "K"),
      holding_record("east", "L2", copy_number: "K-2", barcode: "K"),
      MARC::Record.new.tap do |record|
        record.append(MARC::DataField.new("852", " ", " ", ["a", "west"]))
        record.append(MARC::DataField.new("876", " ", " ", ["p", "K"]))
      end,
      holding_record("north", "L3", copy_number: "K", barcode: "K"),
      holding_record("east", "L1")
    ]

    audit = MARC::TransferAudit.from_marc(records, opening_count: 2,
      from_by_index: {0 => "east", 1 => "east", 2 => "west"},
      origins_by_index: {0 => %w[L1 L2]},
      partial_by_index: {1 => true})

    expect(audit.solve).to be_ambiguous
  end
end
