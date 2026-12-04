# frozen_string_literal: true

# Independent acceptance probe for the RDF exact-value billing reconciliation.
#
# Encodes every requirement from the task prompt:
#   A. exact common-basis keys (integer/decimal exact math, double exact binary,
#      +0/-0 same group, the 9007199254740992 / 9007199254740993 boundary)
#   B. dual sources, one physical RDF statement, two audit occurrence numbers;
#      revoke one; make-up same statement in a new graph; two report versions;
#      old version frozen; new version is revocation-aware and per-graph exact
#   C. same original number revises type at publication and moves from the
#      fixed-point included range to the excluded range; group counts, visible
#      evidence and the graph's real original term all agree
#   D. realistic pack (172 occurrences, 8-id delta): two ingestion orders,
#      segmented roll-up, repeated revocation idempotency, incremental new
#      version equal to a full rebuild and touching only changed ids; plus a
#      3000-occurrence scale proof that the incremental path scans no graph
#
# Run:
#   BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby examples/reconciliation/verify.rb

WORKSPACE = File.expand_path("../..", __dir__)
$LOAD_PATH.unshift(File.join(WORKSPACE, "lib")) unless $LOAD_PATH.include?(File.join(WORKSPACE, "lib"))

begin
  require "bundler/setup"
rescue LoadError
  # Running with a plain ruby that already has the locked gems on GEM_HOME.
end

require "json"
require "rdf"
require "rdf/reconciliation"

include RDF::Reconciliation

@checks = 0
@failures = []

def check(label, actual, expected)
  @checks += 1
  ok = actual == expected
  puts "#{ok ? "PASS" : "FAIL"} #{label}"
  return if ok

  @failures << label
  puts "  expected: #{expected.inspect[0, 800]}"
  puts "  actual:   #{actual.inspect[0, 800]}"
end

def check_true(label, condition)
  check(label, !!condition, true)
end

def section(title)
  puts "\n#{"=" * 78}\n# #{title}\n#{"=" * 78}"
end

XSD_INTEGER = "http://www.w3.org/2001/XMLSchema#integer"
XSD_DECIMAL = "http://www.w3.org/2001/XMLSchema#decimal"
XSD_DOUBLE = "http://www.w3.org/2001/XMLSchema#double"
XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"
PREDICATE = RDF::URI("http://monitor.example/vocab/reading")
SHIFT = "2026-12-05-day"
DATA_DIR = File.join(WORKSPACE, "data", "reconciliation")

# ---------------------------------------------------------------------------
section("A. Exact common-basis value keys (not RDF::Literal ordinary compare)")
# ---------------------------------------------------------------------------
int_boundary = RDF::Literal::Integer.new("9007199254740992")
dec_boundary = RDF::Literal::Decimal.new("9007199254740993")
dbl_boundary = RDF::Literal::Double.new("9007199254740993") # nearest double is 2^53

key_int = ValueKey.for_term(int_boundary)
key_dec = ValueKey.for_term(dec_boundary)
key_dbl = ValueKey.for_term(dbl_boundary)

check("integer 9007199254740992 key label", key_int.label, "9007199254740992")
check("decimal 9007199254740993 key label", key_dec.label, "9007199254740993")
check("double lexical 9007199254740993 exact binary label", key_dbl.label, "9007199254740992")
check_true("double exact 2^53 groups with integer 2^53", key_int == key_dbl)
check_true("fixed-point 2^53+1 stays its own group", key_dec != key_int && key_dec != key_dbl)

group_map = { key_int => :int_double_group, key_dec => :decimal_only_group }
check("three terms land in two groups", group_map.keys.size, 2)
check("integer and double share hash bucket", key_int.hash == key_dbl.hash, true)

zero_plus = ValueKey.for_term(RDF::Literal::Integer.new("0"))
zero_minus_dbl = ValueKey.for_term(RDF::Literal::Double.new("-0.0"))
zero_minus_dec = ValueKey.for_term(RDF::Literal::Decimal.new("-0.00"))
check_true("+0 integer and -0.0 double share group", zero_plus == zero_minus_dbl)
check_true("-0.00 decimal joins the zero group", zero_plus == zero_minus_dec)

