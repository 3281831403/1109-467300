"""Shared short-code grouping for two quality-inspection stations.

The problem (GSB1109-PERSONAL-62715) asks for one common grouping dictionary
for two inspection stations.  For every legal grouping we must compute the
worst-case (guaranteed) sum of the per-station conditional mutual informations

    G(D) = min_{k in K} sum_{s stations} I_s(Y ; C | W)

where ``Y`` is the pass/fail outcome, ``C`` is the published short-code class
from the shared dictionary and ``W`` is the weather.  The unknown pass counts
``k`` belong to pending supplementary batches that may be referenced by several
station/weather reports: the same batch keeps ONE shared pass count and is never
expanded into independent inspections.

The minimisation is enumeration-free in the batch counts: with fixed class
weights (signed group subtotals) each stratum MI is convex in the affine
pass-count channel, so the shared integer counts are located by discrete-convex
one-dimensional minimisation (O(log range) evaluations per coordinate).  The
final reported information values are read back through ``dit`` distributions.

Run ``python qc_shortcode.py`` to solve the canonical even-N small sample and
write ``answer.json`` next to this file.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import dataclass
from decimal import Decimal, getcontext
from pathlib import Path
from typing import Callable, Iterable

import dit
from dit import Distribution
from dit.shannon import conditional_entropy, mutual_information

getcontext().prec = 60
_DECIMAL_LOG2 = Decimal(2).ln()

OUTCOME_PASS = "P"
OUTCOME_FAIL = "F"

Code = str
Station = str
Weather = str
Outcome = str


def binary_entropy(x: float) -> float:
    """Binary Shannon entropy in bits, with 0 log 0 == 0."""
    if x <= 0.0 or x >= 1.0:
        return 0.0
    return -x * math.log2(x) - (1.0 - x) * math.log2(1.0 - x)


def entropy_of_probabilities(probs: Iterable[float]) -> float:
    return -sum(p * math.log2(p) for p in probs if p > 0.0)


def mi_from_count_table(table: dict[tuple[Outcome, Code], float], total: float) -> float:
    """I(Y ; C) in bits from a joint ``(outcome, code)`` count/frequency table."""
    if total <= 0:
        raise ValueError("empty report table")
    joint = [count / total for count in table.values()]
    outcome_margin: dict[Outcome, float] = {}
    code_margin: dict[Code, float] = {}
    for (outcome, code), count in table.items():
        outcome_margin[outcome] = outcome_margin.get(outcome, 0.0) + count
        code_margin[code] = code_margin.get(code, 0.0) + count
    h_joint = entropy_of_probabilities(c / total for c in table.values())
    h_outcome = entropy_of_probabilities(c / total for c in outcome_margin.values())
    h_code = entropy_of_probabilities(c / total for c in code_margin.values())
    return h_outcome + h_code - h_joint


def dit_mi_from_count_table(table: dict[tuple[Outcome, Code], int], total: int) -> float:
    """Authoritative read-back of I(Y ; C) through a dit Distribution."""
    outcomes = list(table.keys())
    probs = [table[key] / total for key in outcomes]
    dist = Distribution(outcomes, probs)
    return float(mutual_information(dist, [0], [1]))


def dit_cmi_from_station_tables(
    tables_by_weather: dict[Weather, dict[tuple[Outcome, Code], int]]
) -> float:
    """I(Y ; C | W) for one station via dit conditional entropies.

    Builds one joint distribution over ``(Y, C, W)`` from the integer stratum
    frequencies and evaluates ``H(Y|W) - H(Y|C,W)`` with ``dit``.
    """
    outcomes: list[tuple[Outcome, Code, Weather]] = []
    counts: list[int] = []
    total = 0
    for weather, table in tables_by_weather.items():
        for (outcome, code), count in table.items():
            if count == 0:
                continue
            outcomes.append((outcome, code, weather))
            counts.append(count)
            total += count
    dist = Distribution(outcomes, [count / total for count in counts])
    h_y_given_w = float(conditional_entropy(dist, [0], [2]))
    h_y_given_cw = float(conditional_entropy(dist, [0], [1, 2]))
    return h_y_given_w - h_y_given_cw


@dataclass(frozen=True)
class SignedLine:
    """A signed grouped subtotal block appearing in one station/weather report."""

    atom_id: str
    station: Station
    weather: Weather
    size: int
    passes: int
    original_code: Code

    def __post_init__(self) -> None:
        if not 0 <= self.passes <= self.size:
            raise ValueError(f"signed line {self.atom_id}: passes out of range")


@dataclass(frozen=True)
class PendingBatch:
    """A supplementary batch with only a total, a pass-count range and subtotals.

    The same batch may be referenced by several ``(station, weather)`` reports;
    every reference shares the single unknown pass count ``batch_id``.
    """

    batch_id: str
    total: int
    low: int
    high: int
    original_code: Code
    occurrences: tuple[tuple[Station, Weather], ...]

    def __post_init__(self) -> None:
        if self.total <= 0:
            raise ValueError(f"batch {self.batch_id}: total must be positive")
        if not 0 <= self.low <= self.high <= self.total:
            raise ValueError(f"batch {self.batch_id}: illegal pass range")
        if not self.occurrences:
            raise ValueError(f"batch {self.batch_id}: no report reference")


@dataclass(frozen=True)
class Archive:
    name: str
    codes: tuple[Code, ...]
    signed_lines: tuple[SignedLine, ...]
    pending_batches: tuple[PendingBatch, ...]

    @property
    def atom_ids(self) -> tuple[str, ...]:
        return tuple(line.atom_id for line in self.signed_lines) + tuple(
            batch.batch_id for batch in self.pending_batches
        )

    def required_weights(
        self,
    ) -> dict[tuple[Station, Weather, Code], int]:
        """Signed original class weights per station/weather stratum.

        The proportion-preservation rule requires every legal dictionary to keep
        these weights (the signed grouping subtotals) unchanged.
        """
        required: dict[tuple[Station, Weather, Code], int] = {}

        def add(station: Station, weather: Weather, code: Code, weight: int) -> None:
            key = (station, weather, code)
            required[key] = required.get(key, 0) + weight

        for line in self.signed_lines:
            add(line.station, line.weather, line.original_code, line.size)
        for batch in self.pending_batches:
            for station, weather in batch.occurrences:
                add(station, weather, batch.original_code, batch.total)
        return required

    def strata(self) -> tuple[tuple[Station, Weather], ...]:
        seen: list[tuple[Station, Weather]] = []
        for line in self.signed_lines:
            pair = (line.station, line.weather)
            if pair not in seen:
                seen.append(pair)
        for batch in self.pending_batches:
            for pair in batch.occurrences:
                if pair not in seen:
                    seen.append(pair)
        return tuple(seen)


def build_report_tables(
    archive: Archive,
    mapping: dict[str, Code],
    pass_counts: dict[str, int | float],
) -> dict[tuple[Station, Weather], dict[tuple[Outcome, Code], float]]:
    """Materialise the per-stratum ``(outcome, code)`` frequency tables.

    Pending batches read ONE shared ``pass_counts[batch_id]`` in every reference.
    Counts may be floats while minimising the continuous convex relaxation.
    """
    tables: dict[tuple[Station, Weather], dict[tuple[Outcome, Code], float]] = {}

    def add(
        stratum: tuple[Station, Weather], outcome: Outcome, code: Code, count: float
    ) -> None:
        table = tables.setdefault(stratum, {})
        key = (outcome, code)
        table[key] = table.get(key, 0) + count

    for line in archive.signed_lines:
        code = mapping[line.atom_id]
        add((line.station, line.weather), OUTCOME_PASS, code, line.passes)
        add((line.station, line.weather), OUTCOME_FAIL, code, line.size - line.passes)

    for batch in archive.pending_batches:
        passed = pass_counts[batch.batch_id]
        code = mapping[batch.batch_id]
        for stratum in batch.occurrences:
            add(stratum, OUTCOME_PASS, code, passed)
            add(stratum, OUTCOME_FAIL, code, batch.total - passed)

    return tables


def total_cmi(
    archive: Archive,
    mapping: dict[str, Code],
    pass_counts: dict[str, int | float],
    *,
    use_dit: bool = False,
) -> tuple[float, dict[Station, float]]:
    """Sum of per-station I(Y ; C | W) over the archive's stations."""
    tables = build_report_tables(archive, mapping, pass_counts)
    by_station: dict[Station, dict[Weather, dict]] = {}
    for (station, weather), table in tables.items():
        by_station.setdefault(station, {})[weather] = table

    station_values: dict[Station, float] = {}
    total = 0.0
    for station, weather_tables in by_station.items():
        if use_dit and len(weather_tables) > 1:
            value = dit_cmi_from_station_tables(weather_tables)
        else:
            station_total = sum(
                sum(table.values()) for table in weather_tables.values()
            )
            value = 0.0
            for table in weather_tables.values():
                stratum_total = sum(table.values())
                if use_dit:
                    value += (stratum_total / station_total) * dit_mi_from_count_table(
                        {key: int(round(count)) for key, count in table.items()},
                        int(round(stratum_total)),
                    )
                else:
                    value += (stratum_total / station_total) * mi_from_count_table(
                        table, stratum_total
                    )
        station_values[station] = value
        total += value
    return total, station_values


