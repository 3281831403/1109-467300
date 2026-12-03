"""Antimeridian-aware GBIF occurrence collection.

The module exposes a geometry layer for polygons with holes that cross the
dateline, and a collector that drives :mod:`pygbif.occurrences` against a
GBIF-compatible service.
"""

from .geometry import (
    BOUNDARY,
    HOLE_BOUNDARY,
    HOLE_INSIDE,
    INSIDE,
    OUTSIDE,
    Shard,
    assert_query_wkt,
    classify_point_in_survey,
    make_shards,
    parse_polygon_wkt,
    unwrap_polygon,
    unwrap_ring,
)
from .collect import (
    CollectionError,
    SurveyCollector,
    result_fingerprint,
    use_baseurl,
)

__all__ = [
    "BOUNDARY",
    "HOLE_BOUNDARY",
    "HOLE_INSIDE",
    "INSIDE",
    "OUTSIDE",
    "Shard",
    "assert_query_wkt",
    "classify_point_in_survey",
    "make_shards",
    "parse_polygon_wkt",
    "unwrap_polygon",
    "unwrap_ring",
    "CollectionError",
    "SurveyCollector",
    "result_fingerprint",
    "use_baseurl",
]
