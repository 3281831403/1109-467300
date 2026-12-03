"""New handoff entry for cross-checking two daily ET report versions with pyet.

The irrigation district keeps two daily reporting lines:

* old version: FAO56 Penman-Monteith, ``pyet.pm_fao56``.  This run only accepts
  **measured mean relative humidity** to derive actual vapour pressure
  (``ea = rh/100 * es``); no separately reported ``ea`` and no Tmin/dew-point
  fallback is allowed.  Its station-day gate is strict: every required input
  must be finite and inside the caller-provided effective range and the net
  radiation must be a routine measured value.
* new version: Priestley-Taylor, ``pyet.priestley_taylor``.  With direct net
  radiation ``rn`` the function only needs mean temperature, ``rn`` and the
  station elevation (pyet README footnote h: RH and latitude are not needed
  when ``rn`` is given).  Its gate additionally honours the station's approved
  supplemental measurements and the one-day net-radiation carry-forward rule.

A station-day is a *true comparable* only when **both** formulas participate
under the input rules adopted for this run.  Comparability is therefore decided
by the handoff entry from the validated inputs, never from whether a product
number happens to exist.  A value that pyet clips from a slightly negative raw
result to exactly ``0.0`` (``clip_zero=True``) is a real delivered result and is
kept; it is distinct from a missing/non-finite input (``NaN``).

The existing ``pyet.calculate_all`` entry is still used unchanged to produce the
original 18-method result matrix for every station; the rule-governed cross-check
layer calls the same two pyet functions that ``calculate_all`` itself uses
(``pm_fao56`` / ``priestley_taylor``) with handoff-prepared inputs.

Policy values (effective ranges, approved supplemental sources, carry rule,
legal station weights and the old journal's per-station printed means) are
supplied by the caller together with the station table via :class:`Policy`.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

import pyet as et

OLD_METHOD_KEY = "fao56"
NEW_METHOD_KEY = "pt"
OLD_METHOD_NAME = "FAO56 Penman-Monteith"
NEW_METHOD_NAME = "Priestley-Taylor"

DATE_COL = "date"
STATION_COL = "station_id"

# ---------------------------------------------------------------------------
# Reason codes
# ---------------------------------------------------------------------------

R_MISSING = "missing"
R_NON_FINITE = "non_finite"
R_OUT_OF_RANGE = "out_of_range"
R_WITHDRAWN = "withdrawn"
R_SOURCE_NOT_ACCEPTED = "source_not_accepted"
R_RN_UNRESOLVED = "rn_breakpoint_unresolved"
R_PYET_ERROR = "pyet_error"


def qc_status(value: Any, lo: float, hi: float) -> str:
    """Return ``ok`` / ``missing`` / ``non_finite`` / ``out_of_range``."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return R_MISSING
    try:
        arr = np.asarray(value, dtype=float)
    except (TypeError, ValueError):
        return R_NON_FINITE
    if not np.isfinite(arr):
        return R_NON_FINITE
    v = float(arr)
    if v < lo or v > hi:
        return R_OUT_OF_RANGE
    return "ok"


def _reason(code: str, variable: str, detail: str | None = None) -> str:
    return f"{code}:{variable}" + (f"[{detail}]" if detail else "")


@dataclasses.dataclass(frozen=True)
class Policy:
    """Caller-supplied rules and legal constants for one cross-check run.

    Parameters
    ----------
    ranges:
        Effective inclusive ranges ``{variable: (lo, hi)}`` for ``tmean``,
        ``rh``, ``wind`` and ``rn`` (units follow the station table: degC, %,
        m/s, MJ m-2 d-1).
    approved_rn_sources:
        Registered supplemental net-radiation source tags that count as
        qualified measured observations for the new formula and as carry
        donors.  ``"routine"`` is always a qualified measured source.
    old_accepted_rn_sources:
        Provenance tags the old FAO56 line accepts this run.  The worked
        policy restricts it to routine measured ``rn``.
    rn_carry_max_days:
        Maximum forward carry of a qualified measured ``rn`` across a single
        breakpoint (station rule: at most one day).
    station_weights:
        Legal per-station weights used for the merged station difference.
        Stations without common days are excluded and the remaining weights
        are renormalised.
    old_publication_means:
        Per-station printed daily mean ET from the old journal/report.
    previous_printed_mean_diff:
        The mean difference (new minus old) that the earlier printed error
        report carried, used by :meth:`CrosscheckReport.diagnose_previous_print`.
    previous_print_stations:
        Station scope of that earlier print.
    diff_sign:
        ``"new_minus_old"`` (default) or ``"old_minus_new"``.
    clip_zero:
        Passed to pyet; pyet's default ``True`` applies the function-mandated
        negative-to-zero clipping.
    """

    ranges: dict[str, tuple[float, float]]
    approved_rn_sources: frozenset[str] = frozenset()
    old_accepted_rn_sources: frozenset[str] = frozenset({"routine"})
    rn_carry_max_days: int = 1
    station_weights: dict[str, float] = dataclasses.field(default_factory=dict)
    old_publication_means: dict[str, float | None] = dataclasses.field(default_factory=dict)
    previous_printed_mean_diff: float | None = None
    previous_print_stations: tuple[str, ...] = ()
    diff_sign: str = "new_minus_old"
    clip_zero: bool = True

    @classmethod
    def from_json(cls, path: str | Path) -> "Policy":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        ranges = {k: (float(v[0]), float(v[1])) for k, v in payload["ranges"].items()}
        return cls(
            ranges=ranges,
            approved_rn_sources=frozenset(payload.get("approved_rn_sources", [])),
            old_accepted_rn_sources=frozenset(
                payload.get("old_accepted_rn_sources", ["routine"])
            ),
            rn_carry_max_days=int(payload.get("rn_carry_max_days", 1)),
            station_weights={k: float(v) for k, v in payload.get("station_weights", {}).items()},
            old_publication_means={
                k: (None if v is None else float(v))
                for k, v in payload.get("old_publication_means", {}).items()
            },
            previous_printed_mean_diff=(
                None
                if payload.get("previous_printed_mean_diff") is None
                else float(payload["previous_printed_mean_diff"])
            ),
            previous_print_stations=tuple(payload.get("previous_print_stations", ())),
            diff_sign=str(payload.get("diff_sign", "new_minus_old")),
            clip_zero=bool(payload.get("clip_zero", True)),
        )

    def range_for(self, variable: str) -> tuple[float, float]:
        if variable not in self.ranges:
            raise KeyError(f"Policy.ranges is missing the effective range for {variable!r}")
        return self.ranges[variable]

    def donor_sources(self) -> frozenset[str]:
        """Provenance tags that qualify a raw ``rn`` observation as a donor."""
        return frozenset({"routine"}) | self.approved_rn_sources


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

REQUIRED_TABLE_COLUMNS = {STATION_COL, DATE_COL, "tmean", "rh", "wind", "rn"}


def load_station_table(path: str | Path) -> pd.DataFrame:
    """Load the caller-supplied station-day table.

    The CSV must contain ``station_id,date,tmean,rh,wind,rn``; optional
    columns are ``tmax,tmin,rn_source,rs,elevation,lat,old_delivered``.  Dates
    are parsed and the frame is sorted by station and original time index.
    """
    frame = pd.read_csv(path, parse_dates=[DATE_COL])
    missing = REQUIRED_TABLE_COLUMNS - set(frame.columns)
    if missing:
        raise ValueError(f"station table {path} is missing columns: {sorted(missing)}")
    frame[DATE_COL] = pd.to_datetime(frame[DATE_COL]).dt.normalize()
    frame = frame.sort_values([STATION_COL, DATE_COL]).reset_index(drop=True)
    return frame


def load_withdrawals(path: str | Path | None) -> pd.DataFrame:
    """Load the withdrawal/audit ledger.

    Expected columns: ``station_id,date,variable,original_value`` and optional
    ``original_source,reason,withdrawn_at``.  An empty/None path yields an empty
    ledger.
    """
    if path is None or not Path(path).exists():
        return pd.DataFrame(
            columns=[STATION_COL, DATE_COL, "variable", "original_value", "original_source", "reason"]
        )
    ledger = pd.read_csv(path, parse_dates=[DATE_COL])
    ledger[DATE_COL] = pd.to_datetime(ledger[DATE_COL]).dt.normalize()
    return ledger


