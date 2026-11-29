import pytest

from glom import Glommer, Iter, S, Invoke, PathAccessError
from glom.core import glom, TargetRegistry, _FrozenRegistry


class Vendor:
    """A quote row. The registered 'get' handler decides which quote a
    path resolves to, so re-registering the handler changes versions."""
    def __init__(self, old_quote, new_quote):
        self.old_quote = old_quote
        self.new_quote = new_quote


class Page:
    def __init__(self, rows):
        self.rows = rows


class Catalog:
    def __init__(self, pages):
        self._pages = pages

    def iter_pages(self):
        for page in self._pages:
            yield page


def _build_catalog():
    # two pages, two rows each; old iteration picks the first row,
    # new iteration picks the second. The selected row's registered
    # get handler resolves 'quote' to 10/20 (old) or 110/120 (new).
    return Catalog([
        Page([Vendor(10, 100), Vendor(11, 110)]),
        Page([Vendor(20, 101), Vendor(21, 120)]),
    ])


def _old_iterate_page(page):
    return iter(page.rows[:1])


def _new_iterate_page(page):
    return iter(page.rows[1:])


def _old_get_quote(vendor, name):
    assert name == 'quote'
    return vendor.old_quote


def _new_get_quote(vendor, name):
    assert name == 'quote'
    return vendor.new_quote


def _make_versioned_glommer():
    glommer = Glommer()
    glommer.register(Catalog, iterate=Catalog.iter_pages)
    glommer.register(Page, iterate=_old_iterate_page)
    glommer.register(Vendor, get=_old_get_quote)
    return glommer


# outer Iter yields pages; each page is read with an inner Iter whose
# path access ('quote') goes through the registered get handler, and
# the tenant comes from this call's S scope
_RULE = Iter().map((
    Iter(Invoke('{}:{}'.format).specs(S.tenant, 'quote')),
    list,
))


def test_interleaved_streams_pin_their_open_version():
    glommer = _make_versioned_glommer()
    prepared = glommer.prepare(_RULE)

    east = glommer.stream(_build_catalog(), prepared, scope={'tenant': 'east'})
    assert next(east) == ['east:10']

    # swap both the page iteration handler and the row get handler
    glommer.register(Page, iterate=_new_iterate_page)
    glommer.register(Vendor, get=_new_get_quote)

    west = glommer.stream(_build_catalog(), prepared, scope={'tenant': 'west'})

    assert next(west) == ['west:110']
    assert next(east) == ['east:20']
    assert next(west) == ['west:120']


def test_stream_is_pinned_before_first_pull():
    glommer = _make_versioned_glommer()
    prepared = glommer.prepare(_RULE)

    # hand back the lazy result without pulling the first item
    east = glommer.stream(_build_catalog(), prepared, scope={'tenant': 'east'})

    glommer.register(Page, iterate=_new_iterate_page)
    glommer.register(Vendor, get=_new_get_quote)

    # the un-pulled stream still runs against the version at open time
    assert next(east) == ['east:10']
    assert next(east) == ['east:20']


def test_same_version_streams_share_one_snapshot():
    glommer = _make_versioned_glommer()
    registry = glommer.scope[TargetRegistry]

    first = registry.freeze()
    second = registry.freeze()
    assert first is second  # no per-stream registry copy

    glommer.register(Vendor, get=_new_get_quote)
    assert registry.freeze() is not first  # a new version makes a new snapshot


def test_lookup_count_does_not_grow_with_row_count():
    class Row:
        def __init__(self, value):
            self.value = value

    def measure(row_count):
        glommer = Glommer()
        glommer.register(Row, get=lambda row, name: getattr(row, name))
        prepared = glommer.prepare(Iter('value'))

        snapshot = glommer.scope[TargetRegistry].freeze()
        calls = []
        original = snapshot.get_handler

        def counting_handler(op, obj, path=None, raise_exc=True):
            calls.append((op, type(obj)))
            return original(op, obj, path=path, raise_exc=raise_exc)

        snapshot.get_handler = counting_handler
        try:
            rows = [Row(i) for i in range(row_count)]
            result = list(glommer.stream(rows, prepared))
        finally:
            snapshot.get_handler = original
        assert result == list(range(row_count))
        return len(calls)

    # one resolution per distinct (type, op), regardless of row count;
    # warmed rows are served from the bound-handler memo
    assert measure(100) == measure(10000) == 2


def test_snapshot_cannot_be_mutated():
    glommer = _make_versioned_glommer()
    snapshot = glommer.scope[TargetRegistry].freeze()
    assert isinstance(snapshot, _FrozenRegistry)
    with pytest.raises(RuntimeError):
        snapshot.register(Vendor, get=_new_get_quote)
    with pytest.raises(RuntimeError):
        snapshot.register_op('another_op')


def test_plain_callables_and_custom_specs_run_like_normal_execution():
    events = []

    def record(value):
        events.append(('callable', value))
        return value

    class CustomSpec:
        def glomit(self, target, scope):
            events.append(('custom-enter', target))
            quote = scope[glom](target, 'quote', scope)
            events.append(('custom-exit', quote))
            return quote

    glommer = _make_versioned_glommer()
    seen_objects = []

    def spying_iterate(page):
        seen_objects.append(id(page))
        return _old_iterate_page(page)

    glommer.register(Page, iterate=spying_iterate)
    rule = Iter().map((Iter((CustomSpec(), record)), list))
    prepared = glommer.prepare(rule)

    catalog = _build_catalog()
    out = list(glommer.stream(catalog, prepared, scope={'tenant': 'east'}))
    assert out == [[10], [20]]

    # the registered handler received the real page objects, in order
    assert seen_objects == [id(page) for page in catalog._pages]

    # call order matches a normal, non-prepared run pinned to the same version
    expected_events = list(events)
    other = _make_versioned_glommer()
    other.register(Page, iterate=spying_iterate)
    events.clear()
    seen_objects.clear()
    list(other.glom(catalog, rule, scope={'tenant': 'east'}))
    assert events == expected_events


