"""
Tests for the non-destructive preflight walk.
"""

import io
import math

import pytest

import rfc8785
import rfc8785._impl as impl
import rfc8785._preflight as preflight_impl


def _shared_nan() -> dict:
    return {"A": {"bad": math.nan}, "B": {"bad": math.nan}}


def test_path_helpers_do_not_render_bad_keys():
    bad_key = chr(0xD800)
    value = {bad_key: {"bad": math.nan}}

    report = rfc8785.preflight(value)
    path = report.errors[1].path

    assert path.parent.to_tuple() == path.to_tuple()[:1]
    assert path.up(1) == path.parent
    assert path.depth == 2
    assert path.key is path[-1]
    assert path[-2:] == path
    assert isinstance(path[-2:], preflight_impl.Path)
    assert path.string == str(path)
    assert path.to_list() == list(path.to_tuple())
    assert path != "/x"
    assert path.to_dotted().startswith("<unprintable-key #0>.bad")
    assert path == str(path)


def test_shared_object_reports_each_path():
    nan = math.nan
    shared = {"bad": nan}
    value = {"A": shared, "B": shared}

    report = rfc8785.preflight(value)

    assert report.total == 2
    assert not report.ok
    assert [error.path.to_tuple() for error in report.errors] == [("A", "bad"), ("B", "bad")]
    assert all(error.kind == "value" for error in report.errors)
    assert all(error.code == "float_domain" for error in report.errors)


def test_cycle_reports_back_edge_and_target():
    value = {"self": None}
    value["self"] = value

    report = rfc8785.preflight(value)

    assert report.total == 1
    (error,) = report.errors
    assert error.kind == "cycle"
    assert error.path.to_tuple() == ("self",)
    assert error.target.to_tuple() == ()
    assert error.edge == "self"
    assert error.path.parent == ()
    assert error.path.depth == 1


def test_bad_key_and_value_are_reported_together():
    bad_key = "x\ud800y"
    value = {bad_key: "value under bad key", "a": 2**60}

    report = rfc8785.preflight(value)

    assert report.total == 2
    value_error, key_error = report.errors

    assert value_error.kind == "value"
    assert value_error.code == "integer_domain"
    assert value_error.path.to_tuple() == ("a",)

    assert key_error.kind == "key"
    assert key_error.code == "invalid_key_string"
    assert key_error.key == bad_key
    assert all(part != bad_key for part in key_error.path.to_tuple())
    expected = "$[<unprintable-key #0>]"
    assert str(key_error.path) == expected
    assert str(key_error).startswith("key at ")

    with pytest.raises(ValueError):
        key_error.path.to_json_pointer()

    rendered = key_error.to_dict()
    assert rendered["key_index"] == 0
    assert rendered["key_is_string"] is True
    assert rendered["key_printable"] is False
    assert rendered["key_repr"] == ascii(bad_key)
    assert bad_key not in repr({k: v for k, v in rendered.items() if k != "key_repr"})


def test_value_under_bad_key_is_still_checked():
    bad_key = "\ud800"
    value = {bad_key: {"bad": math.nan}}

    report = rfc8785.preflight(value)

    assert report.total == 2
    key_error, value_error = report.errors
    assert key_error.kind == "key"
    assert value_error.kind == "value"
    assert value_error.path.to_tuple()[1:] == ("bad",)
    assert isinstance(value_error.path.to_tuple()[0], preflight_impl._BadKeySegment)


def test_nonstring_key_is_not_rendered():
    value = {1: math.nan}

    report = rfc8785.preflight(value)

    assert report.total == 2
    key_error, value_error = report.errors
    assert key_error.kind == "key"
    assert key_error.code == "invalid_key_type"
    assert key_error.key_index == 0
    assert value_error.kind == "value"


def test_good_value_passes_and_serializes_unchanged():
    value = {"b": [1, 2, 3], "a": {"x": "y"}, "c": None}

    report = rfc8785.preflight(value)

    assert report.ok
    assert report.total == 0
    assert list(report.errors) == []
    assert rfc8785.dumps(value) == b'{"a":{"x":"y"},"b":[1,2,3],"c":null}'


def test_preflight_does_not_soften_dumps():
    nan = math.nan
    value = {"bad": nan}

    report = rfc8785.preflight(value)
    assert report.total == 1

    with pytest.raises(impl.FloatDomainError):
        rfc8785.dumps(value)