def load_policy(path: str | Path) -> Policy:
    return Policy.from_json(path)


# ---------------------------------------------------------------------------
# Input preparation: withdrawal state, QC, registered rn carry-forward
# ---------------------------------------------------------------------------


def _withdrawal_lookup(ledger: pd.DataFrame) -> dict[tuple[str, pd.Timestamp, str], pd.Series]:
    lookup: dict[tuple[str, pd.Timestamp, str], pd.Series] = {}
    for _, row in ledger.iterrows():
        key = (str(row[STATION_COL]), pd.Timestamp(row[DATE_COL]).normalize(), str(row["variable"]))
        lookup[key] = row
    return lookup


def prepare_station_inputs(
    station: pd.DataFrame,
    policy: Policy,
    withdrawal_lookup: dict[tuple[str, pd.Timestamp, str], pd.Series],
    state: str = "current",
) -> pd.DataFrame:
    """Return the per-station prepared input frame with QC and rn provenance.

    ``state='current'`` applies withdrawals (withdrawn cells become absent);
    ``state='pre_withdrawal'`` restores the ledger's original measured values.
    The returned frame keeps one row per original station-date and is indexed
    by a :class:`pd.DatetimeIndex` equal to the original time index.
    """
    if state not in ("current", "pre_withdrawal"):
        raise ValueError(f"unknown state {state!r}")
    sid = str(station[STATION_COL].iloc[0])
    prep = station.copy().sort_values(DATE_COL).reset_index(drop=True)
    dates = pd.DatetimeIndex(pd.to_datetime(prep[DATE_COL]).dt.normalize()).rename(None)
    prep[DATE_COL] = dates

    withdrawn_flags = {v: np.zeros(len(prep), dtype=bool) for v in ("tmean", "rh", "wind", "rn")}
    restored_flags = {v: np.zeros(len(prep), dtype=bool) for v in ("tmean", "rh", "wind", "rn")}

    for variable in ("tmean", "rh", "wind", "rn"):
        if variable not in prep.columns:
            prep[variable] = np.nan
        values = pd.to_numeric(prep[variable], errors="coerce").astype(float)
        sources = prep["rn_source"].astype("string") if "rn_source" in prep.columns else pd.Series(
            pd.NA, index=prep.index, dtype="string"
        )
        for i, dt in enumerate(dates):
            record = withdrawal_lookup.get((sid, dt, variable))
            if record is None:
                continue
            if state == "current":
                values.iloc[i] = np.nan
                withdrawn_flags[variable][i] = True
                if variable == "rn":
                    sources.iloc[i] = pd.NA
            else:
                original = pd.to_numeric(record.get("original_value"), errors="coerce")
                values.iloc[i] = float(original) if pd.notna(original) else np.nan
                restored_flags[variable][i] = True
                orig_source = record.get("original_source")
                if variable == "rn" and pd.notna(orig_source) and str(orig_source) != "":
                    sources.iloc[i] = str(orig_source)
        prep[variable] = values
        if variable == "rn":
            prep["rn_source_effective"] = sources.fillna("").astype(str)

    # --- per-cell QC against caller ranges ---------------------------------
    qc: dict[str, list[str]] = {}
    for variable in ("tmean", "rh", "wind", "rn"):
        lo, hi = policy.range_for(variable)
        qc[variable] = [qc_status(v, lo, hi) for v in prep[variable]]
    prep["qc_tmean"] = qc["tmean"]
    prep["qc_rh"] = qc["rh"]
    prep["qc_wind"] = qc["wind"]
    prep["qc_rn"] = qc["rn"]
    prep["rh_withdrawn"] = withdrawn_flags["rh"]
    prep["rn_withdrawn"] = withdrawn_flags["rn"]

    # --- net radiation: qualified observations + one-day carry -------------
    donor_sources = policy.donor_sources()
    rn_effective = np.full(len(prep), np.nan)
    rn_kind = np.array(["none"] * len(prep), dtype=object)
    rn_provenance = np.array([""] * len(prep), dtype=object)
    rn_fill = np.zeros(len(prep), dtype=bool)
    rn_donor_eligible = np.zeros(len(prep), dtype=bool)

    for i in range(len(prep)):
        value = float(prep["rn"].iloc[i])
        source = str(prep["rn_source_effective"].iloc[i])
        if qc["rn"][i] == "ok" and source in donor_sources:
            rn_effective[i] = value
            rn_kind[i] = "routine" if source == "routine" else "supplement"
            rn_provenance[i] = source
            rn_donor_eligible[i] = True
            continue

        donor_j = -1
        for j in range(i - 1, -1, -1):
            if not rn_donor_eligible[j]:
                continue
            gap_days = (dates[i] - dates[j]).days
            if gap_days <= policy.rn_carry_max_days and gap_days >= 1:
                donor_j = j
                break
            if gap_days > policy.rn_carry_max_days:
                break
        if donor_j >= 0:
            donor_date = dates[donor_j].strftime("%Y-%m-%d")
            donor_source = rn_provenance[donor_j]
            rn_effective[i] = rn_effective[donor_j]
            rn_kind[i] = "carryforward"
            rn_provenance[i] = f"carryforward:{donor_date}:{donor_source}"
            rn_fill[i] = True
        else:
            rn_kind[i] = "none"
            rn_provenance[i] = ""

    prep["rn_effective"] = rn_effective
    prep["rn_kind"] = rn_kind
    prep["rn_provenance"] = rn_provenance
    prep["rn_fill_applied"] = rn_fill

    prep.index = dates
    return prep


# ---------------------------------------------------------------------------
# Formula gates and pyet execution
# ---------------------------------------------------------------------------


def _old_gate(prep: pd.DataFrame, policy: Policy) -> tuple[pd.Series, pd.Series]:
    """Strict FAO56 gate: measured T/wind/RH and routine measured rn only."""
    eligible = np.ones(len(prep), dtype=bool)
    reasons: list[list[str]] = [[] for _ in range(len(prep))]

    for i, status in enumerate(prep["qc_tmean"]):
        if status != "ok":
            reasons[i].append(_reason(status, "tmean"))
            eligible[i] = False
    for i, status in enumerate(prep["qc_rh"]):
        if status != "ok":
            tag = R_WITHDRAWN if bool(prep["rh_withdrawn"].iloc[i]) else status
            reasons[i].append(_reason(tag, "rh"))
            eligible[i] = False
    for i, status in enumerate(prep["qc_wind"]):
        if status != "ok":
            reasons[i].append(_reason(status, "wind"))
            eligible[i] = False
    for i in range(len(prep)):
        if not np.isfinite(prep["rn_effective"].iloc[i]) or prep["qc_rn"].iloc[i] != "ok":
            status = prep["qc_rn"].iloc[i] if prep["qc_rn"].iloc[i] != "ok" else R_MISSING
            reasons[i].append(_reason(status, "rn"))
            eligible[i] = False
        elif prep["rn_kind"].iloc[i] not in policy.old_accepted_rn_sources:
            kind = str(prep["rn_kind"].iloc[i])
            reasons[i].append(_reason(R_SOURCE_NOT_ACCEPTED, "rn", f"kind={kind}"))
            eligible[i] = False
    reason_series = pd.Series([";".join(r) for r in reasons], index=prep.index, dtype=object)
    return pd.Series(eligible, index=prep.index, dtype=bool), reason_series


def _new_gate(prep: pd.DataFrame, policy: Policy) -> tuple[pd.Series, pd.Series]:
    """Priestley-Taylor gate: finite in-range T and effective rn (fills allowed)."""
    eligible = np.ones(len(prep), dtype=bool)
    reasons: list[list[str]] = [[] for _ in range(len(prep))]
    for i, status in enumerate(prep["qc_tmean"]):
        if status != "ok":
            reasons[i].append(_reason(status, "tmean"))
            eligible[i] = False
    for i in range(len(prep)):
        rn_value = prep["rn_effective"].iloc[i]
        if not np.isfinite(rn_value):
            if str(prep["rn_kind"].iloc[i]) == "none":
                tag = R_RN_UNRESOLVED
            else:
                tag = prep["qc_rn"].iloc[i]
            reasons[i].append(_reason(tag, "rn"))
            eligible[i] = False
    return (
        pd.Series(eligible, index=prep.index, dtype=bool),
        pd.Series([";".join(r) for r in reasons], index=prep.index, dtype=object),
    )