def test_exceptions_match_normal_execution():
    class Boom(Exception):
        pass

    def raising_get(vendor, name):
        raise Boom('quote unavailable')

    glommer = Glommer()
    glommer.register(Catalog, iterate=Catalog.iter_pages)
    glommer.register(Page, iterate=_old_iterate_page)
    glommer.register(Vendor, get=raising_get)
    prepared = glommer.prepare(Iter().map((Iter('quote'), list)))

    with pytest.raises(PathAccessError) as prepared_exc:
        list(glommer.stream(_build_catalog(), prepared, scope={'tenant': 'east'}))

    other = Glommer()
    other.register(Catalog, iterate=Catalog.iter_pages)
    other.register(Page, iterate=_old_iterate_page)
    other.register(Vendor, get=raising_get)
    with pytest.raises(PathAccessError) as plain_exc:
        list(other.stream(_build_catalog(), Iter().map((Iter('quote'), list))))

    # the original exception raised by the handler is preserved identically
    assert isinstance(prepared_exc.value.exc, Boom)
    assert str(prepared_exc.value.exc) == str(plain_exc.value.exc)


class _ContextProbe:
    """A custom spec that (a) keeps evaluating in the enclosing stream's
    context, and (b) opens its own brand-new stream as a callback."""
    def __init__(self, glommer, prepared):
        self.glommer = glommer
        self.prepared = prepared

    def glomit(self, target, scope):
        in_context = scope[glom](target, 'quote', scope)
        new_stream = next(self.glommer.stream([target], self.prepared))
        return in_context, new_stream


def test_custom_spec_keeps_stream_registry_but_new_stream_uses_current_version():
    glommer = _make_versioned_glommer()
    prepared = glommer.prepare(Iter('quote'))
    # the enclosing rule is itself prepared so its registry is frozen
    enclosing = glommer.prepare(Iter(_ContextProbe(glommer, prepared)))

    # an old-version stream, opened and left un-pulled
    probe_stream = glommer.stream(
        [Vendor(10, 110)], enclosing, scope={'tenant': 'east'})

    # by the time the probe actually evaluates, the live registry moved on
    glommer.register(Vendor, get=_new_get_quote)

    in_context, from_new_stream = next(probe_stream)
    assert in_context == 10          # enclosing stream stays on its frozen version
    assert from_new_stream == 110    # the callback's new stream opens at current version


def test_prepared_rule_on_another_glommer_uses_that_registry():
    first = _make_versioned_glommer()
    prepared = first.prepare((Iter('quote'), list))
    target = [Vendor(10, 110)]

    second = Glommer()
    second.register(Vendor, get=_new_get_quote)

    # the same prepared object obeys the second Glommer's own registry
    assert second.glom(target, prepared) == [110]
    assert list(second.stream(target, prepared)) == [110]

    # while the original Glommer is unaffected
    assert list(first.stream(target, prepared)) == [10]


def test_prepare_is_idempotent_and_keeps_underlying_spec():
    glommer = _make_versioned_glommer()
    prepared = glommer.prepare(_RULE)
    assert glommer.prepare(prepared) is prepared
    assert prepared.spec is _RULE
    assert repr(prepared).startswith('_PreparedSpec(')

    other = _make_versioned_glommer()
    re_prepared = other.prepare(prepared)
    assert re_prepared is not prepared
    assert re_prepared.glommer is other
    assert re_prepared.spec is _RULE


def test_module_level_glom_unwraps_prepared_spec():
    glommer = Glommer()
    prepared = glommer.prepare(Iter('quote'))
    # outside its preparing Glommer the wrapper delegates to the
    # underlying spec against the current (module-level) registration
    assert list(glom([{'quote': 5}], prepared)) == [5]


def test_first_seen_type_uses_the_stream_frozen_version():
    from glom import UnregisteredTarget

    class LateType:
        # not iterable by default; support gets registered later
        def rows(self):
            return [1, 2]

    glommer = Glommer()  # LateType has no iterate handler at this version
    prepared = glommer.prepare(Iter())  # bare Iter stays lazy until pulled

    # opened lazily; LateType is not resolved until the first pull
    old_stream = glommer.stream(LateType(), prepared)

    glommer.register(LateType, iterate=lambda obj: iter(obj.rows()))

    # a stream opened after the change resolves LateType normally
    assert list(glommer.stream(LateType(), prepared)) == [1, 2]

    # the already-open stream keeps the old snapshot, which never
    # learned LateType even though this is its first encounter
    with pytest.raises(UnregisteredTarget):
        list(old_stream)


def test_glom_accepts_user_scope_alongside_prepared_spec():
    glommer = _make_versioned_glommer()
    prepared = glommer.prepare(
        (Iter(Invoke('{}:{}'.format).specs(S.tenant, 'quote')), list))
    target = [Vendor(10, 110)]
    # scope kwarg must not collide with the internal scope plumbing
    assert glommer.glom(target, prepared, scope={'tenant': 'east'}) == ['east:10']


def test_prepared_glom_also_pins_open_version_without_streaming():
    glommer = _make_versioned_glommer()
    prepared = glommer.prepare((Iter('quote'), list))
    target = [Vendor(10, 110)]
    assert glommer.glom(target, prepared) == [10]

    glommer.register(Vendor, get=_new_get_quote)
    # a glom() call opened after the change uses the current version
    assert glommer.glom(target, prepared) == [110]