def test_order_is_utf16be_and_bad_keys_follow_in_insertion_order():
    first_bad = chr(0xD800) + "x"
    second_bad = chr(0xD801) + "y"
    value = {
        "€": math.nan,
        "\r": math.inf,
        "1": -math.inf,
        first_bad: "bad",
        second_bad: "also bad",
        "": "empty",
    }

    report = rfc8785.preflight(value)

    assert report.total == 5
    assert [error.path.to_tuple()[:1] for error in report.errors[:3]] == [
        ("\r",),
        ("1",),
        ("€",),
    ]
    assert [error.path[0].key for error in report.errors[3:]] == [first_bad, second_bad]
    assert [error.kind for error in report.errors] == [
        "value",
        "value",
        "value",
        "key",
        "key",
    ]


def test_small_graph_path_specific_cycles_and_shared_values():
    nan = math.nan
    s: dict = {"up": None}
    jia = {"s": s, "bad": nan}
    s["up"] = jia
    yi = {"s": s}
    value = {"A": jia, "B": yi}

    report = rfc8785.preflight(value)

    assert report.total == 4
    assert [(error.kind, error.path.to_tuple()) for error in report.errors] == [
        ("value", ("A", "bad")),
        ("cycle", ("A", "s", "up")),
        ("value", ("B", "s", "up", "bad")),
        ("cycle", ("B", "s", "up", "s")),
    ]

    first_cycle = report.errors[1]
    assert first_cycle.target == ("A",)
    assert first_cycle.edge == "up"

    second_cycle = report.errors[3]
    assert second_cycle.target == ("B", "s")
    assert second_cycle.edge == "s"


def test_repeated_good_subtree_is_inspected_once():
    shared = {"a": [1, 2, 3], "b": {"c": 4.5}}
    value = {str(i): shared for i in range(100)}

    engine = preflight_impl._Engine(value)
    inspect_calls = 0
    original_inspect = engine._inspect

    def counting_inspect(obj):
        nonlocal inspect_calls
        inspect_calls += 1
        return original_inspect(obj)

    engine._inspect = counting_inspect  # type: ignore[method-assign]
    assert engine.count(value) == 0

    assert inspect_calls == len(engine._nodes)
    assert inspect_calls < 100


def test_report_is_iterable_and_indexable():
    value = {"a": math.nan, "b": math.inf}

    report = rfc8785.preflight(value)

    assert len(report) == 2
    assert report[0].path == ("a",)
    assert report[-1].path == ("b",)
    assert list(report[0:2]) == list(report.errors)
    assert list(report.errors[0:2]) == list(report.errors)
    assert list(report.errors[::2]) == [report.errors[0]]
    assert report["total"] == 2
    assert report["ok"] is False
    with pytest.raises(KeyError):
        report["missing"]
    with pytest.raises(IndexError):
        report.errors[2]


def test_page_metadata():
    value = {str(i): math.nan for i in range(7)}

    report = rfc8785.preflight(value, page_size=3)

    assert report.total == 7
    assert report.total() == 7
    assert report.count() == 7
    assert report.error_count == 7
    assert report.total_pages == 3
    assert report.page_count() == 3
    assert report.page_count(7) == 1
    assert list(report.pages) == [0, 1, 2]

    first = report.page(0)
    assert len(first) == 3
    assert first.total == 7
    assert first.number == 0
    assert first.size == 3
    assert first.start == 0
    assert first.stop == 3
    assert first.page_count == 3
    assert first.has_next and not first.has_previous and not first.is_last

    last = report.last_page()
    assert len(last) == 1
    assert last.number == 2
    assert last.has_previous and last.is_last
    assert last[0].path == ("6",)

    assert report.page(3) == []
    assert report.page(-4) == []
    assert report.page(-1)[0].path == ("6",)
    assert report.get_page(1, 3)[0].path == ("3",)
    assert report.page(page=1, size=3)[0].path == ("3",)
    assert report.page(offset=3, limit=3)[0].path == ("3",)

    with pytest.raises(ValueError):
        rfc8785.preflight(value, page_size=0)
    with pytest.raises(ValueError):
        report.page_count(0)
    with pytest.raises(ValueError):
        report.page(0, 0)


