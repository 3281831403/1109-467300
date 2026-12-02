# edn_format #

Implements the [EDN format](https://github.com/edn-format/edn) in Python.

All features of EDN are implemented, including custom tagged elements.

![Build Status](https://github.com/swaroopch/edn_format/workflows/build/badge.svg)
[![PyPI version](https://img.shields.io/pypi/v/edn_format.svg)](https://pypi.org/project/edn_format/)

## Installation ##

    pip install edn_format

## Usage ##

```pycon
>>> import edn_format
>>> edn_format.dumps({1, 2, 3})
'#{1 2 3}'
>>> edn_format.loads("[1 true nil]")
[1, True, None]
>>> edn_format.loads_all("1 2 3 4")
[1, 2, 3, 4]
```


In general, `edn_format.loads(edn_format.dumps(obj)) == obj`. If this is
false, it may be a bug.

See `tests.py` for full details.

## Namespace map shorthand (`#:ns{...}`) ##

The reader already supports the EDN map-namespace notation
`#:stock{:id 1}` (equivalent to `{:stock/id 1}`; `:_/id` escapes a key
back to an unnamespaced `:id`). The writer can emit this shorter form only
when you opt in with a candidate permission table; plain `dumps(obj)`
always writes every key in full.

```pycon
>>> from edn_format import dumps, Keyword, NamespaceShorthandTable, NamespaceShorthand
>>> entry = {Keyword("stock/id"): 1, Keyword("id"): 2, Keyword("audit/id"): 3,
...          Keyword("stock/sku"): "SKU-7", Keyword("stock/wh"): "WH-1"}
>>> table = NamespaceShorthandTable([NamespaceShorthand(namespace="stock")])
>>> dumps(entry, namespace_shorthand=table)
'#:stock{:id 1 :_/id 2 :audit/id 3 :sku "SKU-7" :wh "WH-1"}'
>>> dumps(entry)  # default: no abbreviation is ever selected
'{:stock/id 1 :id 2 :audit/id 3 :stock/sku "SKU-7" :stock/wh "WH-1"}'
```

The unnamespaced `:id` inside the `#:stock` map is emitted as `:_/id` so it
still reads back as `:id` rather than collapsing into `:stock/id`; the
`:audit/id` key, the string `"stock/id"` and plain Symbols are untouched.

For each licensed map the writer renders the approved candidates together
with the full spelling, keeps only candidates that read back exactly like
the full map (a candidate that collapses or renames a key is discarded),
and chooses the product with the fewest UTF-8 bytes; equal lengths keep
the table's approval order. Maps not listed in the table — including maps
nested inside a licensed map — keep their full keys, and string keys and
plain Symbols are never converted. The table also accepts a namespace
string (`namespace_shorthand="stock"`), a plain mapping/list spec, or
`True`/`"auto"` to derive candidate namespaces from each map's own keys.
`choose_shortest(candidates, full=...)` implements the byte/order selection
on plain texts.

## Contributors ##

Special thanks to the following contributors for making this library
usable:

- [@bfontaine](https://github.com/bfontaine)
- [@marianoguerra](https://github.com/marianoguerra)
- [@bitemyapp](https://github.com/bitemyapp)
- [@jashugan](https://github.com/jashugan)
- [@exilef](https://github.com/exilef)

## FAQ ##

### Why immutable list & dict? ###

IIRC, it was related to https://github.com/edn-format/edn#rationale :

> edn will yield distinct object identities when read, unless a reader implementation goes out of its way to make such a promise. Thus **the resulting values should be considered immutable**, and a reader implementation should yield values that ensure this, to the extent possible.