def _decimal_entropy(counts: list[int], total: int) -> Decimal:
    entropy = Decimal(0)
    total_decimal = Decimal(total)
    for count in counts:
        if count == 0:
            continue
        probability = Decimal(count) / total_decimal
        entropy -= probability * probability.ln() / _DECIMAL_LOG2
    return entropy


def _decimal_mi(table: dict[tuple[Outcome, Code], int], total: int) -> Decimal:
    outcome_margin: dict[Outcome, int] = {}
    code_margin: dict[Code, int] = {}
    for (outcome, code), count in table.items():
        outcome_margin[outcome] = outcome_margin.get(outcome, 0) + count
        code_margin[code] = code_margin.get(code, 0) + count
    h_joint = _decimal_entropy(list(table.values()), total)
    h_outcome = _decimal_entropy(list(outcome_margin.values()), total)
    h_code = _decimal_entropy(list(code_margin.values()), total)
    return h_outcome + h_code - h_joint


def total_cmi_decimal(
    archive: Archive,
    mapping: dict[str, Code],
    pass_counts: dict[str, int],
) -> Decimal:
    """Exact-to-60-digits total CMI used for integer argmin comparisons.

    Double precision cannot separate adjacent pass counts when a batch reaches
    ~1e8 (the objective gap at the balanced point is ~1e-16 bits), so the
    unimodal search compares high-precision entropy values instead.
    """
    tables = build_report_tables(archive, mapping, pass_counts)
    by_station: dict[Station, dict[Weather, dict]] = {}
    for (station, weather), table in tables.items():
        int_table = {key: int(count) for key, count in table.items()}
        by_station.setdefault(station, {})[weather] = int_table

    total_value = Decimal(0)
    for weather_tables in by_station.values():
        station_total = sum(
            sum(table.values()) for table in weather_tables.values()
        )
        for table in weather_tables.values():
            stratum_total = sum(table.values())
            weight = Decimal(stratum_total) / Decimal(station_total)
            total_value += weight * _decimal_mi(table, stratum_total)
    return total_value