def _safe_pyet(callable_fn: Any, **kwargs: Any) -> pd.Series:
    """Run a pyet function; on failure return an all-NaN series on the index."""
    index = kwargs["tmean"].index
    try:
        result = callable_fn(**kwargs)
        if isinstance(result, pd.Series):
            return result.reindex(index).astype(float)
        return pd.Series(np.asarray(result, dtype=float), index=index)
    except Exception as exc:  # pragma: no cover - defensive audit path
        series = pd.Series(np.nan, index=index, dtype=float)
        series.attrs["error"] = f"{type(exc).__name__}: {exc}"
        return series


def compute_formula_results(
    prep: pd.DataFrame,
    policy: Policy,
    station_meta: dict[str, float],
    old_eligible: pd.Series,
    new_eligible: pd.Series,
) -> pd.DataFrame:
    """Call pyet for both target formulas with the prepared inputs.

    Rows failing a formula's handoff gate have their temperature masked to
    NaN before the pyet call, so pyet returns NaN (no delivered product) for
    exactly the rows the gate rejects; gate-valid rows keep the pyet result,
    including a function-mandated zero after clipping.

    Returns a frame with ``old_raw/old_value/old_clipped`` and
    ``new_raw/new_value/new_clipped``.  ``*_raw`` uses ``clip_zero=False`` so
    the function-mandated clipping is visible; ``*_value`` uses the policy
    clip setting (pyet default True) and is the delivered result.
    """
    dates = prep.index
    t_clean = pd.to_numeric(prep["tmean"], errors="coerce")
    rh_clean = pd.to_numeric(prep["rh"], errors="coerce")
    wind_clean = pd.to_numeric(prep["wind"], errors="coerce")
    t_old = t_clean.where(old_eligible)
    t_new = t_clean.where(new_eligible)

    # Old line: only routine measured rn is handed to pyet; anything else NaN.
    rn_old = pd.Series(
        [
            float(prep["rn_effective"].iloc[i])
            if prep["rn_kind"].iloc[i] in policy.old_accepted_rn_sources
            and np.isfinite(prep["rn_effective"].iloc[i])
            else np.nan
            for i in range(len(prep))
        ],
        index=dates,
        dtype=float,
    )
    rn_new = pd.to_numeric(prep["rn_effective"], errors="coerce")

    elevation = station_meta["elevation"]
    lat = station_meta.get("lat")

    old_kwargs = dict(
        tmean=t_old,
        wind=wind_clean,
        rn=rn_old,
        rh=rh_clean if rh_clean.notna().any() else None,
        elevation=elevation,
    )
    if lat is not None and np.isfinite(lat):
        old_kwargs["lat"] = lat
    old_raw = _safe_pyet(et.pm_fao56, clip_zero=False, **old_kwargs)
    old_value = _safe_pyet(et.pm_fao56, clip_zero=policy.clip_zero, **old_kwargs)

    new_kwargs = dict(tmean=t_new, rn=rn_new, elevation=elevation)
    if lat is not None and np.isfinite(lat):
        new_kwargs["lat"] = lat
    new_raw = _safe_pyet(et.priestley_taylor, clip_zero=False, **new_kwargs)
    new_value = _safe_pyet(et.priestley_taylor, clip_zero=policy.clip_zero, **new_kwargs)

    out = pd.DataFrame(index=dates)
    out["old_raw"] = old_raw
    out["old_value"] = old_value
    out["old_clipped"] = (old_raw < 0) & old_raw.notna()
    out["new_raw"] = new_raw
    out["new_value"] = new_value
    out["new_clipped"] = (new_raw < 0) & new_raw.notna()
    return out


def run_calculate_all_original(station: pd.DataFrame) -> pd.DataFrame | None:
    """Use the existing ``pyet.calculate_all`` entry for the original matrix.

    The caller table supplies the raw inputs (including ``rs`` and optional
    ``tmax/tmin``).  This layer is kept exactly as pyet provides it and is not
    used to decide comparability.  Returns ``None`` when the station frame does
    not carry enough metadata for ``calculate_all``.
    """
    try:
        dates = pd.DatetimeIndex(pd.to_datetime(station[DATE_COL]).dt.normalize()).rename(None)
        tmean = pd.to_numeric(station["tmean"], errors="coerce").set_axis(dates)
        wind = pd.to_numeric(station["wind"], errors="coerce").set_axis(dates)
        rh = pd.to_numeric(station["rh"], errors="coerce").set_axis(dates)
        if "rs" in station.columns:
            rs = pd.to_numeric(station["rs"], errors="coerce").set_axis(dates)
        else:
            rs = pd.Series(np.nan, index=dates, dtype=float)
        tmax = (
            pd.to_numeric(station["tmax"], errors="coerce").set_axis(dates)
            if "tmax" in station.columns
            else None
        )
        tmin = (
            pd.to_numeric(station["tmin"], errors="coerce").set_axis(dates)
            if "tmin" in station.columns
            else None
        )
        meta = _station_meta(station)
        elevation = meta.get("elevation")
        lat = meta.get("lat")
        return et.calculate_all(
            tmean, wind, rs, elevation, lat, tmax=tmax, tmin=tmin, rh=rh
        )
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class CrosscheckReport:
    """Container returned by :func:`reconcile_station_days`."""

    policy: Policy
    state: str
    audit: pd.DataFrame
    pairs: pd.DataFrame
    delivered_pairs: pd.DataFrame
    station_summary: pd.DataFrame
    formula_coverage: dict[str, Any]
    weighted_merge: dict[str, Any]
    zero_common_stations: list[dict[str, Any]]
    diagnosis: dict[str, Any]
    original_all: dict[str, pd.DataFrame] = dataclasses.field(default_factory=dict)
    withdrawal_compare: dict[str, Any] | None = None

    # -- query helpers ------------------------------------------------------

    def pair_lookup(self, station_id: str, date: str | pd.Timestamp) -> dict[str, Any] | None:
        """Look up, by the original time index, the two delivered values that
        were placed in a pair for a station-date (including days that have
        since left the comparable window)."""
        target = pd.Timestamp(date).normalize()
        mask = (
            (self.delivered_pairs[STATION_COL].astype(str) == str(station_id))
            & (pd.to_datetime(self.delivered_pairs[DATE_COL]).dt.normalize() == target)
        )
        rows = self.delivered_pairs[mask]
        if rows.empty:
            return None
        row = rows.iloc[0]
        return {
            "station_id": str(row[STATION_COL]),
            "date": pd.Timestamp(row[DATE_COL]).strftime("%Y-%m-%d"),
            "pair_key": row["pair_key"],
            "old_delivered": _none_if_nan(row["old_delivered"]),
            "old_delivered_source": row["old_delivered_source"],
            "new_delivered": _none_if_nan(row["new_delivered"]),
            "delta_delivered": _none_if_nan(row["delta_delivered"]),
            "current_comparable": bool(row["current_comparable"]),
            "exclude_reasons": row["exclude_reasons"],
            "paired_in_previous_print": bool(row["paired_in_previous_print"]),
        }

    def common_dates(self, station_id: str) -> list[str]:
        mask = self.pairs[STATION_COL].astype(str) == str(station_id)
        return [pd.Timestamp(d).strftime("%Y-%m-%d") for d in self.pairs.loc[mask, DATE_COL]]

    # -- serialisation ------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        overall = dict(self.weighted_merge.get("overall", {}))
        overall["pooled_common_day_mean_delta"] = (
            float(self.pairs["delta"].mean()) if len(self.pairs) else None
        )
        return {
            "state": self.state,
            "methods": {"old": OLD_METHOD_NAME, "new": NEW_METHOD_NAME, "diff_sign": self.policy.diff_sign},
            "overall": overall,
            "weighted_merge": {
                k: v for k, v in self.weighted_merge.items() if k != "station_weights_normalized"
            },
            "station_weights_normalized": self.weighted_merge.get("station_weights_normalized", {}),
            "station_summary": _records_jsonable(self.station_summary),
            "zero_common_stations": self.zero_common_stations,
            "formula_coverage": self.formula_coverage,
            "common_pairs": _records_jsonable(self.pairs),
            "delivered_pairs": _records_jsonable(self.delivered_pairs),
            "previous_print_diagnosis": self.diagnosis,
            "withdrawal_compare": self.withdrawal_compare,
        }

    def write_outputs(self, outdir: str | Path) -> list[Path]:
        out = Path(outdir)
        out.mkdir(parents=True, exist_ok=True)
        paths: list[Path] = []
        audit_csv = out / "crosscheck_daily_audit.csv"
        pairs_csv = out / "crosscheck_common_pairs.csv"
        delivered_csv = out / "crosscheck_delivered_pairs.csv"
        summary_csv = out / "crosscheck_station_summary.csv"
        json_path = out / "crosscheck_results.json"
        md_path = out / "crosscheck_report.md"
        self.audit.to_csv(audit_csv, index=False)
        self.pairs.to_csv(pairs_csv, index=False)
        self.delivered_pairs.to_csv(delivered_csv, index=False)
        self.station_summary.to_csv(summary_csv, index=False)
        json_path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        md_path.write_text(self.markdown(), encoding="utf-8")
        paths.extend([audit_csv, pairs_csv, delivered_csv, summary_csv, json_path, md_path])
        return paths

    def markdown(self) -> str:
        return build_markdown_report(self)


