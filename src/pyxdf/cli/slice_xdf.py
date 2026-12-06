# License: BSD (2-clause)

"""Cut a self-contained XDF slice by original sample number.

Examples::

    # keep samples 1000..2000 of stream 2, 0..500 of stream 5
    python -m pyxdf.cli.slice_xdf -f recording.xdf -o slice.xdf -s 2:1000:2000 5:0:500

    # drop the middle of stream 2 (keeps both sides), two explicit markers
    python -m pyxdf.cli.slice_xdf -f recording.xdf -o slice.xdf \\
        -s 2:0:300 2:900:1000 --budget 2:4

Stream IDs and the sample ranges are in the original sample numbering, and
the output reopens under the same clock options with the same per-sample
times.
"""

import argparse
import sys

import pyxdf


def _parse_range(value):
    """Parse ``stream:start:stop`` (or ``start:stop`` for all streams)."""
    parts = value.split(":")
    if len(parts) == 3:
        stream_id, start, stop = (int(part) for part in parts)
        return stream_id, (start, stop)
    if len(parts) == 2:
        start, stop = (int(part) for part in parts)
        return None, (start, stop)
    raise argparse.ArgumentTypeError(
        f"{value!r} is not of the form STREAM:START:STOP or START:STOP"
    )


def _parse_budget(value):
    stream_id, amount = value.split(":")
    return int(stream_id), int(amount)


def main(args):
    per_stream = {}
    shared = []
    for stream_id, part in args.samples:
        if stream_id is None:
            shared.append(part)
        else:
            per_stream.setdefault(stream_id, []).append(part)
    if shared and per_stream:
        raise SystemExit("Use either STREAM:START:STOP or START:STOP, not both")
    if shared:
        ranges = shared[0] if len(shared) == 1 else shared
    else:
        ranges = {
            sid: value[0] if len(value) == 1 else value
            for sid, value in per_stream.items()
        }

    budget = dict(args.budget) if args.budget else None
    try:
        report = pyxdf.slice_xdf(
            args.file,
            ranges,
            args.output,
            explicit_timestamp_budget=budget,
            verify=not args.no_verify,
        )
    except (pyxdf.TimestampBudgetError, pyxdf.SliceConflictError) as error:
        print(error, file=sys.stderr)
        if isinstance(error, pyxdf.TimestampBudgetError):
            print(
                f"minimum explicit budget: {error.required} "
                f"(relax by {error.shortfall})",
                file=sys.stderr,
            )
        return 2
    except pyxdf.SliceVerificationError as error:
        print(error, file=sys.stderr)
        return 1

    for stream_id, info in report.items():
        segments = ", ".join(
            f"src[{s['source_start']}:{s['source_stop']}]" for s in info["segments"]
        )
        print(
            f"Stream {stream_id}: {info['samples']} samples, "
            f"{info['explicit_timestamps']} explicit time stamps "
            f"(minimum {info['required']}); segments: {segments}"
        )
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Cut a self-contained XDF slice by original sample number"
    )
    parser.add_argument("-f", "--file", required=True, help="Input XDF file")
    parser.add_argument("-o", "--output", required=True, help="Output XDF file")
    parser.add_argument(
        "-s",
        "--samples",
        required=True,
        action="append",
        type=_parse_range,
        metavar="STREAM:START:STOP",
        help="Half-open sample range (original numbering); repeat to keep several "
        "parts. Use START:STOP to apply the same range to all streams.",
    )
    parser.add_argument(
        "--budget",
        action="append",
        type=_parse_budget,
        metavar="STREAM:N",
        help="Maximum explicit time stamps for that stream",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Skip reopening the written file and checking it",
    )
    sys.exit(main(parser.parse_args()))
