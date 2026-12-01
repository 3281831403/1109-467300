"""Command line entry point for fragment reconstruction.

Usage:
    python -m pgn_reconstructor.cli archive.json [--no-provenance]

The reconstructed PGN is written to standard output.

"""

import argparse
import sys

from .archive import reconstruct


def main(argv=None):
    """Run reconstruction on a JSON archive and print the PGN."""
    parser = argparse.ArgumentParser(
        description="Reconstruct readable PGN from scanned fragments."
    )
    parser.add_argument("archive", help="path to the JSON fragment archive")
    parser.add_argument(
        "--no-provenance",
        action="store_true",
        help="omit source and layer provenance comments",
    )
    args = parser.parse_args(argv)
    with open(args.archive, encoding="utf-8") as handle:
        text, report = reconstruct(
            handle.read(), include_provenance=not args.no_provenance
        )
    sys.stdout.write(text)
    if report.rejected:
        sys.stderr.write(
            "rejected fragments:\n"
            + "\n".join(
                f"  {fragment_id}: {reason}"
                for fragment_id, reason in report.rejected
            )
            + "\n"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
