import json

from botocore.delivery import DeliveryLedger
from botocore.paginate import Paginator
from tests import mock

PAGINATE_CONFIG = {
    "input_token": "NextToken",
    "limit_key": "MaxResults",
    "output_token": "NextToken",
    "result_key": ["CollectionIds", "FaceModelVersions"],
    "paired_result_keys": [["CollectionIds", "FaceModelVersions"]],
    "strict_paired_result_keys": True,
}


class FakeCollectionService:
    def __init__(self, pages):
        self.pages = [([*ids], [*versions]) for ids, versions in pages]
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(dict(kwargs))
        index = int(kwargs.get("NextToken") or 0)
        collection_ids, versions = self.pages[index]
        response = {
            "CollectionIds": list(collection_ids),
            "FaceModelVersions": list(versions),
        }
        if index + 1 < len(self.pages):
            response["NextToken"] = str(index + 1)
        return response


def _model():
    model = mock.Mock()
    model.input_shape.members = {"MaxResults": mock.Mock(type_name="integer")}
    return model


def _paginator(service):
    return Paginator(service, PAGINATE_CONFIG, _model())


def _ledger():
    ledger = DeliveryLedger()
    ledger.seed_confirmed("E", "4", delivery_id="E/4")
    ledger.seed_confirmed("A", "4", delivery_id="A/4")
    ledger.register("add", "B", "4", delivery_id="B/4")
    return ledger


def _refreshed(ledger):
    return {"ledger": ledger, "refresh": True}


def _run(paginator, ledger, token=None, **config):
    pagination = {"PageSize": 2, "AcknowledgedDelivery": _refreshed(ledger)}
    pagination.update(config)
    if token is not None:
        pagination["StartingToken"] = token
    return list(paginator.paginate(PaginationConfig=pagination))


def _changes(pages):
    return [
        (delivery.delivery_id, delivery.operation, delivery.collection_id)
        for page in pages
        for delivery in page["Deliveries"]
    ]


def test_resume_after_max_items_keeps_face_model_versions():
    service = FakeCollectionService(
        [(["E", "A", "B"], ["4", "4", "4"]), (["C"], ["4"])]
    )
    paginator = _paginator(service)
    first = paginator.paginate(
        PaginationConfig={"MaxItems": 2}
    ).build_full_result()
    assert first["CollectionIds"] == ["E", "A"]
    assert first["FaceModelVersions"] == ["4", "4"]
    second = paginator.paginate(
        PaginationConfig={
            "MaxItems": 2,
            "StartingToken": first["NextToken"],
        }
    ).build_full_result()
    assert second["CollectionIds"] == ["B", "C"]
    assert second["FaceModelVersions"] == ["4", "4"]


def test_pending_resend_then_same_round_after_acknowledgement():
    ledger = _ledger()
    service = FakeCollectionService(
        [(["B", "C"], ["5", "4"]), (["A", "D"], ["5", "4"])]
    )
    paginator = _paginator(service)
    confirmed = []

    def writer(delivery):
        ledger.confirm(delivery.delivery_id)
        confirmed.append(delivery.delivery_id)
        return True

    pages = list(
        paginator.paginate(
            PaginationConfig={
                "PageSize": 2,
                "MaxItems": 3,
                "AcknowledgedDelivery": {
                    "ledger": ledger,
                    "refresh": True,
                    "writer": writer,
                },
            }
        )
    )
    assert confirmed == ["B/4", "B/5", "C/4"]
    assert _changes(pages) == [
        ("B/4", "add", "B"),
        ("B/5", "modify", "B"),
        ("C/4", "add", "C"),
    ]


def test_max_items_applies_to_pending_and_new_work():
    ledger = _ledger()
    service = FakeCollectionService(
        [(["B", "C"], ["5", "4"]), (["A", "D"], ["5", "4"])]
    )
    paginator = _paginator(service)
    pages = _run(paginator, ledger, MaxItems=2)
    assert _changes(pages) == [("B/4", "add", "B")]
    token = pages[-1]["NextToken"]
    ledger.confirm("B/4")
    pages = _run(paginator, ledger, token=token, MaxItems=2)
    assert _changes(pages) == [("B/5", "modify", "B"), ("C/4", "add", "C")]
    for delivery in pages[-1]["Deliveries"]:
        ledger.confirm(delivery.delivery_id)
    pages = _run(paginator, ledger, token=pages[-1]["NextToken"], MaxItems=2)
    assert _changes(pages) == [("A/5", "modify", "A"), ("D/4", "add", "D")]
    for delivery in pages[-1]["Deliveries"]:
        ledger.confirm(delivery.delivery_id)
    pages = _run(paginator, ledger, token=pages[-1]["NextToken"], MaxItems=2)
    assert _changes(pages) == [("remove:E:4", "remove", "E")]


