"""Spherical-bin feasibility for catalogs with finite accuracy circles.

The geometry and the count table are deliberately separate:

1. Every observation center is precessed to a common epoch with PyMeeus.
2. A source is the intersection of all its precessed accuracy caps.
3. A bin is possible only if the closed intersection meets it.  A witness
   inside the bin is preferred; a contact point is assigned to the first bin
   in the catalog's supplied order.
4. Every reported lower or upper bound carries one point per source, and
   recomputing the table from that witness reproduces the whole table.
"""

from __future__ import annotations

import itertools
import json
import math
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from pymeeus.Angle import Angle
from pymeeus.Coordinates import precession_equatorial
from pymeeus.Epoch import Epoch, JDE2000

DOT_TOL = 1.0e-13
INTERIOR_MARGIN_DEG = 1.0e-6
POLE_TOL = 1.0e-12


def unit_vector(ra_deg: float, dec_deg: float) -> tuple[float, float, float]:
    """Return the unit vector for right ascension and declination."""
    ra = math.radians(ra_deg)
    dec = math.radians(dec_deg)
    return (
        math.cos(dec) * math.cos(ra),
        math.cos(dec) * math.sin(ra),
        math.sin(dec),
    )


def vector_to_radec(vector: Sequence[float]) -> tuple[float, float]:
    """Return right ascension and declination in degrees for a vector."""
    x, y, z = vector
    norm = math.sqrt(x * x + y * y + z * z)
    if norm == 0.0:
        raise ValueError("Cannot convert a zero vector")
    x, y, z = x / norm, y / norm, z / norm
    dec = math.degrees(math.asin(max(-1.0, min(1.0, z))))
    if abs(x) < POLE_TOL and abs(y) < POLE_TOL:
        ra = 0.0
    else:
        ra = math.degrees(math.atan2(y, x)) % 360.0
        if abs(ra - 360.0) < 1.0e-12:
            ra = 0.0
    return ra, dec


def angular_separation(
    first: Sequence[float], second: Sequence[float]
) -> float:
    """Return the central angle in radians between two unit vectors."""
    dot = _dot(first, second)
    cross = _cross(first, second)
    return math.atan2(math.sqrt(_dot(cross, cross)), dot)


def _dot(first: Sequence[float], second: Sequence[float]) -> float:
    return sum(a * b for a, b in zip(first, second))


def _cross(
    first: Sequence[float], second: Sequence[float]
) -> tuple[float, float, float]:
    return (
        first[1] * second[2] - first[2] * second[1],
        first[2] * second[0] - first[0] * second[2],
        first[0] * second[1] - first[1] * second[0],
    )


def _normal(vector: Sequence[float]) -> tuple[float, float, float]:
    norm = math.sqrt(_dot(vector, vector))
    if norm == 0.0:
        raise ValueError("Cannot normalize a zero vector")
    return tuple(value / norm for value in vector)


@dataclass(frozen=True)
class Constraint:
    """A closed spherical half-space ``normal . point >= offset``."""

    normal: tuple[float, float, float]
    offset: float


def _satisfied(
    constraint: Constraint,
    point: Sequence[float],
    tol: float = DOT_TOL,
) -> bool:
    return _dot(constraint.normal, point) >= constraint.offset - tol


def _valid(
    point: Sequence[float],
    constraints: Sequence[Constraint],
    tol: float = DOT_TOL,
) -> bool:
    return all(_satisfied(item, point, tol) for item in constraints)


def _pair_intersections(
    first: Constraint, second: Constraint
) -> list[tuple[float, float, float]]:
    """Return intersections of two spherical small-circle boundaries."""
    dot = _dot(first.normal, second.normal)
    denominator = 1.0 - dot * dot
    cross = _cross(first.normal, second.normal)
    cross_norm = math.sqrt(_dot(cross, cross))
    if denominator < 1.0e-16 or cross_norm < 1.0e-14:
        return []
    first_factor = (first.offset - dot * second.offset) / denominator
    second_factor = (second.offset - dot * first.offset) / denominator
    base = tuple(
        first_factor * a + second_factor * b
        for a, b in zip(first.normal, second.normal)
    )
    base_norm_sq = _dot(base, base)
    if base_norm_sq > 1.0 + 1.0e-9:
        return []
    direction = _normal(cross)
    height = math.sqrt(max(0.0, 1.0 - base_norm_sq))
    if height <= 1.0e-15:
        return [tuple(base)]
    delta = tuple(height * value for value in direction)
    return [
        tuple(base[i] + delta[i] for i in range(3)),
        tuple(base[i] - delta[i] for i in range(3)),
    ]


