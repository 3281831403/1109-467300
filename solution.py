"""Cross-archive GraphQL migration query — GSB1109-PERSONAL-59507.

The same migration query walks two archives at once:

* the **old archive** (旧档) keys ``Item`` by integer business keys, so the
  wire token ``"007"`` decodes to ``7`` (``int("007")``);
* the **current archive** (现行档) keeps the raw text key, so ``"007"`` stays
  ``"007"``.

A rendered identifier such as ``Item:007`` therefore does **not** name one
physical object: the archive context supplied by the *relation itself* decides
the key codec and the target archive.  Ordinary child relations are followed
along the batch's original archive (原档); only a relation carrying a valid
cross-archive signature (跨档签字) is rerouted to the signed designated archive.

Rules implemented here:

1. Each relation is routed and provenanced independently (``route`` /
   ``source_archive`` / ``key`` / ``key_type`` on every edge node).
2. An old broken link stays ``pending_verification`` even when the current
   archive happens to hold the same number; no silent cross-archive fallback.
3. Only physical objects explicitly merged in the migration directory
   (名录) share a migration number (迁移编号).  Repeated references to the same
   old physical object record exactly one migration node, while every original
   relation remains stored and pageable.
4. The old batch's original order is paginated with Relay cursors.  The first
   page hands out a signed manifest pinning the ordered relation ids and a
   continuation cursor bound to that batch + manifest fingerprint.
5. Resuming with the saved cursor replays the pinned list, so the second and
   third relations are both delivered even though the first and third point at
   the same old node (edges are never deduplicated by target node).
6. A GraphQL alias is only a response label: it never changes batch identity or
   order, and cursors are alias-independent.  A cursor minted for another
   batch (e.g. the new batch read under another alias while the old batch was
   paused) is rejected with a batch-mismatch error.
7. The current archive may append a relation while an old-batch pagination
   session is paused; the old session keeps its sealed signed order.

The core engine uses only the Python standard library and models the Relay
connection/cursor contract directly.  An optional apischema/``graphql-core``
adapter (``build_graphql_schema`` / ``execute_graphql``) exposes the same
engine as a real GraphQL schema; it is imported lazily so the module works in
environments without ``graphql-core``.  Annotations are evaluated at definition
time (no ``from __future__ import annotations``) so apischema can resolve the
nested adapter resolver's generic return type through the module globals.

Run the narrated end-to-end scenario and print a JSON report:

    python solution.py

Run the behaviour suite:

    pytest test_migration_relay_59507.py
    python test_migration_relay_59507.py
"""

import base64
import hashlib
import hmac
import json
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

__all__ = [
    # constants / exceptions
    "OLD_ARCHIVE",
    "CURRENT_ARCHIVE",
    "ARCHIVE_ALIASES",
    "RESOLVED",
    "PENDING_VERIFICATION",
    "ROUTE_ORIGINAL",
    "ROUTE_CROSS_SIGNED",
    "MigrationError",
    "InvalidItemWire",
    "CursorError",
    "InvalidCursor",
    "CursorBatchMismatch",
    "SignedRelationError",
    "GraphQLUnavailable",
    # identifiers / archives
    "ItemRef",
    "DisplayObject",
    "Item",
    "Archive",
    "item_wire",
    "parse_item_wire",
    "canonical_json",
    # signing
    "Signer",
    "CrossArchiveSignature",
    "SignedManifest",
    "fingerprint_of",
    # domain
    "Relation",
    "Batch",
    "MigrationNode",
    "MergeRecord",
    "MigrationDirectory",
    # relay
    "CursorPayload",
    "PageInfo",
    "Edge",
    "Connection",
    "ResolvedRelation",
    "MigrationService",
    "MigrationQuery",
    # fixtures / scenario
    "World",
    "build_default_world",
    "build_broken_link_world",
    "build_merged_world",
    "run_scenario",
    "main",
    # optional GraphQL adapter
    "graphql_available",
    "build_graphql_schema",
    "execute_graphql",
    "graphql_alias_demo",
]


OLD_ARCHIVE = "old"
CURRENT_ARCHIVE = "current"

ARCHIVE_ALIASES = {
    "old": OLD_ARCHIVE,
    "legacy": OLD_ARCHIVE,
    "旧档": OLD_ARCHIVE,
    "旧": OLD_ARCHIVE,
    "current": CURRENT_ARCHIVE,
    "new": CURRENT_ARCHIVE,
    "latest": CURRENT_ARCHIVE,
    "现行档": CURRENT_ARCHIVE,
    "新档": CURRENT_ARCHIVE,
    "新": CURRENT_ARCHIVE,
}

RESOLVED = "resolved"
PENDING_VERIFICATION = "pending_verification"

ROUTE_ORIGINAL = "original"
ROUTE_CROSS_SIGNED = "cross_signed"

ITEM_WIRE_PREFIX = "Item:"
CURSOR_PREFIX = "RC1"


class MigrationError(Exception):
    """Base class for migration-query errors."""


class InvalidItemWire(MigrationError):
    def __init__(self, wire: Any):
        self.wire = wire
        super().__init__(f"invalid Item wire identifier: {wire!r}")


class CursorError(MigrationError):
    """Base class for Relay continuation-cursor failures."""


class InvalidCursor(CursorError):
    """The cursor is malformed, tampered with, or has a bad fingerprint."""


class CursorBatchMismatch(CursorError):
    """A cursor issued for one batch was used against another batch."""

    def __init__(self, cursor_batch: str, requested_batch: str, detail: str = ""):
        self.cursor_batch = cursor_batch
        self.requested_batch = requested_batch
        message = (
            f"continuation cursor belongs to batch {cursor_batch!r} but the "
            f"requested batch is {requested_batch!r} (cursor/batch mismatch)"
        )
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)


class SignedRelationError(MigrationError):
    """A cross-archive signature is missing, invalid, or bound to another relation."""


class GraphQLUnavailable(MigrationError):
    """graphql-core / apischema GraphQL support is not installed."""


def normalize_archive(archive_id: str) -> str:
    normalized = ARCHIVE_ALIASES.get(str(archive_id).strip().lower(), archive_id)
    if normalized not in (OLD_ARCHIVE, CURRENT_ARCHIVE):
        raise MigrationError(f"unknown archive: {archive_id!r}")
    return normalized


def canonical_json(value: Any) -> str:
    """Deterministic JSON encoding used for signatures and fingerprints."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def item_wire(token: Any) -> str:
    """Render a raw key token as the shared ``Item:<token>`` wire identifier."""
    return f"{ITEM_WIRE_PREFIX}{token}"


def parse_item_wire(wire: str) -> str:
    """Return the raw token after ``Item:`` without normalizing it."""
    if not isinstance(wire, str) or not wire.startswith(ITEM_WIRE_PREFIX):
        raise InvalidItemWire(wire)
    token = wire[len(ITEM_WIRE_PREFIX) :]
    if token == "":
        raise InvalidItemWire(wire)
    return token


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


@dataclass(frozen=True)
class ItemRef:
    """A physical item located in one archive under its faithful key."""

    archive: str
    key: Any

    def __post_init__(self) -> None:
        object.__setattr__(self, "archive", normalize_archive(self.archive))

    @property
    def ref_id(self) -> str:
        return f"{self.archive}:{self.key}"

    def to_dict(self) -> dict[str, Any]:
        return {"archive": self.archive, "key": self.key, "ref": self.ref_id}


@dataclass
class DisplayObject:
    """A presentation object that both archives may borrow/share."""

    display_id: str
    title: str
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "displayId": self.display_id,
            "title": self.title,
            "attributes": dict(self.attributes),
        }


@dataclass
class Item:
    """An archive item.  ``key`` keeps the archive's native key type."""

    archive: str
    key: Any
    title: str = ""
    display: Optional[DisplayObject] = None

    def __post_init__(self) -> None:
        self.archive = normalize_archive(self.archive)

    @property
    def key_kind(self) -> str:
        if isinstance(self.key, bool):
            return "bool"
        if isinstance(self.key, int):
            return "int"
        if isinstance(self.key, str):
            return "str"
        return type(self.key).__name__

    def to_dict(self) -> dict[str, Any]:
        return {
            "archive": self.archive,
            "key": self.key,
            "keyKind": self.key_kind,
            "title": self.title,
            "display": self.display.to_dict() if self.display is not None else None,
        }