dec_tenth = ValueKey.for_term(RDF::Literal::Decimal.new("0.1"))
dbl_tenth = ValueKey.for_term(RDF::Literal::Double.new("0.1"))
check_true("decimal 0.1 exact math differs from double 0.1 exact binary", dec_tenth != dbl_tenth)
check("decimal 0.1 rational", dec_tenth.value, Rational(1, 10))
check("double 0.1 exact binary rational", dbl_tenth.value, Rational(3602879701896397, 36028797018963968))

# The ordinary RDF comparison is precisely the unsafe basis this replaces.
check("ordinary RDF Decimal<=>Double wrongly returns 0 at the boundary",
      (dec_boundary <=> dbl_boundary), 0)
check("ordinary RDF Decimal==Double wrongly treats boundary values equal",
      (dec_boundary == dbl_boundary), true)
check_true("our exact key still distinguishes them", key_dec != key_dbl)

# ---------------------------------------------------------------------------
section("B. Dual sources in one graph: one RDF statement, two original numbers; " \
        "revocation + make-up in a new graph; two report versions")
# ---------------------------------------------------------------------------
repo_dual = RDF::Repository.new
ledger_dual = Ledger.new
registry_dual = GraphRegistry.new
g_old = RDF::URI("http://monitor.example/graph/2026-12-05/raw-shift")
g_new = RDF::URI("http://monitor.example/graph/2026-12-05/corrected-shift")
s_dual = RDF::URI("http://monitor.example/meter/dual/01")
registry_dual.register("gg-old", graphs: [g_old], classification: GraphGroup::INCLUDED)
registry_dual.register("gg-new", graphs: [g_new], classification: GraphGroup::INCLUDED)
service_dual = ReportService.new(ledger: ledger_dual, registry: registry_dual, repository: repo_dual)

o_2001 = ledger_dual.submit(
  id: "O-2001", source: "site-alpha", graph: g_old, subject: s_dual, predicate: PREDICATE,
  term: RDF::Literal::Integer.new("1200"), shift: SHIFT, segment: "seg-02",
  submitted_at: "2026-12-05T08:05:10+08:00"
)
o_2002 = ledger_dual.submit(
  id: "O-2002", source: "site-beta", graph: g_old, subject: s_dual, predicate: PREDICATE,
  term: RDF::Literal::Integer.new("1200"), shift: SHIFT, segment: "seg-02",
  submitted_at: "2026-12-05T08:05:42+08:00"
)
RepositorySync.upsert!(repo_dual, o_2001)
RepositorySync.upsert!(repo_dual, o_2002)
check("repository stores exactly one declaration for the identical dual statement", repo_dual.count, 1)

v1_dual = service_dual.publish(id: "RPT-DUAL", graph_groups: ["gg-old"],
                               note: "published v1 before any revocation")
group_v1 = v1_dual.result.groups.find { |group| group.key.label == "1200" }
check("v1 group keeps both original occurrence numbers", group_v1&.occurrence_ids, %w[O-2001 O-2002])
check("v1 merged count is two audit occurrences", group_v1&.count, 2)
shared = v1_dual.result.cross_check.shared_statements.first
check("cross-check finds the shared physical statement", shared&.[](:occurrence_ids)&.sort, %w[O-2001 O-2002])
check("shared statement has exactly one physical quad", shared&.[](:physical_statements), 1)
fp_dual_v1 = v1_dual.fingerprint

# Later: revoke exactly one original occurrence (twice -> idempotent).
revoked, changed_first = ledger_dual.revoke("O-2001", at: "2026-12-05T17:00:00+08:00",
                                            reason: "site-alpha withdraws duplicate")
check("first revocation changes state", changed_first, true)
check_true("revoked occurrence keeps its original term", revoked.term.value == "1200")
_, changed_repeat = ledger_dual.revoke("O-2001", at: "2026-12-05T17:01:00+08:00",
                                       reason: "repeat revocation")
check("repeated revocation is a no-op", changed_repeat, false)
revoke_events = ledger_dual.events.count { |event| event.type == :revoked && event.occurrence_id == "O-2001" }
check("exactly one revocation event exists", revoke_events, 1)