def _none_if_nan(value: Any) -> Any:
    try:
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return None
    except TypeError:
        return value
    if isinstance(value, (np.floating,)):
        value = float(value)
    return value


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (pd.Timestamp,)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return None if math.isnan(float(value)) else float(value)
    if isinstance(value, float):
        return None if math.isnan(value) else value
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if pd.isna(value) if not isinstance(value, (str, bytes, list, dict)) else False:
        return None
    return value


def _records_jsonable(frame: pd.DataFrame) -> list[dict[str, Any]]:
    records = frame.replace({np.nan: None}).to_dict(orient="records")
    return [_jsonable(r) for r in records]


# ---------------------------------------------------------------------------
# Main reconciliation entry
# ---------------------------------------------------------------------------


def reconcile_station_days(
    table: pd.DataFrame,
    policy: Policy,
    withdrawals: pd.DataFrame | None = None,
    state: str = "current",
    use_calculate_all: bool = True,
) -> CrosscheckReport:
    """Run the two-formula same-station-day cross-check under the adopted rules.

    Parameters
    ----------
    table:
        Caller station-day table (see :func:`load_station_table`).
    policy:
        Caller policy/ranges/weights/publication means.
    withdrawals:
        Withdrawal ledger (see :func:`load_withdrawals`).
    state:
        ``"current"`` applies withdrawals; ``"pre_withdrawal"`` restores the
        ledger originals.
    use_calculate_all:
        If True (default), also run :func:`pyet.calculate_all` per station to
        preserve the original all-method result layer.

    Returns
    -------
    CrosscheckReport
    """
    ledger = withdrawals if withdrawals is not None else load_withdrawals(None)
    wd_lookup = _withdrawal_lookup(ledger)

    audit_rows: list[pd.DataFrame] = []
    original_all: dict[str, pd.DataFrame] = {}

    for sid, station in table.groupby(STATION_COL, sort=True):
        sid = str(sid)
        prep = prepare_station_inputs(station, policy, wd_lookup, state=state)
        meta = _station_meta(station)
        old_eligible, old_reasons = _old_gate(prep, policy)
        new_eligible, new_reasons = _new_gate(prep, policy)
        results = compute_formula_results(
            prep, policy, meta, old_eligible, new_eligible
        )

        audit = prep.drop(columns=["rn_source_effective"]).copy()
        audit["old_eligible"] = old_eligible.values
        audit["old_reasons"] = old_reasons.values
        audit["new_eligible"] = new_eligible.values
        audit["new_reasons"] = new_reasons.values
        for col in ("old_raw", "old_value", "old_clipped", "new_raw", "new_value", "new_clipped"):
            audit[col] = results[col].values

        archived = (
            pd.to_numeric(station.set_index(DATE_COL)["old_delivered"], errors="coerce")
            if "old_delivered" in station.columns
            else pd.Series(np.nan, index=prep.index, dtype=float)
        )
        archived = archived.reindex(prep.index)
        audit["old_archived"] = archived.values

        old_delivered = audit["old_archived"].where(audit["old_archived"].notna(), audit["old_value"])
        new_delivered = audit["new_value"]
        audit["old_delivered_used"] = old_delivered.values
        audit["comparable"] = (
            audit["old_eligible"]
            & audit["new_eligible"]
            & audit["old_value"].notna()
            & audit["new_value"].notna()
        )
        audit["pair_status"] = np.select(
            [
                audit["comparable"],
                audit["new_value"].notna() & audit["old_value"].isna() & audit["old_archived"].isna(),
                audit["old_value"].notna() & audit["new_value"].isna(),
                audit["old_archived"].notna() & audit["old_value"].isna(),
            ],
            ["common", "new_only", "old_only", "archived_old_without_current_basis"],
            default="neither",
        )

        if use_calculate_all:
            original = run_calculate_all_original(station)
            if original is not None:
                original_all[sid] = original
                ca_dates = pd.DatetimeIndex(pd.to_datetime(original.index)).normalize()
                for ca_col, audit_col in (("FAO-56", "ca_fao56_original"),
                                           ("Priestley-Taylor", "ca_pt_original")):
                    if ca_col in original.columns:
                        mapping = dict(zip(ca_dates, pd.to_numeric(original[ca_col], errors="coerce")))
                        audit[audit_col] = [
                            mapping.get(pd.Timestamp(d).normalize(), np.nan) for d in audit[DATE_COL]
                        ]
                    else:
                        audit[audit_col] = np.nan
        audit_rows.append(audit)

    audit_all = (
        pd.concat(audit_rows, axis=0)
        .reset_index(drop=True)
        .sort_values([STATION_COL, DATE_COL])
        .reset_index(drop=True)
    )
    audit_all[DATE_COL] = pd.to_datetime(audit_all[DATE_COL])

    pairs = _build_common_pairs(audit_all, policy)
    delivered_pairs = _build_delivered_pairs(audit_all, policy)
    station_summary, formula_coverage = _build_summaries(audit_all, pairs, policy)
    weighted = _build_weighted_merge(station_summary, policy)
    zero_common = station_summary.loc[station_summary["n_common"] == 0].to_dict(orient="records")
    zero_common = [_jsonable(r) for r in zero_common]
    diagnosis = _diagnose_previous_print(audit_all, delivered_pairs, pairs, policy)

    return CrosscheckReport(
        policy=policy,
        state=state,
        audit=audit_all,
        pairs=pairs,
        delivered_pairs=delivered_pairs,
        station_summary=station_summary,
        formula_coverage=formula_coverage,
        weighted_merge=weighted,
        zero_common_stations=zero_common,
        diagnosis=diagnosis,
        original_all=original_all,
    )


def _station_meta(station: pd.DataFrame) -> dict[str, float]:
    meta: dict[str, float] = {}
    if "elevation" in station.columns:
        el = pd.to_numeric(station["elevation"], errors="coerce").dropna()
        if len(el):
            meta["elevation"] = float(el.iloc[0])
    if "lat" in station.columns:
        lat = pd.to_numeric(station["lat"], errors="coerce").dropna()
        if len(lat):
            meta["lat"] = float(lat.iloc[0])
    return meta


def _signed_delta(new_value: pd.Series, old_value: pd.Series, policy: Policy) -> pd.Series:
    if policy.diff_sign == "old_minus_new":
        return old_value - new_value
    return new_value - old_value