def _min_integer_unimodal(
    evaluate: Callable[[int], float | Decimal], low: int, high: int
) -> int:
    """Exact argmin of a discrete-unimodal slice via comparisons (O(log range))."""
    if high - low <= 2:
        return min(range(low, high + 1), key=lambda k: (evaluate(k), k))
    left, right = low, high
    while left < right:
        mid = (left + right) // 2
        if evaluate(mid) <= evaluate(mid + 1):
            right = mid
        else:
            left = mid + 1
    return left


def robust_minimum(
    archive: Archive,
    mapping: dict[str, Code],
    *,
    max_sweeps: int = 64,
) -> tuple[float, dict[str, int], int]:
    """Worst-case total CMI over all legal shared integer pass counts.

    The objective is jointly convex in the pending pass-rate channel (fixed
    class marginals).  Each coordinate slice is convex, so its integer minimum
    is found by an O(log(high-low+1)) unimodal search -- never by enumerating
    a batch's up-to-1e8 possible pass counts.  Coordinate sweeps polish the
    shared vector for archives with several pending supplements.

    Returns ``(minimum_value_bits, pass_counts, objective_evaluations)``.
    """
    batches = archive.pending_batches
    pass_counts: dict[str, int] = {
        batch.batch_id: (batch.low + batch.high) // 2 for batch in batches
    }
    evaluations = 0

    def objective(k_values: dict[str, int]) -> Decimal:
        nonlocal evaluations
        evaluations += 1
        return total_cmi_decimal(archive, mapping, k_values)

    for _ in range(max_sweeps):
        changed = False
        for batch in batches:
            batch_id = batch.batch_id

            def slice_value(candidate: int, batch_id=batch_id) -> Decimal:
                trial = dict(pass_counts)
                trial[batch_id] = candidate
                return objective(trial)

            best = _min_integer_unimodal(slice_value, batch.low, batch.high)
            if best != pass_counts[batch_id]:
                pass_counts[batch_id] = best
                changed = True
        if not changed:
            break

    minimum_value, station_values = total_cmi(archive, mapping, pass_counts)
    return minimum_value, pass_counts, evaluations