def test_refresh_resends_unacknowledged_before_new_versions():
    ledger = _ledger()
    service = FakeCollectionService(
        [(["B", "C"], ["5", "4"]), (["A", "D"], ["5", "4"])]
    )
    paginator = _paginator(service)
    first = _run(paginator, ledger)
    assert _changes(first) == [("B/4", "add", "B")]
    token = first[-1]["NextToken"]
    ledger.confirm("B/4")
    second = _run(paginator, ledger, token=token)
    assert _changes(second) == [
        ("B/5", "modify", "B"),
        ("C/4", "add", "C"),
        ("A/5", "modify", "A"),
        ("D/4", "add", "D"),
        ("remove:E:4", "remove", "E"),
    ]


def test_removal_waits_for_complete_refresh():
    ledger = _ledger()
    service = FakeCollectionService(
        [(["B", "C"], ["5", "4"]), (["A", "D"], ["5", "4"])]
    )
    paginator = _paginator(service)
    pages = _run(paginator, ledger)
    ledger.confirm("B/4")
    pages = _run(paginator, ledger, token=pages[-1]["NextToken"])
    assert (
        not any(
            delivery.operation == "remove"
            for page in pages
            for delivery in page["Deliveries"]
        )
        or ledger.removal_status("E") == "pending_removal"
    )
    # E must be last in the refresh delivery order.
    flat = [delivery for page in pages for delivery in page["Deliveries"]]
    assert flat[-1].collection_id == "E"
    assert flat[-1].operation == "remove"


def test_incomplete_page_delivers_nothing_and_blocks_removal():
    ledger = _ledger()
    service = FakeCollectionService(
        [(["B", "C"], ["5", "4"]), (["A", "D"], ["5"])]
    )
    paginator = _paginator(service)
    pages = _run(paginator, ledger)
    token = pages[-1]["NextToken"]
    ledger.confirm("B/4")
    pages = _run(paginator, ledger, token=token)
    # The first, complete page is delivered.  The second page is incomplete,
    # so none of its items is delivered and E gets no removal evidence.
    assert _changes(pages) == [("B/5", "modify", "B"), ("C/4", "add", "C")]
    assert pages[-1]["Deliveries"] == []
    assert pages[-1]["PageIncomplete"] is True
    assert not ledger.is_removal_confirmed("E")
    assert pages[-1]["MissingRemovalEvidence"]


def test_incomplete_refresh_restarts_at_the_incomplete_page():
    ledger = _ledger()
    service = FakeCollectionService(
        [(["B", "C"], ["5", "4"]), (["A", "D"], ["5"])]
    )
    paginator = _paginator(service)
    pages = _run(paginator, ledger)
    token = pages[0]["NextToken"]
    ledger.confirm("B/4")
    # Stop after the first refresh page.  The saved token must continue at
    # the second page instead of rereading the first one.
    pages = _run(paginator, ledger, token=token)
    assert "NextToken" in service.calls[-1]
    assert _changes(pages) == [("B/5", "modify", "B"), ("C/4", "add", "C")]
    assert len(pages) == 2
    assert pages[-1]["PageIncomplete"] is True
    assert not ledger.is_removal_confirmed("E")


def test_fixed_page_resumes_without_redelivering_confirmed_changes():
    ledger = _ledger()
    service = FakeCollectionService(
        [(["B", "C"], ["5", "4"]), (["A", "D"], ["5"])]
    )
    paginator = _paginator(service)
    pages = _run(paginator, ledger)
    token = pages[-1]["NextToken"]
    ledger.confirm("B/4")
    pages = _run(paginator, ledger, token=token)
    for delivery in pages[0]["Deliveries"]:
        ledger.confirm(delivery.delivery_id)
    token = pages[-1]["NextToken"]
    service.pages[1] = (["A", "D"], ["5", "4"])
    pages = _run(paginator, ledger, token=token)
    assert _changes(pages) == [
        ("A/5", "modify", "A"),
        ("D/4", "add", "D"),
        ("remove:E:4", "remove", "E"),
    ]


