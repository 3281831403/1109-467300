"""Tests for joint procurement planning over asset/job catalog DAGs."""

import itertools
import random

import pytest

import networkx as nx
from networkx.algorithms.procurement import (
    BusinessRef,
    ProcurementError,
    UnfeasibleProcurement,
    canonical_topological_order,
    plan_procurement,
    validate_procurement_catalog,
    verify_plan,
)

PAIRS = ((0, 1), (1, 2), (0, 2))
N_PARTITIONS = 16
REPORTS_PER_PARTITION = 3


def build_export_catalog(n_partitions=N_PARTITIONS, reverse_insertion=False):
    """Build the sixteen-partition export-report procurement catalog.

    Conventions (all job fees are zero; every cost sits on a physical item):

    - each report has a partition-local original take at cost 3;
    - each of the three table pairs has its own double-table package at cost 4,
      and each member table has an independent pair job referencing it;
    - one global export package (cost 14) is referenced by every global job;
      a global job additionally needs a table-exclusive annex (cost 2) and the
      partition's free control table;
    - every report also has a decoy job with one free input and one control
      input that is neither available nor producible.
    """
    G = nx.DiGraph()
    node_events = []
    edge_events = []

    def add_asset(node, cost=0, physical=None, available=False):
        node_events.append(
            lambda: G.add_node(
                node,
                kind="asset",
                cost=cost,
                physical=node if physical is None else physical,
                available=available,
            )
        )

    def add_job(node):
        node_events.append(lambda: G.add_node(node, kind="job", cost=0))

    def add_edge(src, dst, ref, price=None):
        attrs = {"ref": ref}
        if price is not None:
            attrs["price"] = price
        edge_events.append(lambda: G.add_edge(src, dst, **attrs))

    add_asset(("global", "pkg"), cost=14, physical=("phys", "global"), available=True)
    add_asset(("dead", "control"), cost=0, physical=("phys", "dead"))

    for p in range(n_partitions):
        add_asset(("control", p), cost=0, physical=("phys", "control", p))
        for pair in PAIRS:
            add_asset(
                ("pairpkg", p, pair),
                cost=4,
                physical=("phys", "pairpkg", p, pair),
                available=True,
            )
        for k in range(REPORTS_PER_PARTITION):
            add_asset(
                ("report", p, k),
                cost=3,
                physical=("phys", "orig", p, k),
                available=True,
            )
            add_asset(
                ("annex", p, k),
                cost=2,
                physical=("phys", "annex", p, k),
                available=True,
            )
            add_asset(
                ("freeinput", p, k),
                cost=0,
                physical=("phys", "freeinput", p, k),
                available=True,
            )

            add_job(("job", p, k, "global"))
            add_edge(
                ("global", "pkg"),
                ("job", p, k, "global"),
                ref=f"ref_global_p{p}_r{k}",
            )
            add_edge(
                ("annex", p, k),
                ("job", p, k, "global"),
                ref=f"ref_annex_p{p}_r{k}",
            )
            add_edge(
                ("control", p),
                ("job", p, k, "global"),
                ref=f"ref_control_p{p}_r{k}",
            )
            add_edge(
                ("job", p, k, "global"),
                ("report", p, k),
                ref=f"ref_out_global_p{p}_r{k}",
            )

            add_job(("job", p, k, "decoy"))
            add_edge(
                ("freeinput", p, k),
                ("job", p, k, "decoy"),
                ref=f"ref_free_p{p}_r{k}",
            )
            add_edge(
                ("dead", "control"),
                ("job", p, k, "decoy"),
                ref=f"ref_dead_p{p}_r{k}",
            )
            add_edge(
                ("job", p, k, "decoy"),
                ("report", p, k),
                ref=f"ref_out_decoy_p{p}_r{k}",
            )

            for pair in PAIRS:
                if k not in pair:
                    continue
                add_job(("job", p, k, "pair", pair))
                add_edge(
                    ("pairpkg", p, pair),
                    ("job", p, k, "pair", pair),
                    ref=f"ref_pairpkg_p{p}_r{k}_{pair}",
                )
                add_edge(
                    ("job", p, k, "pair", pair),
                    ("report", p, k),
                    ref=f"ref_out_pair_p{p}_r{k}_{pair}",
                )

    if reverse_insertion:
        node_events.reverse()
        edge_events.reverse()
    for event in node_events + edge_events:
        event()
    return G


