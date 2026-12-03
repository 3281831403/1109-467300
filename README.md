# pyuca: Python Unicode Collation Algorithm implementation

[![Build Status](http://img.shields.io/travis/jtauber/pyuca.svg)](https://travis-ci.org/jtauber/pyuca)
[![Coverage Status](http://img.shields.io/coveralls/jtauber/pyuca.svg)](https://coveralls.io/r/jtauber/pyuca?branch=master)
![MIT License](http://img.shields.io/badge/license-MIT-brightgreen.svg)

[![DOI](https://zenodo.org/badge/3769/jtauber/pyuca.svg)](https://zenodo.org/badge/latestdoi/3769/jtauber/pyuca)
[![JOSS](http://joss.theoj.org/papers/10.21105/joss.00021/status.svg)](http://joss.theoj.org/papers/10.21105/joss.00021)


This is a Python implementation of the
[Unicode Collation Algorithm (UCA)](http://unicode.org/reports/tr10/). It
passes 100% of the UCA conformance tests for Unicode 5.2.0 (Python 2.7),
Unicode 6.3.0 (Python 3.3+), Unicode 8.0.0 (Python 3.5+), Unicode 9.0.0
(Python 3.6+), and Unicode 10.0.0 (Python 3.7+) with a variable-weighting
setting of Non-ignorable.

## What do you use it for?

In short, sorting non-English strings properly.

The core of the algorithm involves multi-level comparison. For example,
``café`` comes before ``caff`` because at the primary level, the accent is
ignored and the first word is treated as if it were ``cafe``. The secondary
level (which considers accents) only applies then to words that are equivalent
at the primary level.

The Unicode Collation Algorithm and pyuca also support contraction and
expansion. **Contraction** is where multiple letters are treated as a single
unit. In Spanish, ``ch`` is treated as a letter coming between ``c`` and ``d``
so that, for example, words beginning ``ch`` should sort after all other words
beginnings with ``c``. **Expansion** is where a single letter is treated as
though it were multiple letters. In German, ``ä`` is sorted as if it were
``ae``, i.e. after ``ad`` but before ``af``.

## How to use it

Here is how to use the ``pyuca`` module.

    pip install pyuca

Usage example:

    from pyuca import Collator
    c = Collator()

    assert sorted(["cafe", "caff", "café"]) == ["cafe", "caff", "café"]
    assert sorted(["cafe", "caff", "café"], key=c.sort_key) == ["cafe", "café", "caff"]

``Collator`` can also take an optional filename for specifying a custom
collation element table.

You can also import collators for specific Unicode versions,
e.g. `from pyuca.collator import Collator_8_0_0`.
But just `from pyuca import Collator` will ensure that the collator version
matches the version of `unicodata` provided by the standard library for your
version of Python.

## Collation-aware goods-name autocomplete index

`pyuca.autocomplete` adds a paged autocomplete index for a roster of goods
names that is ordered with a pyuca collation table. It is the query entry
point for a order-entry box where the clerk types only the first few
characters.

    from pyuca import GoodsNameIndex

    roster = [
        ("R1", "cedar"),
        ("R2", "chips"),          # "ch" is its own contraction unit in the table
        ("R3", "café"),           # NFC saved form
        ("R4", "cafe\u0301"),  # NFD saved form: cafe + combining acute
        ("R5", "ssmooth"),
        ("R6", "ßock"),           # ß expands to the same two primary weights as ss
    ]
    index = GoodsNameIndex.build(roster, page_size=64)
    result = index.query("c")     # default limit is 10

    for item in result.items:
        print(item.record_id, item.name, item.prefix, item.primary_weights)

Each `CompletionItem` records the exact *real prefix* of the stored name that
matched (`item.prefix`) and the primary weights it took
(`item.primary_weights`), plus the precomputed full `sort_key` and the page
that held the record. `CompletionResult` also exposes `touched_pages` and the
`target_primary_keys` used for page selection.

Matching normalises short prefixes of every candidate name through the same
collator and compares only primary weights, so accent storage forms and
`ß`/`ss` expansion are equivalent. When the typed text is the opening of a
multi-character sorting unit (typing `c` while the table defines the `ch`
contraction), the index additionally targets the sort region of the completed
unit: a plain range scan over the `c` sort key would miss the `ch` names.
Candidates are finally ordered by the complete sort key of the whole name and
then the original record number; duplicate record numbers keep only the first
actual name.

The index splits the globally ordered roster into pages. The full sort key of
every name is computed once at build time and stored in the page records, so a
query only normalises the short leading prefixes it actually compares and never
reads every name or runs full-length sort keys. Pages can be persisted and
reopened; a query reads only the selected JSONL page files:

    index.save("goods-index")
    reopened = GoodsNameIndex.open("goods-index")
    print(reopened.query("ss").touched_pages)

A custom collation table (for example one adding the Spanish-style `ch`
contraction) is passed as `table_path` or as a ready `Collator`:

    index = GoodsNameIndex.build(
        roster, table_path="custom-allkeys.txt", page_size=32
    )

Rosters can also be loaded from CSV/JSON/JSONL files (common headers such as
`原记录号`/`货名` are recognised), and the command line builds and queries a
disk index:

    python -m pyuca.autocomplete build roster.csv goods-index --page-size 256
    python -m pyuca.autocomplete query goods-index c --json
    python -m pyuca.autocomplete query goods-index ss --table custom-allkeys.txt

The same API is re-exported from the root-level `goods_index` and `solution`
modules. Behavioural coverage for every scenario above lives in
`test_autocomplete.py` (run `python -m unittest test_autocomplete` or
`pytest test_autocomplete.py`).

## How to cite it

Tauber, J. K. (2016). pyuca: a Python implementation of the Unicode Collation Algorithm. The Journal of Open Source Software. DOI: 10.21105/joss.00021

## License

Python code is made available under an MIT license (see `LICENSE`).
`allkeys.txt` is made available under the similar license defined in
`LICENSE-allkeys`.

## Contacting the Developer

If you have any problems, questions or suggestions, it's best to file an issue
on GitHub although you can also contact me at jtauber@jtauber.com.

For more of my work on linguistics and Ancient Greek, see
<http://jktauber.com/>.
