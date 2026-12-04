# frozen_string_literal: true

# Generates the realistic monitoring batch pack under data/reconciliation.
#
# The pack contains ~170 original occurrences across eight named graphs and six
# ingestion segments. The v2 delta changes only eight original numbers
# (one revocation inside the dual-source graph, one make-up submission in a
# new graph, one publication type revision, two ordinary revocations, one
# ordinary type revision and two new readings), exercising the incremental
# new-version path without rescanning every graph.
#
# Run:
#   BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby examples/reconciliation/generate_fixture.rb

require "fileutils"
require "json"

ROOT = File.expand_path("../../data/reconciliation", __dir__)
GRAPHS_DIR = File.join(ROOT, "graphs")
DELTA_GRAPHS_DIR = File.join(ROOT, "delta_graphs")
FileUtils.mkdir_p(GRAPHS_DIR)
FileUtils.mkdir_p(DELTA_GRAPHS_DIR)

XSD = "http://www.w3.org/2001/XMLSchema"
PREDICATE = "http://monitor.example/vocab/reading"
DAY = "2026-12-05"

G_OLD = "http://monitor.example/graph/#{DAY}/raw-shift"
G_NEW = "http://monitor.example/graph/#{DAY}/corrected-shift"
G_PREC = "http://monitor.example/graph/#{DAY}/precision-boundary"
G_PROD = "http://monitor.example/graph/#{DAY}/production-main"
G_QUAR = "http://monitor.example/graph/#{DAY}/calibration-quarantine"
SITE_GRAPHS = (1..6).map { |i| "http://monitor.example/graph/#{DAY}/site-%02d" % i }

records = []
quad_lines = Hash.new { |hash, graph| hash[graph] = [] }
seq_counter = 0

def add_record(records, seq_counter, id:, source:, graph:, subject:, lexical:, datatype:,
                segment:, shift: "2026-12-05-day", batch: "batch-20261205-initial",
                at: "2026-12-05T08:00:00+08:00", makeup_of: nil)
  seq_counter += 1
  record = {
    "occurrence_id" => id,
    "source" => source,
    "graph" => graph,
    "subject" => subject,
    "predicate" => PREDICATE,
    "term" => { "lexical" => lexical, "datatype" => datatype },
    "shift" => shift,
    "segment" => segment,
    "batch_id" => batch,
    "seq" => seq_counter,
    "submitted_at" => at
  }
  record["makeup_of"] = makeup_of if makeup_of
  records << record
  quad = "<#{subject}> <#{PREDICATE}> \"#{lexical}\"^^<#{datatype}> <#{graph}> ."
  [seq_counter, quad]
end

# --- Narrative track 1: dual sources, identical statement in one graph ----
seq_counter, quad = add_record(
  records, seq_counter, id: "O-2001", source: "site-alpha", graph: G_OLD,
  subject: "http://monitor.example/meter/dual/01", lexical: "1200",
  datatype: "#{XSD}#integer", segment: "seg-02",
  at: "2026-12-05T08:05:10+08:00"
)
quad_lines[G_OLD] << quad
seq_counter, quad = add_record(
  records, seq_counter, id: "O-2002", source: "site-beta", graph: G_OLD,
  subject: "http://monitor.example/meter/dual/01", lexical: "1200",
  datatype: "#{XSD}#integer", segment: "seg-02",
  at: "2026-12-05T08:05:42+08:00"
)
# Same statement as O-2001: the repository stores one quad, so do not append
# a second physical line for O-2002.