# Simultaneously approve the surviving source's make-up of the same statement
# in a new named graph.
o_2003 = ledger_dual.submit(
  id: "O-2003", source: "site-beta", graph: g_new, subject: s_dual, predicate: PREDICATE,
  term: RDF::Literal::Integer.new("1200"), shift: SHIFT, segment: "seg-delta",
  makeup_of: "O-2002", submitted_at: "2026-12-05T17:05:00+08:00"
)
RepositorySync.upsert!(repo_dual, o_2003)
check("repository now holds the old-graph quad and the new-graph make-up quad", repo_dual.count, 2)

v2_dual = service_dual.publish(id: "RPT-DUAL", graph_groups: ["gg-old", "gg-new"],
                                note: "v2 after revocation and new-graph make-up")

check("published v1 is retained by version", service_dual.version("RPT-DUAL", 1).fingerprint, fp_dual_v1)
replayed_v1 = Reconciler.new(registry: registry_dual).reconcile(
  ledger_dual, graph_groups: ["gg-old"], as_of: v1_dual.as_of_seq, repository: repo_dual
)
check("v1 replay at its publication sequence is unchanged (旧值不动)", replayed_v1.fingerprint, fp_dual_v1)
v1_group_now = service_dual.version("RPT-DUAL", 1).result.group_for("O-2001")
check("frozen v1 still lists revoked O-2001 in its group", v1_group_now&.occurrence_ids, %w[O-2001 O-2002])

group_v2 = v2_dual.result.group_for("O-2002")
check("v2 merged group key stays 1200", group_v2&.key&.label, "1200")
check("v2 group contains only genuinely non-revoked occurrences",
      group_v2&.occurrence_ids&.sort, %w[O-2002 O-2003])
excluded_2001 = v2_dual.result.excluded_for("O-2001")
check("revoked O-2001 moves to the excluded endpoint", excluded_2001&.reason, :revoked)
check("excluded row preserves O-2001 original graph", excluded_2001&.graph, g_old.to_s)
check("excluded row preserves O-2001 original term", excluded_2001&.term&.value, "1200")

by_graph = v2_dual.result.by_graph
check("old graph G_OLD active evidence is exactly O-2002 (not two)",
      by_graph[g_old.to_s][:included].map(&:id), %w[O-2002])
check("old graph G_OLD excluded evidence is O-2001",
      by_graph[g_old.to_s][:excluded].map(&:id), %w[O-2001])
check("new graph G_NEW contributes the make-up O-2003",
      by_graph[g_new.to_s][:included].map(&:id), %w[O-2003])

check_true("the old graph literal is still physically present (revocation did not delete it)",
           repo_dual.has_statement?(o_2001.statement))
revoked_present = v2_dual.result.cross_check.revoked_still_present.map { |row| row[:occurrence_id] }
check("cross-check records revoked literal still in graph", revoked_present, %w[O-2001])
shared_after = v2_dual.result.cross_check.shared_statements.first
check("audit still remembers two original numbers for the old shared statement",
      shared_after[:occurrence_ids].sort, %w[O-2001 O-2002])

# Incremental delta build from v1 must equal the full v2 rebuild.
incremental_dual = Reconciler.new(registry: registry_dual).reconcile_delta(
  previous: v1_dual.result, changed_ids: %w[O-2001 O-2003],
  snapshot: ledger_dual.snapshot, graph_groups: ["gg-old", "gg-new"]
)
check("incremental dual result fingerprint equals full v2", incremental_dual.fingerprint, v2_dual.fingerprint)
check("incremental build touched exactly the two changed ids",
      incremental_dual.build_stats[:occurrences_considered], 2)
check("incremental build scanned zero repository statements",
      incremental_dual.build_stats[:repository_statements_scanned], 0)

# Naive baselines that the prompt forbids.
naive_audit_rows_old_graph = ledger_dual.occurrences.values
  .select { |o| o.graph.to_s == g_old.to_s }.map(&:id).sort
check("naive stale-audit count for G_OLD would report both original ids (the 误报两笔)",
      naive_audit_rows_old_graph, %w[O-2001 O-2002])
naive_physical_scan = repo_dual.each.count do |statement|
  [g_old.to_s, g_new.to_s].include?(statement.graph_name&.to_s)
end
check("naive physical graph scan sees two quads and no occurrence numbers", naive_physical_scan, 2)
puts Renderer.report_text(v1_dual)
puts Renderer.report_text(v2_dual)

