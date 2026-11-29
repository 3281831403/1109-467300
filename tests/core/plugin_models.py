from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Union


@dataclass
class Child:
    """Same-named model kept for other callers; plugin bindings must shadow it."""

    name: str


@dataclass
class Marker:
    tag: str


@dataclass
class EastNodeV1:
    code: str
    children: Optional[List["Child"]] = None


@dataclass
class EastChildV1:
    name: str


@dataclass
class EastNodeV2:
    code: str
    children: Optional[List["Child"]] = None


@dataclass
class EastChildV2:
    name: str


@dataclass
class WestNode:
    code: str
    children: Optional[List["Child"]] = None


@dataclass
class WestChild:
    name: str


@dataclass
class Manifest:
    marker: Marker
    by_route: Dict[str, List[Union["Node", Dict[str, Any]]]]