def brute_force_minimum(
    archive: Archive,
    mapping: dict[str, Code],
    *,
    combo_limit: int = 200_000,
) -> tuple[float, dict[str, int], int]:
    """Exhaustive reference minimiser for tiny ranges (used by tests/audit)."""
    batches = archive.pending_batches
    ranges = [range(batch.low, batch.high + 1) for batch in batches]
    product_size = 1
    for batch in batches:
        product_size *= batch.high - batch.low + 1
    if product_size > combo_limit:
        raise ValueError(
            f"brute force refused: {product_size} completions > {combo_limit}; "
            "use robust_minimum (enumeration-free convex search)"
        )

    best_value = math.inf
    best_counts: dict[str, int] = {}
    evaluations = 0

    def recurse(index: int, counts: dict[str, int]) -> None:
        nonlocal best_value, best_counts, evaluations
        if index == len(batches):
            evaluations += 1
            value, _ = total_cmi(archive, mapping, counts)
            tie_key = tuple(sorted(counts.items()))
            if value < best_value or (
                value == best_value
                and tie_key < tuple(sorted(best_counts.items()))
            ):
                best_value = value
                best_counts = dict(counts)
            return
        batch = batches[index]
        for candidate in ranges[index]:
            counts[batch.batch_id] = candidate
            recurse(index + 1, counts)
        counts.pop(batch.batch_id, None)

    recurse(0, {})
    return best_value, best_counts, evaluations


def enumerate_legal_groupings(
    archive: Archive,
    *,
    require_signed_membership: bool = False,
) -> list[dict[str, Code]]:
    """All shared dictionaries satisfying coverage and proportion rules.

    With ``require_signed_membership`` the dictionary must additionally keep
    every signed atom on its original code (the countersigned grouping table).
    """
    required = archive.required_weights()
    strata = archive.strata()
    atom_ids = archive.atom_ids
    codes = archive.codes
    original_code = {
        line.atom_id: line.original_code for line in archive.signed_lines
    }
    original_code.update(
        {batch.batch_id: batch.original_code for batch in archive.pending_batches}
    )
    legal: list[dict[str, Code]] = []
    assignment: dict[str, Code] = {}

    def legal_now() -> bool:
        weights: dict[tuple[Station, Weather, Code], int] = {}

        def weight_add(stratum, code, weight):
            key = (stratum[0], stratum[1], code)
            weights[key] = weights.get(key, 0) + weight

        for line in archive.signed_lines:
            code = assignment.get(line.atom_id)
            if code is None:
                return False
            weight_add((line.station, line.weather), code, line.size)
        for batch in archive.pending_batches:
            code = assignment.get(batch.batch_id)
            if code is None:
                return False
            for stratum in batch.occurrences:
                weight_add(stratum, code, batch.total)

        for stratum in strata:
            for code in codes:
                if weights.get((stratum[0], stratum[1], code), 0) <= 0:
                    return False
                if weights.get((stratum[0], stratum[1], code), 0) != required.get(
                    (stratum[0], stratum[1], code), 0
                ):
                    return False
        if require_signed_membership:
            for atom_id, code in assignment.items():
                if code != original_code[atom_id]:
                    return False
        return True

    def recurse(index: int) -> None:
        if index == len(atom_ids):
            if legal_now():
                legal.append(dict(assignment))
            return
        atom_id = atom_ids[index]
        choices = codes
        if require_signed_membership:
            choices = (original_code[atom_id],)
        for code in choices:
            assignment[atom_id] = code
            recurse(index + 1)
        assignment.pop(atom_id, None)

    recurse(0)
    return legal


