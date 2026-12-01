# PGN fragment reconstructor

Reassembles readable, legal PGN games from scanned score fragments that may
start on the main line or in the middle of a nested recursive annotation
variation (RAV).

## Inputs

Each fragment carries only movetext plus trusted anchors:

- `start_depth`: the RAV layer active at its first move (`0` is the main
  line).
- `start_fen` / `end_fen`: optional full-position anchors before the first
  move and after the last move.  All six FEN fields matter, so an identical
  piece layout with different castling rights or en-passant state is treated
  as a different position.
- `terminates_variation`: the fragment closes the variation at its start
  layer.
- `game_id`: fragments of one game share an id; different games stay apart.

Overlap claims identify two move occurrences by fragment id and move token
index. `same_move: true` permits a merge; `false` keeps similar occurrences
apart even when the notation matches.

## Guarantees

- Original move notation is never rewritten; fragments are only ordered,
  merged on verified overlaps, and wrapped in RAV markers.
- Every SAN move is replayed with `pgn_read` from its anchor FEN, so castling
  rights, en-passant and side-to-move are enforced rather than inferred from
  move text.
- Two fragments join only when the active layer and full position FEN agree.
- Tag-like or result-like strings inside comments stay inside comments and
  can never terminate a game early.
- If more than one assembly is legal, every distinct, recomputable assembly
  is reported; the first one read is never silently preferred.
- Each completed assembly is rendered and re-parsed with
  `PGN.read_games`, so the output is an ordinary complete PGN game.
- Provenance comments record the source fragment and real layer of every
  variation and merged move.

## Usage

```python
from pgn_reconstructor import reconstruct

pgn_text, report = reconstruct(archive_json)
```

`report.unambiguous` maps a game id to its single assembly,
`report.ambiguous` lists games with several legal assemblies, and
`report.rejected` explains fragments that could not be placed.

The command line reads a JSON archive and writes PGN:

```
python -m pgn_reconstructor.cli examples/archive.json
```

Run `python examples/build_fixture.py` to regenerate the worked archive.
