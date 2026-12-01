#!/usr/bin/env ruby
# frozen_string_literal: true

# GSB1109-PERSONAL-41882 acceptance script for Rover::Errata.
# Runs with only the .gsb bundle (rover-df + csv + numo):
#   BUNDLE_GEMFILE=.gsb/Gemfile bundle exec ruby test/gsb1109_acceptance.rb
# Plain assertions, zero external test dependencies.

$LOAD_PATH.unshift(File.expand_path("../lib", __dir__))

require "rover-df"
require "json"

module GsbAcceptance
  module Assertions
    def self.check(name, condition, detail = nil)
      record(name, condition, detail)
    end

    def self.equal(name, expected, actual)
      ok = expected == actual
      record(name, ok, "expected #{expected.inspect} but got #{actual.inspect}")
    end

    def self.include_code(name, result, code)
      codes = result.issues.map(&:code)
      record(name, codes.include?(code), "codes=#{codes.inspect} issues=#{result.issues.map(&:message).inspect}")
    end

    def self.record(name, ok, detail)
      @checks ||= 0
      @failures ||= []
      @checks += 1
      if ok
        puts "    PASS  #{name}"
      else
        @failures << [name, detail]
        puts "    FAIL  #{name} -- #{detail.inspect}"
      end
    end

    def self.summary
      puts "\n=========================================="
      puts "checks=#{@checks} failures=#{@failures.size}"
      @failures.each { |name, detail| puts "  FAILED: #{name} :: #{detail}" }
      @failures.empty?
    end
  end

  A = ["u64", "a", 0]
  B = ["u64", "b", 0]
  C = ["f64", "c", 0]

  def self.canonical_shards
    u = Rover::DataFrame.new(
      {"a" => [2**63], "b" => [2**63 + 1]},
      types: {"a" => :uint64, "b" => :uint64}
    )
    f = Rover::DataFrame.new({"c" => [2**63]}, types: {"c" => :float64})
    [u, f]
  end

  def self.w1_entry
    {id: "l1", reading: B, baseline: A, delta: 1}
  end

  def self.w2_entry
    {id: "l1", reading: C, baseline: B, delta: -1}
  end

  def self.canonical_volume(u, f, order: %w[W1 W2])
    windows =
      if order == %w[W1 W2]
        [{id: "W1", entries: [w1_entry]}, {id: "W2", entries: [w2_entry]}]
      else
        [{id: "W2", entries: [w2_entry]}, {id: "W1", entries: [w1_entry]}]
      end
    Rover::Errata::ConsolidatedVolume.new(shards: {"u64" => u, "f64" => f}, windows: windows)
  end

  def self.order_minus_one
    Rover::Errata::WorkOrder.new(id: "WO-v1", sealed: [A]).tap do |o|
      o.set_difference(B, A, 3, window: "W1", entry: "l1")
      o.set_difference(C, B, -1, window: "W2", entry: "l1")
    end
  end

  def self.order_minus_three
    Rover::Errata::WorkOrder.new(id: "WO-v2", sealed: [A]).tap do |o|
      o.set_difference(B, A, 3, window: "W1", entry: "l1")
      o.set_difference(C, B, -3, window: "W2", entry: "l1")
    end
  end

  def self.snapshot(frame)
    frame.to_a.map do |row|
      row.transform_values do |value|
        value.is_a?(Float) && value.nan? ? :NAN_SENTINEL : value
      end
    end
  end

  def self.run
    run_canonical_two_errata_rounds
    run_merge_order
    run_overlap_and_equal_display
    run_missing_column_and_shard
    run_null_and_nan
    run_pending_segment
    run_contradiction
    run_type_ranges
    run_hash_facade_line_style
    run_archive
    run_atomic_multi_issue
    run_volume_merge
    Assertions.summary
  end

  # ---- 1+2. The exact example from the brief: reject -1 round, accept -3 round.
  def self.run_canonical_two_errata_rounds
    puts "\n[1] canonical example: two different errata rounds on one volume"
    u, f = canonical_shards
    vol = canonical_volume(u, f)

    before_u = snapshot(u)
    before_f = snapshot(f)

    r1 = vol.reconcile(order_minus_one)
    Assertions.equal("round -1 status rejected", :rejected, r1.status)
    Assertions.include_code("round -1 flags float unrepresentable", r1, :unrepresentable_value)
    issue = r1.issues.find { |i| i.code == :unrepresentable_value }
    Assertions.check("round -1 issue names W2", issue&.windows == ["W2"], issue&.windows.inspect)
    Assertions.check("round -1 issue names C cell", issue&.cells&.map(&:to_s) == ["f64:c[0]"], issue&.cells&.map(&:to_s).inspect)
    Assertions.equal("round -1 solved C exact 2**63+2", "9223372036854775810/1", issue&.details&.[](:solved_exact))
    Assertions.check("round -1 preview rounds to 2**63",
                     issue&.details&.[](:encoded_preview)&.[](:exact_rational).to_s == "9223372036854775808/1",
                     issue&.details.inspect)
    Assertions.check("round -1 result has no writes applied flag", r1.applied? == false)
    raised = false
    begin
      r1.apply!
    rescue Rover::Errata::Error
      raised = true
    end
    Assertions.check("applying rejected result raises", raised)
    Assertions.equal("round -1 leaves uint shard untouched", before_u, snapshot(u))
    Assertions.equal("round -1 leaves float shard untouched", before_f, snapshot(f))
    Assertions.equal("round -1 B still 2**63+1", 2**63 + 1, u[:b][0])
    Assertions.equal("round -1 C still exactly 2**63", Rational(2**63), f[:c][0].to_r)

    r2 = vol.apply_errata(order_minus_three)
    Assertions.equal("round -3 status accepted", :accepted, r2.status)
    Assertions.check("round -3 applied", r2.applied?)
    Assertions.equal("round -3 no issues", [], r2.issues.map(&:code))
    Assertions.equal("A sealed stays 2**63", 2**63, u[:a][0])
    Assertions.equal("B reopened as uint64 2**63+3", 2**63 + 3, u[:b][0])
    Assertions.equal("B column type stays uint64", :uint64, u[:b].type)
    Assertions.check("B value is a real Integer (not rounded float)", u[:b][0].is_a?(Integer))
    Assertions.equal("C stays original float exactly 2**63", Rational(2**63), f[:c][0].to_r)
    Assertions.equal("C column type stays float64", :float64, f[:c].type)

    recompute_w1 = vol.recompute_window("W1")
    recompute_w2 = vol.recompute_window("W2")
    Assertions.equal("W1 recomputes B-A=3 by true values", {"l1" => 3}, recompute_w1)
    Assertions.equal("W2 recomputes C-B=-3 by true values", {"l1" => -3}, recompute_w2)
    Assertions.equal("post-write verification has no mismatches", [], r2.verify!)
    Assertions.equal("plan contains only changed B", [B], r2.plan.keys.map(&:to_a))
  end

  # ---- 3. Merge order must not change the reconciliation outcome.
  def self.run_merge_order
    puts "\n[2] merge order independence"
    results = []
    [["W1", "W2"], ["W2", "W1"]].each do |order|
      u, f = canonical_shards
      vol = canonical_volume(u, f, order: order)
      r = vol.apply_errata(order_minus_three)
      results << [vol, r, u, f]
      Assertions.equal("merge #{order.join(",")} accepted", :accepted, r.status)
      Assertions.equal("merge #{order.join(",")} B=2**63+3", 2**63 + 3, u[:b][0])
      Assertions.equal("merge #{order.join(",")} W1=3", 3, vol.recompute_window("W1")["l1"])
      Assertions.equal("merge #{order.join(",")} W2=-3", -3, vol.recompute_window("W2")["l1"])
    end
    vol_ab = results[0][0]
    vol_ba = results[1][0]
    Assertions.equal("merge order A sequence windows", ["W1", "W2"], vol_ab.archive.to_h[:merge_order])
    Assertions.equal("merge order B sequence windows", ["W2", "W1"], vol_ba.archive.to_h[:merge_order])
    seq_ab = vol_ab.occurrences.map { |o| [o.window_id, o.role] }
    seq_ba = vol_ba.occurrences.map { |o| [o.window_id, o.role] }
    Assertions.check("occurrence order follows merge order", seq_ab.first[0] == "W1" && seq_ba.first[0] == "W2",
                     "#{seq_ab.inspect} vs #{seq_ba.inspect}")
    df = vol_ab.to_data_frame
    Assertions.equal("merged Rover frame has 4 selections", 4, df.size)
    Assertions.equal("merged frame row order starts W1", "W1", df[:window_id][0])
  end

  # ---- 4. Overlapping selection collapses to one writable cell; equal values differ by identity.
  def self.run_overlap_and_equal_display
    puts "\n[3] overlapping selection and equal displayed values"
    u, f = canonical_shards
    vol = canonical_volume(u, f)
    overlap = vol.overlapping_refs.map(&:to_a)
    Assertions.equal("only B is selected by both windows", [B], overlap)
    occ_b = vol.occurrences_of(B)
    Assertions.equal("B has two selection provenances", 2, occ_b.size)
    Assertions.check("B roles are reading(W1: B-A) and baseline(W2: C-B)",
                     occ_b.map { |o| [o.window_id, o.role] }.sort == [["W1", :reading], ["W2", :baseline]],
                     occ_b.map { |o| [o.window_id, o.role] }.inspect)
    a_read = u[:a][0]
    c_read = f[:c][0]
    Assertions.check("A and C display equal numeric value", a_read == c_read && a_read.to_f == c_read)
    Assertions.check("A and C are distinct cell identities", A != C && Rover::Errata::CellRef.coerce(A) != Rover::Errata::CellRef.coerce(C))
    r = vol.reconcile(order_minus_three)
    Assertions.equal("accepted for overlap check", :accepted, r.status)
    Assertions.equal("single write for shared B", [B], r.writes.map(&:ref).map(&:to_a))
    refs = vol.distinct_refs.map(&:to_a).sort
    Assertions.equal("distinct refs are A,B,C", [A, B, C].sort, refs)
  end

  # ---- 5. Missing column / missing shard rejection with traceable reasons.
  def self.run_missing_column_and_shard
    puts "\n[4] missing column and missing shard"
    u = Rover::DataFrame.new({"b" => [2**63 + 1]}, types: {"b" => :uint64})
    ghost = ["u64", "ghost_col", 0]
    vol = Rover::Errata::ConsolidatedVolume.new(
      shards: {"u64" => u},
      windows: [{id: "WM", entries: [{id: "l1", reading: ghost, baseline: B, delta: 1}]}]
    )
    before = snapshot(u)
    wo = Rover::Errata::WorkOrder.new
    wo.set_difference(ghost, B, 1, window: "WM", entry: "l1")
    r = vol.reconcile(wo)
    Assertions.equal("missing column status rejected", :rejected, r.status)
    Assertions.include_code("missing column code", r, :missing_column)
    issue = r.issues.find { |i| i.code == :missing_column }
    Assertions.check("missing column issue names WM and ghost cell",
                     issue&.windows == ["WM"] && issue&.cells&.map(&:to_s) == ["u64:ghost_col[0]"],
                     issue&.to_h.inspect)
    Assertions.equal("missing column changes nothing", before, snapshot(u))

    vol2 = Rover::Errata::ConsolidatedVolume.new(
      shards: {},
      windows: [{id: "WM2", entries: [{id: "l1", reading: ["nope", "x", 0], baseline: B, delta: 1}]}]
    )
    wo2 = Rover::Errata::WorkOrder.new
    wo2.set_difference(["nope", "x", 0], B, 1, window: "WM2")
    r2 = vol2.reconcile(wo2)
    Assertions.include_code("missing shard code", r2, :missing_shard)
  end

  # ---- 6. Original null and NaN block difference corrections with codes.
  def self.run_null_and_nan
    puts "\n[5] original null and NaN"
    n = Rover::DataFrame.new({"v" => [nil, 5]}, types: {"v" => :object})
    g = Rover::DataFrame.new({"x" => [Float::NAN, 1.0]}, types: {"x" => :float64})
    u = Rover::DataFrame.new({"b" => [10]}, types: {"b" => :uint64})
    nref = ["n", "v", 0]
    gref = ["g", "x", 0]
    bref = ["u", "b", 0]
    vol = Rover::Errata::ConsolidatedVolume.new(
      shards: {"n" => n, "g" => g, "u" => u},
      windows: [
        {id: "WN", entries: [{id: "l1", reading: nref, baseline: bref, delta: 1}]},
        {id: "WG", entries: [{id: "l1", reading: gref, baseline: bref, delta: -1}]}
      ]
    )
    wo = Rover::Errata::WorkOrder.new(sealed: [bref])
    wo.set_difference(nref, bref, 1, window: "WN", entry: "l1")
    wo.set_difference(gref, bref, -1, window: "WG", entry: "l1")
    r = vol.reconcile(wo)
    Assertions.equal("null/NaN batch rejected", :rejected, r.status)
    Assertions.include_code("null code original_null", r, :original_null)
    Assertions.include_code("nan code nan_value", r, :nan_value)
    null_issue = r.issues.find { |i| i.code == :original_null }
    Assertions.check("null issue names WN + null cell",
                     null_issue&.windows == ["WN"] && null_issue&.cells&.map(&:to_s) == ["n:v[0]"],
                     null_issue&.to_h.inspect)
    nan_issue = r.issues.find { |i| i.code == :nan_value }
    Assertions.check("nan issue names WG + NaN cell",
                     nan_issue&.windows == ["WG"] && nan_issue&.cells&.map(&:to_s) == ["g:x[0]"],
                     nan_issue&.to_h.inspect)
    Assertions.equal("null cell still nil", nil, n[:v][0])
    Assertions.check("NaN cell still NaN", g[:x][0].nan?)

    # An explicit absolute repair on a null cell is a legitimate write.
    wo_abs = Rover::Errata::WorkOrder.new
    wo_abs.set_absolute(nref, 42)
    r_abs = vol.apply_errata(wo_abs)
    Assertions.check("absolute repair of null accepted", r_abs.status == :accepted, r_abs.issues.map(&:to_h).inspect)
    Assertions.equal("null cell reopened as 42 in object column", 42, n[:v][0])
  end

  # ---- 7. Under-anchored segment with multiple legal values -> pending, no writes.
  def self.run_pending_segment
    puts "\n[6] under-anchored segment -> pending verification"
    p = Rover::DataFrame.new({"x" => [10, 20]}, types: {"x" => :int64})
    x = ["p", "x", 0]
    y = ["p", "x", 1]
    vol = Rover::Errata::ConsolidatedVolume.new(
      shards: {"p" => p},
      windows: [{id: "WP", entries: [{id: "l1", reading: x, baseline: y, delta: -10}]}]
    )
    wo = Rover::Errata::WorkOrder.new
    wo.set_difference(x, y, 5, window: "WP", entry: "l1")
    before = snapshot(p)
    r = vol.reconcile(wo)
    Assertions.equal("anchorless diff status pending", :pending, r.status)
    Assertions.equal("one pending segment", 1, r.segments.size)
    seg = r.segments.first
    Assertions.equal("pending reason under_anchored", :under_anchored, seg.reason)
    Assertions.check("segment names both cells", seg.cells.map(&:to_a).sort == [x, y].sort, seg.cells.map(&:to_a).inspect)
    Assertions.check("segment names WP", seg.windows == ["WP"], seg.windows.inspect)
    Assertions.check("segment exposes >=2 legal candidates", seg.candidate_assignments.size >= 2,
                     seg.candidate_assignments.inspect)
    Assertions.equal("pending produces no writes", [], r.writes)
    Assertions.equal("pending writes nothing", before, snapshot(p))
    apply_raised = false
    begin
      r.apply!
    rescue Rover::Errata::Error
      apply_raised = true
    end
    Assertions.check("applying pending raises", apply_raised)

    # Anchoring one endpoint resolves the segment uniquely.
    wo2 = Rover::Errata::WorkOrder.new(sealed: [y])
    wo2.set_difference(x, y, 5, window: "WP", entry: "l1")
    r2 = vol.apply_errata(wo2)
    Assertions.check("anchored segment accepted", r2.status == :accepted, r2.issues.map(&:to_h).inspect)
    Assertions.equal("X becomes 25", 25, p[:x][0])
    Assertions.equal("sealed Y stays 20", 20, p[:x][1])
    Assertions.equal("recompute WP line = 5", {"l1" => 5}, vol.recompute_window("WP"))
  end

  # ---- 8. Contradictory simultaneous corrections.
  def self.run_contradiction
    puts "\n[7] contradictory corrections rejected atomically"
    u, _f = canonical_shards
    a = A
    b = B
    vol = Rover::Errata::ConsolidatedVolume.new(
      shards: {"u64" => u},
      windows: [{id: "W1", entries: [{id: "l1", reading: b, baseline: a, delta: 1}]}]
    )
    wo = Rover::Errata::WorkOrder.new(sealed: [a])
    wo.set_difference(b, a, 3, window: "W1", entry: "l1")
    wo.set_difference(b, a, 4, window: "W1", entry: "l2")
    before = snapshot(u)
    r = vol.reconcile(wo)
    Assertions.equal("contradiction rejected", :rejected, r.status)
    Assertions.include_code("contradictory code", r, :contradictory_constraint)
    Assertions.equal("contradiction writes nothing", before, snapshot(u))
    Assertions.equal("B untouched", 2**63 + 1, u[:b][0])

    # Seal vs absolute conflict on the same cell.
    wo2 = Rover::Errata::WorkOrder.new(sealed: [a])
    wo2.set_absolute(a, 1)
    r2 = vol.reconcile(wo2)
    Assertions.include_code("seal/absolute conflict", r2, :contradictory_constraint)
  end

  # ---- 9. Declared type ranges are enforced on absolute targets.
  def self.run_type_ranges
    puts "\n[8] declared type range / exactness gates"
    i64 = Rover::DataFrame.new({"i" => [-2**63]}, types: {"i" => :int64})
    u64 = Rover::DataFrame.new({"u" => [0]}, types: {"u" => :uint64})
    iref = ["i64", "i", 0]
    uref = ["u64", "u", 0]
    vol = Rover::Errata::ConsolidatedVolume.new(shards: {"i64" => i64, "u64" => u64})

    wo = Rover::Errata::WorkOrder.new
    wo.set_absolute(iref, -(2**63) - 1)
    r = vol.reconcile(wo)
    Assertions.include_code("int64 underflow code", r, :value_out_of_range)

    wo_ok = Rover::Errata::WorkOrder.new
    wo_ok.set_absolute(iref, -(2**63))
    r_ok = vol.apply_errata(wo_ok)
    Assertions.check("int64 min accepted", r_ok.status == :accepted, r_ok.issues.map(&:to_h).inspect)
    Assertions.equal("int64 cell holds -2**63", -(2**63), i64[:i][0])

    wo_u = Rover::Errata::WorkOrder.new
    wo_u.set_absolute(uref, 2**64)
    r_u = vol.reconcile(wo_u)
    Assertions.include_code("uint64 overflow code", r_u, :value_out_of_range)

    wo_u_ok = Rover::Errata::WorkOrder.new
    wo_u_ok.set_absolute(uref, 2**64 - 1)
    r_u_ok = vol.apply_errata(wo_u_ok)
    Assertions.check("uint64 max accepted", r_u_ok.status == :accepted, r_u_ok.issues.map(&:to_h).inspect)
    Assertions.equal("uint64 cell holds 2**64-1", 2**64 - 1, u64[:u][0])
  end

  # ---- 10. Hash facade + line-reference corrections (change a sheet line by id).
  def self.run_hash_facade_line_style
    puts "\n[9] hash DSL facade with line-referenced corrections"
    u, f = canonical_shards
    result = Rover::Errata.reconcile(
      shards: {"u64" => u, "f64" => f},
      windows: [
        {id: "W1", entries: [{id: "l1", reading: B, baseline: A, delta: 1}]},
        {id: "W2", entries: [{id: "l1", reading: C, baseline: B, delta: -1}]}
      ],
      order: {
        id: "HASH-WO",
        sealed: [A],
        corrections: [
          {window: "W1", entry: "l1", delta: 3},
          {window: "W2", entry: "l1", delta: -3}
        ]
      },
      apply: true
    )
    Assertions.check("facade line-style accepted", result.status == :accepted, result.issues.map(&:to_h).inspect)
    Assertions.check("facade applied", result.applied?)
    Assertions.equal("facade B updated", 2**63 + 3, u[:b][0])
    Assertions.equal("facade C exact", Rational(2**63), f[:c][0].to_r)
  end

  # ---- 11. Archive keeps types + provenance but no full table copy.
  def self.run_archive
    puts "\n[10] sparse archive manifest"
    u, f = canonical_shards
    vol = canonical_volume(u, f)
    manifest = vol.archive.to_h
    Assertions.equal("archive format tag", "rover-errata-archive/1", manifest[:format])
    Assertions.equal("archive records 4 selections", 4, manifest[:selections].size)
    types_by_cell = manifest[:selections].to_h { |s| [s[:cell].values_at(:shard, :column, :row).join("/"), s[:type]] }
    Assertions.equal("archive type for A", :uint64, types_by_cell["u64/a/0"])
    Assertions.equal("archive type for B", :uint64, types_by_cell["u64/b/0"])
    Assertions.equal("archive type for C", :float64, types_by_cell["f64/c/0"])
    w1_sel = manifest[:selections].find { |s| s[:window_id] == "W1" && s[:role] == :reading }
    Assertions.check("W1 reading provenance points at B",
                     w1_sel[:cell] == {shard: "u64", column: "b", row: 0}, w1_sel.inspect)
    Assertions.check("archive shards section carries only id/type metadata",
                     manifest[:shards].all? { |s| s.keys.sort == %i[id types] }, manifest[:shards].inspect)
    Assertions.check("archive manifest has no embedded frame/table copy",
                     manifest.keys.none? { |k| %i[frame table vectors data].include?(k) },
                     manifest.keys.inspect)
    json = vol.archive.to_json
    parsed = JSON.parse(json)
    Assertions.equal("archive JSON round trips selections", 4, parsed["selections"].size)
    Assertions.check("archive JSON keeps every selection provenance",
                     parsed["selections"].all? { |s| s["window_id"] && s["entry_id"] && s["cell"] },
                     json[0, 300])
  end

  # ---- 12. Multiple independent problems in one order are all reported and nothing moves.
  def self.run_atomic_multi_issue
    puts "\n[11] atomic batch with several problems"
    u = Rover::DataFrame.new({"a" => [2**63], "b" => [2**63 + 1]}, types: {"a" => :uint64, "b" => :uint64})
    g = Rover::DataFrame.new({"x" => [Float::NAN]}, types: {"x" => :float64})
    vol = Rover::Errata::ConsolidatedVolume.new(shards: {"u64" => u, "g" => g}, windows: [])
    wo = Rover::Errata::WorkOrder.new(sealed: [A])
    wo.set_difference(["u64", "nope", 0], B, 1, window: "WX")
    wo.set_difference(["g", "x", 0], B, 1, window: "WY")
    wo.set_difference(B, A, 3)
    wo.set_difference(B, A, 9)
    before_u = snapshot(u)
    before_g = snapshot(g)
    r = vol.reconcile(wo)
    codes = r.issues.map(&:code)
    Assertions.equal("multi-problem rejected", :rejected, r.status)
    [:missing_column, :nan_value, :contradictory_constraint].each do |code|
      Assertions.include_code("batch collects #{code}", r, code)
    end
    Assertions.check("batch reports at least 3 issues", r.issues.size >= 3, codes.inspect)
    Assertions.equal("uint shard unchanged", before_u, snapshot(u))
    Assertions.equal("nan shard unchanged", before_g, snapshot(g))
  end

  # ---- 13. Volume merge helper preserves order and shards.
  def self.run_volume_merge
    puts "\n[12] volume merge helper"
    u1 = Rover::DataFrame.new({"a" => [1]}, types: {"a" => :uint64})
    u2 = Rover::DataFrame.new({"b" => [2]}, types: {"b" => :uint64})
    v1 = Rover::Errata::ConsolidatedVolume.new(shards: {"u1" => u1}, windows: [
      {id: "WA", entries: [{id: "l", reading: ["u1", "a", 0], baseline: ["u1", "a", 0], delta: 0}]}
    ])
    v2 = Rover::Errata::ConsolidatedVolume.new(shards: {"u2" => u2}, windows: [
      {id: "WB", entries: [{id: "l", reading: ["u2", "b", 0], baseline: ["u2", "b", 0], delta: 0}]}
    ])
    v1.merge(v2)
    Assertions.equal("merged window order", ["WA", "WB"], v1.windows.map(&:id))
    Assertions.check("merged shards registered", v1.shard("u2")&.frame == u2)
    Assertions.equal("merged occurrences", 4, v1.occurrences.size)
  end
end

success = GsbAcceptance.run
exit(success ? 0 : 1)