def _candidate_points(
    constraints: Sequence[Constraint],
    seeds: Iterable[Sequence[float]] = (),
) -> list[tuple[float, float, float]]:
    """Return vertices where a closed convex intersection can occur."""
    candidates: list[tuple[float, float, float]] = []
    seen: set[tuple[float, float, float]] = set()

    def add(point: Sequence[float]) -> None:
        norm = math.sqrt(_dot(point, point))
        if norm == 0.0:
            return
        item = tuple(value / norm for value in point)
        key = tuple(round(value, 14) for value in item)
        if key not in seen:
            seen.add(key)
            candidates.append(item)

    for constraint in constraints:
        add(constraint.normal)
    for seed in seeds:
        add(seed)
    for first, second in itertools.combinations(constraints, 2):
        for point in _pair_intersections(first, second):
            add(point)
    return candidates


def feasible_point(
    constraints: Sequence[Constraint],
    seeds: Iterable[Sequence[float]] = (),
    tol: float = DOT_TOL,
) -> tuple[float, float, float] | None:
    """Return one point in a closed spherical intersection, or ``None``."""
    if not constraints:
        return (1.0, 0.0, 0.0)
    for point in _candidate_points(constraints, seeds):
        if _valid(point, constraints, tol):
            return point
    return None


def intersection_points(
    constraints: Sequence[Constraint],
    seeds: Iterable[Sequence[float]] = (),
    tol: float = DOT_TOL,
) -> list[tuple[float, float, float]]:
    """Return all feasible constraint vertices, or ``[]`` if empty."""
    points = [
        point
        for point in _candidate_points(constraints, seeds)
        if _valid(point, constraints, tol)
    ]
    if not points:
        point = feasible_point(constraints, seeds, tol)
        if point is not None:
            points.append(point)
    return points


@dataclass(frozen=True)
class SphericalBin:
    """A closed RA/Dec bin permitted to cross the RA zero point."""

    name: str
    ra_min: float
    ra_max: float
    dec_min: float
    dec_max: float

    def __post_init__(self) -> None:
        raw_width = self.ra_max - self.ra_min
        if math.isclose(raw_width, 360.0, abs_tol=1.0e-12):
            width = 360.0
        else:
            width = raw_width % 360.0
        if width <= 0.0 or width > 360.0:
            raise ValueError("RA width must be in (0, 360] degrees")
        if width > 180.0 and not width >= 360.0:
            raise ValueError(
                "RA bins wider than 180 degrees must be split into "
                "narrower bins"
            )
        if not (-90.0 <= self.dec_min < self.dec_max <= 90.0):
            raise ValueError("Invalid declination range")
        object.__setattr__(self, "_ra_width", width)
        object.__setattr__(self, "_constraints", self._build(0.0))
        object.__setattr__(
            self, "_interior", self._build(INTERIOR_MARGIN_DEG)
        )

    @property
    def ra_width(self) -> float:
        return self._ra_width

    def _build(self, margin: float) -> tuple[Constraint, ...]:
        dec_min = self.dec_min + margin
        dec_max = self.dec_max - margin
        if dec_min >= dec_max:
            return tuple()
        result = [Constraint((0.0, 0.0, 1.0), math.sin(
            math.radians(dec_min)
        ))]
        if dec_max < 90.0:
            result.append(
                Constraint(
                    (0.0, 0.0, -1.0), -math.sin(math.radians(dec_max))
                )
            )
        width = self.ra_width - 2.0 * margin
        if width >= 360.0:
            width = 360.0
        if 0.0 < width <= 180.0:
            start = math.radians(self.ra_min + margin)
            end = math.radians(self.ra_min + margin + width)
            result.append(
                Constraint(
                    (-math.sin(start), math.cos(start), 0.0), 0.0
                )
            )
            result.append(
                Constraint(
                    (math.sin(end), -math.cos(end), 0.0), 0.0
                )
            )
        return tuple(result)

    def constraints(self) -> tuple[Constraint, ...]:
        return self._constraints

    def interior_constraints(self) -> tuple[Constraint, ...]:
        return self._interior

    def contains(self, point: Sequence[float],
                 tol: float = DOT_TOL) -> bool:
        """Closed membership, including every RA interval at a pole."""
        return _valid(point, self._constraints, tol)

    def has_interior(self) -> bool:
        return bool(self._interior)


