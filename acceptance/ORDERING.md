# GSB1109 shared Avro reader schema — ordering sheet

## Deliverable

`acceptance/reader_schema.json` is the one shared reader schema. It is the only
reader schema handed to `fastavro.reader`; no volume gets a private reader
schema.

```json
{
  "type": "record",
  "name": "InstrumentReading",
  "namespace": "gsb1109",
  "fields": [
    {"name": "station", "type": "string"},
    {"name": "measurement", "type": ["long", "double"]},
    {"name": "remark", "type": ["null", "string"], "default": null}
  ]
}
```

| field | reader union | default | original declaration | note |
| --- | --- | --- | --- | --- |
| `station` | `string` | — | `string` | unchanged |
| `measurement` | `["long", "double"]` | — | `["long", "double"]` | branch order kept |
| `remark` | `["null", "string"]` | `null` | `["null", "string"]` | null is member 0, so default is legal |

## Landing table (writer original branch -> reader branch)

Decided by fastavro's resolver (`read_union`: first reader member accepted by
`match_types`), not by comparing decoded Python values.

| original writer branch | volume | reader branch | decoded Python type |
| --- | --- | --- | --- |
| `int` | `measurement` int | `long` | `int` |
| `long` | `measurement` long | `long` | `int` |

`int` and `long` both land in `long`. That is exactly the long-integer-priority
behaviour the existing `["long", "double"]` order already gives, so the
chosen order has 0 inversions against the original declaration and is the
unique satisfier.

## remark: explicit null vs missing field

| case | writer schema has `remark`? | how the reader gets `null` | writer branch to sign |
| --- | --- | --- | --- |
| explicit null volume | yes, `["null", "string"]`, value `null` | real writer branch, index 0 -> reader `null` | `null` |
| missing-field volume | no | reader `default: null` | none — no branch exists |

The missing-field volume is not evidence about branch order; it only exercises
the reader default. The default is legal because `null` is member 0 of
`["null", "string"]`.

## The stipulation that cannot be delivered

Requirement: `int` must land in `double` while `long` still lands in `long`.

Because `int` promotes to any of `long`/`float`/`double` and the first matching
member wins, the only two orders give:

| reader union | `int` lands | `long` lands |
| --- | --- | --- |
| `["long", "double"]` | `long` | `long` |
| `["double", "long"]` | `double` | `double` |

So no single shared order satisfies `int -> double` **and** `long -> long`.
Reading each with its own short schema would succeed, but that is forbidden
here (one shared reader schema per volume is not allowed).

Conflict, listing the real inputs that mutually require each other to be read
second:

- `measurement`, `int` volume (`acceptance/_volumes/conflict_int.avro`):
  needs `double` before `long` to land `double`.
- `measurement`, `long` volume (`acceptance/_volumes/conflict_long.avro`):
  needs `long` before `double` to land `long`.

Each ordering makes the other real input land in the wrong branch.

## Fixed-position items and default legality

- Branch identity and full names are unchanged (`long`, `double`, `null`,
  `string`; record `gsb1109.InstrumentReading`).
- A union field's default must correspond to its **first** member
  (`_read_default_value` resolves `schema[0]`). `null` on `["null", "string"]`
  is legal; `null` on `["string", "null"]` is not, even though
  `fastavro.parse_schema` does not reject it.
- Only the branch order inside the target union was changed; nothing else.

## Verify

```sh
python acceptance/verify.py
```

It rewrites small volumes with the original writer schemas, checks each file
header still carries the original `int`/`long` branch, then reads with the
shared reader schema. `int` values decoding to `2` are never used as proof of
`long`: the branch is taken from the resolver and the header type.