def test_late_old_acknowledgement_only_confirms_that_delivery():
    ledger = _ledger()
    service = FakeCollectionService(
        [(["B", "C"], ["5", "4"]), (["A", "D"], ["5", "4"])]
    )
    paginator = _paginator(service)
    pages = _run(paginator, ledger)
    assert ledger.confirm("B/4")
    pages = _run(paginator, ledger, token=pages[-1]["NextToken"])
    pending = {delivery.delivery_id for delivery in ledger.pending_deliveries}
    assert "B/5" in pending
    # A late duplicate ack for B/4 changes nothing.
    assert ledger.confirm("B/4")
    assert {
        delivery.delivery_id for delivery in ledger.pending_deliveries
    } == pending
    assert ledger.known_version("B") == "4"


def test_normal_continuation_without_refresh_resumes_where_it_stopped():
    ledger = DeliveryLedger()
    service = FakeCollectionService(
        [(["E", "A", "B"], ["4", "4", "4"]), (["C"], ["4"])]
    )
    paginator = _paginator(service)
    pagination = {"AcknowledgedDelivery": {"ledger": ledger}, "MaxItems": 2}
    pages = list(paginator.paginate(PaginationConfig=pagination))
    assert [
        delivery.collection_id
        for page in pages
        for delivery in page["Deliveries"]
    ] == [
        "E",
        "A",
    ]
    token = pages[-1]["NextToken"]
    ledger.confirm("E/4")
    ledger.confirm("A/4")
    pages = list(
        paginator.paginate(
            PaginationConfig={
                "AcknowledgedDelivery": {"ledger": ledger},
                "MaxItems": 2,
                "StartingToken": token,
            }
        )
    )
    assert [
        delivery.collection_id
        for page in pages
        for delivery in page["Deliveries"]
    ] == [
        "B",
        "C",
    ]


def test_resume_page_version_change_forces_reconciliation():
    ledger = DeliveryLedger()
    ledger.seed_confirmed("E", "4", delivery_id="E/4")
    ledger.seed_confirmed("A", "4", delivery_id="A/4")
    ledger.seed_confirmed("B", "4", delivery_id="B/4")
    service = FakeCollectionService(
        [
            (["E", "X", "A", "Y"], ["4", "4", "4", "4"]),
            (["C"], ["4"]),
        ]
    )
    paginator = _paginator(service)
    pagination = {"AcknowledgedDelivery": {"ledger": ledger}, "MaxItems": 1}
    pages = list(paginator.paginate(PaginationConfig=pagination))
    assert _changes(pages) == [("X/4", "add", "X")]
    token = pages[-1]["NextToken"]
    ledger.confirm("X/4")
    # The resumed page has the same collection order but a changed version
    # for the already-confirmed A.  Resuming at the saved index would skip it.
    service.pages[0] = (["E", "X", "A", "Y"], ["4", "4", "5", "4"])
    pages = list(
        paginator.paginate(
            PaginationConfig={
                "AcknowledgedDelivery": {"ledger": ledger},
                "MaxItems": 1,
                "StartingToken": token,
            }
        )
    )
    assert pages[-1]["Refresh"] is True
    assert ledger.last_roster_change["collection_id"] == "A"
    assert ledger.refresh_required


def test_state_round_trips_by_delivery_id():
    ledger = _ledger()
    record, created = ledger.register_change(
        "add", "C", "4", delivery_id="C/4"
    )
    assert created
    again, created = ledger.register_change("add", "C", "4", delivery_id="C/4")
    assert not created
    assert again.delivery_id == "C/4"
    state = json.loads(json.dumps(ledger.to_dict()))
    restored = DeliveryLedger(state=state)
    assert restored.get("B/4").collection_id == "B"
    assert restored.known_version("A") == "4"
    assert restored.confirm("B/4")
    assert restored.known_version("B") == "4"
    assert not restored.pending_for("B")


def test_removal_status_distinguishes_missing_evidence_from_confirmed():
    ledger = _ledger()
    ledger.mark_missing_removal_evidence(["E"])
    assert ledger.removal_status("E") == "missing_evidence"
    ledger.begin_refresh()
    ledger.observe("B", "5")
    ledger.observe("C", "4")
    ledger.observe("A", "5")
    ledger.observe("D", "4")
    ledger.finish_refresh(removal_evidence_complete=True)
    removal = ledger.register_change(
        "remove", "E", "4", delivery_id="remove:E:4"
    )[0]
    assert ledger.removal_status("E") == "pending_removal"
    assert ledger.confirm(removal.delivery_id)
    assert ledger.removal_status("E") == "confirmed_removal"