@dataclass(frozen=True)
class Observation:
    """One exposure; a zero radius marks an already definite point."""

    obs_id: str
    epoch: Any
    ra_deg: float
    dec_deg: float
    error_arcsec: float = 0.0
    utc: bool = False
    verified_source: str | None = None

    def epoch_object(self) -> Epoch:
        if isinstance(self.epoch, Epoch):
            return self.epoch
        if isinstance(self.epoch, dict):
            values = dict(self.epoch)
            utc = values.pop("utc", self.utc)
            return Epoch(
                (values["year"], values["month"], values["day"]),
                utc=utc,
            )
        if isinstance(self.epoch, (tuple, list)):
            return Epoch(self.epoch, utc=self.utc)
        if isinstance(self.epoch, (int, float)):
            return Epoch(float(self.epoch), utc=self.utc)
        raise TypeError("Epoch must be Epoch, a list, or a JDE number")


@dataclass
class Source:
    """Verified same-source observations and the catalog that books it."""

    source_id: str
    observations: list[Observation]
    catalog: str = ""

    def observation_ids(self) -> list[str]:
        return [item.obs_id for item in self.observations]


@dataclass
class Catalog:
    """An ordered bin list and the sources it contains."""

    name: str
    bins: list[SphericalBin]
    sources: list[Source]

    def bin_names(self) -> list[str]:
        return [item.name for item in self.bins]

    def bin(self, name: str) -> SphericalBin:
        for item in self.bins:
            if item.name == name:
                return item
        raise KeyError(name)

    def first_bin(
        self, point: Sequence[float], tol: float = DOT_TOL
    ) -> SphericalBin | None:
        for item in self.bins:
            if item.contains(point, tol):
                return item
        return None


@dataclass
class SourceRegion:
    """The common-epoch cap intersection for one source."""

    source: Source
    constraints: list[Constraint]
    points: list[tuple[float, float, float]]
    feasible: bool
    centers: dict[str, tuple[float, float, float]]


@dataclass(frozen=True)
class Option:
    """One allowed placement, with a point that realizes it."""

    bin_name: str
    point: tuple[float, float, float]
    ra_deg: float
    dec_deg: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "bin": self.bin_name,
            "ra_deg": self.ra_deg,
            "dec_deg": self.dec_deg,
        }


def precess_observation(
    observation: Observation, common_epoch: Epoch
) -> tuple[float, float, tuple[float, float, float]]:
    """Precess one observation center to the common epoch."""
    start_epoch = observation.epoch_object()
    ra_angle, dec_angle = precession_equatorial(
        start_epoch,
        common_epoch,
        Angle(observation.ra_deg),
        Angle(observation.dec_deg),
    )
    ra_deg = float(ra_angle)
    dec_deg = float(dec_angle)
    return ra_deg, dec_deg, unit_vector(ra_deg, dec_deg)


def source_region(source: Source, common_epoch: Epoch) -> SourceRegion:
    """Build and test the common-epoch cap intersection for one source."""
    constraints: list[Constraint] = []
    centers: dict[str, tuple[float, float, float]] = {}
    for observation in source.observations:
        ra_deg, dec_deg, center = precess_observation(
            observation, common_epoch
        )
        centers[observation.obs_id] = center
        radius = math.radians(observation.error_arcsec / 3600.0)
        constraints.append(Constraint(center, math.cos(radius)))
    points = intersection_points(constraints)
    return SourceRegion(
        source=source,
        constraints=constraints,
        points=points,
        feasible=bool(points),
        centers=centers,
    )


def source_options(
    region: SourceRegion,
    catalog: Catalog,
    tol: float = DOT_TOL,
) -> list[Option]:
    """Return possible bins, each with an actual point of the region."""
    if not region.feasible:
        return []
    found: dict[str, Option] = {}

    def record(point: Sequence[float]) -> None:
        assigned = catalog.first_bin(point, tol)
        if assigned is None or assigned.name in found:
            return
        ra_deg, dec_deg = vector_to_radec(point)
        found[assigned.name] = Option(
            assigned.name, tuple(point), ra_deg, dec_deg
        )

    for item in catalog.bins:
        if not item.has_interior():
            continue
        point = feasible_point(
            region.constraints + list(item.interior_constraints()),
            seeds=region.points,
            tol=tol,
        )
        if point is not None:
            record(point)

    all_bin_constraints = [
        constraint
        for item in catalog.bins
        for constraint in item.constraints()
    ]
    for point in _candidate_points(
        region.constraints + all_bin_constraints, region.points
    ):
        if _valid(point, region.constraints, tol):
            record(point)
    return [
        found[item.name] for item in catalog.bins if item.name in found
    ]


