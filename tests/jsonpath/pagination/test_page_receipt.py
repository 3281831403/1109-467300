from jsonpath_ng import ArchiveSource
from jsonpath_ng import find_page
from jsonpath_ng import PageReceipt
from jsonpath_ng import parse
from jsonpath_ng import resume_page
from jsonpath_ng import VersionedSource
from jsonpath_ng.exceptions import CursorMismatchError
from jsonpath_ng.exceptions import InvalidReceiptError
from jsonpath_ng.exceptions import QueryMismatchError
from jsonpath_ng.exceptions import ReceiptError
from jsonpath_ng.exceptions import SourceMismatchError
from jsonpath_ng.exceptions import SourceUnavailableError
from jsonpath_ng.jsonpath import Descendants
from jsonpath_ng.jsonpath import Fields
from jsonpath_ng.jsonpath import Root


def test_pages_reproduce_find_order_and_duplicates():
    path = Descendants(Root(), Fields("id", "id"))
    data = [{"id": 7, "name": "first"}, {"id": 7, "name": "second"}]

    expected = [(match.value, str(match.full_path)) for match in path.find(data)]
    assert expected == [(7, "[0].id"), (7, "[0].id"), (7, "[1].id"), (7, "[1].id")]

    collected = []
    receipt = None
    while True:
        page = find_page(path, data, page_size=1, receipt=receipt)
        collected.extend((match.value, str(match.full_path)) for match in page)
        receipt = PageReceipt.from_json(page.receipt.to_json())
        if page.done:
            break

    assert collected == expected


def test_resume_returns_real_parent_and_keeps_order():
    path = Descendants(Root(), Fields("id", "id"))
    data = [{"id": 7, "name": "first"}, {"id": 7, "name": "second"}]

    first = find_page(path, data, page_size=1)

    receipt = PageReceipt.from_json(first.receipt.to_json())
    second = resume_page(receipt, data, page_size=1)

    assert [match.value for match in second] == [7]
    assert str(second[0].full_path) == "[0].id"
    assert second[0].context.value == {"id": 7, "name": "first"}


def test_pinned_version_survives_the_ordinary_path_switch():
    first_document = [{"id": 7, "order": 0}, {"id": 7, "order": 1}]
    second_document = [{"id": 9, "order": 2}, {"id": 9, "order": 3}]
    source = VersionedSource(
        {"G1": first_document, "G2": second_document}, current="G1"
    )

    path = Descendants(Root(), Fields("id", "id"))
    first = find_page(path, source, page_size=1)
    assert first.receipt.source_version == "G1"

    source.current = "G2"
    receipt = PageReceipt.from_json(first.receipt.to_json())
    second = find_page(path, source, page_size=1, receipt=receipt)

    assert second.receipt.source_version == "G1"
    assert second[0].context.value == {"id": 7, "order": 0}


def test_switching_to_a_reordered_document_is_rejected():
    first_document = [{"id": 7, "order": 0}, {"id": 7, "order": 1}]
    reordered = [{"id": 7, "order": 1}, {"id": 7, "order": 0}]
    path = Descendants(Root(), Fields("id", "id"))

    first = find_page(path, first_document, page_size=1)
    receipt = PageReceipt.from_json(first.receipt.to_json())
    receipt["source_version"] = None

    try:
        find_page(path, reordered, page_size=1, receipt=receipt)
    except CursorMismatchError:
        pass
    else:  # pragma: no cover
        raise AssertionError("A reordered document must not be accepted.")


def test_a_different_query_is_rejected():
    path = Descendants(Root(), Fields("id", "id"))
    data = [{"id": 7}]
    first = find_page(path, data, page_size=1)
    receipt = PageReceipt.from_json(first.receipt.to_json())

    try:
        find_page(parse("$..id"), data, page_size=1, receipt=receipt)
    except QueryMismatchError:
        pass
    else:  # pragma: no cover
        raise AssertionError("A different query must not resume a receipt.")


def test_a_missing_source_is_rejected():
    path = Descendants(Root(), Fields("id", "id"))
    first = find_page(path, [{"id": 7}], page_size=1)
    receipt = PageReceipt.from_json(first.receipt.to_json())

    try:
        find_page(path, None, page_size=1, receipt=receipt)
    except SourceUnavailableError:
        pass
    else:  # pragma: no cover
        raise AssertionError("A missing source must not resume a receipt.")


def test_a_changed_file_is_rejected(tmp_path):
    document = tmp_path / "orders.json"
    document.write_text('[{"id": 7, "order": 0}, {"id": 7, "order": 1}]')

    path = Descendants(Root(), Fields("id", "id"))
    first = find_page(path, str(document), page_size=1)
    receipt = PageReceipt.from_json(first.receipt.to_json())

    document.write_text('[{"id": 7, "order": 1}, {"id": 7, "order": 0}]')

    try:
        find_page(path, str(document), page_size=1, receipt=receipt)
    except SourceMismatchError:
        pass
    else:  # pragma: no cover
        raise AssertionError("A changed file must not be accepted.")


def test_malformed_receipt_is_rejected():
    try:
        PageReceipt.from_json('{"format": "another-format"}')
    except InvalidReceiptError:
        pass
    else:  # pragma: no cover
        raise AssertionError("A malformed receipt must be rejected.")


def test_a_full_page_can_finish_on_the_following_empty_page():
    path = parse("$[*]")
    data = [1, 2, 3]
    page = find_page(path, data, page_size=3)
    assert not page.done
    assert [match.value for match in page] == [1, 2, 3]
    assert page.position == 3

    receipt = PageReceipt.from_json(page.receipt.to_json())
    again = find_page(path, data, page_size=3, receipt=receipt)
    assert again.done
    assert list(again) == []