# ---------------------------------------------------------------------------
section("C. Same original number revises type at publication and crosses the " \
        "included/excluded selection boundary")
# ---------------------------------------------------------------------------
repo_type = RDF::Repository.new
ledger_type = Ledger.new
registry_type = GraphRegistry.new
g_prod = RDF::URI("http://monitor.example/graph/2026-12-05/production-type-track")
s_9 = RDF::URI("http://monitor.example/meter/prod/09")
s_2 = RDF::URI("http://monitor.example/meter/prod/02")
s_3 = RDF::URI("http://monitor.example/meter/prod/03")
registry_type.register("gg-prod", graphs: [g_prod], classification: GraphGroup::INCLUDED)
service_type = ReportService.new(ledger: ledger_type, registry: registry_type, repository: repo_type)

term_dec_old = RDF::Literal::Decimal.new("9007199254740993")
o_4001 = ledger_type.submit(
  id: "O-4001", source: "site-01", graph: g_prod, subject: s_9, predicate: PREDICATE,
  term: term_dec_old, shift: SHIFT, segment: "seg-03", submitted_at: "2026-12-05T09:10:00+08:00"
)
o_4002 = ledger_type.submit(
  id: "O-4002", source: "site-02", graph: g_prod, subject: s_2, predicate: PREDICATE,
  term: RDF::Literal::Integer.new("9007199254740992"), shift: SHIFT, segment: "seg-03",
  submitted_at: "2026-12-05T09:11:00+08:00"
)
o_4003 = ledger_type.submit(
  id: "O-4003", source: "site-03", graph: g_prod, subject: s_3, predicate: PREDICATE,
  term: RDF::Literal::Decimal.new("9007199254740993"), shift: SHIFT, segment: "seg-03",
  submitted_at: "2026-12-05T09:12:00+08:00"
)
RepositorySync.sync_all!(repo_type, ledger_type.occurrences.values)

fixed_policy = SelectionPolicy.fixed_point
type_v1 = service_type.publish(id: "RPT-TYPE", graph_groups: ["gg-prod"], policy: fixed_policy)
check("type-track v1 group count", type_v1.result.group_count, 2)
check("v1 fixed-point K2^53 holds integer O-4002 only",
      type_v1.result.group_for("O-4002")&.occurrence_ids, %w[O-4002])
check("v1 fixed-point K2^53+1 holds decimal O-4001 and O-4003",
      type_v1.result.group_for("O-4001")&.occurrence_ids.sort, %w[O-4001 O-4003])
fp_type_v1 = type_v1.fingerprint

# At publication the same original number revises its type decimal -> double.
revised_double = RDF::Literal::Double.new("9007199254740993")
updated_4001 = ledger_type.revise(
  "O-4001", term: revised_double, at: "2026-12-05T17:10:00+08:00",
  reason: "publication type correction decimal->double"
)
RepositorySync.replace_term!(repo_type, updated_4001, term_dec_old)

type_v2 = service_type.publish(id: "RPT-TYPE", graph_groups: ["gg-prod"], policy: fixed_policy)
check("old type report v1 stays frozen after revision",
      service_type.version("RPT-TYPE", 1).fingerprint, fp_type_v1)

excluded_4001 = type_v2.result.excluded_for("O-4001")
check("revised double leaves the fixed-point included range", excluded_4001&.reason,
      :datatype_out_of_scope)
check("excluded evidence carries the revised real double term",
      [excluded_4001.term.value, excluded_4001.term.datatype.to_s],
      ["9007199254740993", XSD_DOUBLE])
check("fixed-point K2^53+1 now contains only the still-decimal O-4003",
      type_v2.result.group_for("O-4003")&.occurrence_ids, %w[O-4003])
check("fixed-point included group count stays two with recomputed membership",
      type_v2.result.group_count, 2)

# Under the common-basis policy the revised double lands in the exact 2^53
# group with the integer, moving the occurrence between value groups.
common_v2 = Reconciler.new(registry: registry_type).reconcile(
  ledger_type, graph_groups: ["gg-prod"]
)
merged_4001 = common_v2.group_for("O-4001")
check("revised double key is exact binary 2^53", merged_4001&.key&.label, "9007199254740992")
check("revised O-4001 merges with integer O-4002 in the common-basis view",
      merged_4001&.occurrence_ids.sort, %w[O-4001 O-4002])
