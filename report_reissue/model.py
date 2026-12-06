"""Data model for the grouped report reissue planner.

The domain vocabulary is kept close to the way the report is produced:

* a :class:`Customer` owns one group of body rows;
* :class:`ReportParams` is the approved parameter table;
* a rendered body is paginated into :class:`Page` records that carry the
  exact stamped text, the owning customer of every body line, and the
  downstream sample line numbers;
* a :class:`Manifest` is the list of pages of one version of the report.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import replace
from typing import Iterable
from typing import Mapping
from typing import Optional

BLANK_FILTERS = ("none", "trim_rows", "drop_blank", "both")
SEPARATOR_PRINTS = ("mark", "blank", "none")
SEPARATOR_SIDES = ("prev", "next")


@dataclass(frozen=True)
class Customer:
    code: str
    name: str
    region: str
    amount: str
    details: tuple[str, ...] = ()

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "Customer":
        return cls(
            code=str(value["code"]),
            name=str(value["name"]),
            region=str(value["region"]),
            amount=str(value["amount"]),
            details=tuple(str(d) for d in value.get("details", ())),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "code": self.code,
            "name": self.name,
            "region": self.region,
            "amount": self.amount,
            "details": list(self.details),
        }


@dataclass(frozen=True)
class ReportParams:
    blank_filter: str = "both"
    separator_print: str = "mark"
    separator_side: str = "prev"
    page_size: int = 4
    split_group: Optional[str] = None
    split_at: int = 1
    locked_pages: tuple[int, ...] = ()

    def __post_init__(self):
        if self.blank_filter not in BLANK_FILTERS:
            raise ValueError("unknown blank_filter %r" % self.blank_filter)
        if self.separator_print not in SEPARATOR_PRINTS:
            raise ValueError(
                "unknown separator_print %r" % self.separator_print
            )
        if self.separator_side not in SEPARATOR_SIDES:
            raise ValueError(
                "unknown separator_side %r" % self.separator_side
            )
        if self.page_size < 0:
            raise ValueError("page_size must not be negative")
        if self.split_at < 0:
            raise ValueError("split_at must not be negative")

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "ReportParams":
        known = {
            "blank_filter",
            "separator_print",
            "separator_side",
            "page_size",
            "split_group",
            "split_at",
            "locked_pages",
        }
        kwargs = {k: value[k] for k in value if k in known}
        if "page_size" in kwargs:
            kwargs["page_size"] = int(kwargs["page_size"])
        if "split_at" in kwargs:
            kwargs["split_at"] = int(kwargs["split_at"])
        if "locked_pages" in kwargs:
            kwargs["locked_pages"] = tuple(
                int(x) for x in kwargs["locked_pages"]
            )
        return cls(**kwargs)

    def to_mapping(self) -> dict[str, object]:
        return {
            "blank_filter": self.blank_filter,
            "separator_print": self.separator_print,
            "separator_side": self.separator_side,
            "page_size": self.page_size,
            "split_group": self.split_group,
            "split_at": self.split_at,
            "locked_pages": list(self.locked_pages),
        }


@dataclass(frozen=True)
class Page:
    """One signed page of the report.

    ``text`` is the exact stamped output; ``owners`` gives the owning
    customer of each body line (separator lines carry the customer approved
    to receive them).  ``samples`` is the downstream review key:
    ``(customer, line_within_page)`` for every owned body line.
    """

    page_no: int
    text: str
    body_lines: tuple[str, ...]
    owners: tuple[Optional[str], ...]
    samples: tuple[tuple[str, int], ...]
    checked_line: Optional[int]
    original_customers: tuple[str, ...]
    break_before: bool = False

    @property
    def out_bytes(self) -> bytes:
        return self.text.encode("utf-8")

    @property
    def byte_hex(self) -> str:
        return self.out_bytes.hex()

    def reusable_as(self, other: "Page") -> bool:
        """An old page may be reused only when bytes, page number, and
        ownership are all identical (the prompt's exact reuse rule)."""

        return (
            self.page_no == other.page_no
            and self.text == other.text
            and self.owners == other.owners
        )

    def sample_lines(self, customer: str) -> tuple[int, ...]:
        return tuple(
            line for owner, line in self.samples if owner == customer
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "page_no": self.page_no,
            "text": self.text,
            "out_bytes_hex": self.byte_hex,
            "body_lines": list(self.body_lines),
            "owners": list(self.owners),
            "samples": [list(sample) for sample in self.samples],
            "checked_line": self.checked_line,
            "original_customers": list(self.original_customers),
            "break_before": self.break_before,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "Page":
        return cls(
            page_no=int(value["page_no"]),
            text=str(value["text"]),
            body_lines=tuple(str(x) for x in value["body_lines"]),
            owners=tuple(
                None if x is None else str(x) for x in value["owners"]
            ),
            samples=tuple(
                (str(customer), int(line))
                for customer, line in value["samples"]
            ),
            checked_line=(
                None
                if value.get("checked_line") is None
                else int(value["checked_line"])
            ),
            original_customers=tuple(
                str(x) for x in value["original_customers"]
            ),
            break_before=bool(value.get("break_before", False)),
        )


@dataclass(frozen=True)
class Manifest:
    pages: tuple[Page, ...]
    body: str
    params: ReportParams
    customers: tuple[Customer, ...]
    ownership: tuple[str, ...]

    @property
    def page_numbers(self) -> tuple[int, ...]:
        return tuple(page.page_no for page in self.pages)

    def page_for(self, page_no: int) -> Optional[Page]:
        for page in self.pages:
            if page.page_no == page_no:
                return page
        return None

    def to_mapping(self) -> dict[str, object]:
        return {
            "pages": [page.to_mapping() for page in self.pages],
            "body": self.body,
            "params": self.params.to_mapping(),
            "customers": [c.to_mapping() for c in self.customers],
            "ownership": list(self.ownership),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "Manifest":
        return cls(
            pages=tuple(
                Page.from_mapping(page) for page in value["pages"]
            ),
            body=str(value["body"]),
            params=ReportParams.from_mapping(value["params"]),
            customers=tuple(
                Customer.from_mapping(c) for c in value["customers"]
            ),
            ownership=tuple(str(x) for x in value["ownership"]),
        )


@dataclass(frozen=True)
class PageConflict:
    page_no: int
    customer: Optional[str]
    old_line: Optional[int]
    new_line: Optional[int]
    kind: str

    def to_mapping(self) -> dict[str, object]:
        return {
            "page_no": self.page_no,
            "customer": self.customer,
            "old_line": self.old_line,
            "new_line": self.new_line,
            "kind": self.kind,
        }


@dataclass(frozen=True)
class ReissuePlan:
    feasible: bool
    reprint_count: int
    reprinted_pages: tuple[int, ...]
    reused_pages: tuple[int, ...]
    new_pages: tuple[int, ...]
    conflicts: tuple[PageConflict, ...]
    ownership: tuple[str, ...]
    manifest: Manifest
    locked_pages: tuple[int, ...]
    mako_body_bytes: Optional[bytes] = None

    def to_mapping(self) -> dict[str, object]:
        return {
            "feasible": self.feasible,
            "reprint_count": self.reprint_count,
            "reprinted_pages": list(self.reprinted_pages),
            "reused_pages": list(self.reused_pages),
            "new_pages": list(self.new_pages),
            "conflicts": [c.to_mapping() for c in self.conflicts],
            "ownership": list(self.ownership),
            "locked_pages": list(self.locked_pages),
            "pages": [page.to_mapping() for page in self.manifest.pages],
            "body": self.manifest.body,
            "mako_body_bytes_hex": (
                None
                if self.mako_body_bytes is None
                else self.mako_body_bytes.hex()
            ),
        }


@dataclass
class ParameterTable:
    """The approved parameter table for one reissue.

    Only the fields named in ``updates`` are applied, mirroring an approval
    sheet that permits one customer region change and one include-facing
    print trade-off.
    """

    customers: tuple[Customer, ...]
    params: ReportParams

    def apply(
        self,
        *,
        regions: Mapping[str, str] = (),
        params: Mapping[str, object] = (),
    ) -> "ParameterTable":
        new_customers = tuple(
            replace(customer, region=str(regions[customer.code]))
            if customer.code in regions
            else customer
            for customer in self.customers
        )
        unknown = set(regions) - {c.code for c in self.customers}
        if unknown:
            raise KeyError("unknown customer(s): %s" % sorted(unknown))
        new_params = replace(self.params, **dict(params)) if params else (
            self.params
        )
        return ParameterTable(
            customers=new_customers,
            params=new_params,
        )


def normalize_allowed_sides(
    boundaries: int,
    allowed: Iterable[Iterable[str] | str],
) -> tuple[tuple[str, ...], ...]:
    if boundaries <= 0:
        return ()
    items = list(allowed)
    if all(isinstance(item, str) for item in items):
        sides = tuple(sorted(set(items)))
        return tuple(sides for _ in range(boundaries))
    result = []
    for index in range(boundaries):
        value = items[index] if index < len(items) else ("prev", "next")
        sides = tuple(sorted(set(value)))
        for side in sides:
            if side not in SEPARATOR_SIDES:
                raise ValueError("unknown separator side %r" % side)
        result.append(sides)
    return tuple(result)


__all__ = [
    "BLANK_FILTERS",
    "SEPARATOR_PRINTS",
    "SEPARATOR_SIDES",
    "Customer",
    "Manifest",
    "Page",
    "PageConflict",
    "ParameterTable",
    "ReissuePlan",
    "ReportParams",
    "normalize_allowed_sides",
]
