require_relative 'helper'

class DataPinTest < Minitest::Test
  PARTIALS = {
    outer: "{{u}}{{>inner}}{{w}}",
    inner: "{{v}}",
    same_outer: "P:{{a}}{{>same_inner}}",
    same_inner: "I:{{a}}"
  }.freeze

  class FailingMustache < Mustache
    attr_accessor :fail_values

    def initialize(*)
      super
      @fail_values = []
    end

    def escape(value)
      raise "format failure for #{value.inspect}" if @fail_values.include?(value)
      super
    end
  end

  def build_view(template, klass = Mustache)
    view = klass.new
    view.template = template
    view.define_singleton_method(:partial) do |name|
      PARTIALS.fetch(name.to_sym)
    end
    view
  end

  def bind(view, fragments)
    stream = Mustache::FragmentStream.new(fragments)
    view.context.bind_fragment_stream(stream)
    stream
  end

  def test_each_column_claims_one_fragment_and_nil_false_are_definite
    view = build_view("{{a}}|{{b}}|{{c}}|{{d}}")
    view[:b] = 'outer-b'
    view[:d] = 'outer-d'

    stream = bind(view, [
      { a: 'one' },
      { b: nil },
      { c: false },
      {}
    ])

    assert_equal "one||false|outer-d", view.render
    assert_equal 4, stream.claimed

    keys = view.context.journal.map { |entry| entry[:key] }
    assert_equal [:a, :b, :c, :d], keys
    assert_equal ['one', nil, false, 'outer-d'],
                 view.context.journal.map { |entry| entry.key?(:value) ? entry[:value] : entry[:default] }
    assert_equal [0, 0, 0, 4], view.context.journal.map { |entry| entry[:hit_depth] }
    assert_equal [3, 4, 5, 6], view.context.journal.map { |entry| entry[:fetch_depth] }
  end

  def test_nil_and_false_in_fragment_shadow_outer_frames
    view = build_view("{{b}}|{{c}}")
    view[:b] = 'outer-b'
    view[:c] = 'outer-c'

    bind(view, [{ b: nil }, { c: false }])

    assert_equal "|false", view.render
  end

  def test_dot_notation_stays_inside_claimed_fragment
    view = build_view("{{item.name}}|{{item.name}}")
    stream = bind(view, [
      { item: { name: 'first' } },
      { item: { name: 'second' } }
    ])

    assert_equal "first|second", view.render
    assert_equal 2, stream.claimed
  end

  def test_dot_notation_falls_back_when_fragment_lacks_key
    view = build_view("{{item.name}}")
    view[:item] = { name: 'outer' }
    bind(view, [{}])

    assert_equal 'outer', view.render
  end

  def test_dot_notation_with_nil_intermediate_never_touches_outer
    view = build_view("{{item.name}}")
    view[:item] = { name: 'outer' }
    stream = bind(view, [{ item: nil }])

    assert_equal '', view.render
    assert_equal 1, stream.claimed
  end

  def test_same_partial_field_at_outer_and_inner_gets_distinct_values
    view = build_view("{{>same_outer}}")
    stream = bind(view, [{ a: 1 }, { a: 2 }])

    assert_equal "P:1I:2", view.render
    assert_equal 2, stream.claimed

    entries = view.context.journal
    assert_equal [:a, :a], entries.map { |e| e[:key] }
    assert_equal [1, 2], entries.map { |e| e[:fetch_depth] }
    assert_equal [0, 0], entries.map { |e| e[:hit_depth] }
    assert_equal [1, 2], entries.map { |e| e[:value] }
  end

  def test_retry_replays_visited_lookups_without_new_claims
    view = build_view("{{>same_outer}}")
    stream = bind(view, [{ a: 1 }, { a: 2 }])

    assert_equal "P:1I:2", view.render
    view.context.retry_row
    assert_equal "P:1I:2", view.render
    assert_equal 2, stream.claimed
    view.context.complete_row
  end

  def test_retry_same_row_replays_u_v_and_new_position_claims_w
    view = build_view("{{>outer}}", FailingMustache)
    frag_u = { u: 'U' }
    frag_v = { v: 'V' }
    frag_w = { w: 'W' }
    frag_x = { x: 'X' }
    stream = bind(view, [frag_u, frag_v, frag_w, frag_x])

    view.fail_values = ['V']
    error = assert_raises(RuntimeError) { view.render }
    assert_match(/format failure/, error.message)
    assert_equal 2, stream.claimed
    assert_equal [frag_u, frag_v], view.context.journal.map { |e| e[:fragment] }

    view.fail_values = []
    view.context.retry_row
    assert_equal 'UVW', view.render
    assert_equal 3, stream.claimed
    assert_equal [frag_u, frag_v, frag_w], view.context.journal.map { |e| e[:fragment] }
    assert_equal ['U', 'V', 'W'], view.context.journal.map { |e| e[:value] }
    view.context.complete_row

    view.context.begin_row
    view.template = "{{x}}"
    assert_equal 'X', view.render
    assert_equal 4, stream.claimed
    assert_equal [frag_x], view.context.journal.map { |e| e[:fragment] }
  end

  def test_returned_row_lets_next_row_claim_w_and_leaked_frames_vanish
    view = build_view("{{>outer}}", FailingMustache)
    frag_u = { u: 'U' }
    frag_v = { v: 'V', secret: 'leaked' }
    frag_w = { w: 'W' }
    frag_x = { x: 'X' }
    view[:secret] = 'outer-secret'
    stream = bind(view, [frag_u, frag_v, frag_w, frag_x])

    view.fail_values = ['V']
    assert_raises(RuntimeError) { view.render }
    assert_equal 2, stream.claimed

    view.context.return_row
    assert_empty view.context.journal

    view.context.begin_row
    view.fail_values = []
    view.template = "{{w}}{{x}}{{secret}}"
    assert_equal 'WXouter-secret', view.render
    assert_equal 4, stream.claimed
    assert_equal [frag_w, frag_x], view.context.journal.map { |e| e[:fragment] }.first(2)
  end

  def test_replay_conflict_on_changed_key_is_locatable_and_keeps_pins
    view = build_view("{{a}}{{b}}")
    frag_a = { a: 1 }
    frag_b = { b: 2 }
    stream = bind(view, [frag_a, frag_b])

    view.render
    assert_equal 2, stream.claimed

    view.context.retry_row
    view.template = "{{c}}{{b}}"
    conflict = assert_raises(Mustache::ReplayConflict) { view.render }
    assert_equal 0, conflict.position
    assert_equal :a, conflict.expected_key
    assert_equal :c, conflict.actual_key

    assert_equal 2, stream.claimed
    assert_equal [frag_a, frag_b], view.context.journal.map { |e| e[:fragment] }
    assert_equal [:a, :b], view.context.journal.map { |e| e[:key] }
  end

  def test_replay_conflict_on_changed_branch_at_completion
    view = build_view("{{a}}")
    stream = bind(view, [{ a: 1 }])

    view.render
    view.context.retry_row
    view.template = "static only"
    view.render

    conflict = assert_raises(Mustache::ReplayConflict) { view.context.complete_row }
    assert_equal 0, conflict.position
    assert_equal :a, conflict.expected_key
    assert_equal 1, stream.claimed
  end

  def test_replay_ignores_hash_default_proc_caching_and_nil_fallback
    caching = Hash.new { |hash, key| hash[key] = "default-#{key}" }
    view = build_view("{{z}}")
    stream = bind(view, [caching])

    assert_equal 'default-z', view.render
    caching.delete(:z)

    view.context.retry_row
    assert_equal 'default-z', view.render
    assert_equal 1, stream.claimed

    outer_view = build_view("{{q}}")
    outer_view[:q] = 'first-outer'
    bind(outer_view, [{}])
    assert_equal 'first-outer', outer_view.render
    outer_view[:q] = 'second-outer'
    outer_view.context.retry_row
    assert_equal 'first-outer', outer_view.render
  end

  def test_exhausted_stream_raises_fragment_exhausted
    stream = Mustache::FragmentStream.new([{ a: 1 }])
    assert_equal({ a: 1 }, stream.next_fragment)
    assert_raises(Mustache::FragmentExhausted) { stream.next_fragment }
  end

  def test_exhausted_stream_falls_back_to_outer_frames_for_remaining_columns
    view = build_view("{{a}}{{b}}")
    view[:b] = 'outer-b'
    stream = bind(view, [{ a: 1 }])

    assert_equal '1outer-b', view.render
    assert_equal 1, stream.claimed
  end

  def test_replay_preserves_context_miss_raise
    view = Mustache.new
    view.raise_on_context_miss = true
    view.template = "{{missing}}"
    stream = bind(view, [{}])

    assert_raises(Mustache::ContextMiss) { view.render }
    view.context.retry_row
    assert_raises(Mustache::ContextMiss) { view.render }
    assert_equal 1, stream.claimed
  end

  def test_unbind_restores_ordinary_behavior
    view = build_view("{{a}}")
    stream = bind(view, [{ a: 1 }])
    assert_equal '1', view.render

    view.context.unbind_fragment_stream
    view.template = "{{a}}"
    view[:a] = 'plain'
    assert_equal 'plain', view.render
    assert_nil view.context.fragment_stream
    assert_empty view.context.journal
    assert_equal 1, stream.claimed
  end

  def test_unbound_context_keeps_ordinary_lookup_behavior
    view = build_view("{{a}}|{{b}}")
    view[:a] = 'plain'

    assert_equal 'plain|', view.render
    assert_empty view.context.journal
    assert_nil view.context.fragment_stream
  end

  def test_batch_reuses_context_across_rows_with_independent_journals
    view = build_view("{{a}}")
    stream = bind(view, [{ a: 1 }, { a: 2 }, { a: 3 }])

    assert_equal '1', view.render
    view.context.complete_row
    view.context.begin_row
    assert_equal '2', view.render
    view.context.complete_row
    view.context.begin_row
    assert_equal '3', view.render
    assert_equal 3, stream.claimed
    assert_equal [:a], view.context.journal.map { |e| e[:key] }
  end
end
