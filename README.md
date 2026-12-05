# jsonata-python

[![Build Status][github-actions-shield]][github-actions-link]
[![PyPI](https://img.shields.io/pypi/v/jsonata-python.svg)](https://www.pypi.org/project/jsonata-python)

[github-actions-shield]: https://github.com/rayokota/jsonata-python/actions/workflows/test.yml/badge.svg?branch=master
[github-actions-link]: https://github.com/rayokota/jsonata-python/actions

Pure Python implementation of JSONata.

This is a Python port of the  [JSONata reference implementation](https://github.com/jsonata-js/jsonata), 
and also borrows from the [Dashjoin Java port](https://github.com/dashjoin/jsonata-java).

This implementation supports 100% of the language features of JSONata, with no external dependencies.
The JSONata documentation can be found [here](https://jsonata.org).


## Installation

```
pipx install jsonata-python
```

## Getting Started

A very simple start:

```
>>> import jsonata
>>> data = {"example": [{"value": 4}, {"value": 7}, {"value": 13}]}
>>> expr = jsonata.Jsonata("$sum(example.value)")
>>> result = expr.evaluate(data)
>>> result
24
```

## Command Line Interface

The CLI provides the same functionality as the [Dashjoin JSONata CLI](https://github.com/dashjoin/jsonata-cli).

```
% jsonata -h
usage: jsonata [-h] [-v] [-e <file>] [-i <arg>] [-ic <arg>] [-f {auto,json,string}] [-o <arg>] [-oc <arg>] [-time] [-c] [-b <json-string>]
                   [-bf <file>] [-it]
                   [expr]

Pure Python JSONata CLI

positional arguments:
  expr

options:
  -h, --help            show this help message and exit
  -v, --version         show program's version number and exit
  -e <file>, --expression <file>
                        JSON expression to evaluate.
  -i <arg>, --input <arg>
                        JSON input file (- for stdin)
  -ic <arg>, --icharset <arg>
                        Input character set (default=utf-8)
  -f {auto,json,string}, --format {auto,json,string}
                        Input format (default=auto)
  -o <arg>, --output <arg>
                        JSON output file (default=stdout)
  -oc <arg>, --ocharset <arg>
                        Output character set (default=utf-8)
  -time                 Print performance timers to stderr
  -c, --compact         Compact JSON output (don't prettify)
  -b <json-string>, --bindings <json-string>
                        JSONata variable bindings
  -bf <file>, --bindings-file <file>
                        JSONata variable bindings file
  -it, --interactive    Interactive REPL (requires input file)
```

### Examples

```
% echo '{"a":"hello", "b":" world"}' | jsonata '(a & b)'
hello world

% echo '{"a":"hello", "b":" world"}' | jsonata -o helloworld.json $
# helloworld.json written

% ls | jsonata $
helloworld.json

% ps -o pid="",%cpu="",%mem="" | jsonata '$.$split(/\n/).$trim().[ $split(/\s+/)[$length()>0].$number() ]' -c
[[4105,0,0],[4646,0,0],[4666,0,0],[33696,0,0]...]

% curl -s https://raw.githubusercontent.com/jsonata-js/jsonata/master/test/test-suite/datasets/dataset1.json | jsonata '{"Name": FirstName & " " & Surname, "Cities": **.City, "Emails": Email[type="home"].address}'
{
  "Name": "Fred Smith",
  "Cities": [
    "Winchester",
    "London"
  ],
  "Emails": [
    "freddy@my-social.com",
    "frederic.smith@very-serious.com"
  ]
}

% jsonata -i helloworld.json -it
Enter an expression to have it evaluated.
JSONata> (a & b)
hello world
```

## Guardrails

JSONata is Turing-complete, so it's possible to write expressions that loop forever or exhaust memory. If you evaluate
untrusted expressions, configure these guardrails (see the JS reference implementation's
[guardrails docs](https://docs.jsonata.org/guardrails) for more background):

- **Stack overflow** — the `stack` parameter caps the depth of the eval-apply cycle. Exceeding it raises `D1011`.
- **Excessive execution time** — the `timeout` parameter (in milliseconds) catches tail-recursive infinite loops that
  `stack` can't. Exceeding it raises `D1012`.
- **Excessive sequence length** — the `sequence` parameter caps the length of any sequence the expression creates,
  including intermediate sequences, to protect against memory exhaustion. Exceeding it raises `D2015`.
- **Rogue regular expressions** — the `regex_engine` parameter lets you swap in a linear-time engine (e.g.
  [`google-re2`](https://pypi.org/project/google-re2/)) to protect against [ReDoS](https://en.wikipedia.org/wiki/ReDoS),
  since the `timeout` guardrail can't interrupt a regex match in progress.

```python
import re2  # pip install google-re2
import jsonata
from jsonata.regex_engine import RegexFlags


def re2_regex_engine(pattern: str, flags: RegexFlags):
    options = re2.Options()
    options.case_sensitive = not flags.case_insensitive
    options.one_line = not flags.multiline
    return re2.compile(pattern, options)


expr = jsonata.Jsonata("<JSONata expression>", re2_regex_engine, timeout=1000, stack=500)
result = expr.evaluate(data)
```

## Reusing pricing rules under a receiving contract

`jsonata.pricing_reuse` decides which expressions from a JSONata pricing rule can be copied into a smaller
receiving contract. A contract records, per original field, the allowed value domain, whether the field may be
missing, whether it may be an explicit null, which part relationships may occur, and which sources each price class
may read. Only the slices that need no external service are supported: field selection, conditions, function bindings,
and same-shape parts up to a bounded depth.

```python
import json
from jsonata import pricing_reuse as reuse

contract = reuse.Contract.from_dict(json.load(open("samples/pricing/contract.json")))
old_rule = open("samples/pricing/old_rule.jsonata").read()
new_rule = open("samples/pricing/new_rule.jsonata").read()
inputs = json.load(open("samples/pricing/inputs.json"))

verdict = reuse.decide_reuse(old_rule, new_rule, contract, inputs)
print(verdict.applicable)
print(verdict.minimal.describe())          # fewest-node input that still diverges
for change in verdict.minimal.source_changes:
    print(change.describe())               # which rule, which binding, which occurrence
```

Rules are evaluated as written. `evaluate_rule` turns a raised `$error(...)` into a functional-error outcome and a
no-match path into an undefined outcome, both distinct from an explicit JSON null and from a negative result. Input
nodes are counted as one each for the root, every container, every scalar and every explicit null; ties in the
fewest-node choice keep the first input in the given order. Runtime binding events are fed by the optional observer
(`Jsonata.set_binding_observer`), so the report can name the rule and the order of the binding that changed a value's
source (own field, inherited parent, or local function argument).

`samples/pricing/` holds the old and new rules, the contract, candidate inputs and `review.py`, which prints the
verdict as JSON.

## Running Tests

This project uses the repository of the reference implementation as a submodule. This allows referencing the current version of the unit tests. To clone this repository, run:

```
git clone --recurse-submodules https://github.com/rayokota/jsonata-python
```

To build and run the unit tests:

```
python3 -m pip install nox
nox --sessions tests
```

## Notes

JSONata date/time functions that use ISO 8601 formats are only supported with Python 3.11+.