# --- Narrative track 2: exact precision boundary trio + signed zero ----------
[
  ["O-1001", "site-prec-a", "http://monitor.example/meter/prec/01", "9007199254740992", "#{XSD}#integer"],
  ["O-1002", "site-prec-b", "http://monitor.example/meter/prec/02", "9007199254740993", "#{XSD}#decimal"],
  ["O-1003", "site-prec-c", "http://monitor.example/meter/prec/03", "9007199254740993", "#{XSD}#double"],
  ["O-1004", "site-prec-d", "http://monitor.example/meter/prec/04", "-0.0", "#{XSD}#double"],
  ["O-1005", "site-prec-e", "http://monitor.example/meter/prec/05", "0", "#{XSD}#integer"]
].each do |id, source, subject, lexical, datatype|
  seq_counter, quad = add_record(
    records, seq_counter, id: id, source: source, graph: G_PREC, subject: subject,
    lexical: lexical, datatype: datatype, segment: "seg-01",
    at: "2026-12-05T07:50:00+08:00"
  )
  quad_lines[G_PREC] << quad
end

# --- Narrative track 3: same original number revises type at publication ----
seq_counter, quad = add_record(
  records, seq_counter, id: "O-4001", source: "site-01", graph: G_PROD,
  subject: "http://monitor.example/meter/prod/09", lexical: "9007199254740993",
  datatype: "#{XSD}#decimal", segment: "seg-03",
  at: "2026-12-05T09:10:00+08:00"
)
quad_lines[G_PROD] << quad
seq_counter, quad = add_record(
  records, seq_counter, id: "O-4002", source: "site-02", graph: G_PROD,
  subject: "http://monitor.example/meter/prod/02", lexical: "9007199254740992",
  datatype: "#{XSD}#integer", segment: "seg-03",
  at: "2026-12-05T09:11:00+08:00"
)
quad_lines[G_PROD] << quad
seq_counter, quad = add_record(
  records, seq_counter, id: "O-4003", source: "site-03", graph: G_PROD,
  subject: "http://monitor.example/meter/prod/03", lexical: "9007199254740993",
  datatype: "#{XSD}#decimal", segment: "seg-03",
  at: "2026-12-05T09:12:00+08:00"
)
quad_lines[G_PROD] << quad

# --- Excluded graph group: calibration/quarantine evidence ------------------
seq_counter, quad = add_record(
  records, seq_counter, id: "O-5001", source: "calib-rig", graph: G_QUAR,
  subject: "http://monitor.example/meter/cal/01", lexical: "0.1",
  datatype: "#{XSD}#double", segment: "seg-06",
  at: "2026-12-05T06:00:00+08:00"
)
quad_lines[G_QUAR] << quad
seq_counter, quad = add_record(
  records, seq_counter, id: "O-5002", source: "calib-rig", graph: G_QUAR,
  subject: "http://monitor.example/meter/cal/02", lexical: "calibration-ok",
  datatype: "#{XSD}#string", segment: "seg-06",
  at: "2026-12-05T06:01:00+08:00"
)
quad_lines[G_QUAR] << quad

# --- Ordinary realistic site readings ---------------------------------------
# Deterministic pseudo-random stream so the pack is reproducible.
seed = 59473
rand_value = -> { seed = (seed * 110_351_524_525 + 12_345) & 0x7fffffff; seed / 0x7fffffff.to_f }

ordinary_ids = []
SITE_GRAPHS.each_with_index do |graph, site_index|
  segment = "seg-%02d" % (site_index + 1)
  26.times do |offset|
    id = "O-%04d" % (6001 + ordinary_ids.size)
    ordinary_ids << id
    meter = "site-%02d/meter-%03d" % [site_index + 1, offset + 1]
    subject = "http://monitor.example/meter/#{meter}"
    family = (offset + site_index) % 4
    lexical, datatype =
      case family
      when 0 then [(1000 + (rand_value.call * 9000).to_i).to_s, "#{XSD}#integer"]
      when 1 then [format("%.2f", 10 + rand_value.call * 990), "#{XSD}#decimal"]
      when 2 then [format("%.4f", 0.5 + rand_value.call * 49.5), "#{XSD}#double"]
      else [(rand_value.call * 1000).round(1).to_s, "#{XSD}#double"]
      end
    seq_counter, quad = add_record(
      records, seq_counter, id: id, source: "site-%02d" % (site_index + 1), graph: graph,
      subject: subject, lexical: lexical, datatype: datatype, segment: segment,
      at: "2026-12-05T%02d:%02d:00+08:00" % [7 + (offset % 12), (offset * 7) % 60]
    )
    quad_lines[graph] << quad
  end
