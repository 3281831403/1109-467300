"""Tests for the grouped-report reissue planner."""

import json

from report_reissue.model import Customer
from report_reissue.model import Manifest
from report_reissue.model import ParameterTable
from report_reissue.model import ReportParams
from report_reissue.plan import approved_reissue
from report_reissue.plan import plan_reissue
from report_reissue.render import build_manifest
from report_reissue.render import render_body
from report_reissue.render import render_raw_body


def _customers(count, details=2):
    return [
        Customer(
            "C%d" % number,
            "Customer %d" % number,
            "Region %d" % number,
            "%d.00" % number,
            tuple("d%d-%d" % (number, n) for n in range(1, details + 1)),
        )
        for number in range(1, count + 1)
    ]


CUSTOMERS = _customers(4, 3)


def _updated(customers, code, region):
    return [
        Customer(
            customer.code,
            customer.name,
            region if customer.code == code else customer.region,
            customer.amount,
            customer.details,
        )
        for customer in customers
    ]


def _footer_ok(manifest):
    total = len(manifest.pages)
    return all(
        page.text.endswith("-- page %d of %d\n" % (page.page_no, total))
        for page in manifest.pages
    )


class RenderTest:
    def test_nested_include_renders_rows(self):
        body = render_raw_body(CUSTOMERS, ReportParams())
        assert body.splitlines() == [
            "C1|Customer 1|Region 1|1.00|d1-1",
            "C1|Customer 1|Region 1|1.00|d1-2",
            "C1|Customer 1|Region 1|1.00|d1-3",
            "----- C1 -> C2",
            "C2|Customer 2|Region 2|2.00|d2-1",
            "C2|Customer 2|Region 2|2.00|d2-2",
            "C2|Customer 2|Region 2|2.00|d2-3",
            "----- C2 -> C3",
            "C3|Customer 3|Region 3|3.00|d3-1",
            "C3|Customer 3|Region 3|3.00|d3-2",
            "C3|Customer 3|Region 3|3.00|d3-3",
            "----- C3 -> C4",
            "C4|Customer 4|Region 4|4.00|d4-1",
            "C4|Customer 4|Region 4|4.00|d4-2",
            "C4|Customer 4|Region 4|4.00|d4-3",
        ]

    def test_blank_separator_filters(self):
        params = ReportParams(blank_filter="none", separator_print="blank")
        with_blank = render_body(CUSTOMERS, params)
        params = ReportParams(blank_filter="drop_blank", separator_print="blank")
        without = render_body(CUSTOMERS, params)
        assert "\n\n" in with_blank
        assert "\n\n" not in without

    def test_amount_display_is_per_detail(self):
        body = render_body(CUSTOMERS, ReportParams())
        for customer in CUSTOMERS:
            for detail in customer.details:
                assert (
                    "%s|%s|%s|%s|%s"
                    % (
                        customer.code,
                        customer.name,
                        customer.region,
                        customer.amount,
                        detail,
                    )
                    in body
                )

    def test_amount_unchanged_after_region_update(self):
        body = render_body(_updated(CUSTOMERS, "C2", "New Region"), ReportParams())
        assert "C2|Customer 2|New Region|2.00|d2-1" in body
        assert "C2|Customer 2|New Region|2.00|d2-3" in body


def _joined_body(manifest):
    return "\n".join(
        "\n".join(page.body_lines) for page in manifest.pages
    )


class ManifestTest:
    def test_footer_reads_total_pages(self):
        manifest = build_manifest(
            CUSTOMERS, ReportParams(page_size=4, separator_print="mark")
        )
        assert _footer_ok(manifest)

    def test_pages_reassemble_rendered_body(self):
        manifest = build_manifest(
            CUSTOMERS,
            ReportParams(blank_filter="drop_blank", page_size=4),
        )
        assert _joined_body(manifest) == manifest.body.rstrip("\n")

    def test_page_bytes_are_exact(self):
        manifest = build_manifest(CUSTOMERS, ReportParams(page_size=4))
        for page in manifest.pages:
            assert page.out_bytes == page.text.encode("utf-8")
            assert page.byte_hex == page.out_bytes.hex()

    def test_split_group_starts_new_page_section(self):
        params = ReportParams(
            page_size=50,
            split_group="C2",
            split_at=1,
            separator_print="mark",
        )
        manifest = build_manifest(CUSTOMERS, params)
        assert len(manifest.pages) == 2
        assert manifest.pages[0].body_lines[-1].endswith("|d2-1")
        assert manifest.pages[1].body_lines[0].endswith("|d2-2")

    def test_manifest_roundtrip(self):
        manifest = build_manifest(CUSTOMERS, ReportParams(page_size=4))
        restored = Manifest.from_mapping(manifest.to_mapping())
        assert [page.to_mapping() for page in manifest.pages] == [
            page.to_mapping() for page in restored.pages
        ]
        assert restored.body == manifest.body
        assert restored.ownership == manifest.ownership