check("decimal O-4003 remains in K2^53+1",
      common_v2.group_for("O-4003")&.key&.label, "9007199254740993")

# Evidence trail visible in the published report (当班可见证据).
current_4001 = ledger_type.occurrence("O-4001")
check("same original number keeps revision number 1", current_4001.revision, 1)
check("previous term retained in revision history", current_4001.term_history.size, 1)
check_true("history preserves the exact old decimal term", current_4001.term_history.first.eql?(term_dec_old))
type_report_json = JSON.parse(type_v2.to_json)
o4001_json = type_report_json["result"]["excluded"].find { |row| row["occurrence_id"] == "O-4001" }
check("published excluded evidence records revision", o4001_json&.fetch("revision"), 1)
check_true("published evidence records revision reason",
           o4001_json&.fetch("revision_reason").to_s.include?("type correction"))
check_true("report carries shift evidence", type_report_json["result"]["scope_graphs"].include?(g_prod.to_s))
evidence_row = type_v2.result.evidence_trail.find { |row| row[:occurrence_id] == "O-4001" }
check("evidence trail shows revised type and retained previous term",
      [evidence_row[:revision], evidence_row[:current_term][:datatype],
       evidence_row[:previous_terms].size, evidence_row[:shift]],
      [1, XSD_DOUBLE, 1, SHIFT])

# The real term in each graph must be the revised term.
check_true("graph now contains the revised double statement",
           repo_type.has_statement?(RDF::Statement.new(s_9, PREDICATE, revised_double, graph_name: g_prod)))
check_true("graph no longer contains the superseded decimal statement",
           !repo_type.has_statement?(RDF::Statement.new(s_9, PREDICATE, term_dec_old, graph_name: g_prod)))
graph_term = repo_type.each.find { |statement| statement.subject == s_9 }&.object
check_true("term read from the graph equals the occurrence's current real term",
           graph_term && graph_term.eql?(current_4001.term))
puts Renderer.report_text(type_v2)

# ---------------------------------------------------------------------------
section("D. Realistic pack: two ingestion orders, segmented roll-up, repeated " \
        "revocation, incremental new version, 3000-row scale proof")
# ---------------------------------------------------------------------------
pack = FixturePack.new(DATA_DIR)
pack_names = pack.registry.groups.map(&:name)
pack_records = BatchLoader.load_jsonl(File.join(DATA_DIR, "occurrences.jsonl"))
check("pack loads 172 realistic original occurrences", pack_records.size, 172)
check("pack repository has the deduplicated baseline quads", pack.repository.count, 171)

pack_reconciler = Reconciler.new(registry: pack.registry)
result_order_file = pack_reconciler.reconcile(pack.ledger.snapshot, graph_groups: pack_names)

ledger_reversed = Ledger.new
ledger_reversed.import_records(pack_records.reverse)
result_order_reversed = pack_reconciler.reconcile(ledger_reversed.snapshot, graph_groups: pack_names)
check("two ingestion orders produce identical reconciliation fingerprint",
      result_order_reversed.fingerprint, result_order_file.fingerprint)
check("reversed-order ledger keeps every occurrence id", ledger_reversed.occurrences.size, 172)

# Segmented aggregation: each segment reconciled alone, counts roll up.
by_segment = pack_records.group_by { |record| record["segment"] }
segment_included = {}
by_segment.sort.each do |segment, segment_records|
  segment_ledger = Ledger.new
  segment_ledger.import_records(segment_records)
  segment_result = pack_reconciler.reconcile(segment_ledger.snapshot, graph_groups: pack_names)
  segment_included[segment] = segment_result.included_count
end
check("segment included counts sum to the whole included count",
      segment_included.values.sum, result_order_file.included_count)
check("segment summary roll-up matches group memberships",
      result_order_file.segment_summary.sum { |_segment, bucket| bucket[:included_count] },
      result_order_file.included_count)
check("segment set matches the data segments",
      result_order_file.segment_summary.keys.sort, by_segment.keys.sort)