def _source_option_map(
    catalog: Catalog, common_epoch: Epoch
) -> tuple[dict[str, SourceRegion], dict[str, list[Option]]]:
    regions = {
        source.source_id: source_region(source, common_epoch)
        for source in catalog.sources
    }
    options = {
        source.source_id: source_options(regions[source.source_id], catalog)
        for source in catalog.sources
    }
    return regions, options


def _witness(
    catalog: Catalog,
    options: dict[str, list[Option]],
    target: str | None,
    maximize: bool,
) -> dict[str, dict[str, Any]]:
    witness: dict[str, dict[str, Any]] = {}
    for source in catalog.sources:
        available = options[source.source_id]
        if not available:
            continue
        chosen = None
        matching = [
            option for option in available
            if target is not None and option.bin_name == target
        ]
        if maximize and matching:
            chosen = matching[0]
        elif maximize:
            others = [
                option for option in available
                if option.bin_name != target
            ]
            chosen = others[0] if others else available[0]
        else:
            others = [
                option for option in available
                if option.bin_name != target
            ]
            chosen = others[0] if others else available[0]
        witness[source.source_id] = chosen.as_dict()
    return witness


def witness_counts(
    catalog: Catalog, witness: dict[str, dict[str, Any]]
) -> dict[str, int]:
    """Recompute the whole table from one per-source witness."""
    counts = {item.name: 0 for item in catalog.bins}
    viewed: set[str] = set()
    for source in catalog.sources:
        viewed.add(source.source_id)
        entry = witness.get(source.source_id)
        if entry is None:
            continue
        if entry["bin"] not in counts:
            raise ValueError("Witness names an unknown bin")
        counts[entry["bin"]] += 1
    unknown = set(witness) - viewed
    if unknown:
        raise ValueError("Witness names unknown sources")
    return counts


def witness_is_valid(
    catalog: Catalog,
    witness: dict[str, dict[str, Any]],
    common_epoch: Epoch = JDE2000,
    tol: float = DOT_TOL,
) -> bool:
    """Check all witness points against all caps and their stated bin."""
    for source in catalog.sources:
        region = source_region(source, common_epoch)
        entry = witness.get(source.source_id)
        if entry is None:
            if region.feasible:
                return False
            continue
        if not region.feasible:
            return False
        point = unit_vector(entry["ra_deg"], entry["dec_deg"])
        if not _valid(point, region.constraints, tol):
            return False
        item = catalog.bin(entry["bin"])
        if not item.contains(point, tol):
            return False
    return True


def analyze_catalog(
    catalog: Catalog,
    common_epoch: Epoch = JDE2000,
) -> dict[str, Any]:
    """Return regions, options, certified ranges, and their witnesses."""
    regions, options = _source_option_map(catalog, common_epoch)
    ranges: dict[str, Any] = {}
    for item in catalog.bins:
        required = [
            source.source_id
            for source in catalog.sources
            if options[source.source_id]
            and all(
                option.bin_name == item.name
                for option in options[source.source_id]
            )
        ]
        possible = [
            source.source_id
            for source in catalog.sources
            if any(
                option.bin_name == item.name
                for option in options[source.source_id]
            )
        ]
        minimum_witness = _witness(catalog, options, item.name, False)
        maximum_witness = _witness(catalog, options, item.name, True)
        minimum = witness_counts(catalog, minimum_witness)
        maximum = witness_counts(catalog, maximum_witness)
        if minimum[item.name] != len(required):
            raise AssertionError("Minimum witness is inconsistent")
        if maximum[item.name] != len(possible):
            raise AssertionError("Maximum witness is inconsistent")
        ranges[item.name] = {
            "min": minimum[item.name],
            "max": maximum[item.name],
            "min_sources": required,
            "max_sources": possible,
            "min_witness": minimum_witness,
            "max_witness": maximum_witness,
            "min_table": minimum,
            "max_table": maximum,
            "min_certified": witness_is_valid(
                catalog, minimum_witness, common_epoch
            ),
            "max_certified": witness_is_valid(
                catalog, maximum_witness, common_epoch
            ),
        }
    return {
        "catalog": catalog.name,
        "common_epoch_jde": float(common_epoch),
        "bins": catalog.bin_names(),
        "sources": {
            source.source_id: {
                "observation_ids": source.observation_ids(),
                "status": (
                    "bookable"
                    if regions[source.source_id].feasible
                    else "empty_intersection"
                ),
                "options": [
                    option.as_dict()
                    for option in options[source.source_id]
                ],
            }
            for source in catalog.sources
        },
        "unbookable": [
            {
                "source_id": source.source_id,
                "observation_ids": source.observation_ids(),
                "reason": "common-epoch accuracy caps have empty intersection",
            }
            for source in catalog.sources
            if not regions[source.source_id].feasible
        ],
        "ranges": ranges,
    }