end

# Cross-segment identical exact values to exercise segment roll-up merging.
cross_segment = [
  ["O-7101", "site-01", SITE_GRAPHS[0], "http://monitor.example/meter/cross/01", "2026.125", "#{XSD}#decimal", "seg-01"],
  ["O-7102", "site-04", SITE_GRAPHS[3], "http://monitor.example/meter/cross/01", "2026.125", "#{XSD}#double", "seg-04"],
  ["O-7103", "site-02", SITE_GRAPHS[1], "http://monitor.example/meter/cross/02", "0", "#{XSD}#integer", "seg-02"],
  ["O-7104", "site-05", SITE_GRAPHS[4], "http://monitor.example/meter/cross/02", "-0.0", "#{XSD}#double", "seg-05"]
]
cross_segment.each do |id, source, graph, subject, lexical, datatype, segment|
  seq_counter, quad = add_record(
    records, seq_counter, id: id, source: source, graph: graph, subject: subject,
    lexical: lexical, datatype: datatype, segment: segment,
    at: "2026-12-05T10:00:00+08:00"
  )
  quad_lines[graph] << quad
end

# --- Write occurrences.jsonl -------------------------------------------------
File.write(File.join(ROOT, "occurrences.jsonl"),
            records.map { |record| JSON.generate(record) }.join("\n") + "\n")

# --- Write graph N-Quads files -----------------------------------------------
file_names = {
  G_OLD => "01-raw-shift.nq",
  G_PREC => "02-precision-boundary.nq",
  G_PROD => "03-production-main.nq",
  G_QUAR => "04-calibration-quarantine.nq"
}
SITE_GRAPHS.each_with_index { |graph, index| file_names[graph] = "%02d-site-%02d.nq" % [index + 5, index + 1] }

quad_lines.each do |graph, lines|
  File.write(File.join(GRAPHS_DIR, file_names[graph]), lines.join("\n") + "\n")
end

# --- Graph group configuration ----------------------------------------------
group_config = {
  "description" => "Graph groups for the 2026-12-05 monitoring billing reconciliation",
  "groups" => [
    { "name" => "gg-raw", "classification" => "included", "description" => "原始当班图组：双来源同图相同语句",
      "graphs" => [G_OLD] },
    { "name" => "gg-corrected", "classification" => "included", "description" => "新图补交图组（v2 起有证据）",
      "graphs" => [G_NEW] },
    { "name" => "gg-precision", "classification" => "included", "description" => "精确值边界图组",
      "graphs" => [G_PREC] },
    { "name" => "gg-production", "classification" => "included", "description" => "生产读数主图组",
      "graphs" => [G_PROD] },
    { "name" => "gg-sites", "classification" => "included", "description" => "六个站点常规图组",
      "graphs" => SITE_GRAPHS },
    { "name" => "gg-quarantine", "classification" => "excluded", "description" => "校准/隔离图组，只对账不出账",
      "graphs" => [G_QUAR] }
  ]
}
File.write(File.join(ROOT, "graph_groups.json"), JSON.pretty_generate(group_config) + "\n")

