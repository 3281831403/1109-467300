"""Read-only impact query for company-type lexicon (types.yml) changes.

Given a snapshot of the historical customer directory - organisation aliases
("drafts" of each original name) with the fingerprints stored under the old
lexicon, their language, and the alias pairs already signed as the same
organisation - plus the old and the fixed lexicon, this tool reports:

* which pending candidate relations would be ADDED by the lexicon fix,
* which would be INVALIDATED (with the fingerprint moves that explain why),
* which are KEPT, with the original name fields still supporting each one.

Principles:

* Read-only: the directory snapshot is only read, never written, and signed
  entity IDs are never overwritten. Same-fingerprint aliases of different
  entities remain pending review candidates.
* Selective: only aliases whose cleaned text hits a token changed by the
  lexicon page are re-fingerprinted; the rest of the partition keeps its
  stored fingerprint.
* Verified: hitting a changed word is not proof of impact - an alias whose
  fingerprint comes out identical (e.g. the word sits inside dropped
  brackets) is reported as hit-but-unchanged and its support for other
  relations is left intact.
* Signed same-organisation aliases are listed as confirmed and are never
  revoked by the recompute, even if their fingerprints drift apart.

Lexicon files use the types.yml format, with one extension: an empty
``main:`` marks a strip entry whose forms are deleted from names (the
behaviour of the old, broken lexicon that dropped company forms).

Usage:

    python tools/impact_query.py directory.yml \
        --lexicon-old lexicon_old.yml --lexicon-new lexicon_new.yml [--json]
"""

import argparse
import json
import logging
import re
import sys
from dataclasses import asdict, dataclass, field
from itertools import combinations
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml
from normality import WS, stringify

from fingerprints.cleanup import (
    clean_brackets,
    clean_entity_prefix,
    clean_name_ascii,
)
from fingerprints.types.replacer import Replacer

log = logging.getLogger(__name__)

STRIP = ""  # canonical target for forms the old lexicon deleted from names


@dataclass
class Alias:
    id: str
    entity: str
    name: str
    language: str
    note: str
    fingerprint: Optional[str]  # stored, computed under the old lexicon


@dataclass
class Directory:
    entities: Dict[str, str]  # entity id -> label
    aliases: List[Alias]
    confirmed: List[Tuple[str, str]]  # signed same-organisation alias pairs


@dataclass
class AliasImpact:
    alias: Alias
    old_fp: Optional[str] = None  # recomputed under the old lexicon
    new_fp: Optional[str] = None  # recomputed under the fixed lexicon
    rescanned: bool = False
    affected: bool = False

    @property
    def effective_fp(self) -> Optional[str]:
        """Fingerprint to group on under the fixed lexicon."""
        if self.rescanned:
            return self.new_fp
        return self.alias.fingerprint


@dataclass
class Relation:
    left: str  # entity id
    right: str  # entity id
    fingerprint: str
    status: str  # "added" | "invalidated" | "kept"
    support: Dict[str, List[str]] = field(default_factory=dict)
    reasons: List[str] = field(default_factory=list)


@dataclass
class ConfirmedPair:
    left: str  # alias id
    right: str  # alias id
    entity: str
    names: List[str]
    languages: List[str]
    preserved: bool = True
    note: str = ""


@dataclass
class ImpactReport:
    changed_tokens: Dict[str, Tuple[str, str]]
    total_aliases: int
    rescanned: List[str]
    affected: List[str]
    hit_unchanged: List[str]
    skipped: List[str]
    drift_warnings: List[str]
    added: List[Relation]
    invalidated: List[Relation]
    kept: List[Relation]
    confirmed: List[ConfirmedPair]
    impacts: List[AliasImpact]


