"""Archive input and output for fragment reconstruction.

A reconstruction archive is a JSON document.  Each game lists its scanned
fragments with the trusted anchors (game id, position before the break as a
FEN, and the variation layer active there) and the librarian's overlap
claims.  Reconstruction emits readable PGN while keeping every move's source
fragment and real variation layer in provenance comments.

"""

import json

from .engine import OverlapClaim, ReconstructionEngine
from .fragment import Fragment
from .render import provenance_report, render_pgn


def load_archive(document):
    """Build fragments and overlap claims from an archive mapping or string."""
    if isinstance(document, str):
        document = json.loads(document)
    root_fens = document.get("root_fens", {})
    games = []
    for entry in document.get("games", ()):
        game_id = entry.get("game_id")
        fragments = [
            Fragment(
                fragment_id=item["id"],
                text=item["text"],
                start_depth=item.get("start_depth", 0),
                start_fen=item.get("start_fen"),
                end_fen=item.get("end_fen"),
                game_id=game_id,
                terminates_variation=item.get(
                    "terminates_variation", False
                ),
            )
            for item in entry.get("fragments", ())
        ]
        claims = [
            OverlapClaim(
                claim["fragment_a"],
                claim["index_a"],
                claim["fragment_b"],
                claim["index_b"],
                bool(claim["same_move"]),
            )
            for claim in entry.get("overlap_claims", ())
        ]
        games.append((game_id, fragments, claims))
    return games, root_fens


def reconstruct(document, include_provenance=True):
    """Reconstruct every game in an archive.

    Returns a tuple (pgn_text, report).  Unambiguous games are emitted as a
    single PGN game each; an ambiguous game is emitted once per distinct,
    recomputable assembly with a distinguishing provenance comment.

    """
    games, root_fens = load_archive(document)
    all_fragments = []
    all_claims = []
    for _, fragments, claims in games:
        all_fragments.extend(fragments)
        all_claims.extend(claims)
    engine = ReconstructionEngine(
        all_fragments,
        overlap_claims=all_claims,
        root_fens=root_fens,
    )
    report = engine.run()

    blocks = []
    ordered = [
        (game_id, assembly, None)
        for game_id, assembly in report.unambiguous.items()
    ]
    for game_id, assemblies in report.ambiguous:
        for number, assembly in enumerate(assemblies, start=1):
            ordered.append((game_id, assembly, number))
    for game_id, assembly, ambiguity in sorted(ordered, key=_sort_key):
        blocks.append(
            _game_block(game_id, assembly, include_provenance, ambiguity)
        )
    return "\n".join(blocks), report


def _sort_key(item):
    game_id = item[0]
    return () if game_id is None else (str(game_id),)


def _game_block(game_id, assembly, include_provenance, ambiguity=None):
    rendered = render_pgn(assembly, include_provenance=include_provenance)
    header = [f'[GameId "{_value(game_id)}"]']
    if ambiguity is not None:
        header.append(f'[Reconstruction "alternative {ambiguity}"]')
    lines = rendered.splitlines()
    insert_at = 0
    while insert_at < len(lines) and lines[insert_at].startswith("["):
        insert_at += 1
    lines = lines[:insert_at] + header + lines[insert_at:]
    if include_provenance:
        provenance = provenance_report(assembly)
        if provenance:
            # A comment after the terminator would start a new game, so the
            # provenance summary is inserted immediately before it.
            summary = "{provenance\n" + provenance + "\n}"
            body_index = next(
                index
                for index in range(insert_at + len(header), len(lines))
                if lines[index]
            )
            body = lines[body_index]
            marker = " " + assembly.termination
            if body.endswith(marker):
                body = body[: -len(marker)] + " " + summary + marker
            else:
                body = body + " " + summary
            lines[body_index] = body
    return "\n".join(lines) + "\n"


def _value(game_id):
    return "?" if game_id is None else str(game_id)