def all_reports(n_partitions=N_PARTITIONS):
    return [
        ("report", p, k)
        for p in range(n_partitions)
        for k in range(REPORTS_PER_PARTITION)
    ]


def all_controls(n_partitions=N_PARTITIONS):
    return [("control", p) for p in range(n_partitions)]


@pytest.fixture
def catalog():
    return build_export_catalog()


class TestCatalogConstruction:
    def test_validates_as_dag_with_two_kinds(self, catalog):
        data = validate_procurement_catalog(catalog)
        assert nx.is_directed_acyclic_graph(catalog)
        assert len(data["assets"]) == 2 + N_PARTITIONS * (
            1 + 3 + 3 + 3 + 3
        )
        assert len(data["jobs"]) == N_PARTITIONS * 3 * 4

    def test_dead_control_has_no_producer(self, catalog):
        data = validate_procurement_catalog(catalog)
        assert data["producers"][("dead", "control")] == []
        for p in range(N_PARTITIONS):
            assert data["producers"][("control", p)] == []

    def test_each_report_has_four_listed_methods(self, catalog):
        data = validate_procurement_catalog(catalog)
        for report in all_reports():
            producing_jobs = data["producers"][report]
            assert len(producing_jobs) == 4
            names = {
                job[-1] if isinstance(job[-1], str) else job[-2]
                for job in producing_jobs
            }
            assert "global" in names
            assert "decoy" in names

    def test_canonical_order_independent_of_insertion(self):
        g1 = build_export_catalog(reverse_insertion=False)
        g2 = build_export_catalog(reverse_insertion=True)
        assert canonical_topological_order(g1) == canonical_topological_order(g2)

    def test_non_asset_job_edge_rejected(self):
        G = nx.DiGraph()
        G.add_node("a", kind="asset")
        G.add_node("b", kind="job")
        G.add_node("c", kind="asset")
        G.add_edge("a", "b")
        G.add_edge("b", "c")
        validate_procurement_catalog(G)
        G.nodes["a"]["kind"] = "job"
        with pytest.raises(ProcurementError):
            validate_procurement_catalog(G)

    def test_cycle_rejected(self):
        G = nx.DiGraph()
        G.add_node("a", kind="asset")
        G.add_node("j", kind="job")
        G.add_node("b", kind="asset")
        G.add_edge("a", "j")
        G.add_edge("j", "b")
        G.add_edge("b", "j")
        with pytest.raises(ProcurementError):
            plan_procurement(G, ["a"])