def test_a_receipt_loaded_from_disk_continues_in_another_process(tmp_path):
    document = tmp_path / "orders.json"
    document.write_text('[{"id": 7, "order": 0}, {"id": 7, "order": 1}]')
    receipt_path = tmp_path / "receipt.json"

    path = Descendants(Root(), Fields("id", "id"))
    first = find_page(path, str(document), page_size=1)
    first.receipt.save(receipt_path)

    # A new PageReceipt object stands in for the next process's fresh state.
    loaded = PageReceipt.load(receipt_path)
    second = resume_page(loaded, str(document), page_size=1)

    assert [match.value for match in second] == [7]
    assert str(second[0].full_path) == "[0].id"
    assert second[0].context.value == {"id": 7, "order": 0}
    assert second.receipt.expression_repr == repr(path)


def test_the_query_text_survives_a_round_trip():
    path = Descendants(Root(), Fields("id", "id"))
    data = [{"id": 7}]
    first = find_page(path, data, page_size=1)

    assert first.receipt.expression == "($..id,id)"
    receipt = PageReceipt.from_json(first.receipt.to_json())
    assert receipt.expression == first.receipt.expression


def test_page_aliases_match_the_canonical_entry_point():
    path = Descendants(Root(), Fields("id", "id"))
    data = [{"id": 7}, {"id": 7}]

    assert [match.value for match in path.find_page(data, 1)] == [7]
    assert [match.value for match in path.page(data, 1)] == [7]
    assert [match.value for match in path.find_paginated(data, 1).page()] == [7]


def test_wildcard_and_slice_pages_match_find():
    data = {"a": [10, 20, 30, 40], "b": {"c": 50}}
    for query in ("$..*", "$.a[1:3]", "$.a[::2]", "$.*"):
        path = __import__("jsonpath_ng").parse(query)
        expected = [(match.value, str(match.full_path)) for match in path.find(data)]
        collected = []
        receipt = None
        while True:
            page = find_page(path, data, page_size=2, receipt=receipt)
            collected.extend((match.value, str(match.full_path)) for match in page)
            receipt = PageReceipt.from_json(page.receipt.to_json())
            if page.done:
                break
        assert collected == expected, query


def test_a_receipt_loads_from_a_pathlike_object(tmp_path):
    data = [{"id": 7}, {"id": 7}]
    path = Descendants(Root(), Fields("id", "id"))
    first = find_page(path, data, page_size=1)

    receipt_path = tmp_path / "receipt.json"
    first.receipt.write(receipt_path)

    receipt = PageReceipt.read(receipt_path)
    second = find_page(path, data, page_size=1, receipt=receipt)
    assert [match.value for match in second] == [7]
    assert str(second[0].full_path) == "[0].id"


def test_a_versioned_source_can_expose_loaded_versions():
    class Source:
        version_id = "G1"

        def __init__(self):
            self.documents = {
                "G1": [{"id": 7, "name": "first"}, {"id": 7, "name": "second"}],
                "G2": [{"id": 7, "name": "second"}, {"id": 7, "name": "first"}],
            }

        def open(self, version=None):
            return self.documents[version or self.version_id]

    source = Source()
    path = Descendants(Root(), Fields("id", "id"))
    first = find_page(path, source, page_size=1)
    assert first.receipt.source_version == "G1"

    source.version_id = "G2"
    receipt = PageReceipt.from_json(first.receipt.to_json())
    second = find_page(path, source, page_size=1, receipt=receipt)
    assert second.receipt.source_version == "G1"
    assert second[0].context.value == {"id": 7, "name": "first"}


def test_alias_source_names():
    assert ArchiveSource is VersionedSource


def test_a_missing_version_is_rejected():
    source = VersionedSource({"G1": [{"id": 7}, {"id": 7}]}, current="G1")
    path = Descendants(Root(), Fields("id", "id"))
    first = find_page(path, source, page_size=1)

    source.versions.pop("G1")
    source.current = "G2"
    source.versions["G2"] = [{"id": 7}, {"id": 7}]

    receipt = PageReceipt.from_json(first.receipt.to_json())
    try:
        find_page(path, source, page_size=1, receipt=receipt)
    except SourceUnavailableError:
        pass
    else:  # pragma: no cover
        raise AssertionError("A missing pinned version must be rejected.")


def test_a_different_source_object_is_rejected():
    path = Descendants(Root(), Fields("id", "id"))
    first = find_page(path, [{"id": 7}, {"id": 7}], page_size=1)
    receipt = PageReceipt.from_json(first.receipt.to_json())

    other = VersionedSource(
        {"G1": [{"id": 8}, {"id": 8}]},
        current="G1",
    )
    try:
        find_page(path, other, page_size=1, receipt=receipt)
    except ReceiptError:
        pass
    else:  # pragma: no cover
        raise AssertionError("A different source object must be rejected.")


def test_a_bare_cursor_can_continue_with_an_explicit_query():
    path = Descendants(Root(), Fields("id", "id"))
    data = [{"id": 7}, {"id": 7}, {"id": 8}]
    first = find_page(path, data, page_size=1)

    second = find_page(path, data, page_size=1, cursor=first.receipt.cursor)
    assert [match.value for match in second] == [7]
    assert str(second[0].full_path) == "[0].id"
    assert second[0].context.value == {"id": 7}
