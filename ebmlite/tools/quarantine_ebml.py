import argparse
import json
import os.path
import sys

from ebmlite.tools import utils
from ebmlite import core
from ebmlite import quarantine


def main():
    argparser = argparse.ArgumentParser(
        description=(
            "Plan and apply whole-sub-element quarantine for an EBML file. "
            "Only sub-elements named in the quarantine table can be removed; "
            "the retained output stays structurally legal and keeps every "
            "calibration reference resolvable."
        )
    )
    argparser.add_argument(
        'input', metavar="FILE.ebml", help="The source EBML file.",
    )
    argparser.add_argument(
        'schema', metavar="SCHEMA.xml",
        help=(
            "The schema file. Only the name is required if it is in the "
            "standard schema directory."
        ),
    )
    argparser.add_argument(
        'table', metavar="TABLE.json",
        help=(
            "A JSON quarantine table: either a list of device entries or an "
            "object with a 'devices' list. Each entry uses 'id' (or 'offset') "
            "and optional 'readings', 'calibrations', and 'children' lists of "
            "{'offset': int, 'weight': int, 'quarantinable': bool} items."
        ),
    )
    argparser.add_argument(
        '-o', '--output', metavar="FILE.ebml",
        help="Write the retained EBML document here.",
    )
    argparser.add_argument(
        '-r', '--receipt', metavar="FILE.json",
        help="Write the retention receipts here as JSON.",
    )
    argparser.add_argument(
        '-c', '--clobber', action="store_true",
        help="Clobber (overwrite) existing output files.",
    )

    args = argparser.parse_args()

    if not os.path.exists(args.table):
        utils.errPrint("Quarantine table does not exist: %s" % args.table)
    with open(args.table, 'r', encoding='utf-8') as tableFile:
        table = json.load(tableFile)

    try:
        schema = core.loadSchema(args.schema)
    except IOError as err:
        utils.errPrint("Error loading schema: %s" % err)

    doc = schema.load(args.input, headers=True)
    try:
        plans = quarantine.planRetention(doc, table)
    except quarantine.NoRetentionPlanError as err:
        message = str(err)
        if err.reasons:
            message += "\n  " + "\n  ".join(err.reasons)
        utils.errPrint(message)

    if args.receipt:
        receiptPath = os.path.realpath(os.path.expanduser(args.receipt))
        if os.path.exists(receiptPath) and not args.clobber:
            utils.errPrint("Error: Receipt file already exists: %s"
                           % args.receipt)
        with open(receiptPath, 'w', encoding='utf-8') as receiptFile:
            json.dump([plan.receipt.toDict() for plan in plans],
                      receiptFile, indent=2)

    if args.output:
        outputPath = os.path.realpath(os.path.expanduser(args.output))
        if os.path.exists(outputPath) and not args.clobber:
            utils.errPrint("Error: Output file already exists: %s"
                           % args.output)
        with open(outputPath, 'wb') as out:
            out.write(quarantine.extractDocument(doc, plans))
    else:
        sys.stdout.buffer.write(quarantine.extractDocument(doc, plans))


if __name__ == "__main__":
    main()