class TestSixteenPartitionScenarios:
    def test_scenario_a_all_controls_optimal_110(self, catalog):
        result = plan_procurement(
            catalog,
            all_reports(),
            available=all_controls(),
            candidate_limit=4096,
        )
        assert result.optimal
        assert result.total_cost == 110
        assert result.lower_bound == 110
        assert result.candidate_checks <= 4096
        assert verify_plan(
            result.plan, catalog, all_reports(), available=all_controls()
        )

        plan = result.plan
        assert len(plan.jobs) == 48
        prices = {purchase.physical: purchase.price for purchase in plan.purchases}
        assert prices[("phys", "global")] == 14
        assert sum(purchase.price for purchase in plan.purchases) == 110
        # 110 can be realized by several equivalent mixtures of global and
        # pair routes; assert the cost-accounting invariants instead of one
        # particular mix.
        annex_cost = sum(
            purchase.price for purchase in plan.purchases
            if purchase.physical[1] == "annex"
        )
        pair_cost = sum(
            purchase.price for purchase in plan.purchases
            if purchase.physical[1] == "pairpkg"
        )
        orig_cost = sum(
            purchase.price for purchase in plan.purchases
            if purchase.physical[1] == "orig"
        )
        assert annex_cost % 2 == 0 and pair_cost % 4 == 0 and orig_cost % 3 == 0
        assert 14 + annex_cost + pair_cost + orig_cost == 110

        global_refs = [
            ref for ref in plan.business_refs if ref.physical == ("phys", "global")
        ]
        assert global_refs
        assert sum(ref.paid for ref in global_refs) == 14
        assert sum(1 for ref in global_refs if ref.paid == 0) == len(global_refs) - 1

    def test_scenario_b_three_controls_revoked_optimal_112(self, catalog):
        revoked = [("control", 0), ("control", 7), ("control", 15)]
        result = plan_procurement(
            catalog,
            all_reports(),
            unavailable=revoked,
            candidate_limit=4096,
        )
        assert result.optimal
        assert result.total_cost == 112
        assert result.lower_bound == 112
        assert result.candidate_checks <= 4096
        assert verify_plan(
            result.plan, catalog, all_reports(), unavailable=revoked
        )

        plan = result.plan
        affected_reports = [
            asset
            for asset in plan.asset_methods
            if asset[0] == "report" and asset[1] in {0, 7, 15}
        ]
        assert len(affected_reports) == 9
        for asset in affected_reports:
            assert plan.method_of(asset) != ("job", asset[1], asset[2], "global")
        global_jobs = [job for job in plan.jobs if job[3] == "global"]
        assert all(job[1] not in {0, 7, 15} for job in global_jobs)

    @pytest.mark.parametrize("reverse_insertion", [False, True])
    def test_order_invariance(self, reverse_insertion):
        g1 = build_export_catalog(reverse_insertion=False)
        g2 = build_export_catalog(reverse_insertion=reverse_insertion)
        rng = random.Random(42)
        shuffled = all_reports()
        rng.shuffle(shuffled)

        r1 = plan_procurement(g1, all_reports(), available=all_controls())
        r2 = plan_procurement(g2, shuffled, available=list(reversed(all_controls())))
        assert r1.total_cost == r2.total_cost == 110
        assert r1.lower_bound == r2.lower_bound
        assert r1.optimal == r2.optimal
        assert r1.candidate_checks == r2.candidate_checks

        revoked = [("control", 2), ("control", 9), ("control", 11)]
        rng.shuffle(revoked)
        b1 = plan_procurement(g1, all_reports(), unavailable=revoked[:3])
        b2 = plan_procurement(g2, shuffled, unavailable=list(reversed(revoked[:3])))
        assert b1.total_cost == b2.total_cost == 112
        assert b1.lower_bound == b2.lower_bound
        assert b1.candidate_checks == b2.candidate_checks

    def test_limit_1024_feasible_plan_and_valid_bounds(self, catalog):
        revoked = [("control", 3), ("control", 8), ("control", 12)]

        for kw, true_optimum in (
            (dict(available=all_controls()), 110),
            (dict(unavailable=revoked), 112),
        ):
            result = plan_procurement(
                catalog, all_reports(), candidate_limit=1024, **kw
            )
            assert result.plan is not None
            assert result.total_cost <= 112
            assert 108 <= result.lower_bound <= true_optimum
            assert result.candidate_checks <= 1024
            verify_plan(result.plan, catalog, all_reports(), **kw)
            if result.limit_reached:
                assert not result.optimal
                assert result.gap >= 0
            else:
                assert result.optimal
                assert result.total_cost == true_optimum
                assert result.lower_bound == true_optimum

    def test_tiny_quota_returns_feasible_plan_or_valid_bound(self, catalog):
        for limit in (1, 2, 3, 8, 48, 64):
            result = plan_procurement(
                catalog,
                all_reports(),
                available=all_controls(),
                candidate_limit=limit,
            )
            assert result.candidate_checks <= limit
            assert result.lower_bound <= 110
            if result.plan is not None:
                verify_plan(
                    result.plan, catalog, all_reports(), available=all_controls()
                )
                assert result.total_cost >= result.lower_bound
            if result.optimal:
                assert result.total_cost == result.lower_bound

    def test_bound_basis_documents_catalog_facts(self, catalog):
        result = plan_procurement(
            catalog, all_reports(), available=all_controls(), candidate_limit=256
        )
        types = {fact["type"] for fact in result.bound_basis}
        assert "quota_cutoff" in types
        assert "component_evidence" in types
        assert "uniform_share_dual" in types
        dual = next(
            fact for fact in result.bound_basis if fact["type"] == "uniform_share_dual"
        )
        assert dual["sharing_counts"]["phys:('phys', 'global')"] == 48
        for entry in dual["per_asset"]:
            assert entry["terms"]
            for term in entry["terms"]:
                assert term["price"] >= 0
                assert term["sharing_assets"] >= 1
        cutoff = next(
            fact
            for fact in result.bound_basis
            if fact["type"] == "quota_cutoff"
        )
        assert cutoff["reported_integer_lower_bound"] == result.lower_bound
        assert cutoff["reported_integer_lower_bound"] <= 110

        full = plan_procurement(
            catalog, all_reports(), available=all_controls(), candidate_limit=4096
        )
        opt_facts = {fact["type"] for fact in full.bound_basis}
        assert "exhaustive_branch_and_bound" in opt_facts