@dataclass
class Archive:
    """One archive with its own business-key codec and item table."""

    archive_id: str
    key_type: type
    label: str = ""
    items: dict[Any, Item] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.archive_id = normalize_archive(self.archive_id)
        if self.key_type not in (int, str):
            raise MigrationError(f"unsupported key type for archive {self.archive_id}")

    def decode_token(self, token: str) -> Any:
        """Decode a wire token using this archive's key convention.

        Old archive uses integer business keys (``"007" -> 7``); the current
        archive keeps raw text (``"007" -> "007"``).
        """
        if self.key_type is int:
            return int(token)
        return token

    def put(self, item: Item) -> Item:
        if item.archive != self.archive_id:
            raise MigrationError(
                f"item archive {item.archive!r} does not match archive {self.archive_id!r}"
            )
        self.items[item.key] = item
        return item

    def get(self, key: Any) -> Optional[Item]:
        return self.items.get(key)

    def resolve_wire(self, wire: str) -> tuple[str, Any, Optional[Item]]:
        token = parse_item_wire(wire)
        try:
            key = self.decode_token(token)
        except (ValueError, TypeError) as exc:
            raise InvalidItemWire(wire) from exc
        return token, key, self.items.get(key)


class Signer:
    """HMAC-SHA256 signer for cross-archive signatures and cursor tokens."""

    def __init__(self, secret: str | bytes = "gsb1109-59507-signing-key"):
        self._secret = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)

    def sign(self, message: str) -> str:
        return hmac.new(
            self._secret, message.encode("utf-8"), hashlib.sha256
        ).hexdigest()

    def verify(self, message: str, signature: str) -> bool:
        if not isinstance(signature, str):
            return False
        return hmac.compare_digest(self.sign(message), signature)


@dataclass(frozen=True)
class CrossArchiveSignature:
    """The signed authorization carried by the one cross-archive relation."""

    relation_id: str
    target_archive: str
    target_wire: str
    signature: str
    nonce: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "target_archive", normalize_archive(self.target_archive))

    def canonical_message(self) -> str:
        return canonical_json(
            {
                "kind": "cross-archive-signature-v1",
                "relationId": self.relation_id,
                "targetArchive": self.target_archive,
                "targetWire": self.target_wire,
                "nonce": self.nonce,
            }
        )

    @classmethod
    def issue(
        cls,
        signer: Signer,
        *,
        relation_id: str,
        target_archive: str,
        target_wire: str,
        nonce: str = "cross-arc-59507",
    ) -> "CrossArchiveSignature":
        signature = cls(
            relation_id=relation_id,
            target_archive=target_archive,
            target_wire=target_wire,
            signature="",
            nonce=nonce,
        )
        return replace(signature, signature=signer.sign(signature.canonical_message()))

    def verify(self, signer: Signer) -> bool:
        return signer.verify(self.canonical_message(), self.signature)

    def to_dict(self) -> dict[str, Any]:
        return {
            "relationId": self.relation_id,
            "targetArchive": self.target_archive,
            "targetWire": self.target_wire,
            "nonce": self.nonce,
            "signature": self.signature,
            "valid": None,
        }


@dataclass(frozen=True)
class SignedManifest:
    """Signed pinning of a batch's original ordered relation ids."""

    manifest_id: str
    batch_id: str
    relation_ids: tuple[str, ...]
    fingerprint: str
    signature: str
    created_at: float

    def canonical_message(self) -> str:
        return canonical_json(
            {
                "kind": "signed-manifest-v1",
                "manifestId": self.manifest_id,
                "batchId": self.batch_id,
                "relationIds": list(self.relation_ids),
            }
        )

    def verify(self, signer: Signer) -> bool:
        return signer.verify(self.canonical_message(), self.signature)

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifestId": self.manifest_id,
            "batchId": self.batch_id,
            "relationIds": list(self.relation_ids),
            "fingerprint": self.fingerprint,
            "signature": self.signature,
            "createdAt": self.created_at,
        }


def fingerprint_of(batch_id: str, relation_ids: list[str] | tuple[str, ...]) -> str:
    return hashlib.sha256(
        canonical_json({"batchId": batch_id, "relationIds": list(relation_ids)}).encode(
            "utf-8"
        )
    ).hexdigest()


@dataclass
class Relation:
    """One original-order relation on a migration batch (原单关系)."""

    relation_id: str
    target_wire: str
    source_archive: Optional[str] = None
    cross_signature: Optional[CrossArchiveSignature] = None
    position: Optional[int] = None
    note: str = ""

    def __post_init__(self) -> None:
        if self.source_archive is not None:
            self.source_archive = normalize_archive(self.source_archive)
        if self.cross_signature is not None and self.cross_signature.relation_id != self.relation_id:
            raise SignedRelationError(
                f"signature bound to {self.cross_signature.relation_id!r} cannot "
                f"ride relation {self.relation_id!r}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "relationId": self.relation_id,
            "position": self.position,
            "targetWire": self.target_wire,
            "sourceArchive": self.source_archive,
            "crossSigned": self.cross_signature is not None,
            "crossSignature": (
                self.cross_signature.to_dict() if self.cross_signature else None
            ),
            "note": self.note,
        }


@dataclass
class Batch:
    """A migration batch whose relations keep their original order."""

    batch_id: str
    home_archive: str
    title: str = ""
    relations: list[Relation] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.home_archive = normalize_archive(self.home_archive)

    def add_relation(self, relation: Relation) -> Relation:
        if relation.position is None:
            relation.position = len(self.relations)
        self.relations.append(relation)
        return relation

    def ordered_relations(self) -> list[Relation]:
        return sorted(
            self.relations,
            key=lambda relation: relation.position if relation.position is not None else 0,
        )

    def relation_by_id(self, relation_id: str) -> Relation:
        for relation in self.relations:
            if relation.relation_id == relation_id:
                return relation
        raise MigrationError(f"relation {relation_id!r} not found in batch {self.batch_id!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "batchId": self.batch_id,
            "homeArchive": self.home_archive,
            "title": self.title,
            "relations": [relation.to_dict() for relation in self.ordered_relations()],
        }


@dataclass
class MigrationNode:
    """One migration node (迁移编号) representing one physical artifact."""

    migration_number: str
    members: list[ItemRef] = field(default_factory=list)
    kind: str = "physical"

    def to_dict(self) -> dict[str, Any]:
        return {
            "migrationNumber": self.migration_number,
            "kind": self.kind,
            "members": [member.to_dict() for member in self.members],
        }


@dataclass
class MergeRecord:
    """An explicit 名录 entry declaring two archive items as one physical object."""

    migration_number: str
    old_ref: ItemRef
    current_ref: ItemRef
    declared_by: str = "migration-directory"

    def to_dict(self) -> dict[str, Any]:
        return {
            "migrationNumber": self.migration_number,
            "old": self.old_ref.to_dict(),
            "current": self.current_ref.to_dict(),
            "declaredBy": self.declared_by,
        }


