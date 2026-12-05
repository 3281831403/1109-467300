"""Run the catalog binning example and print a self-recomputing table."""

import argparse
import json

from catalog_bins import (
    analyze_input,
    dumps_result,
    load_catalogs,
    witness_counts,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "input",
        nargs="?",
        default="examples/two_catalogs.json",
    )
    args = parser.parse_args()
    with open(args.input, encoding="utf-8") as handle:
        data = json.load(handle)
    result = analyze_input(data)
    catalogs = {item.name: item for item in load_catalogs(data)}

    print("common epoch JDE: {:.1f}".format(result["common_epoch_jde"]))
    for table in result["tables"]:
        print("\n[{}] source regions".format(table["catalog"]))
        for source_id, source in table["sources"].items():
            options = ", ".join(
                "{} @ ({:.6f}, {:.6f})".format(
                    option["bin"],
                    option["ra_deg"],
                    option["dec_deg"],
                )
                for option in source["options"]
            )
            print(
                "  {} [{}] {}: {}".format(
                    source_id,
                    ", ".join(source["observation_ids"]),
                    source["status"],
                    options or "unbookable",
                )
            )
        print("[{}] per-bin ranges".format(table["catalog"]))
        for name, values in table["ranges"].items():
            print("  {}: {}..{}".format(name, values["min"], values["max"]))
        print("[{}] whole tables from bound witnesses".format(
            table["catalog"]
        ))
        catalog = catalogs[table["catalog"]]
        for name, values in table["ranges"].items():
            for bound in ("min", "max"):
                counts = witness_counts(
                    catalog, values["{}_witness".format(bound)]
                )
                print(
                    "  {} {} -> {}".format(
                        name,
                        bound,
                        json.dumps(counts, sort_keys=True),
                    )
                )
    for query in result["joint_queries"]:
        print("\njoint [{}:{}] vs [{}:{}]".format(
            query["first_catalog"],
            query["first_bin"],
            query["second_catalog"],
            query["second_bin"],
        ))
        for item in query["combinations"]:
            print(
                "  ({}, {})".format(
                    item["first_count"], item["second_count"]
                )
            )
        for item in query["unbookable"]:
            print(
                "  unbookable {} ({})".format(
                    item["source_id"],
                    ", ".join(item["observation_ids"]),
                )
            )
    print("\nfull result")
    print(dumps_result(result))


if __name__ == "__main__":
    main()