class TestUnfeasibleAndOverlays:
    def test_dead_control_makes_decoy_only_path_unfeasible(self):
        G = nx.DiGraph()
        G.add_node(("dead",), kind="asset", cost=0)
        G.add_node(("free",), kind="asset", cost=0, available=True)
        G.add_node(("report",), kind="asset", cost=5, available=False)
        G.add_node(("job",), kind="job", cost=0)
        G.add_edge(("dead",), ("job",), ref="d")
        G.add_edge(("free",), ("job",), ref="f")
        G.add_edge(("job",), ("report",), ref="o")
        with pytest.raises(UnfeasibleProcurement):
            plan_procurement(G, [("report",)])

    def test_availability_overlay_opens_and_closes_take(self):
        G = nx.DiGraph()
        G.add_node("a", kind="asset", cost=3, available=False)
        with pytest.raises(UnfeasibleProcurement):
            plan_procurement(G, ["a"])
        result = plan_procurement(G, ["a"], available=["a"])
        assert result.total_cost == 3
        assert result.optimal
        with pytest.raises(UnfeasibleProcurement):
            plan_procurement(G, ["a"], available=["a"], unavailable=["a"])

    def test_unknown_overlay_asset_rejected(self):
        G = nx.DiGraph()
        G.add_node("a", kind="asset", available=True)
        with pytest.raises(ProcurementError):
            plan_procurement(G, ["a"], available=["ghost"])


class TestSharedPhysicalAndVerification:
    def _shared_physical_graph(self):
        G = nx.DiGraph()
        G.add_node("pkg", kind="asset", cost=4, physical="PHYS", available=True)
        G.add_node("r1", kind="asset", cost=10, available=True)
        G.add_node("r2", kind="asset", cost=10, available=True)
        G.add_node("j1", kind="job", cost=0)
        G.add_node("j2", kind="job", cost=0)
        G.add_edge("pkg", "j1", ref="ref1")
        G.add_edge("j1", "r1", ref="out1")
        G.add_edge("pkg", "j2", ref="ref2")
        G.add_edge("j2", "r2", ref="out2")
        return G

    def test_shared_physical_paid_once_but_both_refs_listed(self):
        G = self._shared_physical_graph()
        result = plan_procurement(G, ["r1", "r2"])
        assert result.optimal
        assert result.total_cost == 4
        plan = result.plan
        assert len(plan.purchases) == 1
        assert plan.purchases[0].physical == "PHYS"
        job_refs = [
            r for r in plan.business_refs
            if r.physical == "PHYS" and r.job is not None
        ]
        assert {r.ref for r in job_refs} == {"ref1", "ref2"}
        assert sorted(r.paid for r in job_refs) == [0, 4]
        # The shared package itself is taken once; its take ref is listed too.
        take_refs = [r for r in plan.business_refs if r.ref == "take:pkg"]
        assert len(take_refs) == 1
        assert verify_plan(plan, G, ["r1", "r2"])

    def test_verify_detects_double_payment(self):
        G = self._shared_physical_graph()
        plan = plan_procurement(G, ["r1", "r2"]).plan
        tampered = BusinessRef(
            job=plan.business_refs[0].job,
            ref=plan.business_refs[0].ref,
            asset=plan.business_refs[0].asset,
            physical=plan.business_refs[0].physical,
            price=plan.business_refs[0].price,
            paid=4,
        )
        plan.business_refs[0] = tampered
        with pytest.raises(ProcurementError):
            verify_plan(plan, G, ["r1", "r2"])

    def test_verify_detects_missing_method(self):
        G = self._shared_physical_graph()
        plan = plan_procurement(G, ["r1", "r2"]).plan
        del plan.asset_methods["r2"]
        with pytest.raises(ProcurementError):
            verify_plan(plan, G, ["r1", "r2"])

    def test_repeated_request_dedupes_to_one_method(self):
        G = self._shared_physical_graph()
        result = plan_procurement(G, ["r1", "r1", "r2"])
        assert result.total_cost == 4
        # The duplicated request is served by one method per requested asset;
        # transitive inputs such as the shared package take are listed too.
        assert result.plan.method_of("r1") == "j1"
        assert result.plan.method_of("r2") == "j2"
        assert len([j for j in result.plan.jobs if j == "j1"]) == 1