# Ingest segment by segment into one ledger and compare with the whole import.
ledger_segmented = Ledger.new
by_segment.each_value { |segment_records| ledger_segmented.import_records(segment_records) }
result_segmented_ingest = pack_reconciler.reconcile(ledger_segmented.snapshot, graph_groups: pack_names)
check("segment-by-segment ingestion matches whole-batch fingerprint",
      result_segmented_ingest.fingerprint, result_order_file.fingerprint)

# Publish pack v1 (repository cross-check on the consistent baseline).
pack_service = pack.service
pack_v1 = pack_service.publish(id: "PACK-DAILY", graph_groups: pack_names)
check("pack v1 cross-check is fully consistent", pack_v1.result.cross_check.consistent?, true)

# Load v2 delta graph evidence files, then publish the incremental v2.
delta_graph_paths = pack.delta["graph_files"].map { |name| File.join(DATA_DIR, name) }
BatchLoader.load_graph_files!(pack.repository, delta_graph_paths)
pack_v2 = pack_service.publish_delta(id: "PACK-DAILY", delta: pack.delta,
                                      graph_groups: pack_names, repository: nil)
pack_full_v2 = pack_reconciler.reconcile(pack.ledger.snapshot, graph_groups: pack_names)
check("pack incremental v2 fingerprint equals full rebuild", pack_v2.fingerprint, pack_full_v2.fingerprint)
delta_ids = pack.delta["changes"].map { |change| change["occurrence_id"] }.uniq.sort
check("incremental touched exactly the delta original numbers",
      pack_v2.result.build_stats[:changed_occurrence_ids], delta_ids)
check("incremental considered only the 8 changed occurrences",
      pack_v2.result.build_stats[:occurrences_considered], 8)
check("pack old v1 version remains available and unchanged",
      pack_service.version("PACK-DAILY", 1).fingerprint, pack_v1.fingerprint)
check("pack v2 excludes revoked O-2001", pack_v2.result.excluded_for("O-2001")&.reason, :revoked)
pack_g_2003 = pack_v2.result.group_for("O-2003")
check("pack v2 make-up O-2003 merges with surviving O-2002 at value 1200",
      [pack_g_2003&.key&.label, pack_g_2003&.occurrence_ids&.sort],
      ["1200", %w[O-2002 O-2003]])
pack_g_4001 = pack_v2.result.group_for("O-4001")
check("pack v2 revised O-4001 joins exact 2^53 group with integer O-4002",
      [pack_g_4001&.key&.label, pack_g_4001&.occurrence_ids&.include?("O-4002")],
      ["9007199254740992", true])

# Repeated revocation comparison on the pack.
_, pack_repeat = pack.ledger.revoke("O-6010")
check("revoking an already-delta-revoked id is a no-op", pack_repeat, false)
fp_after_repeat_revoke = pack_reconciler.reconcile(pack.ledger.snapshot, graph_groups: pack_names).fingerprint
check("repeated revocation leaves reconciliation unchanged", fp_after_repeat_revoke, pack_full_v2.fingerprint)

probe_id = "O-6005"
fp_before_probe = pack_reconciler.reconcile(pack.ledger.snapshot, graph_groups: pack_names).fingerprint
pack.ledger.revoke(probe_id, reason: "probe revocation")
fp_after_first = pack_reconciler.reconcile(pack.ledger.snapshot, graph_groups: pack_names).fingerprint
pack.ledger.revoke(probe_id, reason: "probe revocation repeat")
fp_after_second = pack_reconciler.reconcile(pack.ledger.snapshot, graph_groups: pack_names).fingerprint
check_true("a fresh revocation changes the reconciliation", fp_after_first != fp_before_probe)
check("a second revocation of the same id is stable (重复撤回对照)", fp_after_second, fp_after_first)

# Scale proof: 3000 occurrences, delta of 5 ids, incremental equals full and
# touches only 5 while never scanning repository statements.
scale_ledger = Ledger.new
scale_registry = GraphRegistry.new
scale_graphs = (1..12).map { |i| "http://scale.example/graph/g%02d" % i }
scale_registry.register("gg-scale", graphs: scale_graphs, classification: GraphGroup::INCLUDED)
scale_service = ReportService.new(ledger: scale_ledger, registry: scale_registry, repository: RDF::Repository.new)
SCALE_N = 3000
SCALE_N.times do |i|
  scale_ledger.submit(
    id: "S-%05d" % i, source: "site-%02d" % (i % 12), graph: scale_graphs[i % 12],
    subject: "http://scale.example/meter/%05d" % i, predicate: PREDICATE,
    term: RDF::Literal::Integer.new((i % 1000).to_s), shift: SHIFT,
    segment: "seg-scale-%02d" % (i % 4), submitted_at: "2026-12-05T00:00:00+08:00"
  )