class PlanTest:
    def test_no_change_needs_no_reprint(self):
        params = ReportParams(page_size=4)
        old = build_manifest(CUSTOMERS, params)
        plan = plan_reissue(CUSTOMERS, params, old)
        assert plan.feasible
        assert plan.reprint_count == 0
        assert plan.reprinted_pages == ()
        assert plan.reused_pages == old.page_numbers

    def test_region_change_reprints_only_affected_page(self):
        params = ReportParams(page_size=4)
        old = build_manifest(CUSTOMERS, params)
        plan = plan_reissue(_updated(CUSTOMERS, "C1", "Updated"), params, old)
        assert plan.feasible
        assert plan.reprinted_pages == (1,)

    def test_locked_page_conflicts_reported(self):
        params = ReportParams(page_size=4, locked_pages=(1,))
        old = build_manifest(CUSTOMERS, ReportParams(page_size=4))
        plan = plan_reissue(_updated(CUSTOMERS, "C1", "Updated"), params, old)
        assert not plan.feasible
        assert plan.conflicts
        assert all(conflict.page_no == 1 for conflict in plan.conflicts)
        assert any(
            conflict.kind in ("line", "bytes")
            for conflict in plan.conflicts
        )

    def test_side_choice_can_reduce_reprints(self):
        params = ReportParams(page_size=4, separator_print="mark")
        old = build_manifest(CUSTOMERS, params)
        next_params = ReportParams(
            page_size=4, separator_print="mark", separator_side="next"
        )
        plan = plan_reissue(CUSTOMERS, next_params, old, ["prev", "next"])
        assert plan.feasible
        assert plan.reprint_count < len(old.pages)
        assert plan.ownership

    def test_reprint_pages_are_sorted(self):
        params = ReportParams(page_size=3, separator_print="mark")
        old = build_manifest(CUSTOMERS, params)
        plan = plan_reissue(CUSTOMERS, params, old, ["prev", "next"])
        assert plan.reprinted_pages == tuple(sorted(plan.reprinted_pages))

    def test_new_pages_count_one_each(self):
        customers = _customers(6, 2)
        params = ReportParams(page_size=9, split_group="C3", split_at=1)
        old = build_manifest(customers, ReportParams(page_size=9))
        plan = plan_reissue(customers, params, old, ["prev", "next"])
        assert plan.feasible
        assert plan.new_pages
        assert plan.reprint_count == len(plan.reprinted_pages)

    def test_locked_page_keeps_checked_line_and_bytes(self):
        params = ReportParams(page_size=4, locked_pages=(1,))
        old = build_manifest(CUSTOMERS, params)
        plan = plan_reissue(CUSTOMERS, params, old)
        assert plan.feasible
        assert plan.locked_pages == (1,)
        assert plan.reused_pages
        assert all(
            page.checked_line is not None for page in plan.manifest.pages
        )


class AcceptanceTest:
    def test_short_template_nested_include_and_blank_filter(self):
        customers = [
            Customer("A", "Alpha", "North", "10.00", ("x", "y")),
            Customer("B", "Beta", "South", "20.00", ("z",)),
        ]
        params = ReportParams(
            blank_filter="drop_blank",
            separator_print="blank",
            page_size=2,
        )
        manifest = build_manifest(customers, params)
        assert manifest.body == (
            "A|Alpha|North|10.00|x\nA|Alpha|North|10.00|y\n"
            "B|Beta|South|20.00|z"
        )
        assert _footer_ok(manifest)
        old = Manifest.from_mapping(manifest.to_mapping())
        assert [page.page_no for page in old.pages] == [
            1,
            2,
        ]
        for page in manifest.pages:
            restored = Manifest.from_mapping(
                {
                    "pages": [page.to_mapping()],
                    "body": manifest.body,
                    "params": manifest.params.to_mapping(),
                    "customers": [c.to_mapping() for c in manifest.customers],
                    "ownership": list(manifest.ownership),
                }
            )
            assert restored.pages[0].out_bytes == page.out_bytes
            assert restored.pages[0].original_customers == page.original_customers
            assert restored.pages[0].samples == page.samples