class MigrationDirectory:
    """The migration 名录 (explicit merges) plus the migration-node ledger.

    The ledger is keyed by physical item reference, so encountering the same old
    physical item through several relations records exactly one migration node.
    A shared migration number is only ever assigned through an explicit merge
    record — never through numeric/text similarity of wire tokens.
    """

    def __init__(self) -> None:
        self.merges: list[MergeRecord] = []
        self.nodes: dict[str, MigrationNode] = {}
        self._node_by_ref: dict[ItemRef, str] = {}

    def declare_merge(
        self,
        migration_number: str,
        old_ref: ItemRef,
        current_ref: ItemRef,
        declared_by: str = "migration-directory",
    ) -> MergeRecord:
        if old_ref.archive != OLD_ARCHIVE or current_ref.archive != CURRENT_ARCHIVE:
            raise MigrationError("a merge must pair an old-archive item with a current item")
        record = MergeRecord(
            migration_number=migration_number,
            old_ref=old_ref,
            current_ref=current_ref,
            declared_by=declared_by,
        )
        self.merges.append(record)
        node = self.nodes.get(migration_number)
        if node is None:
            node = MigrationNode(migration_number=migration_number, kind="merged")
            self.nodes[migration_number] = node
        for ref in (old_ref, current_ref):
            existing_number = self._node_by_ref.get(ref)
            if existing_number is not None and existing_number != migration_number:
                previous = self.nodes.pop(existing_number)
                for member in previous.members:
                    if member not in node.members:
                        node.members.append(member)
                    self._node_by_ref[member] = migration_number
            if ref not in node.members:
                node.members.append(ref)
            self._node_by_ref[ref] = migration_number
        return record

    def node_for_ref(self, ref: ItemRef) -> Optional[MigrationNode]:
        number = self._node_by_ref.get(ref)
        return self.nodes.get(number) if number is not None else None

    def record_physical_item(self, ref: ItemRef) -> MigrationNode:
        """Return the single migration node for ``ref``, creating it once."""
        existing = self.node_for_ref(ref)
        if existing is not None:
            return existing
        number = f"MIG-{ref.archive.upper()}-{ref.key}"
        node = self.nodes.get(number)
        if node is None:
            node = MigrationNode(migration_number=number, kind="physical")
            self.nodes[number] = node
        if ref not in node.members:
            node.members.append(ref)
        self._node_by_ref[ref] = number
        return node

    def all_nodes(self) -> list[MigrationNode]:
        return [self.nodes[key] for key in sorted(self.nodes)]

    def to_dict(self) -> dict[str, Any]:
        return {
            "merges": [record.to_dict() for record in self.merges],
            "nodes": [node.to_dict() for node in self.all_nodes()],
        }


@dataclass(frozen=True)
class CursorPayload:
    """Signed Relay continuation position bound to a batch and pinned list."""

    version: int
    batch_id: str
    manifest_id: str
    fingerprint: str
    next_index: int
    relation_ids: tuple[str, ...]


def encode_cursor(payload: CursorPayload, signer: Signer) -> str:
    body = canonical_json(asdict(payload))
    signature = signer.sign(body)
    return f"{CURSOR_PREFIX}.{_b64e(body.encode('utf-8'))}.{signature}"


