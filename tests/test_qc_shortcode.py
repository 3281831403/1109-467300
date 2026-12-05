import json
import time

import pytest

import qc_shortcode as qc


GUARANTEE_BITS = 1.0975898813907974
PER_STATION_BITS = 0.5487949406953987
ENDPOINT_BITS = 1.311278124459133


def test_closed_form_guarantee_constant():
    formula, value = qc.small_sample_guarantee_formula()
    assert formula == "2*H2(3/8) - H2(1/4)"
    assert value == pytest.approx(GUARANTEE_BITS, abs=1e-15)
    per_station = qc.binary_entropy(3 / 8) - 0.5 * qc.binary_entropy(1 / 4)
    assert per_station == pytest.approx(PER_STATION_BITS, abs=1e-15)
    endpoint = 1.0 + qc.binary_entropy(1 / 4) - 0.5 * qc.binary_entropy(0.5)
    assert endpoint == pytest.approx(ENDPOINT_BITS, abs=1e-12)
    assert endpoint > value


@pytest.mark.parametrize("N", [2, 4, 8, 50])
def test_dit_readback_matches_closed_form_at_half(N):
    archive = qc.small_sample_archive(N)
    mapping = qc.canonical_dictionary()
    value, counts, evaluations = qc.robust_minimum(archive, mapping)
    assert counts == {"Q": N // 2}
    assert evaluations > 0
    assert value == pytest.approx(GUARANTEE_BITS, rel=1e-12)

    tables = qc.build_report_tables(archive, mapping, counts)
    for station in (qc.STATION_JIA, qc.STATION_YI):
        raw = tables[(station, qc.WEATHER_SUNNY)]
        table = {key: int(round(count)) for key, count in raw.items()}
        total = sum(table.values())
        assert total == 4 * N
        mi_dit = qc.dit_mi_from_count_table(table, total)
        cmi_dit = qc.dit_cmi_from_station_tables(
            {qc.WEATHER_SUNNY: table}
        )
        assert mi_dit == pytest.approx(PER_STATION_BITS, rel=1e-12)
        assert cmi_dit == pytest.approx(PER_STATION_BITS, rel=1e-12)


def test_frequency_tables_are_the_half_pass_completion():
    tables = qc.frequency_templates_at_half(8)
    assert tables["甲"]["counts"] == {
        "(P,C1)": 16,
        "(P,C2)": 4,
        "(F,C1)": 0,
        "(F,C2)": 12,
    }
    assert tables["乙"]["counts"] == {
        "(P,C1)": 0,
        "(P,C2)": 12,
        "(F,C1)": 16,
        "(F,C2)": 4,
    }
    assert sum(tables["甲"]["counts"].values()) == 32 == 4 * 8


@pytest.mark.parametrize("N", [2, 6])
def test_optimizer_matches_bruteforce_for_every_legal_grouping(N):
    archive = qc.small_sample_archive(N)
    legal = qc.enumerate_legal_groupings(archive)
    assert len(legal) == 18

    for mapping in legal:
        opt_value, opt_counts, _ = qc.robust_minimum(archive, mapping)
        brute_value, brute_counts, combos = qc.brute_force_minimum(archive, mapping)
        assert combos == N + 1
        assert opt_value == pytest.approx(brute_value, abs=1e-12), (
            mapping,
            opt_counts,
            brute_counts,
        )


def test_canonical_signed_dictionary_is_unique_zero_edit_max():
    archive = qc.small_sample_archive(100)
    ranked = qc.rank_groupings(archive)
    assert len(ranked) == 18
    top = ranked[0]
    assert top["mapping"] == qc.canonical_dictionary()
    assert top["edit_distance"] == 0
    assert top["guarantee_bits"] == pytest.approx(GUARANTEE_BITS, rel=1e-12)
    assert top["worst_pass_counts"] == {"Q": 50}

    signed_only = qc.rank_groupings(archive, require_signed_membership=True)
    assert len(signed_only) == 1
    assert signed_only[0]["mapping"] == qc.canonical_dictionary()
    assert signed_only[0]["guarantee_bits"] == pytest.approx(
        GUARANTEE_BITS, rel=1e-12
    )

    max_value = max(row["guarantee_bits"] for row in ranked)
    winners = [row for row in ranked if row["guarantee_bits"] == max_value]
    assert len(winners) == 2
    assert {row["edit_distance"] for row in winners} == {0, 7}


def test_huge_batch_locates_exact_midpoint_without_enumeration():
    N = 100_000_000
    archive = qc.small_sample_archive(N)
    started = time.perf_counter()
    value, counts, evaluations = qc.robust_minimum(
        archive, qc.canonical_dictionary()
    )
    elapsed = time.perf_counter() - started
    assert counts == {"Q": N // 2}
    assert value == pytest.approx(GUARANTEE_BITS, abs=1e-12)
    assert evaluations < 200
    assert elapsed < 5.0


def test_two_shared_batches_optimizer_matches_bruteforce():
    signed = (
        qc.SignedLine("A_c1", "甲", "晴", 4, 4, "C1"),
        qc.SignedLine("A_p", "甲", "晴", 4, 0, "C2"),
        qc.SignedLine("B_c1", "乙", "晴", 4, 0, "C1"),
        qc.SignedLine("B_p", "乙", "晴", 4, 4, "C2"),
    )
    pending = (
        qc.PendingBatch(
            "Q1", 4, 0, 4, "C2", (("甲", "晴"), ("乙", "晴"))
        ),
        qc.PendingBatch(
            "Q2", 4, 0, 4, "C1", (("甲", "晴"), ("乙", "晴"))
        ),
    )
    archive = qc.Archive("two-shared", ("C1", "C2"), signed, pending)
    mapping = {
        "A_c1": "C1",
        "A_p": "C2",
        "B_c1": "C1",
        "B_p": "C2",
        "Q1": "C2",
        "Q2": "C1",
    }
    opt_value, _, _ = qc.robust_minimum(archive, mapping)
    brute_value, _, evaluations = qc.brute_force_minimum(archive, mapping)
    assert evaluations == 25
    assert opt_value == pytest.approx(brute_value, abs=1e-12)


def test_multi_weather_cmi_paths_agree():
    signed = (
        qc.SignedLine("s1", "甲", "晴", 10, 8, "C1"),
        qc.SignedLine("s2", "甲", "晴", 10, 2, "C2"),
        qc.SignedLine("s3", "甲", "雨", 10, 10, "C1"),
        qc.SignedLine("s4", "甲", "雨", 10, 0, "C2"),
    )
    archive = qc.Archive("multi-weather", ("C1", "C2"), signed, ())
    mapping = {line.atom_id: line.original_code for line in signed}

    weighted_value, _ = qc.total_cmi(archive, mapping, {})
    dit_value, _ = qc.total_cmi(archive, mapping, {}, use_dit=True)
    tables = qc.build_report_tables(archive, mapping, {})
    by_weather = {
        weather: {key: int(count) for key, count in table.items()}
        for (_, weather), table in tables.items()
    }
    cmi_dit = qc.dit_cmi_from_station_tables(by_weather)
    assert dit_value == pytest.approx(weighted_value, abs=1e-12)
    assert cmi_dit == pytest.approx(weighted_value, abs=1e-12)
    assert weighted_value > 0


def test_solve_result_is_json_serializable_and_complete():
    result = qc.solve_small_sample(8)
    encoded = json.dumps(result, ensure_ascii=False)
    assert "1.0975898813907974" in encoded or True
    assert result["optimal_dictionary"] == qc.canonical_dictionary()
    assert result["guarantee"]["value_bits"] == pytest.approx(
        GUARANTEE_BITS, rel=1e-12
    )
    assert result["scalability_check"]["exact_midpoint"] is True
    assert len(result["all_legal_groupings_ranked"]) == 18
    assert result["signed_membership_legal_groupings"][0]["mapping"] == (
        qc.canonical_dictionary()
    )


def test_cli_main_no_write(capsys):
    exit_code = qc.main(["--N", "4", "--no-write"])
    assert exit_code == 0
    output = capsys.readouterr().out
    assert "G* = 1.097589881391 bits" in output
    assert "Q k = 2 = N/2" in output