def _build_common_pairs(audit: pd.DataFrame, policy: Policy) -> pd.DataFrame:
    pairs = audit.loc[audit["comparable"]].copy()
    pairs["delta"] = _signed_delta(pairs["new_value"], pairs["old_value"], policy)
    pairs["pair_key"] = pairs[STATION_COL].astype(str) + "|" + pairs[DATE_COL].dt.strftime("%Y-%m-%d")
    cols = [
        STATION_COL, DATE_COL, "pair_key", "tmean", "rh", "wind",
        "rn_effective", "rn_kind", "rn_provenance",
        "old_raw", "old_value", "old_clipped",
        "new_raw", "new_value", "new_clipped", "delta",
    ]
    return pairs[cols].reset_index(drop=True)


def _build_delivered_pairs(audit: pd.DataFrame, policy: Policy) -> pd.DataFrame:
    """Every (station, date) where two delivered products exist.

    The old delivered value is the archived report final when present (the
    legacy product), otherwise the rule recomputation.  This ledger is what the
    index-based pair lookup queries, including days excluded from the common
    window.
    """
    rows = []
    print_scope = set(policy.previous_print_stations)
    for _, r in audit.iterrows():
        old_delivered = r["old_archived"] if pd.notna(r["old_archived"]) else r["old_value"]
        new_delivered = r["new_value"]
        if pd.isna(old_delivered) or pd.isna(new_delivered):
            continue
        delta = _signed_delta(pd.Series([new_delivered]), pd.Series([old_delivered]), policy).iloc[0]
        reasons = []
        if not bool(r["comparable"]):
            if pd.notna(r["old_archived"]) and pd.isna(r["old_value"]):
                reasons.append("old_archived_final_without_current_input_basis")
                if bool(r["rh_withdrawn"]) or bool(r["rn_withdrawn"]):
                    reasons.append("withdrawn_measurement")
            if not bool(r["old_eligible"]):
                reasons.append("old_gate:" + str(r["old_reasons"]))
            if not bool(r["new_eligible"]):
                reasons.append("new_gate:" + str(r["new_reasons"]))
        in_prev = (str(r[STATION_COL]) in print_scope) and bool(pd.notna(r["old_archived"]))
        rows.append(
            {
                STATION_COL: str(r[STATION_COL]),
                DATE_COL: r[DATE_COL],
                "pair_key": f"{r[STATION_COL]}|{pd.Timestamp(r[DATE_COL]):%Y-%m-%d}",
                "old_delivered": float(old_delivered),
                "old_delivered_source": "archived_report" if pd.notna(r["old_archived"]) else "pyet_rule",
                "new_delivered": float(new_delivered),
                "delta_delivered": float(delta),
                "current_comparable": bool(r["comparable"]),
                "exclude_reasons": ";".join(reasons),
                "paired_in_previous_print": bool(in_prev),
            }
        )
    columns = [
        STATION_COL, DATE_COL, "pair_key", "old_delivered", "old_delivered_source",
        "new_delivered", "delta_delivered", "current_comparable", "exclude_reasons",
        "paired_in_previous_print",
    ]
    frame = pd.DataFrame(rows, columns=columns)
    if frame.empty:
        return frame
    return frame.sort_values([STATION_COL, DATE_COL]).reset_index(drop=True)


def _reason_counter(audit: pd.DataFrame, formula: str) -> dict[str, int]:
    col = f"{formula}_reasons"
    counter: Counter[str] = Counter()
    for text in audit[col].fillna(""):
        for token in str(text).split(";"):
            token = token.strip()
            if token:
                counter[token.split("[")[0]] += 1
    return dict(sorted(counter.items()))


def _build_summaries(audit: pd.DataFrame, pairs: pd.DataFrame, policy: Policy) -> tuple[pd.DataFrame, dict[str, Any]]:
    rows = []
    for sid, station in audit.groupby(STATION_COL, sort=True):
        sid = str(sid)
        sp = pairs[pairs[STATION_COL].astype(str) == sid]
        common_dates = [pd.Timestamp(d).strftime("%Y-%m-%d") for d in sp[DATE_COL]]
        old_mask = station["old_eligible"].astype(bool) & station["old_value"].notna()
        new_mask = station["new_eligible"].astype(bool) & station["new_value"].notna()
        old_days = int(old_mask.sum())
        new_days = int(new_mask.sum())
        old_own_mean = float(station.loc[old_mask, "old_value"].mean()) if old_days else None
        new_own_mean = float(station.loc[new_mask, "new_value"].mean()) if new_days else None
        pub = policy.old_publication_means.get(sid)
        rows.append(
            {
                STATION_COL: sid,
                "legal_weight": policy.station_weights.get(sid),
                "n_table_days": int(len(station)),
                "old_computable_days": old_days,
                "new_computable_days": new_days,
                "old_missing_reasons": _reason_counter(station, "old"),
                "new_missing_reasons": _reason_counter(station, "new"),
                "n_common": int(len(sp)),
                "common_dates": common_dates,
                "station_mean_delta_common": float(sp["delta"].mean()) if len(sp) else None,
                "old_mean_on_common": float(sp["old_value"].mean()) if len(sp) else None,
                "new_mean_on_common": float(sp["new_value"].mean()) if len(sp) else None,
                "old_mean_own_coverage": old_own_mean,
                "new_mean_own_coverage": new_own_mean,
                "old_publication_mean": pub,
                "delta_old_vs_publication": (
                    None if pub is None or old_own_mean is None else old_own_mean - float(pub)
                ),
            }
        )
    summary = pd.DataFrame(rows)

    coverage = {
        "old": {
            "method": OLD_METHOD_NAME,
            "total_computable_station_days": int((audit["old_eligible"].astype(bool) & audit["old_value"].notna()).sum()),
            "total_table_station_days": int(len(audit)),
            "missing_reason_counts": _reason_counter(audit, "old"),
        },
        "new": {
            "method": NEW_METHOD_NAME,
            "total_computable_station_days": int((audit["new_eligible"].astype(bool) & audit["new_value"].notna()).sum()),
            "total_table_station_days": int(len(audit)),
            "missing_reason_counts": _reason_counter(audit, "new"),
        },
        "common": {
            "total_common_station_days": int(audit["comparable"].sum()),
            "pooled_mean_delta": float(pairs["delta"].mean()) if len(pairs) else None,
        },
    }
    return summary, coverage


def _build_weighted_merge(summary: pd.DataFrame, policy: Policy) -> dict[str, Any]:
    active = summary[(summary["n_common"] > 0) & summary["legal_weight"].notna()].copy()
    zero = summary[summary["n_common"] == 0]
    normalized: dict[str, float] = {}
    weighted_mean = None
    if not active.empty:
        total_weight = float(active["legal_weight"].astype(float).sum())
        if total_weight > 0:
            normalized = {
                str(r[STATION_COL]): float(r["legal_weight"]) / total_weight for _, r in active.iterrows()
            }
            weighted_mean = float(
                sum(normalized[str(r[STATION_COL])] * float(r["station_mean_delta_common"]) for _, r in active.iterrows())
            )
        else:
            # Caller supplied zero/negative weights for active stations; fall
            # back to equal station weighting rather than silently dropping.
            normalized = {str(r[STATION_COL]): 1.0 / len(active) for _, r in active.iterrows()}
            weighted_mean = float(active["station_mean_delta_common"].astype(float).mean())
    unweighted_station_mean = float(summary.loc[summary["n_common"] > 0, "station_mean_delta_common"].mean()) if (summary["n_common"] > 0).any() else None
    return {
        "overall": {
            "n_common_station_days": int(summary["n_common"].sum()),
            "unweighted_station_mean_delta": unweighted_station_mean,
            "legal_weighted_station_mean_delta": weighted_mean,
            "diff_sign": policy.diff_sign,
        },
        "station_weights_normalized": normalized,
        "stations_used": [str(s) for s in active[STATION_COL]],
        "zero_common_stations_excluded": [str(s) for s in zero[STATION_COL]],
        "note": "Weights are renormalised only over stations that still have common days; "
        "zero-common stations are listed separately and receive no weight in the merge.",
    }


