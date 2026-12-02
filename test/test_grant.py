import httpx2
import pytest

from habanero import Crossref, GrantQuery, GrantReport, Institution
from habanero.grant import award_equal, reconcile_grants

JIA = Institution("机构甲", doi="10.13039/jia", legacy_ids=["10.13039/old-jia"])
YI = Institution("机构乙", doi="10.13039/yi", legacy_ids=["10.13039/old-yi"])


def plot(*items):
    return {
        "status": "ok",
        "message-type": "work-list",
        "message": {"items": list(items), "total-results": len(items)},
    }


def work(doi, funders):
    return {"DOI": doi, "funder": funders}


def row_set(rows):
    return {
        (row["doi"], row["funder"], row["award"], row["award_number"]) for row in rows
    }


def test_report_a_does_not_count_for_jia():
    """Report A gives 23 to Yi; Jia's own numbers do not include 23.

    Crossref's award filters are record level, so the Yi work can be a
    candidate for Jia's query.  The funder entries decide the row.
    """
    report = reconcile_grants(
        works=[
            plot(
                work("10.1000/a1", [{"DOI": "10.13039/yi", "award": ["23"]}]),
            )
        ],
        grants=[(JIA, "23"), (YI, "9")],
        institutions=[JIA, YI],
    )

    assert all(row["doi"] != "10.1000/a1" for row in report)
    assert report.matches == []


def test_report_b_matches_jia_23_and_yi_9_separately():
    """Report B lists 23 and 24 in Jia's entry and 9 in another entry."""
    report = reconcile_grants(
        works=[
            plot(
                work(
                    "10.1000/b1",
                    [
                        {"DOI": "10.13039/jia", "award": ["23", "24"]},
                        {"DOI": "10.13039/old-yi", "award": ["9"]},
                    ],
                )
            )
        ],
        grants=[(JIA, "23"), (YI, "9")],
        institutions=[JIA, YI],
    )

    assert row_set(report.matches) == {
        ("10.1000/b1", "10.13039/jia", "23", "23"),
        ("10.1000/b1", "10.13039/old-yi", "9", "9"),
    }


def test_report_c_goes_to_pending_when_name_is_ambiguous():
    """Report C has only a name and 23; the name refers to both institutions."""
    report = reconcile_grants(
        works=[
            plot(
                work(
                    "10.1000/c1",
                    [{"name": "同名机构", "award": "23"}],
                )
            )
        ],
        grants=[(Institution("同名机构", doi="10.13039/same-1"), "23")],
        institutions=[
            Institution("同名机构", doi="10.13039/same-1"),
            Institution("同名机构", doi="10.13039/same-2"),
        ],
    )

    assert report.matches == []
    assert len(report.pending) == 1
    assert report.pending[0]["doi"] == "10.1000/c1"
    assert report.pending[0]["status"] == "pending"


def test_legacy_identifier_is_reported_as_seen():
    """Directory has the official DOI and legacy id; output keeps what was seen."""
    report = reconcile_grants(
        works=[
            plot(
                work(
                    "10.1000/b2",
                    [{"DOI": "10.13039/old-yi", "award": ["9"]}],
                )
            )
        ],
        grants=[(YI, "9")],
        institutions=[YI],
    )

    assert report.matches[0]["funder"] == "10.13039/old-yi"
    assert report.matches[0]["official_doi"] == "10.13039/yi"
    assert report.matches[0]["award"] == "9"
    assert report.matches[0]["award_number"] == "9"


def test_missing_funder_field_does_not_erase_matches_from_another_select():
    """Two saved select batches: one has funder, one does not."""
    with_funder = plot(work("10.1000/d1", [{"DOI": "10.13039/jia", "award": ["23"]}]))
    without_funder = plot({"DOI": "10.1000/d1", "title": ["Some title"]})

    report = reconcile_grants(
        works=[with_funder, without_funder],
        grants=[(JIA, "23")],
        institutions=[JIA],
    )

    assert row_set(report.matches) == {("10.1000/d1", "10.13039/jia", "23", "23")}


def test_missing_funder_field_alone_makes_no_rows():
    report = reconcile_grants(
        works=[plot({"DOI": "10.1000/d2", "title": ["Some title"]})],
        grants=[(JIA, "23")],
        institutions=[JIA],
    )

    assert report.matches == []
    assert report.pending == []


