"""Proof-backed compression of redundant bookmarks.

The archive wants the smallest possible read list, but bookmark strings are
opaque tokens owned by a database.  Two bookmarks may only be collapsed into a
single representative when the *issuing database* provides a fact proving that
the two bookmarks mutually contain each other (i.e. they denote the same
causal state, so either one is sufficient).

Lexicographic sorting of raw bookmark strings is never used to decide
equivalence or to pick the representative.  When a proven equivalence class
has no database-designated canonical token, the representative is chosen from
commit-evidence order (the token issued by the later committed attempt); the
caller may also supply an explicit evidence ranking.
"""

from __future__ import annotations

from dataclasses import dataclass

from .model import CompactionRecord, DbBookmark

MUTUAL_CONTAINMENT = "mutual_containment"
ONE_WAY_CONTAINMENT = "contains"


@dataclass(frozen=True)
class ContainmentProof:
    """A database-issued fact relating two bookmarks of one database.

    Only ``kind == MUTUAL_CONTAINMENT`` proofs authorize compression.  A
    one-directional ``contains`` fact (newer state includes older state) does
    *not* make the two tokens interchangeable for a minimal read list: a task
    explicitly pinned to the older token must keep it until the flow moves it.
    """

    proof_id: str
    database: str
    left_token: str
    right_token: str
    issuer: str
    kind: str = MUTUAL_CONTAINMENT
    canonical_token: str | None = None
    issued_at: str | None = None

    def involves(self, bookmark: DbBookmark) -> bool:
        return bookmark.database == self.database and bookmark.token in (
            self.left_token,
            self.right_token,
        )

    def other(self, token: str) -> str:
        if token == self.left_token:
            return self.right_token
        if token == self.right_token:
            return self.left_token
        raise KeyError(token)

    def to_dict(self) -> dict:
        return {
            "proof_id": self.proof_id,
            "database": self.database,
            "left_token": self.left_token,
            "right_token": self.right_token,
            "issuer": self.issuer,
            "kind": self.kind,
            "canonical_token": self.canonical_token,
            "issued_at": self.issued_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> ContainmentProof:
        return cls(
            proof_id=data["proof_id"],
            database=data["database"],
            left_token=data["left_token"],
            right_token=data["right_token"],
            issuer=data["issuer"],
            kind=data.get("kind", MUTUAL_CONTAINMENT),
            canonical_token=data.get("canonical_token"),
            issued_at=data.get("issued_at"),
        )


class ProofRegistry:
    """Holds containment facts issued by database doubles / real servers."""

    def __init__(self) -> None:
        self._proofs: list[ContainmentProof] = []

    def add(self, proof: ContainmentProof) -> ContainmentProof:
        if proof.kind != MUTUAL_CONTAINMENT:
            # One-way facts are recorded for audit but never authorize merge.
            self._proofs.append(proof)
            return proof
        if proof.left_token == proof.right_token:
            raise ValueError(
                "a containment proof must relate two distinct tokens"
            )
        for existing in self._proofs:
            if (
                existing.kind == MUTUAL_CONTAINMENT
                and existing.database == proof.database
                and {existing.left_token, existing.right_token}
                == {proof.left_token, proof.right_token}
            ):
                return existing
        self._proofs.append(proof)
        return proof

    def proofs_for(self, database: str) -> tuple[ContainmentProof, ...]:
        return tuple(p for p in self._proofs if p.database == database)

    def mutual_proofs(
        self, database: str | None = None
    ) -> tuple[ContainmentProof, ...]:
        return tuple(
            p
            for p in self._proofs
            if p.kind == MUTUAL_CONTAINMENT
            and (database is None or p.database == database)
        )

    def __len__(self) -> int:
        return len(self._proofs)

    def to_list(self) -> list[dict]:
        return [p.to_dict() for p in self._proofs]

    @classmethod
    def from_list(cls, data: list[dict]) -> ProofRegistry:
        registry = cls()
        for item in data:
            registry.add(ContainmentProof.from_dict(item))
        return registry


class _UnionFind:
    def __init__(self, members: tuple[DbBookmark, ...]) -> None:
        self._parent: dict[DbBookmark, DbBookmark] = {m: m for m in members}
        self._rank: dict[DbBookmark, int] = {m: 0 for m in members}

    def find(self, member: DbBookmark) -> DbBookmark:
        root = member
        while self._parent[root] is not root:
            root = self._parent[root]
        while self._parent[member] is not member:
            nxt = self._parent[member]
            self._parent[member] = root
            member = nxt
        return root

    def union(self, a: DbBookmark, b: DbBookmark) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if self._rank[ra] < self._rank[rb]:
            ra, rb = rb, ra
        self._parent[rb] = ra
        if self._rank[ra] == self._rank[rb]:
            self._rank[ra] += 1


def _choose_representative(
    members: list[DbBookmark],
    proofs: list[ContainmentProof],
    evidence_rank: dict[str, int],
) -> tuple[DbBookmark, str]:
    """Pick the surviving token without opaque-string sorting.

    Preference order:

    1. A canonical token designated by a database-issued mutual proof.
    2. The member with the highest commit-evidence rank (later real commit).
    3. First member in the caller's evidence/declaration order.
    """

    canonical: set[str] = {
        proof.canonical_token
        for proof in proofs
        if proof.canonical_token is not None
    }
    for member in members:
        if member.token in canonical:
            return member, "database_proof_canonical"

    ranked = [m for m in members if m.token in evidence_rank]
    if ranked:
        best = max(ranked, key=lambda m: evidence_rank[m.token])
        return best, "commit_evidence_order"

    return members[0], "declaration_order"


def compact_bookmarks(
    bookmarks: list[DbBookmark] | tuple[DbBookmark, ...],
    proofs: ProofRegistry | tuple[ContainmentProof, ...] | None = None,
    *,
    evidence_rank: dict[str, int] | None = None,
) -> tuple[tuple[DbBookmark, ...], tuple[CompactionRecord, ...]]:
    """Compress proven-equivalent bookmarks.

    Returns the surviving bookmarks (in input order with duplicates removed)
    and audit records for every merge performed.  Bookmarks from different
    databases are never merged; pairs without a mutual-containment proof are
    left untouched.
    """

    evidence_rank = evidence_rank or {}
    if proofs is None:
        proof_list: tuple[ContainmentProof, ...] = ()
    elif isinstance(proofs, ProofRegistry):
        proof_list = proofs.mutual_proofs()
    else:
        proof_list = tuple(p for p in proofs if p.kind == MUTUAL_CONTAINMENT)

    # De-duplicate exact (database, token) pairs while preserving order.
    unique: list[DbBookmark] = []
    seen: set[DbBookmark] = set()
    for bookmark in bookmarks:
        if bookmark not in seen:
            seen.add(bookmark)
            unique.append(bookmark)

    mergeable = [
        proof
        for proof in proof_list
        if any(
            b.database == proof.database and b.token == proof.left_token
            for b in unique
        )
        and any(
            b.database == proof.database and b.token == proof.right_token
            for b in unique
        )
    ]
    if not mergeable:
        return tuple(unique), ()

    uf = _UnionFind(tuple(unique))
    proofs_by_pair: dict[frozenset[str], list[ContainmentProof]] = {}
    for proof in mergeable:
        left = DbBookmark(proof.database, proof.left_token)
        right = DbBookmark(proof.database, proof.right_token)
        uf.union(left, right)
        key = frozenset((proof.left_token, proof.right_token))
        proofs_by_pair.setdefault(key, []).append(proof)

    classes: dict[DbBookmark, list[DbBookmark]] = {}
    for bookmark in unique:
        classes.setdefault(uf.find(bookmark), []).append(bookmark)

    survivors: list[DbBookmark] = []
    records: list[CompactionRecord] = []
    merged_away: set[DbBookmark] = set()

    for members in classes.values():
        if len(members) == 1:
            survivors.append(members[0])
            continue
        class_proofs = [
            proof
            for pair_proofs in proofs_by_pair.values()
            for proof in pair_proofs
            if proof.database == members[0].database
            and any(m.token == proof.left_token for m in members)
            and any(m.token == proof.right_token for m in members)
        ]
        representative, source = _choose_representative(
            members, class_proofs, evidence_rank
        )
        survivors.append(representative)
        for member in members:
            if member is not representative:
                merged_away.add(member)
        for proof in class_proofs:
            merged_tokens = tuple(
                token
                for token in (proof.left_token, proof.right_token)
                if token != representative.token
            ) + (representative.token,)
            records.append(
                CompactionRecord(
                    proof_id=proof.proof_id,
                    database=proof.database,
                    merged_tokens=tuple(dict.fromkeys(merged_tokens)),
                    representative=representative.token,
                    canonical_source=source,
                )
            )

    # Preserve the original ordering of the surviving tokens.
    ordered_survivors = tuple(b for b in unique if b not in merged_away)
    return ordered_survivors, tuple(records)