def _diagnose_previous_print(
    audit: pd.DataFrame,
    delivered_pairs: pd.DataFrame,
    pairs: pd.DataFrame,
    policy: Policy,
) -> dict[str, Any]:
    """Reconstruct where the previously printed mean error came from."""
    scope = list(policy.previous_print_stations)
    scoped = delivered_pairs[delivered_pairs[STATION_COL].astype(str).isin(scope)] if scope else delivered_pairs
    naive_rows = scoped[scoped["paired_in_previous_print"]] if scope else scoped
    naive_mean = float(naive_rows["delta_delivered"].mean()) if len(naive_rows) else None
    correct_scoped = pairs[pairs[STATION_COL].astype(str).isin(scope)] if scope else pairs
    correct_mean = float(correct_scoped["delta"].mean()) if len(correct_scoped) else None

    contaminated = naive_rows[~naive_rows["current_comparable"]]
    contaminated_detail = _records_jsonable(contaminated[
        [STATION_COL, DATE_COL, "pair_key", "old_delivered", "new_delivered", "delta_delivered", "exclude_reasons"]
    ]) if not contaminated.empty else []

    recorded = policy.previous_printed_mean_diff
    matches = None
    if recorded is not None and naive_mean is not None:
        matches = abs(round(naive_mean, 2) - float(recorded)) < 1e-9 or abs(naive_mean - float(recorded)) < 0.005

    return {
        "recorded_previous_printed_mean_diff": recorded,
        "print_scope_stations": scope,
        "legacy_pairing_rule": (
            "旧打印脚本按“两侧都有交付数”逐站日配对：旧值优先取旧日报归档最终数（old_delivered），"
            "只要产物列有个数就入对，不复核该站日本次采用的输入规则与撤回状态。"
        ),
        "recomputed_naive_mean_from_delivered_ledger": naive_mean,
        "naive_pair_count": int(len(naive_rows)),
        "naive_pairs": _records_jsonable(naive_rows[
            [STATION_COL, DATE_COL, "pair_key", "old_delivered", "old_delivered_source",
             "new_delivered", "delta_delivered", "current_comparable"]
        ]),
        "contaminating_non_comparable_pairs": contaminated_detail,
        "correct_rule_common_mean_same_scope": correct_mean,
        "correct_rule_common_dates": [
            f"{r[STATION_COL]}|{pd.Timestamp(r[DATE_COL]):%Y-%m-%d}" for _, r in correct_scoped.iterrows()
        ],
        "recorded_value_reproduced_by_naive_rule": matches,
        "explanation": (
            "之前打印的均值误差来自旧日报归档列的“按产物存在即配对”口径：它把已撤回实测湿度、"
            "不再具备确认依据的站日（DB-01 2026-01-08，旧归档最终数 2.92）仍与新式当日交付值配对，"
            "且旧值用刊印/归档的两位小数；校正入口只保留按本次输入规则两式均实际可算的共同站日，"
            "并严格按原时间索引配对、按法定站权合并。"
        ),
    }


# ---------------------------------------------------------------------------
# Withdrawal before/after comparison
# ---------------------------------------------------------------------------


def compare_withdrawal_states(
    table: pd.DataFrame,
    policy: Policy,
    withdrawals: pd.DataFrame | None = None,
    use_calculate_all: bool = True,
) -> dict[str, Any]:
    """Run the cross-check in current and pre-withdrawal states and diff them."""
    current = reconcile_station_days(table, policy, withdrawals, state="current", use_calculate_all=use_calculate_all)
    pre = reconcile_station_days(table, policy, withdrawals, state="pre_withdrawal", use_calculate_all=use_calculate_all)

    impact_events: list[dict[str, Any]] = []
    ledger = withdrawals if withdrawals is not None else load_withdrawals(None)
    for _, w in ledger.iterrows():
        sid = str(w[STATION_COL])
        dt = pd.Timestamp(w[DATE_COL]).normalize()
        variable = str(w["variable"])
        cur_row = current.audit[(current.audit[STATION_COL].astype(str) == sid) & (pd.to_datetime(current.audit[DATE_COL]).dt.normalize() == dt)]
        pre_row = pre.audit[(pre.audit[STATION_COL].astype(str) == sid) & (pd.to_datetime(pre.audit[DATE_COL]).dt.normalize() == dt)]
        if cur_row.empty or pre_row.empty:
            continue
        c, p = cur_row.iloc[0], pre_row.iloc[0]
        impact_events.append(
            {
                "station_id": sid,
                "date": dt.strftime("%Y-%m-%d"),
                "variable": variable,
                "original_value": _none_if_nan(w.get("original_value")),
                "original_source": _none_if_nan(w.get("original_source")),
                "reason": _none_if_nan(w.get("reason")),
                "current_input_value": _none_if_nan(c[variable]) if variable in c.index else None,
                "restored_input_value": _none_if_nan(p[variable]) if variable in p.index else None,
                "rn_effective_current": _none_if_nan(c["rn_effective"]),
                "rn_provenance_current": c["rn_provenance"],
                "rn_effective_pre": _none_if_nan(p["rn_effective"]),
                "rn_provenance_pre": p["rn_provenance"],
                "old_result_current": _none_if_nan(c["old_value"]),
                "old_result_pre_withdrawal": _none_if_nan(p["old_value"]),
                "new_result_current": _none_if_nan(c["new_value"]),
                "new_result_pre_withdrawal": _none_if_nan(p["new_value"]),
                "comparable_current": bool(c["comparable"]),
                "comparable_pre_withdrawal": bool(p["comparable"]),
                "affected_results": [
                    name
                    for name, cv, pv in [
                        ("old_fao56", c["old_value"], p["old_value"]),
                        ("new_pt", c["new_value"], p["new_value"]),
                        ("rn_effective", c["rn_effective"], p["rn_effective"]),
                    ]
                    if not (_vals_close(cv, pv))
                ],
            }
        )

    def state_brief(report: CrosscheckReport) -> dict[str, Any]:
        stations = []
        for _, r in report.station_summary.iterrows():
            stations.append(
                {
                    "station_id": r[STATION_COL],
                    "common_dates": r["common_dates"],
                    "n_common": int(r["n_common"]),
                    "station_mean_delta_common": _none_if_nan(r["station_mean_delta_common"]),
                    "old_computable_days": int(r["old_computable_days"]),
                    "new_computable_days": int(r["new_computable_days"]),
                    "old_mean_own_coverage": _none_if_nan(r["old_mean_own_coverage"]),
                    "delta_old_vs_publication": _none_if_nan(r["delta_old_vs_publication"]),
                }
            )
        return {
            "weighted_legal_mean_delta": report.weighted_merge["overall"]["legal_weighted_station_mean_delta"],
            "pooled_common_mean_delta": report.weighted_merge["overall"]["unweighted_station_mean_delta"],
            "stations": stations,
            "zero_common_stations": report.zero_common_stations,
        }

    diff_fields = [
        "rn_effective", "rn_kind", "rn_provenance", "old_value", "new_value",
        "old_eligible", "new_eligible", "comparable", "old_reasons", "new_reasons",
        "pair_status",
    ]
    merged = current.audit[["station_id", "date"] + diff_fields].merge(
        pre.audit[["station_id", "date"] + diff_fields],
        on=["station_id", "date"],
        suffixes=("_current", "_pre"),
    )
    state_diff: list[dict[str, Any]] = []
    for _, r in merged.iterrows():
        changed = [
            col
            for col in diff_fields
            if not _vals_close(r[f"{col}_current"], r[f"{col}_pre"])
        ]
        if not changed:
            continue
        state_diff.append(
            _jsonable(
                {
                    "station_id": str(r["station_id"]),
                    "date": pd.Timestamp(r["date"]).strftime("%Y-%m-%d"),
                    "changed_fields": changed,
                    "current": {col: r[f"{col}_current"] for col in changed},
                    "pre_withdrawal": {col: r[f"{col}_pre"] for col in changed},
                }
            )
        )

    return {
        "current": state_brief(current),
        "pre_withdrawal": state_brief(pre),
        "impact_events": impact_events,
        "state_diff": state_diff,
        "current_report": current,
        "pre_report": pre,
    }