end
scale_v1 = scale_service.publish(id: "SCALE-DAILY", graph_groups: ["gg-scale"], repository: nil)
check("scale full build considers all 3000 occurrences",
      scale_v1.result.build_stats[:occurrences_considered], SCALE_N)
scale_delta = {
  "changes" => [
    { "event" => "revoked", "seq" => 900_001, "occurrence_id" => "S-00010" },
    { "event" => "revoked", "seq" => 900_002, "occurrence_id" => "S-00020" },
    { "event" => "revised", "seq" => 900_003, "occurrence_id" => "S-00030",
      "term" => { "lexical" => "10", "datatype" => XSD_DOUBLE } },
    { "event" => "submitted", "seq" => 900_004, "occurrence_id" => "S-09001",
      "source" => "site-01", "graph" => scale_graphs[0],
      "subject" => "http://scale.example/meter/9001", "predicate" => PREDICATE.to_s,
      "term" => { "lexical" => "42", "datatype" => XSD_INTEGER }, "segment" => "seg-delta" },
    { "event" => "submitted", "seq" => 900_005, "occurrence_id" => "S-09002",
      "source" => "site-02", "graph" => scale_graphs[1],
      "subject" => "http://scale.example/meter/9002", "predicate" => PREDICATE.to_s,
      "term" => { "lexical" => "43", "datatype" => XSD_INTEGER }, "segment" => "seg-delta" }
  ]
}
scale_v2 = scale_service.publish_delta(id: "SCALE-DAILY", delta: scale_delta,
                                       graph_groups: ["gg-scale"], repository: nil)
scale_full = Reconciler.new(registry: scale_registry).reconcile(scale_ledger.snapshot, graph_groups: ["gg-scale"])
check("scale incremental fingerprint equals full 3005-occurrence rebuild",
      scale_v2.fingerprint, scale_full.fingerprint)
check("scale incremental touches exactly 5 changed ids",
      scale_v2.result.build_stats[:occurrences_considered], 5)
check("scale incremental reports zero statement scans",
      scale_v2.result.build_stats[:repository_statements_scanned], 0)
puts "scale: full v1 groups=#{scale_v1.result.group_count} " \
     "v2 groups=#{scale_v2.result.group_count} excluded=#{scale_v2.result.excluded_count}"

# ---------------------------------------------------------------------------
section("E. Query endpoints (包含/排除图组查口)")
# ---------------------------------------------------------------------------
check("Report#included returns the included groups", v2_dual.included.size, v2_dual.result.group_count)
check("Report#excluded returns the excluded entries", v2_dual.excluded.size, v2_dual.result.excluded_count)
excluded_reasons = v2_dual.excluded.map(&:reason)
check("dual v2 excluded endpoint carries the revocation reason", excluded_reasons, [:revoked])
pack_included_names = pack_v2.included.map { |g| g.key.label }
check_true("pack included endpoint has the boundary groups",
           pack_included_names.include?("9007199254740992") && pack_included_names.include?("9007199254740993"))
pack_excluded_reasons = pack_v2.excluded.map(&:reason).tally
check("pack excluded endpoint covers graph-group and revocation reasons",
      pack_excluded_reasons.keys.sort, %i[graph_group_excluded revoked])
check("JSON report serializes without loss", JSON.parse(pack_v2.to_json)["id"], "PACK-DAILY")

# ---------------------------------------------------------------------------
puts "\n#{"=" * 78}"
puts "CHECKS RUN: #{@checks}  FAILURES: #{@failures.size}"
if @failures.empty?
  puts "ALL ACCEPTANCE CHECKS PASSED"
  exit 0
else
  puts "FAILED LABELS:"
  @failures.each { |label| puts "  - #{label}" }
  exit 1
end