def load_lexicon(path: Path) -> Dict[str, str]:
    """Load a types.yml-style lexicon as normalized form -> canonical main.

    An empty ``main:`` denotes a strip entry: the form is deleted from
    names entirely (the old lexicon's behaviour for dropped company forms).
    """
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    replacements: Dict[str, str] = {}
    for entry in data.get("types", []):
        main = entry.get("main")
        main_norm = clean_name_ascii(main) if main else None
        for form in entry.get("forms", []):
            form_norm = clean_name_ascii(form)
            if form_norm is None:
                continue
            if main_norm is None:
                replacements[form_norm] = STRIP
            elif form_norm != main_norm:
                replacements[form_norm] = main_norm
    return replacements


def diff_lexicons(
    old: Dict[str, str], new: Dict[str, str]
) -> Dict[str, Tuple[str, str]]:
    """Effective token-mapping changes between two lexicons.

    A token absent from a lexicon maps to itself, so deleted forms show up
    as ``(old_main, token)`` and added forms as ``(token, new_main)``.
    """
    changed: Dict[str, Tuple[str, str]] = {}
    for token in set(old) | set(new):
        old_main = old.get(token, token)
        new_main = new.get(token, token)
        if old_main != new_main:
            changed[token] = (old_main, new_main)
    return changed


def fingerprint_with(text: str, replacer) -> Optional[str]:
    """fingerprints.fingerprint() with a caller-supplied type replacer."""
    text = stringify(text)
    if text is None:
        return None
    text = text.lower()
    text = clean_entity_prefix(text)
    text = clean_brackets(text)
    text = clean_name_ascii(text)
    if text is None:
        return None
    text = replacer(text)
    parts = [p for p in text.split(WS) if len(p)]
    text = WS.join(sorted(set(parts)))
    if not len(text):
        return None
    return text


def make_replacer(replacements: Dict[str, str]):
    if not replacements:
        return lambda text: text
    return Replacer(replacements)


def token_matcher(tokens) -> Optional[re.Pattern]:
    forms = sorted(tokens, key=lambda token: -1 * len(token))
    if not forms:
        return None
    regex = "\\b(%s)\\b" % "|".join(re.escape(form) for form in forms)
    return re.compile(regex, re.U)