def _vals_close(a: Any, b: Any, tol: float = 1e-9) -> bool:
    try:
        if pd.isna(a) and pd.isna(b):
            return True
        return abs(float(a) - float(b)) <= tol
    except (TypeError, ValueError):
        return bool(a == b)


# ---------------------------------------------------------------------------
# Markdown report
# ---------------------------------------------------------------------------


def _fmt(value: Any, digits: int = 4) -> str:
    value = _none_if_nan(value)
    if value is None:
        return "—"
    if isinstance(value, (bool, np.bool_)):
        return "是" if bool(value) else "否"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return str(value)


def _diff_cell(value: Any) -> str:
    """Human-readable cell for the before/after state-diff listing."""
    if value is None:
        return "—"
    if isinstance(value, (bool, np.bool_)):
        return "是" if bool(value) else "否"
    if isinstance(value, str):
        return value if value.strip() else "（空）"
    rendered = _fmt(value)
    return rendered if rendered != "—" else "—"


def build_markdown_report(report: CrosscheckReport) -> str:
    p = report.policy
    lines: list[str] = []
    add = lines.append

    add("# 两版日报方法同站日校对报告（pyet）")
    add("")
    add(f"- 数据状态：`{report.state}`（`current`=按撤回台账后的现表；`pre_withdrawal`=恢复台账原值）")
    add(f"- 旧式（旧刊日报口径）：**{OLD_METHOD_NAME}** → `pyet.pm_fao56`，仅用实测湿度求水汽压，无另报 ea、无估算回退")
    add(f"- 新式：**{NEW_METHOD_NAME}** → `pyet.priestley_taylor`（直接净辐射 `rn`，按登记补测/一日沿用规则备料）")
    add(f"- 差值约定：`{p.diff_sign}`（报告中 Δ = 新式 − 旧式，除非策略另有声明）")
    add(f"- 可比判定：交接入口按本次输入规则逐站逐日核验，两式均实际参与且交付值有限；函数裁零得到的 `0.0` 计为真实结果")
    add("")

    wm = report.weighted_merge["overall"]
    add("## 1. 总览")
    add("")
    add(f"- 共同可比站日数：**{int(report.audit['comparable'].sum())}**；共同天 pooled 均差：**{_fmt(report.pairs['delta'].mean() if len(report.pairs) else None)} mm/d**")
    add(f"- 逐站均差的简单平均：**{_fmt(wm['unweighted_station_mean_delta'])} mm/d**")
    add(f"- 按法定站权合并（仅在仍有共同日的站间归一）：**{_fmt(wm['legal_weighted_station_mean_delta'])} mm/d**")
    norm = report.weighted_merge["station_weights_normalized"]
    if norm:
        add("- 归一后权重：" + "，".join(f"`{s}`={w:.4f}" for s, w in norm.items()))
    if report.zero_common_stations:
        add("- 共同日为零、单列不参与权重合并的站：" + "，".join(f"`{z[STATION_COL]}`" for z in report.zero_common_stations))
    add("")

    add("## 2. 共同天配对明细（按原时间索引）")
    add("")
    if report.pairs.empty:
        add("本次没有任何共同可比站日。")
    else:
        add("| 站 | 日期 | 旧 FAO56 | 新 PT | Δ(新−旧) | 新是否裁零 | rn 来源 |")
        add("|---|---|---:|---:|---:|:---:|---|")
        for _, r in report.pairs.iterrows():
            add(
                f"| {r[STATION_COL]} | {pd.Timestamp(r[DATE_COL]):%Y-%m-%d} | {_fmt(r['old_value'])} | "
                f"{_fmt(r['new_value'])} | {_fmt(r['delta'])} | {'是(原值'+_fmt(r['new_raw'])+')' if bool(r['new_clipped']) else '否'} | "
                f"{r['rn_provenance'] or r['rn_kind']} |"
            )
    add("")

    add("## 3. 逐站可比覆盖与均差")
    add("")
    add("| 站 | 法定权重 | 表内天数 | 旧式可算 | 新式可算 | 共同天数 | 共同日期 | 逐站均差 | 旧式共同均值 | 旧式自有覆盖均值 | 旧刊刊印均值 | 与旧刊差 |")
    add("|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|")
    for _, r in report.station_summary.iterrows():
        weight = "—" if r["legal_weight"] is None or pd.isna(r["legal_weight"]) else _fmt(r["legal_weight"], 3)
        pub = _fmt(r["old_publication_mean"], 2)
        add(
            f"| {r[STATION_COL]} | {weight} | {r['n_table_days']} | {r['old_computable_days']} | "
            f"{r['new_computable_days']} | **{r['n_common']}** | {', '.join(r['common_dates']) or '—'} | "
            f"{_fmt(r['station_mean_delta_common'])} | {_fmt(r['old_mean_on_common'])} | "
            f"{_fmt(r['old_mean_own_coverage'])} | {pub} | {_fmt(r['delta_old_vs_publication'])} |"
        )
    add("")

    add("### 3.1 各公式可算日数与缺件说明")
    add("")
    for key, label in (("old", "旧式 FAO56"), ("new", "新式 PT")):
        cov = report.formula_coverage[key]
        add(f"- **{label}**：可算 {cov['total_computable_station_days']}/{cov['total_table_station_days']} 站日；拒因计数："
            + (", ".join(f"{k}×{v}" for k, v in cov["missing_reason_counts"].items()) or "无"))
    add("")
    add("逐站缺件明细见 `crosscheck_daily_audit.csv` 的 `old_reasons` / `new_reasons` 列。")
    add("")

    add("## 4. 交付值配对台账与出窗查询")
    add("")
    add("下表登记所有“两侧都有交付数”的站日（含已退出共同窗口的日子）；可用 `report.pair_lookup(station_id, date)` 按原时间索引查到被放在一对的两个交付值。")
    add("")
    if report.delivered_pairs.empty:
        add("无交付配对。")
    else:
        add("| 站 | 日期 | 旧交付值(来源) | 新交付值 | 交付差 | 当前是否可比 | 排除原因 |")
        add("|---|---|---:|---:|---:|:---:|---|")
        for _, r in report.delivered_pairs.iterrows():
            add(
                f"| {r[STATION_COL]} | {pd.Timestamp(r[DATE_COL]):%Y-%m-%d} | {_fmt(r['old_delivered'])}"
                f"({r['old_delivered_source']}) | {_fmt(r['new_delivered'])} | {_fmt(r['delta_delivered'])} | "
                f"{'是' if bool(r['current_comparable']) else '否'} | {r['exclude_reasons'] or '—'} |"
            )
    add("")

    diag = report.diagnosis
    add("## 5. 之前打印均值误差的来源")
    add("")
    add(f"- 旧打印记录的均值差：**{_fmt(diag['recorded_previous_printed_mean_diff'], 3)} mm/d**，范围站：{', '.join(diag['print_scope_stations']) or '（未指定）'}")
    add(f"- 用交付台账按“有两个产物即配对”的旧规则重算：**{_fmt(diag['recomputed_naive_mean_from_delivered_ledger'], 6)} mm/d**（{diag['naive_pair_count']} 对）；"
        f"能否复现旧打印值：{'是' if diag['recorded_value_reproduced_by_naive_rule'] else '否'}")
    add(f"- 同一范围按本次输入规则的正确共同天均差：**{_fmt(diag['correct_rule_common_mean_same_scope'], 6)} mm/d**，共同日：{', '.join(diag['correct_rule_common_dates'])}")
    if diag["contaminating_non_comparable_pairs"]:
        add("- 混入旧打印、但当前不具备可比依据的配对：")
        for item in diag["contaminating_non_comparable_pairs"]:
            add(
                f"  - `{item['pair_key']}`：旧交付 {_fmt(item['old_delivered'])} / 新交付 {_fmt(item['new_delivered'])}，"
                f"差 {_fmt(item['delta_delivered'])}；原因：{item['exclude_reasons']}"
            )
    add(f"- 溯源结论：{diag['explanation']}")
    add("")

    add("## 6. 撤回前后查询与受影响输入/结果")
    add("")
    wc = report.withdrawal_compare
    if wc is None:
        add("本次报告未附带撤回台账对比；调用 `compare_withdrawal_states(...)` 可生成撤回前后对照。")
    else:
        add("| 状态 | 法定加权均差 | 站 | 共同日期 | 共同数 | 逐站均差 | 旧式可算日 | 与旧刊差 |")
        add("|---|---:|---|---|---:|---:|---:|---:|")
        for state_key, state_label in (("current", "撤回后(当前)"), ("pre_withdrawal", "撤回前(恢复原值)")):
            brief = wc[state_key]
            for st in brief["stations"]:
                add(
                    f"| {state_label} | {_fmt(brief['weighted_legal_mean_delta'])} | {st['station_id']} | "
                    f"{', '.join(st['common_dates']) or '—'} | {st['n_common']} | {_fmt(st['station_mean_delta_common'])} | "
                    f"{st['old_computable_days']} | {_fmt(st['delta_old_vs_publication'])} |"
                )
        add("")
        add("### 受影响的原输入与结果")
        add("")
        if not wc["impact_events"]:
            add("撤回台账为空或未命中本表站日。")
        for ev in wc["impact_events"]:
            add(f"- `{ev['station_id']} {ev['date']} {ev['variable']}`（台账原值 {_fmt(ev['original_value'])}，来源 {ev['original_source']}，事由 {ev['reason']}）")
            if ev["variable"] == "rn":
                add(
                    f"  - 原输入 `rn`：当前表值 {_fmt(ev['current_input_value'])} → 撤回前恢复 {_fmt(ev['restored_input_value'])}；"
                    f"有效辐射料：当前 `{ev['rn_provenance_current'] or _fmt(ev['rn_effective_current'])}`"
                    f"（rn={_fmt(ev['rn_effective_current'])}） vs 撤回前 `{ev['rn_provenance_pre'] or _fmt(ev['rn_effective_pre'])}`"
                    f"（rn={_fmt(ev['rn_effective_pre'])}）"
                )
            else:
                add(
                    f"  - 原输入 `{ev['variable']}`：当前值 {_fmt(ev['current_input_value'])} → "
                    f"撤回前恢复 {_fmt(ev['restored_input_value'])}"
                )
            add(f"  - 结果：旧式 {_fmt(ev['old_result_current'])} → {_fmt(ev['old_result_pre_withdrawal'])}；"
                f"新式 {_fmt(ev['new_result_current'])} → {_fmt(ev['new_result_pre_withdrawal'])}")
            add(f"  - 可比状态：当前 {'是' if ev['comparable_current'] else '否'}；"
                f"撤回前 {'是' if ev['comparable_pre_withdrawal'] else '否'}；"
                f"变化的结果项：{', '.join(ev['affected_results']) or '无'}")
        state_diff = wc.get("state_diff", [])
        if state_diff:
            add("")
            add("**撤回前后全部发生变化的站日（含 D+1 沿用级联）：**")
            for item in state_diff:
                add(
                    f"- `{item['station_id']} {item['date']}` 变化字段：{', '.join(item['changed_fields'])}"
                )
                cur = item["current"]
                pre = item["pre_withdrawal"]
                for field in item["changed_fields"]:
                    add(
                        f"  - `{field}`：当前 {_diff_cell(cur.get(field))} → "
                        f"撤回前 {_diff_cell(pre.get(field))}"
                    )
        add("")
        add("> 辐射补测纪律：补单日断点只取过去最近一次合格实测净辐射且最多沿用一天；派生沿用值不得再作为实测捐赠源；"
            "撤回日 D 的实测/补测在当前状态下被移除后，D+1 不得把 D 的值再次当作实测（若 D 与 D+1 间无其他合格实测且超出一天沿用，则 D+1 新式亦缺件，见上表 `DB-02 2026-01-07`）。"
            "另一公式同日若有独立数据，仍计该公式自己的覆盖。")
    add("")

    add("## 7. 旧刊逐站刊印均值对照")
    add("")
    for _, r in report.station_summary.iterrows():
        pub = r["old_publication_mean"]
        if pub is None or pd.isna(pub):
            add(f"- `{r[STATION_COL]}`：调用方未提供旧刊刊印均值（且共同日 {r['n_common']} 天，单列）。")
        else:
            add(
                f"- `{r[STATION_COL]}`：旧刊刊印 {_fmt(pub, 2)} mm/d；本次旧式自有覆盖均值 {_fmt(r['old_mean_own_coverage'])} mm/d；"
                f"差（本次重算−刊印）= {_fmt(r['delta_old_vs_publication'], 4)} mm/d；"
                f"旧式当前可算日期覆盖 {r['old_computable_days']} 天。"
            )
    add("")

    add("## 8. 原结果层（calculate_all 照用）")
    add("")
    add(f"已对 {len(report.original_all)} 个站调用 `pyet.calculate_all` 生成全部 18 个方法的原结果矩阵（保留 pyet 原样，未改公式）；"
        "逐站逐日的 `FAO-56` / `Priestley-Taylor` 原结果已按原时间索引并入 `crosscheck_daily_audit.csv` 的 "
        "`ca_fao56_original` / `ca_pt_original` 列。校对配对的权威值来自交接入口按本次输入规则备料后调用的 "
        "`pyet.pm_fao56` / `pyet.priestley_taylor`；`calculate_all` 层使用表内 `rs/tmax/tmin` 走 pyet 原有辐射估算路径，"
        "仅作原结果留存与对照，不参与可比判定。")
    add("")
    add("## 输出文件")
    add("- `crosscheck_common_pairs.csv`：共同可比站日配对与 Δ")
    add("- `crosscheck_daily_audit.csv`：逐站逐日输入、QC、rn 来源、两式原始/交付值与拒因")
    add("- `crosscheck_delivered_pairs.csv`：全部交付配对台账（含出窗日）")
    add("- `crosscheck_station_summary.csv`：逐站覆盖、均差、权重与旧刊差")
    add("- `crosscheck_results.json`：上述结果的结构化 JSON")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