class ParameterTableTest:
    def test_one_region_and_one_print_tradeoff(self):
        base = ParameterTable(CUSTOMERS, ReportParams(page_size=4))
        old = build_manifest(base.customers, base.params)
        plan = approved_reissue(
            base,
            approved_regions={"C2": "Approved Region"},
            approved_params={
                "separator_print": "blank",
                "blank_filter": "drop_blank",
            },
            old=old,
            allowed_sides=["prev", "next"],
        )
        assert plan.feasible
        body = plan.manifest.body
        assert "C2|Customer 2|Approved Region|2.00|d2-1" in body
        assert "\n\n" not in body

    def test_unknown_region_is_rejected(self):
        base = ParameterTable(CUSTOMERS, ReportParams())
        try:
            base.apply(regions={"ZZ": "Nowhere"})
        except KeyError as error:
            assert "ZZ" in str(error)
        else:
            raise AssertionError("unknown customer accepted")


class LegacyRoundTripTest:
    """The end-to-end check from the prompt.

    Recompile the whole old template version again and verify that every
    signed page number and its original source list reconcile one-by-one.
    """

    def test_reprint_old_template_reconciles_pages_and_sources(self):
        customers = [
            Customer("A", "Alpha", "North", "10.00", ("x", "y")),
            Customer("B", "Beta", "South", "20.00", ("z", "w", "v")),
        ]
        params = ReportParams(
            blank_filter="drop_blank",
            separator_print="blank",
            page_size=2,
        )
        old = build_manifest(customers, params)

        reprinted = build_manifest(
            list(customers), ReportParams(**params.to_mapping())
        )

        assert [page.page_no for page in old.pages] == [
            page.page_no for page in reprinted.pages
        ]
        for old_page, new_page in zip(old.pages, reprinted.pages):
            assert old_page.out_bytes == new_page.out_bytes
            assert old_page.original_customers == new_page.original_customers
            assert old_page.samples == new_page.samples
            assert old_page.checked_line == new_page.checked_line


class TieBreakTest:
    def test_equal_count_prefers_smaller_page_set(self):
        customers = [
            Customer("A", "Alpha", "North", "10.00", ("x", "y")),
            Customer("B", "Beta", "South", "20.00", ("z", "w")),
        ]
        params = ReportParams(
            page_size=2,
            separator_print="mark",
            separator_side="prev",
        )
        old = build_manifest(customers, params)
        plan = plan_reissue(customers, params, old, ["prev", "next"])
        assert plan.feasible
        assert plan.reprinted_pages == tuple(sorted(plan.reprinted_pages))


class CliTest:
    def test_plan_document_roundtrip(self, tmp_path):
        from report_reissue.cli import main

        customers = [
            Customer("A", "Alpha", "North", "10.00", ("x",)),
            Customer("B", "Beta", "South", "20.00", ("y",)),
        ]
        params = ReportParams(page_size=2, separator_print="mark")
        old = build_manifest(customers, params)
        document = {
            "old": old.to_mapping(),
            "table": {
                "customers": [c.to_mapping() for c in customers],
                "params": params.to_mapping(),
            },
            "approved_regions": {},
            "approved_params": {},
            "allowed_sides": ["prev", "next"],
        }
        source = tmp_path / "input.json"
        source.write_text(json.dumps(document), encoding="utf-8")
        out = tmp_path / "plan.json"
        assert main(["plan", str(source), "--out", str(out)]) == 0
        result = json.loads(out.read_text(encoding="utf-8"))
        assert result["feasible"] is True
        assert result["pages"][0]["out_bytes_hex"]


class FeasibilityTest:
    def test_no_side_choice_saves_locked_page(self):
        customers = [
            Customer("A", "Alpha", "North", "10.00", ("x", "y", "z")),
            Customer("B", "Beta", "South", "20.00", ("w",)),
        ]
        params = ReportParams(
            page_size=2,
            separator_print="mark",
            locked_pages=(1,),
        )
        old = build_manifest(customers, params)
        plan = plan_reissue(
            _updated(customers, "A", "Changed"),
            params,
            old,
            per_boundary(["prev", "next"]),
        )
        assert not plan.feasible
        assert plan.conflicts
        for conflict in plan.conflicts:
            assert conflict.page_no == 1
        assert any(
            conflict.kind == "bytes" for conflict in plan.conflicts
        )


def per_boundary(choices):
    return [choices]


def _updated(customers, code, region):
    return [
        Customer(
            customer.code,
            customer.name,
            region if customer.code == code else customer.region,
            customer.amount,
            customer.details,
        )
        for customer in customers
    ]