def grouping_edit_distance(
    archive: Archive, mapping: dict[str, Code]
) -> int:
    original = {
        line.atom_id: line.original_code for line in archive.signed_lines
    }
    original.update(
        {batch.batch_id: batch.original_code for batch in archive.pending_batches}
    )
    return sum(mapping[atom] != original[atom] for atom in archive.atom_ids)


def rank_groupings(
    archive: Archive,
    *,
    require_signed_membership: bool = False,
) -> list[dict]:
    """Evaluate the guaranteed floor of every legal dictionary, best first."""
    ranked = []
    for mapping in enumerate_legal_groupings(
        archive, require_signed_membership=require_signed_membership
    ):
        guarantee, worst_counts, evaluations = robust_minimum(archive, mapping)
        ranked.append(
            {
                "mapping": mapping,
                "guarantee_bits": guarantee,
                "worst_pass_counts": worst_counts,
                "objective_evaluations": evaluations,
                "edit_distance": grouping_edit_distance(archive, mapping),
            }
        )
    ranked.sort(key=lambda row: (-row["guarantee_bits"], row["edit_distance"],
                                 tuple(row["mapping"][a] for a in archive.atom_ids)))
    return ranked


# ---------------------------------------------------------------------------
# Canonical small sample from the question (two stations, sunny only).
# ---------------------------------------------------------------------------

STATION_JIA = "甲"
STATION_YI = "乙"
WEATHER_SUNNY = "晴"
CODE_ONE = "C1"
CODE_TWO = "C2"


def small_sample_archive(N: int) -> Archive:
    if N % 2 != 0:
        raise ValueError("the small sample requires even N")
    signed = (
        SignedLine("甲-第一类-块a", STATION_JIA, WEATHER_SUNNY, N, N, CODE_ONE),
        SignedLine("甲-第一类-块b", STATION_JIA, WEATHER_SUNNY, N, N, CODE_ONE),
        SignedLine("甲-第二类-P", STATION_JIA, WEATHER_SUNNY, N, 0, CODE_TWO),
        SignedLine("乙-第一类-块a", STATION_YI, WEATHER_SUNNY, N, 0, CODE_ONE),
        SignedLine("乙-第一类-块b", STATION_YI, WEATHER_SUNNY, N, 0, CODE_ONE),
        SignedLine("乙-第二类-P", STATION_YI, WEATHER_SUNNY, N, N, CODE_TWO),
    )
    pending = (
        PendingBatch(
            "Q",
            total=N,
            low=0,
            high=N,
            original_code=CODE_TWO,
            occurrences=((STATION_JIA, WEATHER_SUNNY),
                        (STATION_YI, WEATHER_SUNNY)),
        ),
    )
    return Archive(
        name="GSB1109-PERSONAL-62715-small",
        codes=(CODE_ONE, CODE_TWO),
        signed_lines=signed,
        pending_batches=pending,
    )


def canonical_dictionary() -> dict[str, Code]:
    """The countersigned common short-code table described in the prompt."""
    return {
        "甲-第一类-块a": CODE_ONE,
        "甲-第一类-块b": CODE_ONE,
        "甲-第二类-P": CODE_TWO,
        "Q": CODE_TWO,
        "乙-第一类-块a": CODE_ONE,
        "乙-第一类-块b": CODE_ONE,
        "乙-第二类-P": CODE_TWO,
    }