# Caller-facing aliases for the handoff entry.
handoff_crosscheck = reconcile_station_days
crosscheck_station_days = reconcile_station_days

DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "crosscheck_data"
DEFAULT_OUT_DIR = Path(__file__).resolve().parent / "crosscheck_output"


def run_from_files(
    table_path: str | Path = DEFAULT_DATA_DIR / "station_daily.csv",
    policy_path: str | Path = DEFAULT_DATA_DIR / "policy.json",
    withdrawals_path: str | Path | None = DEFAULT_DATA_DIR / "withdrawals.csv",
    outdir: str | Path = DEFAULT_OUT_DIR,
) -> CrosscheckReport:
    table = load_station_table(table_path)
    policy = load_policy(policy_path)
    withdrawals = load_withdrawals(withdrawals_path)
    comparison = compare_withdrawal_states(table, policy, withdrawals)
    report: CrosscheckReport = comparison["current_report"]
    report.withdrawal_compare = {k: v for k, v in comparison.items() if k not in ("current_report", "pre_report")}
    paths = report.write_outputs(outdir)
    print(f"[daily_crosscheck] table={table_path} stations={table[STATION_COL].nunique()} days={len(table)}")
    print(f"[daily_crosscheck] common station-days={int(report.audit['comparable'].sum())} "
          f"legal weighted mean delta={_fmt(report.weighted_merge['overall']['legal_weighted_station_mean_delta'], 6)} mm/d")
    for p in paths:
        print(f"[daily_crosscheck] wrote {p}")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cross-check FAO56-PM vs Priestley-Taylor on rule-valid common station-days.")
    parser.add_argument("--table", default=str(DEFAULT_DATA_DIR / "station_daily.csv"))
    parser.add_argument("--policy", default=str(DEFAULT_DATA_DIR / "policy.json"))
    parser.add_argument("--withdrawals", default=str(DEFAULT_DATA_DIR / "withdrawals.csv"))
    parser.add_argument("--outdir", default=str(DEFAULT_OUT_DIR))
    args = parser.parse_args(argv)
    wd = args.withdrawals if args.withdrawals and Path(args.withdrawals).exists() else None
    run_from_files(args.table, args.policy, wd, args.outdir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
