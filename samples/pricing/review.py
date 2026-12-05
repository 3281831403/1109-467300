"""Replay both pricing rules against a receiving contract and print the verdict.

Usage:
    python samples/pricing/review.py [inputs.json]

Prints a JSON report: whether the new rule is portable into the contract, each
input where the rules diverge, the fewest-node input that still diverges, and
the binding that changed a value's source.
"""

import json
import pathlib
import sys

from jsonata import pricing_reuse as reuse

BASE = pathlib.Path(__file__).resolve().parent


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    inputs_path = pathlib.Path(argv[0]) if argv else BASE / "inputs.json"
    contract = reuse.Contract.from_dict(json.loads((BASE / "contract.json").read_text(encoding="utf-8")))
    old_rule = (BASE / "old_rule.jsonata").read_text(encoding="utf-8")
    new_rule = (BASE / "new_rule.jsonata").read_text(encoding="utf-8")
    inputs = json.loads(inputs_path.read_text(encoding="utf-8"))

    verdict = reuse.decide_reuse(old_rule, new_rule, contract, inputs)

    report = {
        "contract": verdict.contract,
        "applicable": verdict.applicable,
        "equal_on_quoted": verdict.equal_on_quoted,
        "old_rule_portable": verdict.old_audit.portable,
        "new_rule_portable": verdict.new_audit.portable,
        "notes": verdict.notes,
        "differences": [
            {
                "input": divergence.input,
                "nodes": divergence.nodes,
                "kind": divergence.kind,
                "details": divergence.details,
                "old": _value(divergence.old_value),
                "new": _value(divergence.new_value),
                "source_changes": [change.describe() for change in divergence.source_changes],
            }
            for divergence in verdict.divergences
        ],
    }
    if verdict.minimal is not None:
        report["minimal_input"] = {
            "input": verdict.minimal.input,
            "nodes": verdict.minimal.nodes,
            "kind": verdict.minimal.kind,
            "details": verdict.minimal.details,
            "source_changes": [change.describe() for change in verdict.minimal.source_changes],
        }
    else:
        report["minimal_input"] = None

    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0 if verdict.applicable else 1


def _value(value):
    if value is None:
        return None
    return reuse._jsonable(value)


if __name__ == "__main__":
    raise SystemExit(main())