def small_sample_guarantee_formula() -> tuple[str, float]:
    value = 2.0 * binary_entropy(3.0 / 8.0) - binary_entropy(1.0 / 4.0)
    return "2*H2(3/8) - H2(1/4)", value


def frequency_templates_at_half(N: int) -> dict[str, dict]:
    """Actual integer frequency tables at the shared worst case k = N/2."""
    half = N // 2
    return {
        STATION_JIA: {
            "total": 4 * N,
            "counts": {
                f"({OUTCOME_PASS},{CODE_ONE})": 2 * N,
                f"({OUTCOME_PASS},{CODE_TWO})": half,
                f"({OUTCOME_FAIL},{CODE_ONE})": 0,
                f"({OUTCOME_FAIL},{CODE_TWO})": 3 * half,
            },
            "shared_Q_pass": half,
        },
        STATION_YI: {
            "total": 4 * N,
            "counts": {
                f"({OUTCOME_PASS},{CODE_ONE})": 0,
                f"({OUTCOME_PASS},{CODE_TWO})": 3 * half,
                f"({OUTCOME_FAIL},{CODE_ONE})": 2 * N,
                f"({OUTCOME_FAIL},{CODE_TWO})": half,
            },
            "shared_Q_pass": half,
        },
    }


def solve_small_sample(N: int = 100) -> dict:
    """Full requested deliverable for the canonical even-N small sample."""
    archive = small_sample_archive(N)
    dictionary = canonical_dictionary()

    guarantee_formula, guarantee_analytic = small_sample_guarantee_formula()
    guarantee_robust, worst_counts, evaluations = robust_minimum(archive, dictionary)
    assert worst_counts == {"Q": N // 2}, worst_counts

    worst_k = worst_counts["Q"]
    tables = build_report_tables(archive, dictionary, worst_counts)
    per_station_mi: dict[str, float] = {}
    dit_readback: dict[str, float] = {}
    for station in (STATION_JIA, STATION_YI):
        table = tables[(station, WEATHER_SUNNY)]
        int_table = {key: int(round(value)) for key, value in table.items()}
        per_station_mi[station] = mi_from_count_table(
            int_table, sum(int_table.values())
        )
        dit_readback[station] = dit_mi_from_count_table(
            int_table, sum(int_table.values())
        )

    dit_cmi = {
        station: dit_cmi_from_station_tables(
            {WEATHER_SUNNY: {key: int(round(value)) for key, value in tables[(station, WEATHER_SUNNY)].items()}}
        )
        for station in (STATION_JIA, STATION_YI)
    }

    ranking = rank_groupings(archive)
    signed_only = rank_groupings(archive, require_signed_membership=True)

    large_N = 100_000_000
    large_archive = small_sample_archive(large_N)
    started = time.perf_counter()
    large_guarantee, large_counts, large_evals = robust_minimum(
        large_archive, dictionary
    )
    large_seconds = time.perf_counter() - started

    result = {
        "task": "GSB1109-PERSONAL-62715",
        "units": "bits (dit default base-2)",
        "N": N,
        "N_even_required": True,
        "optimal_dictionary": dictionary,
        "dictionary_description": [
            "甲站/晴天/第一类 两块（均全过，各 N 项）-> C1",
            "甲站/晴天/第二类 P（全没过，N 项）-> C2",
            "Q 待补批次（N 项，允许通过数 0..N）在甲、乙两站晴天各被引用一次，共用同一实际通过数 -> C2",
            "乙站/晴天/第一类 两块（均全没过，各 N 项）-> C1",
            "乙站/晴天/第二类 P（全过，N 项）-> C2",
        ],
        "guarantee": {
            "formula": guarantee_formula,
            "value_bits": guarantee_analytic,
            "value_from_convex_optimizer_bits": guarantee_robust,
            "per_station_mi_at_worst_bits": per_station_mi,
            "dit_mi_readback_bits": dit_readback,
            "dit_cmi_readback_bits": dit_cmi,
            "worst_shared_pass_count": {"batch": "Q", "k": worst_k, "k_over_N": 0.5},
            "note": "S(q)=I_A(q)+I_B(q) is strictly convex and symmetric about q=1/2; "
            "for even N the integer worst case is exactly k=N/2. At either legal "
            "endpoint k=0 or k=N the sum is 1 + H2(1/4) - H2(1/2)/2 = 1.311278... "
            "bits, strictly larger than the half-pass floor.",
            "endpoint_guarantee_bits": 1.0 + binary_entropy(1.0 / 4.0) - 0.5
            * binary_entropy(0.5),
        },
        "actual_frequency_tables_at_lower_bound": frequency_templates_at_half(N),
        "all_legal_groupings_ranked": [
            {
                "rank": index + 1,
                "guarantee_bits": row["guarantee_bits"],
                "worst_pass_counts": row["worst_pass_counts"],
                "edit_distance_to_signed_table": row["edit_distance"],
                "mapping": row["mapping"],
            }
            for index, row in enumerate(ranking)
        ],
        "signed_membership_legal_groupings": [
            {
                "guarantee_bits": row["guarantee_bits"],
                "worst_pass_counts": row["worst_pass_counts"],
                "mapping": row["mapping"],
            }
            for row in signed_only
        ],
        "scalability_check": {
            "large_N": large_N,
            "worst_Q_pass": large_counts["Q"],
            "exact_midpoint": large_counts["Q"] == large_N // 2,
            "guarantee_bits": large_guarantee,
            "objective_evaluations": large_evals,
            "elapsed_seconds": large_seconds,
            "pass_counts_enumerated": False,
            "duplicate_references_expanded": False,
        },
        "dit_version": dit.__version__,
    }
    return result


def render_report(result: dict) -> str:
    lines = []
    lines.append("=== GSB1109-PERSONAL-62715 common short-code grouping ===")
    lines.append(f"N = {result['N']} (even); units: {result['units']}")
    guarantee = result["guarantee"]
    lines.append(
        f"Best guaranteed retained CMI sum G* = {guarantee['value_bits']:.12f} bits "
        f"[{guarantee['formula']}]"
    )
    lines.append(
        f"Worst shared actual pass count: Q k = {guarantee['worst_shared_pass_count']['k']} "
        f"= N/2 (q=1/2); optimizer value "
        f"{guarantee['value_from_convex_optimizer_bits']:.12f}"
    )
    lines.append(
        "dit read-back per station MI: "
        + ", ".join(
            f"{station}={value:.12f}"
            for station, value in guarantee["dit_mi_readback_bits"].items()
        )
    )
    lines.append(
        "dit CMI(Y;C|W): "
        + ", ".join(
            f"{station}={value:.12f}"
            for station, value in guarantee["dit_cmi_readback_bits"].items()
        )
    )
    lines.append("")
    lines.append("Actual frequencies at the lower bound (k=N/2):")
    for station, report in result["actual_frequency_tables_at_lower_bound"].items():
        lines.append(f"  {station}站晴天 (total {report['total']}):")
        for cell, count in report["counts"].items():
            lines.append(f"    {cell}: {count}")
    lines.append("")
    lines.append(
        f"Legal weight-preserving dictionaries evaluated: "
        f"{len(result['all_legal_groupings_ranked'])}; "
        f"signed-membership dictionaries: "
        f"{len(result['signed_membership_legal_groupings'])}"
    )
    top = result["all_legal_groupings_ranked"][0]
    lines.append(
        f"Top dictionary guarantee {top['guarantee_bits']:.12f} "
        f"edit_distance={top['edit_distance_to_signed_table']}"
    )
    scale = result["scalability_check"]
    lines.append(
        f"Scale check N={scale['large_N']}: k_Q={scale['worst_Q_pass']}, "
        f"G={scale['guarantee_bits']:.12f} bits, evaluations="
        f"{scale['objective_evaluations']}, elapsed={scale['elapsed_seconds']:.4f}s, "
        f"enumerated={scale['pass_counts_enumerated']}"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--N", type=int, default=100, help="even block size for the concrete read-back")
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent / "answer.json")
    parser.add_argument("--no-write", action="store_true", help="print only, do not write answer.json")
    args = parser.parse_args(argv)

    result = solve_small_sample(args.N)
    report = render_report(result)
    print(report)
    if not args.no_write:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\nWrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