def test_large_shared_subtree_last_page_is_direct():
    nan = math.nan
    leaf = {"bad": nan}
    node = leaf
    for _ in range(24):
        node = {"a": node, "b": node}

    report = rfc8785.preflight(node)

    assert report.total == 2**24
    assert report.total_pages == math.ceil(2**24 / report.page_size)

    page = report.page(2**24 - 1, 1)

    assert len(page) == 1
    error = page[0]
    assert error.kind == "value"
    assert error.path.to_tuple() == ("b",) * 24 + ("bad",)
    assert page.total == 2**24


def test_all_leaf_errors_available_from_pages():
    nan = math.nan
    value = {"a": {"bad": nan}, "b": {"bad": nan}}

    report = rfc8785.preflight(value, page_size=1)

    assert report.total_pages == 2
    assert [error.path.to_tuple() for error in report.page(0)] == [("a", "bad")]
    assert [error.path.to_tuple() for error in report.page(1)] == [("b", "bad")]


def test_helper_entrypoints():
    value = {"bad": math.nan}

    assert rfc8785.validate(value).total == 1
    assert rfc8785.check(value).total == 1
    assert rfc8785.preflight_page(value, 0).total == 1
    assert rfc8785.preflight(value) == rfc8785.preflight(value)
    assert rfc8785.count_errors(value) == 1
    assert [path.to_tuple() for path in rfc8785.error_paths(value)] == [("bad",)]
    assert len(list(rfc8785.iter_errors(value))) == 1

    report = rfc8785.preflight(value)
    with pytest.raises(rfc8785.PreflightFailure) as raised:
        report.raise_for_errors()
    assert raised.value.report is report
    assert isinstance(raised.value, impl.CanonicalizationError)

    assert rfc8785.preflight({}).raise_for_errors() is None
    assert rfc8785.preflight({}).total() == 0


def test_error_as_exception_matches_library_types():
    with pytest.raises(impl.FloatDomainError):
        raise rfc8785.preflight({"x": math.nan}).first_error.as_exception()

    with pytest.raises(impl.IntegerDomainError):
        raise rfc8785.preflight({"x": 2**60}).first_error.as_exception()

    key_error = rfc8785.preflight({chr(0xD800): 1}).first_error
    with pytest.raises(impl.CanonicalizationError):
        raise key_error.as_exception()


def test_report_conveniences():
    value = {"a": math.nan, "b": math.inf}

    report = rfc8785.preflight(value, page_size=1)

    assert report.has_errors and report.failed
    assert report.first.path == ("a",)
    assert report.last.path == ("b",)
    assert report.last_error is report.last
    assert report.at(1) == report.last
    assert len(list(report.paginate())) == 2
    assert [len(page) for page in report.paginate()] == [1, 1]
    assert report.to_dict()["total"] == 2
    assert report.get("missing") is None
    assert dict(report.items())["ok"] is False


def test_preflight_bytes_gate():
    good = {"b": 2, "a": 1}

    assert rfc8785.preflight_bytes(good) == rfc8785.dumps(good) == b'{"a":1,"b":2}'
    assert rfc8785.preflight_dumps(good) == rfc8785.dumps(good)

    buffer = io.BytesIO()
    rfc8785.preflight_dump(good, buffer)
    assert buffer.getvalue() == rfc8785.dumps(good)

    with pytest.raises(impl.CanonicalizationError):
        rfc8785.preflight_bytes({"bad": math.nan})
    with pytest.raises(impl.CanonicalizationError):
        rfc8785.preflight_dumps({"bad": math.inf})
    with pytest.raises(impl.CanonicalizationError):
        rfc8785.preflight_dump({"bad": 2**60}, io.BytesIO())


def test_root_scalar_and_unsupported_value():
    assert rfc8785.preflight(math.nan).total == 1
    assert rfc8785.preflight(math.nan).errors[0].path.to_tuple() == ()

    report = rfc8785.preflight({"x": {1, 2}})
    assert report.total == 1
    assert report.errors[0].code == "unsupported_type"


def test_cycles_count_does_not_repeat_ancestor_errors():
    nan = math.nan
    value: dict = {"bad": nan}
    value["again"] = value

    report = rfc8785.preflight(value)

    assert report.total == 2
    assert [(error.kind, error.path.to_tuple()) for error in report.errors] == [
        ("cycle", ("again",)),
        ("value", ("bad",)),
    ]