def decode_cursor(token: str, signer: Signer) -> CursorPayload:
    try:
        prefix, body_b64, signature = token.split(".")
        if prefix != CURSOR_PREFIX:
            raise InvalidCursor(f"unknown cursor prefix: {prefix!r}")
        payload = json.loads(_b64d(body_b64).decode("utf-8"))
    except InvalidCursor:
        raise
    except Exception as exc:  # malformed base64/json/shape
        raise InvalidCursor(f"malformed cursor: {exc}") from exc
    body = canonical_json(payload)
    if not signer.verify(body, signature):
        raise InvalidCursor("cursor signature verification failed")
    try:
        return CursorPayload(
            version=int(payload["version"]),
            batch_id=str(payload["batch_id"]),
            manifest_id=str(payload["manifest_id"]),
            fingerprint=str(payload["fingerprint"]),
            next_index=int(payload["next_index"]),
            relation_ids=tuple(str(identifier) for identifier in payload["relation_ids"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise InvalidCursor(f"cursor payload has invalid shape: {exc}") from exc


@dataclass
class PageInfo:
    has_previous_page: bool = False
    has_next_page: bool = False
    start_cursor: Optional[str] = None
    end_cursor: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "hasPreviousPage": self.has_previous_page,
            "hasNextPage": self.has_next_page,
            "startCursor": self.start_cursor,
            "endCursor": self.end_cursor,
        }


@dataclass
class Edge:
    node: "ResolvedRelation"
    cursor: str

    def to_dict(self) -> dict[str, Any]:
        return {"cursor": self.cursor, "node": self.node.to_dict()}


@dataclass
class Connection:
    edges: list[Edge]
    page_info: PageInfo
    batch_id: str = ""
    alias: Optional[str] = None
    manifest: Optional[SignedManifest] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "batchId": self.batch_id,
            "alias": self.alias,
            "edges": [edge.to_dict() for edge in self.edges],
            "pageInfo": self.page_info.to_dict(),
            "manifest": self.manifest.to_dict() if self.manifest is not None else None,
        }


@dataclass
class ResolvedRelation:
    """One relation after per-relation source confirmation."""

    relation_id: str
    position: int
    target_wire: str
    route: str
    requested_archive: str
    source_archive: str
    key: Any
    key_kind: str
    found: bool
    status: str
    migration_number: Optional[str] = None
    display_id: Optional[str] = None
    signature_valid: Optional[bool] = None
    same_token_present_in_other_archive: bool = False
    reasons: list[str] = field(default_factory=list)

    @property
    def migration_node_id(self) -> Optional[str]:
        return self.migration_number

    def to_dict(self) -> dict[str, Any]:
        return {
            "relationId": self.relation_id,
            "position": self.position,
            "targetWire": self.target_wire,
            "route": self.route,
            "requestedArchive": self.requested_archive,
            "sourceArchive": self.source_archive,
            "key": self.key,
            "keyKind": self.key_kind,
            "found": self.found,
            "status": self.status,
            "migrationNumber": self.migration_number,
            "migrationNodeId": self.migration_number,
            "displayId": self.display_id,
            "signatureValid": self.signature_valid,
            "sameTokenPresentInOtherArchive": self.same_token_present_in_other_archive,
            "reasons": list(self.reasons),
        }


class MigrationService:
    """Routes relations, pages batches with signed Relay cursors, keeps ledger."""

    def __init__(
        self,
        old_archive: Archive,
        current_archive: Archive,
        directory: Optional[MigrationDirectory] = None,
        signer: Optional[Signer] = None,
    ) -> None:
        self.archives: dict[str, Archive] = {
            OLD_ARCHIVE: old_archive,
            CURRENT_ARCHIVE: current_archive,
        }
        self.directory = directory or MigrationDirectory()
        self.signer = signer or Signer()
        self.batches: dict[str, Batch] = {}
        self.manifests: dict[str, SignedManifest] = {}

    def register_batch(self, batch: Batch) -> Batch:
        self.batches[batch.batch_id] = batch
        return batch

    def get_batch(self, batch_id: str) -> Batch:
        try:
            return self.batches[batch_id]
        except KeyError as exc:
            raise MigrationError(f"unknown batch: {batch_id!r}") from exc

    def archive(self, archive_id: str) -> Archive:
        normalized = normalize_archive(archive_id)
        return self.archives[normalized]

    def seal_manifest(self, batch: Batch) -> SignedManifest:
        """Pin the batch's current original order into a signed manifest."""
        relation_ids = tuple(relation.relation_id for relation in batch.ordered_relations())
        fingerprint = fingerprint_of(batch.batch_id, relation_ids)
        manifest_id = f"MAN-{batch.batch_id}-{fingerprint[:16]}"
        existing = self.manifests.get(manifest_id)
        if existing is not None:
            return existing
        manifest = SignedManifest(
            manifest_id=manifest_id,
            batch_id=batch.batch_id,
            relation_ids=relation_ids,
            fingerprint=fingerprint,
            signature="",
            created_at=time.time(),
        )
        signed = replace(manifest, signature=self.signer.sign(manifest.canonical_message()))
        self.manifests[manifest_id] = signed
        return signed

    def _route(self, batch: Batch, relation: Relation) -> tuple[str, str, str, Optional[bool]]:
        """Return ``(archive_id, wire, route_kind, signature_valid)``."""
        signature = relation.cross_signature
        if signature is not None:
            valid = signature.verify(self.signer)
            if not valid:
                raise SignedRelationError(
                    f"cross-archive signature on relation {relation.relation_id!r} "
                    "failed verification"
                )
            if signature.relation_id != relation.relation_id:
                raise SignedRelationError(
                    f"cross-archive signature relation mismatch for {relation.relation_id!r}"
                )
            return (
                signature.target_archive,
                signature.target_wire,
                ROUTE_CROSS_SIGNED,
                True,
            )
        archive_id = relation.source_archive or batch.home_archive
        return archive_id, relation.target_wire, ROUTE_ORIGINAL, None

    def resolve_relation(
        self, batch: Batch, relation: Relation, position: int
    ) -> ResolvedRelation:
        archive_id, wire, route, signature_valid = self._route(batch, relation)
        archive = self.archive(archive_id)
        requested_archive = normalize_archive(
            relation.cross_signature.target_archive
            if relation.cross_signature is not None
            else (relation.source_archive or batch.home_archive)
        )
        reasons: list[str] = []

        try:
            token, key, item = archive.resolve_wire(wire)
        except InvalidItemWire:
            return ResolvedRelation(
                relation_id=relation.relation_id,
                position=position,
                target_wire=wire,
                route=route,
                requested_archive=requested_archive,
                source_archive=archive_id,
                key=None,
                key_kind=archive.key_type.__name__,
                found=False,
                status=PENDING_VERIFICATION,
                signature_valid=signature_valid,
                reasons=[f"wire {wire!r} cannot be decoded by {archive_id} archive"],
            )

        other_id = CURRENT_ARCHIVE if archive_id == OLD_ARCHIVE else OLD_ARCHIVE
        other_archive = self.archives[other_id]
        same_token_other = False
        try:
            other_key = other_archive.decode_token(token)
            same_token_other = other_archive.get(other_key) is not None
        except (ValueError, TypeError):
            same_token_other = False

        if item is None:
            reason = (
                f"target {wire} decodes to {archive_id} key {key!r} "
                f"({archive.key_type.__name__}) but no such Item exists"
            )
            if same_token_other:
                reason += (
                    f"; the {other_id} archive has a same-token item, but a relation "
                    "may only follow its own confirmed source — the old broken link "
                    "remains pending verification"
                )
            reasons.append(reason)
            return ResolvedRelation(
                relation_id=relation.relation_id,
                position=position,
                target_wire=wire,
                route=route,
                requested_archive=requested_archive,
                source_archive=archive_id,
                key=key,
                key_kind=archive.key_type.__name__,
                found=False,
                status=PENDING_VERIFICATION,
                signature_valid=signature_valid,
                same_token_present_in_other_archive=same_token_other,
                reasons=reasons,
            )

        node = self.directory.record_physical_item(ItemRef(archive_id, key))
        if route == ROUTE_CROSS_SIGNED:
            reasons.append(
                f"cross-archive signature redirects {relation.relation_id} from "
                f"batch home {batch.home_archive} to {archive_id}"
            )
        else:
            reasons.append(f"ordinary relation followed along original archive {archive_id}")

        return ResolvedRelation(
            relation_id=relation.relation_id,
            position=position,
            target_wire=wire,
            route=route,
            requested_archive=requested_archive,
            source_archive=archive_id,
            key=key,
            key_kind=archive.key_type.__name__,
            found=True,
            status=RESOLVED,
            migration_number=node.migration_number,
            display_id=item.display.display_id if item.display is not None else None,
            signature_valid=signature_valid,
            same_token_present_in_other_archive=same_token_other,
            reasons=reasons,
        )

    def page(
        self,
        batch: Batch | str,
        *,
        first: Optional[int] = None,
        after: Optional[str] = None,
        alias: Optional[str] = None,
    ) -> Connection:
        """Return one Relay page of the batch's pinned original relations."""
        batch = self.get_batch(batch) if isinstance(batch, str) else batch
        if first is not None and first < 0:
            raise MigrationError("first must be non-negative")

        if after is None:
            manifest = self.seal_manifest(batch)
            pinned = list(manifest.relation_ids)
            start = 0
            manifest_id = manifest.manifest_id
            fingerprint = manifest.fingerprint
            signed_manifest: Optional[SignedManifest] = manifest
        else:
            payload = decode_cursor(after, self.signer)
            if payload.batch_id != batch.batch_id:
                raise CursorBatchMismatch(
                    cursor_batch=payload.batch_id,
                    requested_batch=batch.batch_id,
                    detail=f"cursor manifest {payload.manifest_id}",
                )
            expected_fingerprint = fingerprint_of(payload.batch_id, payload.relation_ids)
            if not hmac.compare_digest(expected_fingerprint, payload.fingerprint):
                raise InvalidCursor("cursor manifest fingerprint does not match its relation list")
            pinned = list(payload.relation_ids)
            start = payload.next_index
            if not 0 <= start <= len(pinned):
                raise InvalidCursor(
                    f"cursor offset {start} outside pinned list of length {len(pinned)}"
                )
            manifest_id = payload.manifest_id
            fingerprint = payload.fingerprint
            signed_manifest = self.manifests.get(manifest_id)

        limit = len(pinned) if first is None else min(first, len(pinned) - start)
        page_ids = pinned[start : start + limit]

        edges: list[Edge] = []
        for offset, relation_id in enumerate(page_ids):
            position = start + offset
            relation = batch.relation_by_id(relation_id)
            view = self.resolve_relation(batch, relation, position)
            edge_cursor = encode_cursor(
                CursorPayload(
                    version=1,
                    batch_id=batch.batch_id,
                    manifest_id=manifest_id,
                    fingerprint=fingerprint,
                    next_index=position + 1,
                    relation_ids=tuple(pinned),
                ),
                self.signer,
            )
            edges.append(Edge(node=view, cursor=edge_cursor))

        has_next = start + len(page_ids) < len(pinned)
        page_info = PageInfo(
            has_previous_page=False,
            has_next_page=has_next,
            start_cursor=edges[0].cursor if edges else None,
            end_cursor=edges[-1].cursor if edges else None,
        )
        return Connection(
            edges=edges,
            page_info=page_info,
            batch_id=batch.batch_id,
            alias=alias,
            manifest=signed_manifest,
        )

    def read_all(
        self,
        batch: Batch | str,
        *,
        page_size: Optional[int] = 1,
        alias: Optional[str] = None,
    ) -> list[ResolvedRelation]:
        """Read a whole batch through successive Relay pages."""
        batch = self.get_batch(batch) if isinstance(batch, str) else batch
        views: list[ResolvedRelation] = []
        after: Optional[str] = None
        while True:
            connection = self.page(
                batch, first=page_size, after=after, alias=alias
            )
            views.extend(edge.node for edge in connection.edges)
            if not connection.page_info.has_next_page:
                break
            after = connection.page_info.end_cursor
            if after is None:  # pragma: no cover - defensive
                break
        return views

    def recover_relations(self, batch: Batch | str) -> list[ResolvedRelation]:
        """Return every original relation of a batch in original order."""
        return self.read_all(batch, page_size=None)


MigrationQuery = MigrationService
"""Alias for the migration query/pagination service."""


# ---------------------------------------------------------------------------
# Fixture world for GSB1109-PERSONAL-59507
# ---------------------------------------------------------------------------


@dataclass
class World:
    signer: Signer
    old_archive: Archive
    current_archive: Archive
    directory: MigrationDirectory
    service: MigrationService
    old_batch: Batch
    new_batch: Batch
    shared_display: DisplayObject

    def append_current_relation(self, relation: Relation) -> Relation:
        """Simulate the current archive adding one relation after the pause."""
        return self.new_batch.add_relation(relation)


def build_default_world(secret: str | bytes = "gsb1109-59507-story-key") -> World:
    """Construct the exact narrated three-relation old batch + interleaved new batch.

    The headline pair old ``7`` / current ``"007"`` is deliberately **not**
    merged in the 名录: same rendered token does not imply the same physical
    object.  The cross-archive signed second relation is the only thing that
    routes to the current archive's ``"007"``.
    """
    signer = Signer(secret)
    shared_display = DisplayObject(
        display_id="DISP-007",
        title="共享展示对象 · Seven",
        attributes={"renderAs": "item-card", "sharedBy": ["old", "current"]},
    )

    old_archive = Archive(OLD_ARCHIVE, int, label="旧档（整数业务键）")
    old_archive.put(
        Item(
            archive=OLD_ARCHIVE,
            key=7,
            title="旧 Item 7",
            display=shared_display,
        )
    )
    old_archive.put(Item(archive=OLD_ARCHIVE, key=1, title="旧 Item 1"))

    current_archive = Archive(CURRENT_ARCHIVE, str, label="现行档（原样文本键）")
    current_archive.put(
        Item(
            archive=CURRENT_ARCHIVE,
            key="007",
            title="新 Item 007",
            display=shared_display,
        )
    )
    current_archive.put(Item(archive=CURRENT_ARCHIVE, key="009", title="新 Item 009"))
    current_archive.put(Item(archive=CURRENT_ARCHIVE, key="008", title="新 Item 008"))
    current_archive.put(Item(archive=CURRENT_ARCHIVE, key="001", title="新 Item 001"))

    directory = MigrationDirectory()
    # Positive merge path exists in the 名录 for a different pair; the 7/007
    # pair is intentionally absent so the per-relation source rule is exercised.
    directory.declare_merge(
        migration_number="MIG-0001",
        old_ref=ItemRef(OLD_ARCHIVE, 1),
        current_ref=ItemRef(CURRENT_ARCHIVE, "001"),
        declared_by="名录 v1 · 明确合并",
    )

    service = MigrationService(old_archive, current_archive, directory, signer)

    old_batch = Batch(
        batch_id="BATCH-OLD-59507",
        home_archive=OLD_ARCHIVE,
        title="旧批次 · 原单三条",
    )
    second_signature = CrossArchiveSignature.issue(
        signer,
        relation_id="REL-OLD-02",
        target_archive=CURRENT_ARCHIVE,
        target_wire=item_wire("007"),
    )
    old_batch.add_relation(
        Relation(
            relation_id="REL-OLD-01",
            target_wire=item_wire("007"),
            note="原顺序第一条：普通子关系，沿旧档解出整数 7",
        )
    )
    old_batch.add_relation(
        Relation(
            relation_id="REL-OLD-02",
            target_wire=item_wire("007"),
            cross_signature=second_signature,
            note="原顺序第二条：跨档签字，改去现行档解出文本 007",
        )
    )
    old_batch.add_relation(
        Relation(
            relation_id="REL-OLD-03",
            target_wire=item_wire("007"),
            note="原顺序第三条：普通子关系，再次指向旧 7",
        )
    )
    service.register_batch(old_batch)

    new_batch = Batch(
        batch_id="BATCH-NEW-59507",
        home_archive=CURRENT_ARCHIVE,
        title="另一别名下的新批次",
    )
    new_batch.add_relation(
        Relation(
            relation_id="REL-NEW-01",
            target_wire=item_wire("007"),
            note="新批次第一条：现行档文本 007",
        )
    )
    new_batch.add_relation(
        Relation(
            relation_id="REL-NEW-02",
            target_wire=item_wire("009"),
            note="新批次第二条：现行档文本 009",
        )
    )
    service.register_batch(new_batch)

    return World(
        signer=signer,
        old_archive=old_archive,
        current_archive=current_archive,
        directory=directory,
        service=service,
        old_batch=old_batch,
        new_batch=new_batch,
        shared_display=shared_display,
    )


def build_broken_link_world() -> World:
    """Old batch containing a broken old link whose number exists in new archive."""
    world = build_default_world(secret="gsb1109-59507-broken-key")
    broken_batch = Batch(
        batch_id="BATCH-OLD-BROKEN-59507",
        home_archive=OLD_ARCHIVE,
        title="旧断链批次",
    )
    broken_batch.add_relation(
        Relation(
            relation_id="REL-BROKEN-01",
            target_wire=item_wire("999"),
            note="旧档没有整数 999；现行档却有文本 999",
        )
    )
    world.current_archive.put(
        Item(archive=CURRENT_ARCHIVE, key="999", title="新 Item 999（同号巧合）")
    )
    world.service.register_batch(broken_batch)
    world.old_batch = broken_batch  # type: ignore[assignment]
    return World(
        signer=world.signer,
        old_archive=world.old_archive,
        current_archive=world.current_archive,
        directory=world.directory,
        service=world.service,
        old_batch=broken_batch,
        new_batch=world.new_batch,
        shared_display=world.shared_display,
    )


def build_merged_world() -> World:
    """World where the directory explicitly merges old 7 with current 007."""
    world = build_default_world(secret="gsb1109-59507-merged-key")
    world.directory.declare_merge(
        migration_number="MIG-0007",
        old_ref=ItemRef(OLD_ARCHIVE, 7),
        current_ref=ItemRef(CURRENT_ARCHIVE, "007"),
        declared_by="名录 v1 · 实物明确合并（旧 7 ≡ 新 007）",
    )
    return world


# ---------------------------------------------------------------------------
# End-to-end narrated scenario + self-check report
# ---------------------------------------------------------------------------


class CheckRecorder:
    def __init__(self) -> None:
        self.checks: list[dict[str, Any]] = []
        self.trace: list[str] = []

    def check(self, name: str, condition: bool, detail: str = "") -> bool:
        self.checks.append(
            {"name": name, "passed": bool(condition), "detail": detail}
        )
        if not condition:
            self.trace.append(f"[FAIL] {name} {detail}")
        return bool(condition)

    def event(self, message: str) -> None:
        self.trace.append(message)

    @property
    def all_passed(self) -> bool:
        return all(check["passed"] for check in self.checks)


def run_scenario() -> dict[str, Any]:
    """Execute the full narrated sequence and return a JSON-serializable report."""
    recorder = CheckRecorder()
    world = build_default_world()
    service = world.service
    old_batch = world.old_batch
    new_batch = world.new_batch

    recorder.event("场景启动：同一份 GraphQL 迁移查询并查旧档与现行档")
    recorder.event(
        f"旧档键类型={world.old_archive.key_type.__name__}（Item:007 -> "
        f"{world.old_archive.decode_token('007')!r}）；"
        f"现行档键类型={world.current_archive.key_type.__name__}（Item:007 -> "
        f"{world.current_archive.decode_token('007')!r}）"
    )

    # --- Step 1: first old-batch page under alias `oldFirst`, page size 1. ---
    first_page = service.page(old_batch, first=1, alias="oldFirst")
    first_nodes = [edge.node for edge in first_page.edges]
    recorder.check(
        "first_page_returns_only_relation_one",
        [node.relation_id for node in first_nodes] == ["REL-OLD-01"],
        str([node.relation_id for node in first_nodes]),
    )
    first_node = first_nodes[0]
    recorder.check(
        "relation_one_routes_to_old_integer_7",
        first_node.route == ROUTE_ORIGINAL
        and first_node.source_archive == OLD_ARCHIVE
        and first_node.key == 7
        and first_node.key_kind == "int"
        and first_node.status == RESOLVED,
        f"route={first_node.route} source={first_node.source_archive} "
        f"key={first_node.key!r}({first_node.key_kind}) status={first_node.status}",
    )
    saved_continuation = first_page.page_info.end_cursor
    recorder.check(
        "first_page_saves_relay_continuation_cursor",
        bool(saved_continuation) and first_page.page_info.has_next_page is True,
        f"endCursor={saved_continuation}",
    )
    signed_manifest = first_page.manifest
    recorder.check(
        "first_page_carries_signed_manifest_of_three_relations",
        signed_manifest is not None
        and signed_manifest.relation_ids
        == ("REL-OLD-01", "REL-OLD-02", "REL-OLD-03")
        and signed_manifest.verify(world.signer),
        str(signed_manifest.relation_ids if signed_manifest else None),
    )
    recorder.event(
        f"先领第一条 REL-OLD-01 -> 旧 7；保存 Relay 继续位置 "
        f"{saved_continuation[:24]}…；已签清单钉住三条原单"
    )

    # --- Alias independence: another alias over the SAME old batch/order. ---
    alias_page_a = service.page(old_batch, first=1, alias="aliasA")
    alias_page_b = service.page(old_batch, first=1, alias="aliasB")
    recorder.check(
        "graphql_alias_does_not_change_original_order_or_cursor",
        alias_page_a.page_info.end_cursor == alias_page_b.page_info.end_cursor
        and [edge.node.relation_id for edge in alias_page_a.edges]
        == [edge.node.relation_id for edge in alias_page_b.edges]
        == ["REL-OLD-01"],
        f"cursorA={alias_page_a.page_info.end_cursor} cursorB={alias_page_b.page_info.end_cursor}",
    )
    recorder.event("换 GraphQL 别名（aliasA/aliasB）仍指向同一原单与同一继续位置")

    # --- Pause old session; fully read the new batch under another alias. ---
    new_views_before_append = service.read_all(new_batch, page_size=1, alias="newBatchAlias")
    recorder.check(
        "new_batch_under_other_alias_reads_two_relations_first",
        [node.relation_id for node in new_views_before_append] == ["REL-NEW-01", "REL-NEW-02"],
        str([node.relation_id for node in new_views_before_append]),
    )
    new_cursor = service.page(new_batch, first=1).page_info.end_cursor
    # Walk to the true end cursor of the new batch (continuation position of its last page).
    new_end_connection = service.page(
        new_batch, after=new_cursor, first=1
    )
    new_batch_continuation = new_end_connection.page_info.end_cursor
    recorder.check(
        "new_batch_reaches_end_after_two_relations",
        new_end_connection.page_info.has_next_page is False
        and [edge.node.relation_id for edge in new_end_connection.edges] == ["REL-NEW-02"],
        f"edges={[e.node.relation_id for e in new_end_connection.edges]} "
        f"hasNext={new_end_connection.page_info.has_next_page}",
    )
    recorder.event(
        "暂停旧批次期间，另一别名下的新批次 BATCH-NEW-59507 按 Relay 分页先读完"
    )

    # --- Current archive appends one relation while the old session is paused. ---
    world.append_current_relation(
        Relation(
            relation_id="REL-NEW-03",
            target_wire=item_wire("008"),
            note="现行档后来补的一条关系",
        )
    )
    new_views_after_append = service.recover_relations(new_batch)
    recorder.check(
        "current_archive_appended_relation_is_visible_on_fresh_read",
        [node.relation_id for node in new_views_after_append]
        == ["REL-NEW-01", "REL-NEW-02", "REL-NEW-03"],
        str([node.relation_id for node in new_views_after_append]),
    )
    recorder.event("现行档后来补了 REL-NEW-03；新批次追加后新鲜读取可见三条")

    # --- Foreign continuation cursor must be rejected as a batch mismatch. ---
    mismatch_detected = False
    mismatch_message = ""
    try:
        service.page(old_batch, after=new_batch_continuation)
    except CursorBatchMismatch as exc:
        mismatch_detected = True
        mismatch_message = str(exc)
    recorder.check(
        "another_batch_continuation_cursor_is_reported_mismatch",
        mismatch_detected
        and "BATCH-NEW-59507" in mismatch_message
        and "BATCH-OLD-59507" in mismatch_message,
        mismatch_message,
    )
    recorder.event(f"拿另一份批次的继续位置回来 -> 不匹配：{mismatch_message}")

    tampered = saved_continuation[:-4] + ("0000" if not saved_continuation.endswith("0000") else "1111")
    tamper_detected = False
    try:
        service.page(old_batch, after=tampered)
    except InvalidCursor:
        tamper_detected = True
    recorder.check("tampered_cursor_is_rejected", tamper_detected)

    # --- Resume the OLD batch with the ORIGINAL saved continuation position. ---
    resumed = service.page(old_batch, after=saved_continuation)
    resumed_nodes = [edge.node for edge in resumed.edges]
    recorder.check(
        "resume_delivers_second_and_third_relations_in_order",
        [node.relation_id for node in resumed_nodes]
        == ["REL-OLD-02", "REL-OLD-03"],
        str([node.relation_id for node in resumed_nodes]),
    )
    second = resumed_nodes[0]
    third = resumed_nodes[1]
    recorder.check(
        "second_relation_uses_cross_archive_signature_to_current_007",
        second.route == ROUTE_CROSS_SIGNED
        and second.signature_valid is True
        and second.source_archive == CURRENT_ARCHIVE
        and second.key == "007"
        and second.key_kind == "str"
        and second.status == RESOLVED
        and second.display_id == "DISP-007",
        f"route={second.route} sig={second.signature_valid} source={second.source_archive} "
        f"key={second.key!r}({second.key_kind}) node={second.migration_number}",
    )
    recorder.check(
        "third_relation_returns_to_old_integer_7_and_is_not_skipped",
        third.route == ROUTE_ORIGINAL
        and third.source_archive == OLD_ARCHIVE
        and third.key == 7
        and third.key_kind == "int"
        and third.status == RESOLVED
        and third.relation_id == "REL-OLD-03",
        f"route={third.route} source={third.source_archive} key={third.key!r} "
        f"node={third.migration_number}",
    )
    recorder.check(
        "resume_page_info_reaches_end_after_third",
        resumed.page_info.has_next_page is False
        and resumed.page_info.end_cursor is not None,
        f"hasNext={resumed.page_info.has_next_page}",
    )
    recorder.event(
        "拿原继续位置回来，沿第一次领的已签清单交第二、第三条；"
        "首尾同指旧 7，第三条未被略掉"
    )

    # --- Full recovery: all three original relations come back in order. ---
    recovered = service.recover_relations(old_batch)
    recorder.check(
        "all_three_original_relations_recoverable_in_original_order",
        [node.relation_id for node in recovered]
        == ["REL-OLD-01", "REL-OLD-02", "REL-OLD-03"]
        and [node.position for node in recovered] == [0, 1, 2],
        str([(node.relation_id, node.position) for node in recovered]),
    )

    # --- Migration ledger: one node per old physical object; no auto-merge. ---
    old_seven_node = world.directory.node_for_ref(ItemRef(OLD_ARCHIVE, 7))
    current_zero_zero_seven_node = world.directory.node_for_ref(
        ItemRef(CURRENT_ARCHIVE, "007")
    )
    recorder.check(
        "same_old_physical_object_records_only_one_migration_node",
        old_seven_node is not None
        and old_seven_node.migration_number == "MIG-OLD-7"
        and len(old_seven_node.members) == 1
        and world.directory.record_physical_item(ItemRef(OLD_ARCHIVE, 7)).migration_number
        == "MIG-OLD-7",
        f"old7 node={old_seven_node.migration_number if old_seven_node else None} "
        f"members={old_seven_node.members if old_seven_node else None}",
    )
    recorder.check(
        "unmerged_same_token_items_get_distinct_migration_numbers",
        current_zero_zero_seven_node is not None
        and current_zero_zero_seven_node.migration_number == "MIG-CURRENT-007"
        and old_seven_node is not None
        and current_zero_zero_seven_node.migration_number != old_seven_node.migration_number,
        f"old7={old_seven_node.migration_number if old_seven_node else None} "
        f"current007={current_zero_zero_seven_node.migration_number if current_zero_zero_seven_node else None}",
    )
    recorder.check(
        "shared_display_object_is_used_by_both_archives",
        world.old_archive.get(7).display is world.current_archive.get("007").display
        and recovered[0].display_id == recovered[1].display_id == "DISP-007",
        "same DisplayObject instance shared",
    )

    # --- Broken-link rule on a dedicated world. ---
    broken_world = build_broken_link_world()
    broken_views = broken_world.service.recover_relations(broken_world.old_batch)
    broken_view = broken_views[0]
    broken_ledger_after = {node.migration_number for node in broken_world.directory.all_nodes()}
    recorder.check(
        "old_broken_link_with_new_same_number_stays_pending",
        broken_view.found is False
        and broken_view.status == PENDING_VERIFICATION
        and broken_view.migration_number is None
        and broken_view.same_token_present_in_other_archive is True
        and "MIG-OLD-999" not in broken_ledger_after,
        f"status={broken_view.status} key={broken_view.key!r} "
        f"otherSame={broken_view.same_token_present_in_other_archive} "
        f"reasons={broken_view.reasons}",
    )

    # --- Explicit registry merge is the only way to share a migration number. ---
    merged_world = build_merged_world()
    merged_views = merged_world.service.recover_relations(merged_world.old_batch)
    merged_old = merged_world.directory.node_for_ref(ItemRef(OLD_ARCHIVE, 7))
    merged_new = merged_world.directory.node_for_ref(ItemRef(CURRENT_ARCHIVE, "007"))
    recorder.check(
        "explicit_directory_merge_shares_one_migration_number",
        merged_old is not None
        and merged_new is not None
        and merged_old.migration_number == merged_new.migration_number == "MIG-0007"
        and len(merged_old.members) == 2
        and {node.migration_number for node in merged_views if node.migration_number}
        <= {"MIG-0001", "MIG-0007"},
        f"old={merged_old.migration_number if merged_old else None} "
        f"new={merged_new.migration_number if merged_new else None}",
    )
    recorder.check(
        "merged_world_still_recovers_all_three_relations",
        [node.relation_id for node in merged_views]
        == ["REL-OLD-01", "REL-OLD-02", "REL-OLD-03"],
        str([node.relation_id for node in merged_views]),
    )

    graphql_checks: list[dict[str, Any]] = []

    def graphql_check(name: str, condition: bool, detail: str = "") -> None:
        graphql_checks.append(
            {"name": name, "passed": bool(condition), "detail": detail}
        )

    graphql_section: dict[str, Any]
    if graphql_available():
        try:
            graphql_section = graphql_alias_demo(world)
            graphql_check(
                "graphql_adapter_alias_queries_succeed",
                bool(graphql_section.get("aliasSameOrder")),
                json.dumps(graphql_section.get("alias", {}), ensure_ascii=False)[:400],
            )
            graphql_check(
                "graphql_adapter_reports_cursor_mismatch",
                bool(graphql_section.get("mismatchReported")),
                json.dumps(graphql_section.get("mismatch", {}), ensure_ascii=False)[:400],
            )
            graphql_check(
                "graphql_adapter_resumes_second_and_third",
                graphql_section.get("resumeIds") == ["REL-OLD-02", "REL-OLD-03"]
                and not graphql_section.get("resumeErrors"),
                json.dumps(
                    {"resumeIds": graphql_section.get("resumeIds"),
                     "resumeErrors": graphql_section.get("resumeErrors")},
                    ensure_ascii=False,
                )[:400],
            )
        except Exception as exc:  # optional dependency path; never fails core report
            graphql_section = {"available": True, "error": repr(exc)}
            graphql_check("graphql_adapter_runs", False, repr(exc))
    else:
        graphql_section = {"available": False, "reason": "graphql-core not installed"}
        recorder.event("graphql-core 未安装：核心 Relay 语义由纯 Python 引擎承载（可选适配器已就绪）")

    report = {
        "task": "GSB1109-PERSONAL-59507",
        "spec": (
            "同一份 GraphQL 迁移查询并排查旧档/现行档；按每条关系确认来源；"
            "普通子关系沿原档，跨档签字才改指定档；旧断链同号仍待核；"
            "仅名录明确合并共用迁移编号；旧批次原单三条 Relay 分页，"
            "首条领走保存续位，暂停期间另一别名新批次读完且现行档补关系，"
            "带原续位回来交第二三条且不略第三条；别名不改原单，"
            "他批续位报不匹配；同一旧实物只记一个迁移节点但三条关系可找回。"
        ),
        "allPassed": recorder.all_passed,
        "checks": recorder.checks,
        "graphqlChecks": graphql_checks,
        "trace": recorder.trace,
        "world": {
            "oldArchive": {
                "id": world.old_archive.archive_id,
                "keyType": world.old_archive.key_type.__name__,
                "items": [item.to_dict() for item in world.old_archive.items.values()],
            },
            "currentArchive": {
                "id": world.current_archive.archive_id,
                "keyType": world.current_archive.key_type.__name__,
                "items": [item.to_dict() for item in world.current_archive.items.values()],
            },
            "directory": world.directory.to_dict(),
            "oldBatch": old_batch.to_dict(),
            "newBatch": new_batch.to_dict(),
        },
        "headlineRecoveredRelations": [node.to_dict() for node in recovered],
        "migrationNodesAfterScenario": [
            node.to_dict() for node in world.directory.all_nodes()
        ],
        "mismatchExample": {"error": mismatch_message},
        "graphql": graphql_section,
    }
    return report


def main() -> int:
    report = run_scenario()
    report_text = json.dumps(report, ensure_ascii=False, indent=2)
    script_dir = Path(__file__).resolve().parent
    for report_name in ("scenario_report.json", "result.json"):
        try:
            (script_dir / report_name).write_text(report_text + "\n", encoding="utf-8")
        except OSError:
            pass
    print("=" * 78)
    print("GSB1109-PERSONAL-59507 · 跨档 GraphQL 迁移查询 / Relay 原单分页")
    print("=" * 78)
    for line in report["trace"]:
        print(line)
    print("-" * 78)
    for check in report["checks"]:
        marker = "PASS" if check["passed"] else "FAIL"
        print(f"[{marker}] {check['name']}")
        if not check["passed"] and check["detail"]:
            print(f"        {check['detail']}")
    for check in report.get("graphqlChecks", []):
        marker = "PASS-GQL" if check["passed"] else "FAIL-GQL"
        print(f"[{marker}] {check['name']}")
        if not check["passed"] and check["detail"]:
            print(f"        {check['detail']}")
    print("-" * 78)
    print("JSON_REPORT_BEGIN")
    print(report_text)
    print("JSON_REPORT_END")
    print(f"RESULT: {'ALL CHECKS PASSED' if report['allPassed'] else 'CHECKS FAILED'}")
    return 0 if report["allPassed"] else 1


# ---------------------------------------------------------------------------
# Optional real GraphQL adapter (apischema + graphql-core), lazy imports only
# ---------------------------------------------------------------------------


def graphql_available() -> bool:
    try:
        import graphql  # noqa: F401
        from apischema.graphql import graphql_schema  # noqa: F401
    except Exception:
        return False
    return True


def build_graphql_schema(world: Optional[World] = None):
    """Build an apischema GraphQL schema exposing ``migrationBatch``."""
    try:
        from dataclasses import dataclass as _dataclass

        from apischema.graphql import graphql_schema, relay
        import graphql  # noqa: F401
    except ImportError as exc:
        raise GraphQLUnavailable(
            "GraphQL adapter requires graphql-core and apischema.graphql"
        ) from exc

    world = world or build_default_world()
    service = world.service
    batches = {world.old_batch.batch_id: world.old_batch, world.new_batch.batch_id: world.new_batch}

    @_dataclass
    class RelationNode:
        relation_id: str
        position: int
        target_wire: str
        route: str
        source_archive: str
        key_text: str
        key_kind: str
        status: str
        migration_number: Optional[str]
        display_id: Optional[str]
        cross_signed: bool

    RelationConnection = relay.Connection[
        RelationNode, str, relay.Edge[RelationNode, str]
    ]

    def migration_batch(
        batch_id: str,
        first: Optional[int] = None,
        after: Optional[str] = None,
    ) -> RelationConnection:
        batch = batches.get(batch_id)
        if batch is None:
            raise MigrationError(f"unknown batch: {batch_id}")
        connection = service.page(batch, first=first, after=after)

        def to_node(view: ResolvedRelation) -> RelationNode:
            return RelationNode(
                relation_id=view.relation_id,
                position=view.position,
                target_wire=view.target_wire,
                route=view.route,
                source_archive=view.source_archive,
                key_text=str(view.key) if view.key is not None else "",
                key_kind=view.key_kind,
                status=view.status,
                migration_number=view.migration_number,
                display_id=view.display_id,
                cross_signed=view.route == ROUTE_CROSS_SIGNED,
            )

        edges = [
            relay.Edge(node=to_node(edge.node), cursor=edge.cursor)
            for edge in connection.edges
        ]
        page_info = relay.PageInfo(
            has_previous_page=connection.page_info.has_previous_page,
            has_next_page=connection.page_info.has_next_page,
            start_cursor=connection.page_info.start_cursor,
            end_cursor=connection.page_info.end_cursor,
        )
        return RelationConnection(edges, page_info)

    return graphql_schema(query=[migration_batch])


def execute_graphql(
    document: str,
    variables: Optional[dict[str, Any]] = None,
    schema: Any = None,
    world: Optional[World] = None,
) -> Any:
    """Execute a GraphQL document against the migration schema."""
    from graphql import graphql_sync

    if schema is None:
        schema = build_graphql_schema(world=world)
    return graphql_sync(schema, document, variable_values=variables)


def graphql_alias_demo(world: World) -> dict[str, Any]:
    """Run the alias-equivalence and cursor-mismatch checks over real GraphQL."""
    schema = build_graphql_schema(world=world)
    alias_document = """
    query AliasEquivalence {
      oldFirst: migrationBatch(batchId: "BATCH-OLD-59507", first: 1) {
        pageInfo { endCursor hasNextPage }
        edges { cursor node { relationId position sourceArchive keyText keyKind route status migrationNumber } }
      }
      oldAgain: migrationBatch(batchId: "BATCH-OLD-59507", first: 1) {
        pageInfo { endCursor hasNextPage }
        edges { cursor node { relationId position sourceArchive keyText keyKind route status migrationNumber } }
      }
    }
    """
    alias_result = execute_graphql(alias_document, schema=schema)
    alias_data = alias_result.data or {}
    first = alias_data.get("oldFirst") or {}
    again = alias_data.get("oldAgain") or {}
    alias_same_order = (
        not alias_result.errors
        and first.get("pageInfo", {}).get("endCursor")
        == again.get("pageInfo", {}).get("endCursor")
        and [edge["node"]["relationId"] for edge in first.get("edges", [])]
        == ["REL-OLD-01"]
        and [edge["node"]["relationId"] for edge in again.get("edges", [])]
        == ["REL-OLD-01"]
    )

    new_first = execute_graphql(
        """
        query NewFirst {
          migrationBatch(batchId: "BATCH-NEW-59507", first: 1) {
            pageInfo { endCursor hasNextPage }
            edges { cursor node { relationId } }
          }
        }
        """,
        schema=schema,
    )
    new_end_cursor = (
        (new_first.data or {}).get("migrationBatch", {}).get("pageInfo", {}).get("endCursor")
    )
    new_second = execute_graphql(
        """
        query NewSecond($after: String) {
          migrationBatch(batchId: "BATCH-NEW-59507", first: 1, after: $after) {
            pageInfo { endCursor hasNextPage }
            edges { cursor node { relationId } }
          }
        }
        """,
        variables={"after": new_end_cursor},
        schema=schema,
    )
    foreign_cursor = (
        (new_second.data or {}).get("migrationBatch", {}).get("pageInfo", {}).get("endCursor")
    )

    mismatch_result = execute_graphql(
        """
        query ResumeOldWithForeignCursor($after: String) {
          migrationBatch(batchId: "BATCH-OLD-59507", after: $after) {
            edges { node { relationId } }
          }
        }
        """,
        variables={"after": foreign_cursor},
        schema=schema,
    )
    mismatch_reported = bool(mismatch_result.errors) and any(
        "mismatch" in str(error).lower() or "BATCH-NEW-59507" in str(error)
        for error in mismatch_result.errors
    )

    resume_document = """
    query ResumeOld($after: String) {
      migrationBatch(batchId: "BATCH-OLD-59507", after: $after) {
        pageInfo { hasNextPage }
        edges { node { relationId position route sourceArchive keyText keyKind status migrationNumber } }
      }
    }
    """
    old_first = execute_graphql(
        """
        query OldFirst {
          migrationBatch(batchId: "BATCH-OLD-59507", first: 1) {
            pageInfo { endCursor }
          }
        }
        """,
        schema=schema,
    )
    old_cursor = (old_first.data or {}).get("migrationBatch", {}).get("pageInfo", {}).get("endCursor")
    resume_result = execute_graphql(
        resume_document, variables={"after": old_cursor}, schema=schema
    )
    resume_ids = [
        edge["node"]["relationId"]
        for edge in ((resume_result.data or {}).get("migrationBatch") or {}).get("edges", [])
    ]

    return {
        "available": True,
        "aliasSameOrder": alias_same_order,
        "aliasErrors": [str(error) for error in (alias_result.errors or [])],
        "alias": alias_data,
        "mismatchReported": mismatch_reported,
        "mismatch": {
            "errors": [str(error) for error in (mismatch_result.errors or [])],
        },
        "resumeIds": resume_ids,
        "resumeErrors": [str(error) for error in (resume_result.errors or [])],
    }


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