# --- v2 delta: only a few original numbers change ----------------------------
delta = {
  "batch_id" => "batch-20261205-v2-delta",
  "generated_at" => "2026-12-05T18:30:00+08:00",
  "note" => "Only 8 of %d original occurrences change; incremental report build touches just those ids." % records.size,
  "graph_files" => [
    "delta_graphs/delta-corrected-shift.nq",
    "delta_graphs/delta-production-type-revision.nq"
  ],
  "changes" => [
    { "event" => "revoked", "seq" => 1001, "occurrence_id" => "O-2001",
      "at" => "2026-12-05T17:00:00+08:00",
      "reason" => "source-alpha withdrew the duplicate; source-beta occurrence O-2002 survives" },
    { "event" => "submitted", "seq" => 1002, "occurrence_id" => "O-2003", "source" => "site-beta",
      "graph" => G_NEW, "subject" => "http://monitor.example/meter/dual/01",
      "predicate" => PREDICATE,
      "term" => { "lexical" => "1200", "datatype" => "#{XSD}#integer" },
      "shift" => "2026-12-05-day", "segment" => "seg-delta", "batch_id" => "batch-20261205-v2-delta",
      "makeup_of" => "O-2002", "submitted_at" => "2026-12-05T17:05:00+08:00" },
    { "event" => "revised", "seq" => 1003, "occurrence_id" => "O-4001",
      "at" => "2026-12-05T17:10:00+08:00",
      "reason" => "publication type correction: decimal fixed-point restated as xsd:double exact binary",
      "term" => { "lexical" => "9007199254740993", "datatype" => "#{XSD}#double" } },
    { "event" => "revoked", "seq" => 1004, "occurrence_id" => ordinary_ids[9],
      "at" => "2026-12-05T17:15:00+08:00", "reason" => "meter replaced and reading withdrawn" },
    { "event" => "revoked", "seq" => 1005, "occurrence_id" => ordinary_ids[119],
      "at" => "2026-12-05T17:16:00+08:00", "reason" => "duplicate upload revoked" },
    { "event" => "revised", "seq" => 1006, "occurrence_id" => ordinary_ids[54],
      "at" => "2026-12-05T17:20:00+08:00",
      "reason" => "sensor channel datatype fix decimal -> double",
      "term" => { "lexical" => "12.34", "datatype" => "#{XSD}#double" } },
    { "event" => "submitted", "seq" => 1007, "occurrence_id" => "O-9001", "source" => "site-04",
      "graph" => SITE_GRAPHS[3], "subject" => "http://monitor.example/meter/site-04/meter-9001",
      "predicate" => PREDICATE,
      "term" => { "lexical" => "77.77", "datatype" => "#{XSD}#decimal" },
      "shift" => "2026-12-05-day", "segment" => "seg-delta", "batch_id" => "batch-20261205-v2-delta",
      "submitted_at" => "2026-12-05T17:25:00+08:00" },
    { "event" => "submitted", "seq" => 1008, "occurrence_id" => "O-9002", "source" => "site-04",
      "graph" => SITE_GRAPHS[3], "subject" => "http://monitor.example/meter/site-04/meter-9002",
      "predicate" => PREDICATE,
      "term" => { "lexical" => "78", "datatype" => "#{XSD}#integer" },
      "shift" => "2026-12-05-day", "segment" => "seg-delta", "batch_id" => "batch-20261205-v2-delta",
      "submitted_at" => "2026-12-05T17:26:00+08:00" }
  ]
}
File.write(File.join(ROOT, "delta-v2.json"), JSON.pretty_generate(delta) + "\n")

# --- Delta graph files (v2 physical evidence) --------------------------------
File.write(File.join(DELTA_GRAPHS_DIR, "delta-corrected-shift.nq"),
           "<http://monitor.example/meter/dual/01> <#{PREDICATE}> \"1200\"^^<#{XSD}#integer> <#{G_NEW}> .\n")
File.write(File.join(DELTA_GRAPHS_DIR, "delta-production-type-revision.nq"),
           "<http://monitor.example/meter/prod/09> <#{PREDICATE}> \"9007199254740993\"^^<#{XSD}#double> <#{G_PROD}> .\n")

puts "generated #{records.size} occurrences, #{quad_lines.values.sum(&:size)} baseline quads, " \
     "#{delta['changes'].size} delta changes under #{ROOT}"