def recompute_summary(
    catalog: Catalog,
    table: dict[str, Any],
) -> dict[str, dict[str, int]]:
    """Recompute the full table from each reported bound witness."""
    summary = {}
    for name, values in table["ranges"].items():
        for bound in ("min", "max"):
            summary[f"{name}.{bound}"] = witness_counts(
                catalog, values[f"{bound}_witness"]
            )
            if not witness_is_valid(
                catalog, values[f"{bound}_witness"]
            ):
                raise AssertionError(
                    "Uncertified witness: {}.{}".format(name, bound)
                )
    return summary


def load_catalogs(
    data: dict[str, Any],
) -> list[Catalog]:
    """Build catalogs from a JSON-compatible description.

    A top-level ``sources`` list is the master list of verified sources.  A
    catalog may list the same source ID as another catalog; both then share
    the identical common-epoch region, which is what makes a joint table
    consistent.
    """
    master: dict[str, Source] = {}
    for entry in data.get("sources", []):
        master[entry["source_id"]] = Source(
            source_id=entry["source_id"],
            observations=[
                Observation(**obs) for obs in entry["observations"]
            ],
        )
    catalogs = []
    for item in data["catalogs"]:
        bins = [SphericalBin(**entry) for entry in item["bins"]]
        if "source_ids" in item:
            sources = []
            for source_id in item["source_ids"]:
                if source_id not in master:
                    raise KeyError("Unknown source ID: " + source_id)
                sources.append(master[source_id])
        else:
            sources = [
                Source(
                    source_id=entry["source_id"],
                    observations=[
                        Observation(**obs)
                        for obs in entry["observations"]
                    ],
                    catalog=item["name"],
                )
                for entry in item["sources"]
            ]
        for source in sources:
            source.catalog = item["name"]
        catalogs.append(Catalog(item["name"], bins, sources))
    return catalogs


def common_epoch(data: dict[str, Any]) -> Epoch:
    value = data.get("common_epoch", [2000, 1, 1.5])
    if isinstance(value, (list, tuple)):
        return Epoch(value, utc=bool(data.get("common_epoch_utc", False)))
    return Epoch(float(value))


def analyze_input(
    data: dict[str, Any],
) -> dict[str, Any]:
    """Analyze all catalogs and any requested joint count queries."""
    epoch = common_epoch(data)
    catalogs = load_catalogs(data)
    tables = [analyze_catalog(item, epoch) for item in catalogs]
    by_name = {item.name: item for item in catalogs}
    joints = []
    for query in data.get("joint_queries", []):
        first = by_name[query["first_catalog"]]
        second = by_name[query["second_catalog"]]
        combos, unbookable = joint_count_combinations(
            first,
            query["first_bin"],
            second,
            query["second_bin"],
            epoch,
        )
        joints.append({
            "first_catalog": first.name,
            "first_bin": query["first_bin"],
            "second_catalog": second.name,
            "second_bin": query["second_bin"],
            "combinations": combos,
            "unbookable": unbookable,
        })
    return {
        "common_epoch_jde": float(epoch),
        "tables": tables,
        "joint_queries": joints,
    }


