"""Acceptance fixture for schema-declared cross references."""

from strictyaml import (
    Bool,
    Enum,
    Int,
    Map,
    Optional,
    Reference,
    Seq,
    Str,
    validate_all,
)


def target_schema():
    return Map(
        {
            Optional("warehouse", default="east"): Enum(["east", "west"]),
            "name": Enum(["daily", "raw", "events"]),
            Optional("partitioned", default=True): Bool(),
            Optional("timeout"): Int(),
        }
    )


def source_schema():
    return Map(
        {
            "warehouse": Enum(["east", "west"]),
            "name": Enum(["daily", "raw", "events"]),
            Optional("partition_key"): Str(),
        },
        reference=Reference("targets", match=("warehouse", "name")),
    )


def schema():
    return Map(
        {
            "targets": Seq(target_schema()),
            "sources": Seq(source_schema()),
        }
    )


BEFORE = """targets:
- name: daily
  timeout: oops
- warehouse: east
  name: unknown
- warehouse: west
  name: daily
- name: raw
  partitioned: no
  warehouse: unknown
sources:
- warehouse: east
  name: daily
- warehouse: west
  name: daily
- warehouse: west
  name: raw
- warehouse: west
  name: events
"""

AFTER = """targets:
- name: daily
  timeout: oops
- warehouse: east
  name: events
- warehouse: west
  name: daily
- name: raw
  partitioned: no
  warehouse: east
sources:
- warehouse: east
  name: daily
- warehouse: west
  name: daily
- warehouse: west
  name: raw
- warehouse: west
  name: events
"""


def summary(result):
    return [
        (item.status, item.code, [str(part) for part in item.path])
        for item in result.diagnostics
    ]


if __name__ == "__main__":
    import json

    for name, text in (("before", BEFORE), ("after", AFTER)):
        result = validate_all(text, schema())
        print("=== " + name)
        for item in result.diagnostics:
            print(json.dumps(item.as_dict(), default=str, sort_keys=True))