def load_directory(path: Path) -> Directory:
    with open(path, "r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    entities = {e["id"]: e.get("label", e["id"]) for e in data.get("entities", [])}
    aliases = [
        Alias(
            id=a["id"],
            entity=a["entity"],
            name=a["name"],
            language=a.get("language", ""),
            note=a.get("note", ""),
            fingerprint=a.get("fingerprint"),
        )
        for a in data.get("aliases", [])
    ]
    confirmed = [tuple(pair) for pair in data.get("confirmed", [])]
    return Directory(entities, aliases, confirmed)


def _relations(groups: Dict[str, List[AliasImpact]]) -> Dict[Tuple, Relation]:
    """Pending candidate relations: entity pairs sharing a fingerprint."""
    relations: Dict[Tuple, Relation] = {}
    for fp, members in groups.items():
        entities = sorted({m.alias.entity for m in members})
        if len(entities) < 2:
            continue
        for left, right in combinations(entities, 2):
            support = {
                entity: sorted(
                    m.alias.name for m in members if m.alias.entity == entity
                )
                for entity in (left, right)
            }
            relations[(left, right, fp)] = Relation(
                left=left, right=right, fingerprint=fp, status="", support=support
            )
    return relations


def run_impact(
    directory: Directory, old: Dict[str, str], new: Dict[str, str]
) -> ImpactReport:
    changed = diff_lexicons(old, new)
    matcher = token_matcher(changed.keys())
    old_replacer = make_replacer(old)
    new_replacer = make_replacer(new)

    # Selective rescan: only aliases whose cleaned text hits a changed
    # token are re-fingerprinted, never the whole partition.
    impacts: List[AliasImpact] = []
    drift_warnings: List[str] = []
    for alias in directory.aliases:
        impact = AliasImpact(alias=alias)
        cleaned = clean_name_ascii(alias.name)
        if matcher is not None and cleaned is not None and matcher.search(cleaned):
            impact.rescanned = True
            impact.old_fp = fingerprint_with(alias.name, old_replacer)
            impact.new_fp = fingerprint_with(alias.name, new_replacer)
            # A token hit is not proof of impact: verify the fingerprint.
            impact.affected = impact.old_fp != impact.new_fp
            if alias.fingerprint != impact.old_fp:
                drift_warnings.append(
                    "alias %s stored fingerprint %r differs from old-lexicon "
                    "recompute %r" % (alias.id, alias.fingerprint, impact.old_fp)
                )
        impacts.append(impact)

    def group_by(key) -> Dict[str, List[AliasImpact]]:
        groups: Dict[str, List[AliasImpact]] = {}
        for impact in impacts:
            fp = key(impact)
            if fp is not None:
                groups.setdefault(fp, []).append(impact)
        return groups

    old_groups = group_by(lambda i: i.alias.fingerprint)
    new_groups = group_by(lambda i: i.effective_fp)
    old_relations = _relations(old_groups)
    new_relations = _relations(new_groups)

    added: List[Relation] = []
    invalidated: List[Relation] = []
    kept: List[Relation] = []
    for key, relation in sorted(new_relations.items()):
        if key in old_relations:
            relation.status = "kept"
            kept.append(relation)
        else:
            relation.status = "added"
            added.append(relation)
    for key, relation in sorted(old_relations.items()):
        if key not in new_relations:
            relation.status = "invalidated"
            left, right, fp = key
            for impact in old_groups[fp]:
                if impact.alias.entity not in (left, right):
                    continue
                if impact.effective_fp != fp:
                    relation.reasons.append(
                        "alias %s fingerprint %r -> %r"
                        % (impact.alias.id, fp, impact.effective_fp)
                    )
            invalidated.append(relation)

    by_id = {a.id: a for a in directory.aliases}
    confirmed: List[ConfirmedPair] = []
    for left_id, right_id in directory.confirmed:
        left, right = by_id[left_id], by_id[right_id]
        moved = [
            i.alias.id
            for i in impacts
            if i.affected and i.alias.id in (left_id, right_id)
        ]
        note = "signed same-organisation drafts; not revoked by recompute"
        if moved:
            note += "; fingerprint of %s moved, confirmation retained" % ", ".join(
                moved
            )
        confirmed.append(
            ConfirmedPair(
                left=left_id,
                right=right_id,
                entity=left.entity,
                names=[left.name, right.name],
                languages=[left.language, right.language],
                preserved=True,
                note=note,
            )
        )

    return ImpactReport(
        changed_tokens=changed,
        total_aliases=len(impacts),
        rescanned=[i.alias.id for i in impacts if i.rescanned],
        affected=[i.alias.id for i in impacts if i.affected],
        hit_unchanged=[
            i.alias.id for i in impacts if i.rescanned and not i.affected
        ],
        skipped=[i.alias.id for i in impacts if not i.rescanned],
        drift_warnings=drift_warnings,
        added=added,
        invalidated=invalidated,
        kept=kept,
        confirmed=confirmed,
        impacts=impacts,
    )


def render_text(report: ImpactReport, directory: Directory) -> str:
    lines: List[str] = []
    lines.append("LEXICON DIFF (effective token mapping, old -> new)")
    for token, (old_main, new_main) in sorted(report.changed_tokens.items()):
        old_show = old_main if old_main != STRIP else "<strip>"
        new_show = new_main if new_main != STRIP else "<strip>"
        lines.append("  %s: %s -> %s" % (token, old_show, new_show))
    lines.append("")

    lines.append(
        "SCAN (selective: only aliases hitting a changed token are "
        "re-fingerprinted)"
    )
    lines.append(
        "  %d aliases total, %d rescanned (%d affected, %d hit-but-unchanged), "
        "%d skipped"
        % (
            report.total_aliases,
            len(report.rescanned),
            len(report.affected),
            len(report.hit_unchanged),
            len(report.skipped),
        )
    )
    lines.append("  rescanned: %s" % ", ".join(report.rescanned) or "  rescanned: -")
    for warning in report.drift_warnings:
        lines.append("  WARNING: %s" % warning)
    lines.append("")

    lines.append("ENTITIES (drafts of each original name, with language)")
    confirmed_by_entity: Dict[str, List[str]] = {}
    for pair in report.confirmed:
        confirmed_by_entity.setdefault(pair.entity, []).extend(
            [pair.left, pair.right]
        )
    impacts_by_entity: Dict[str, List[AliasImpact]] = {}
    for impact in report.impacts:
        impacts_by_entity.setdefault(impact.alias.entity, []).append(impact)
    for entity, label in directory.entities.items():
        lines.append("  %s (%s)" % (entity, label))
        for impact in impacts_by_entity.get(entity, []):
            alias = impact.alias
            note = " — %s" % alias.note if alias.note else ""
            lines.append(
                '    %s [%s] "%s"%s' % (alias.id, alias.language, alias.name, note)
            )
            if impact.rescanned:
                marker = "CHANGED" if impact.affected else "unchanged"
                lines.append(
                    "        fingerprint: %s -> %s (%s)"
                    % (impact.old_fp, impact.new_fp, marker)
                )
            else:
                lines.append(
                    "        fingerprint: %s (stored, not rescanned)"
                    % alias.fingerprint
                )
        signed = confirmed_by_entity.get(entity)
        if signed:
            lines.append(
                "    confirmed same-organisation drafts: %s (signed)"
                % ", ".join(sorted(set(signed)))
            )
    lines.append("")

    lines.append(
        "PENDING CANDIDATE RELATIONS (signed entity IDs are never overwritten)"
    )

    def render_relation(relation: Relation) -> None:
        lines.append(
            "  %s %s <-> %s @ %r"
            % (
                relation.status.upper(),
                relation.left,
                relation.right,
                relation.fingerprint,
            )
        )
        for reason in relation.reasons:
            lines.append("    reason: %s" % reason)
        verb = "was supported by" if relation.status == "invalidated" else "supported by"
        for entity in (relation.left, relation.right):
            names = "; ".join('"%s"' % n for n in relation.support.get(entity, []))
            lines.append("    %s: %s %s" % (verb, entity, names))

    if not (report.invalidated or report.kept or report.added):
        lines.append("  (none)")
    for relation in report.invalidated + report.kept + report.added:
        render_relation(relation)
    lines.append("")

    lines.append("CONFIRMED SAME-ORGANISATION DRAFTS (signed; never revoked)")
    if not report.confirmed:
        lines.append("  (none)")
    for pair in report.confirmed:
        lines.append(
            '  %s <-> %s (%s): "%s" [%s] / "%s" [%s] — %s'
            % (
                pair.left,
                pair.right,
                pair.entity,
                pair.names[0],
                pair.languages[0],
                pair.names[1],
                pair.languages[1],
                pair.note,
            )
        )
    return "\n".join(lines)


def report_json(report: ImpactReport) -> str:
    data = asdict(report)
    data.pop("impacts")
    return json.dumps(data, ensure_ascii=False, indent=2)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only impact query for lexicon (types.yml) changes."
    )
    parser.add_argument("directory", type=Path, help="directory snapshot (YAML)")
    parser.add_argument("--lexicon-old", type=Path, required=True)
    parser.add_argument("--lexicon-new", type=Path, required=True)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    args = parser.parse_args(argv)

    directory = load_directory(args.directory)
    old = load_lexicon(args.lexicon_old)
    new = load_lexicon(args.lexicon_new)
    report = run_impact(directory, old, new)
    if args.json:
        print(report_json(report))
    else:
        print(render_text(report, directory))
    return 0


if __name__ == "__main__":
    sys.exit(main())
