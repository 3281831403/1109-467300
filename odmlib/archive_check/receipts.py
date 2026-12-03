"""Receipt ledger: which archive attachment locations have actually arrived."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional


@dataclass
class ReceiptLedger:
    locations: set[str] = field(default_factory=set)
    attachment_ids: set[str] = field(default_factory=set)
    source: Optional[str] = None

    @classmethod
    def from_dict(cls, data: dict[str, Any], source: Optional[str] = None) -> "ReceiptLedger":
        if not isinstance(data, dict):
            raise ValueError("receipt ledger must be a JSON object")
        locations = set(data.get("received_locations") or data.get("locations") or [])
        attachment_ids = set(data.get("received_attachments") or data.get("attachment_ids") or [])
        for item in data.get("received", []) or []:
            if isinstance(item, str):
                locations.add(item)
            elif isinstance(item, dict):
                if item.get("location"):
                    locations.add(str(item["location"]))
                if item.get("attachment_id"):
                    attachment_ids.add(str(item["attachment_id"]))
        return cls(locations={str(v) for v in locations},
                   attachment_ids={str(v) for v in attachment_ids},
                   source=source)

    @classmethod
    def load(cls, path: str) -> "ReceiptLedger":
        with open(path, encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return cls.from_dict(data, source=path)

    @classmethod
    def from_iterable(
        cls,
        locations: Iterable[str] = (),
        attachment_ids: Iterable[str] = (),
    ) -> "ReceiptLedger":
        return cls(locations={str(v) for v in locations}, attachment_ids={str(v) for v in attachment_ids})

    def is_received(self, location: str, attachment_id: str) -> bool:
        return location in self.locations or attachment_id in self.attachment_ids

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "received_locations": sorted(self.locations),
            "received_attachments": sorted(self.attachment_ids),
        }