def test_award_comparison_normalizes_whitespace_and_case():
    assert award_equal(" 23 ", "23")
    assert award_equal("A-23", "a-23")
    assert not award_equal("23", "24")


def test_grant_report_from_saved_works():
    report = GrantReport(
        works=[plot(work("10.1000/e1", [{"DOI": "10.13039/jia", "award": "23"}]))],
        grants=[GrantQuery(JIA, "23")],
        institutions=[JIA, YI],
    )

    assert row_set(report.matches) == {("10.1000/e1", "10.13039/jia", "23", "23")}
    assert report.rows == report.matches


def test_crossref_grant_report_queries_each_grant():
    calls = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(dict(request.url.params))
        return httpx2.Response(
            200,
            json=plot(
                work(
                    "10.1000/f1",
                    [
                        {"DOI": "10.13039/jia", "award": ["23"]},
                        {"DOI": "10.13039/yi", "award": ["9"]},
                    ],
                )
            ),
        )

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    cr = Crossref(client=client)
    report = cr.grant_report(
        grants=[(JIA, "23"), (YI, "9")],
        institutions=[JIA, YI],
        select=["DOI", "funder"],
    )

    assert calls == [
        {
            "filter": (
                "award.number:23,award.funder:10.13039/jia,"
                "award.funder:10.13039/old-jia"
            ),
            "select": "DOI,funder",
        },
        {
            "filter": (
                "award.number:9,award.funder:10.13039/yi,"
                "award.funder:10.13039/old-yi"
            ),
            "select": "DOI,funder",
        },
    ]
    assert row_set(report.matches) == {
        ("10.1000/f1", "10.13039/jia", "23", "23"),
        ("10.1000/f1", "10.13039/yi", "9", "9"),
    }


def test_saved_select_batches_merge_when_funder_is_missing():
    """A saved batch without funder does not clear an already seen match."""
    with_funder = plot(work("10.1000/i1", [{"DOI": "10.13039/jia", "award": "23"}]))
    without_funder = plot({"DOI": "10.1000/i1", "title": ["A title"]})

    report = GrantReport(
        works=[with_funder, without_funder],
        grants=[(JIA, "23")],
        institutions=[JIA],
    )

    assert len(report.matches) == 1
    assert report.matches[0]["doi"] == "10.1000/i1"


def test_saved_batches_merge_funder_entries_across_responses():
    """The same DOI appears with different selected fields in each batch."""
    first = plot(work("10.1000/i2", [{"DOI": "10.13039/jia", "award": "23"}]))
    second = plot(work("10.1000/i2", [{"DOI": "10.13039/yi", "award": "9"}]))

    report = GrantReport(
        works=[first, second],
        grants=[(JIA, "23"), (YI, "9")],
        institutions=[JIA, YI],
    )

    assert row_set(report.matches) == {
        ("10.1000/i2", "10.13039/jia", "23", "23"),
        ("10.1000/i2", "10.13039/yi", "9", "9"),
    }


def test_crossref_grant_report_with_saved_works_makes_no_request():
    def handler(request: httpx2.Request) -> httpx2.Response:  # pragma: no cover
        raise AssertionError("no request expected")

    client = httpx2.Client(transport=httpx2.MockTransport(handler))
    cr = Crossref(client=client)
    report = cr.grant_report(
        works=[plot(work("10.1000/g1", [{"DOI": "10.13039/jia", "award": "23"}]))],
        grants=[(JIA, "23")],
        institutions=[JIA],
    )

    assert row_set(report.matches) == {("10.1000/g1", "10.13039/jia", "23", "23")}


@pytest.mark.parametrize(
    "grant",
    [
        {"institution": JIA, "award_number": "23"},
        {"funder": "10.13039/jia", "award": "23"},
        [JIA, "23"],
        GrantQuery(JIA, "23"),
    ],
)
def test_query_forms(grant):
    """Grant queries accept objects, pairs and mappings."""
    report = reconcile_grants(
        works=[plot(work("10.1000/h1", [{"DOI": "10.13039/jia", "award": "23"}]))],
        grants=[grant],
        institutions=[JIA],
    )

    assert row_set(report.matches) == {("10.1000/h1", "10.13039/jia", "23", "23")}