def _pair_choices(
    first_catalog: Catalog,
    second_catalog: Catalog,
    region: SourceRegion,
) -> list[tuple[str, str, dict[str, Any]]]:
    """Return every realizable (first bin, second bin) pair for one region."""
    if not region.feasible:
        return []
    result: dict[tuple[str, str], dict[str, Any]] = {}

    def record(point: Sequence[float]) -> None:
        left = first_catalog.first_bin(point)
        right = second_catalog.first_bin(point)
        if left is None or right is None:
            return
        key = (left.name, right.name)
        if key not in result:
            ra_deg, dec_deg = vector_to_radec(point)
            result[key] = {
                "first_bin": left.name,
                "second_bin": right.name,
                "ra_deg": ra_deg,
                "dec_deg": dec_deg,
            }

    for left in first_catalog.bins:
        for right in second_catalog.bins:
            if not left.has_interior() or not right.has_interior():
                continue
            point = feasible_point(
                region.constraints
                + list(left.interior_constraints())
                + list(right.interior_constraints()),
                seeds=region.points,
            )
            if point is not None:
                record(point)

    all_constraints = [
        constraint
        for catalog in (first_catalog, second_catalog)
        for item in catalog.bins
        for constraint in item.constraints()
    ]
    for point in _candidate_points(
        region.constraints + all_constraints, region.points
    ):
        if _valid(point, region.constraints):
            record(point)
    return [
        (key[0], key[1], value) for key, value in result.items()
    ]


def _shared_choices(
    first_catalog: Catalog,
    second_catalog: Catalog,
    region: SourceRegion,
    first_bin: str,
    second_bin: str,
) -> list[tuple[int, int, dict[str, Any]]]:
    """Return joint choices with at most one counted source row each."""
    choices = []
    for left, right, witness in _pair_choices(
        first_catalog, second_catalog, region
    ):
        choices.append((
            int(left == first_bin),
            int(right == second_bin),
            witness,
        ))
    return choices


def joint_count_combinations(
    first_catalog: Catalog,
    first_bin: str,
    second_catalog: Catalog,
    second_bin: str,
    common_epoch: Epoch = JDE2000,
) -> list[dict[str, Any]]:
    """Return achievable simultaneous count pairs for two published bins."""
    sources: dict[str, Source] = {}
    for catalog in (first_catalog, second_catalog):
        for source in catalog.sources:
            sources.setdefault(source.source_id, source)

    first_only = {
        source.source_id for source in first_catalog.sources
        if not any(
            other.source_id == source.source_id
            for other in second_catalog.sources
        )
    }
    second_only = {
        source.source_id for source in second_catalog.sources
        if not any(
            other.source_id == source.source_id
            for other in first_catalog.sources
        )
    }
    shared = {
        source.source_id
        for source in first_catalog.sources
        if any(
            other.source_id == source.source_id
            for other in second_catalog.sources
        )
    }

    states: dict[tuple[int, int], dict[str, Any]] = {
        (0, 0): {"choices": {}}
    }
    unbookable = []
    for source_id in sorted(sources):
        source = sources[source_id]
        region = source_region(source, common_epoch)
        if not region.feasible:
            unbookable.append({
                "source_id": source_id,
                "observation_ids": source.observation_ids(),
                "reason": "common-epoch accuracy caps have empty intersection",
            })
            continue
        choices: list[tuple[int, int, dict[str, Any]]] = []
        if source_id in shared:
            for left, right, witness in _shared_choices(
                first_catalog,
                second_catalog,
                region,
                first_bin,
                second_bin,
            ):
                choices.append((
                    left,
                    right,
                    {
                        "source_id": source_id,
                        "observation_ids": source.observation_ids(),
                        **witness,
                    },
                ))
        else:
            catalog = (
                first_catalog if source_id in first_only else second_catalog
            )
            for option in source_options(region, catalog):
                left = int(
                    source_id in first_only
                    and option.bin_name == first_bin
                )
                right = int(
                    source_id in second_only
                    and option.bin_name == second_bin
                )
                choices.append((
                    left,
                    right,
                    {
                        "source_id": source_id,
                        "observation_ids": source.observation_ids(),
                        "first_bin": option.bin_name,
                        "second_bin": None,
                        "ra_deg": option.ra_deg,
                        "dec_deg": option.dec_deg,
                    },
                ))
        next_states: dict[tuple[int, int], dict[str, Any]] = {}
        for counts, state in states.items():
            for left, right, choice in choices:
                key = (counts[0] + left, counts[1] + right)
                if key in next_states:
                    continue
                chosen = dict(state["choices"])
                chosen[source_id] = choice
                next_states[key] = {"choices": chosen}
        states = next_states

    return [
        {
            "first_count": key[0],
            "second_count": key[1],
            "first_bin": first_bin,
            "second_bin": second_bin,
            "witness": state["choices"],
        }
        for key, state in sorted(states.items())
    ], unbookable


def dumps_result(result: Any) -> str:
    return json.dumps(result, indent=2, sort_keys=True, default=str)
