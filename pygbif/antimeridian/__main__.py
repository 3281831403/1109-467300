"""Run an antimeridian survey against a GBIF-compatible base URL.

Example (the bundled local stand-in is only for tests; production would use
the default GBIF service):

    python -m pygbif.antimeridian \\
        --wkt 'POLYGON((179 -10, 179 10, -179 10, -179 -10, 179 -10),...)' \\
        --candidate-key 4001 --candidate-key 4002 --out survey.json

The report contains the exact query WKTs, per-shard progress, accepted
occurrences, review items, and per-key location evidence.
"""

from __future__ import annotations

import argparse
import json
import sys

from .collect import SurveyCollector
from .geometry import BOUNDARY, HOLE_BOUNDARY, HOLE_INSIDE, INSIDE, OUTSIDE


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wkt", required=True, help="survey POLYGON WKT")
    parser.add_argument("--page-size", type=int, default=2)
    parser.add_argument("--max-vertices", type=int, default=5)
    parser.add_argument(
        "--candidate-key",
        type=int,
        action="append",
        default=[],
        help="numeric GBIF occurrence key to fetch as a non-spatial candidate",
    )
    parser.add_argument("--base-url", default=None, help="GBIF-compatible base URL")
    parser.add_argument("--out", default="-", help="JSON output path, default stdout")
    parser.add_argument(
        "--resume",
        action="store_true",
        help="after a run with failures, refetch only unconfirmed pages once",
    )
    args = parser.parse_args(argv)

    collector = SurveyCollector(
        args.wkt,
        page_size=args.page_size,
        max_vertices=args.max_vertices,
        candidate_keys=args.candidate_key,
        base_url=args.base_url,
    ).run()
    if args.resume and any(
        shard["status"] != "complete" for shard in collector.report()["shards"]
    ):
        collector.resume()

    report = collector.report()
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out == "-":
        print(text)
    else:
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