class TestBruteForceAgreement:
    @staticmethod
    def _small_catalog(seed):
        rng = random.Random(seed)
        G = nx.DiGraph()
        sources = ["s0", "s1", "s2", "s3"]
        for idx, name in enumerate(sources):
            G.add_node(
                name,
                kind="asset",
                cost=rng.choice([0, 1, 2, 3]),
                physical="P0" if idx == 0 else f"P{idx}",
                available=rng.random() > 0.25,
            )
        reports = ["r0", "r1", "r2"]
        jobs = []
        for r_idx, report in enumerate(reports):
            G.add_node(report, kind="asset", cost=4 + r_idx, available=False)
            for j_idx in range(2):
                job = f"j_{report}_{j_idx}"
                jobs.append(job)
                G.add_node(job, kind="job", cost=rng.choice([0, 1]))
                chosen = rng.sample(sources, k=rng.choice([1, 2, 3]))
                for s_idx, src in enumerate(chosen):
                    G.add_edge(src, job, ref=f"{src}->{job}#{s_idx}")
                G.add_edge(job, report, ref=f"out->{report}")
        return G, reports, sources, jobs

    def _brute_force_optimum(self, G, reports):
        data = validate_procurement_catalog(G)
        options = {}
        obtainable = dict(data["base_available"])
        for node in data["order"]:
            if node not in data["job_fee"]:
                continue
            if all(obtainable[s] for s, _r, _p, _w in data["job_inputs"][node]):
                obtainable[data["job_output"][node]] = True
        for asset in data["assets"]:
            choices = []
            if data["base_available"][asset]:
                choices.append("take")
            for job in data["producers"][asset]:
                if all(
                    obtainable[s] for s, _r, _p, _w in data["job_inputs"][job]
                ):
                    choices.append(job)
            options[asset] = choices
        if any(not options[r] for r in reports):
            return None

        best = None
        for assignment in itertools.product(*(options[r] for r in reports)):
            methods = dict(zip(reports, assignment))
            stack = list(reports)
            seen = set()
            while stack:
                asset = stack.pop()
                if asset in seen:
                    continue
                seen.add(asset)
                method = methods[asset]
                if method != "take":
                    for src, _r, _p, _w in data["job_inputs"][method]:
                        methods.setdefault(src, "take")
                        stack.append(src)
            cost = 0
            paid_phys = set()
            selected = {m for m in methods.values() if m != "take"}
            for job in selected:
                cost += data["job_fee"][job]
                for _src, _ref, phys, price in data["job_inputs"][job]:
                    if phys not in paid_phys:
                        paid_phys.add(phys)
                        cost += price
            for asset, method in methods.items():
                if method == "take":
                    phys = data["physical"][asset]
                    if phys not in paid_phys:
                        paid_phys.add(phys)
                        cost += data["take_cost"][asset]
            if best is None or cost < best:
                best = cost
        return best

    @pytest.mark.parametrize("seed", range(8))
    def test_matches_brute_force(self, seed):
        G, reports, _sources, _jobs = self._small_catalog(seed)
        expected = self._brute_force_optimum(G, reports)
        if expected is None:
            with pytest.raises(UnfeasibleProcurement):
                plan_procurement(G, reports, candidate_limit=10_000)
            return
        result = plan_procurement(G, reports, candidate_limit=10_000)
        assert result.optimal
        assert result.total_cost == expected
        assert result.lower_bound == expected
        assert verify_plan(result.plan, G, reports)
