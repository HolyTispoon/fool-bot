"""
The cog's memory of each game's current turn, kept on disk so a restart
does not lose it: `data/codex_turn_lines.json`.

`Codex.turn_lines` -- the turn's lines so far, in the model's tokens --
and `Codex.turn_heads` -- each recent turn's first lines, what an undo
puts back -- are what the turn message's text, the panels' log, **Full
log** and a repost are made of. Nothing in the save holds them: the
journal records actions, not what they said, and a turn's opening lines
are said before its snapshot is taken. They were in memory alone, so
every restart -- every deploy -- left the current turn with no log until
it ended (docs/design/codex.md, "The turn's lines after a restart").

It is not the games file, for the reasons the publisher's record is not
(docs/design/pbd-site.md, "The log is the publisher's file, not the
game's"): the save format is the contract and a log is not the game.
And it is not the publisher's record, which exists only where
publishing is set up.

**A game's lines are kept with the turn they belong to**, the match's
`turn` as saved when they were written, and read back only where the
match is still on that turn: lines written before a turn's end that the
restart came between are not the next turn's. Only games being played
are kept. Like a games file, a write is a temporary file renamed over
the real one and **never raises**; a failure is a WARNING, since what it
loses is a log, not a game -- the first of a run alone, the ones behind
it the same fact once a click, so they stay at INFO, as a games file's
do (`gamekit.storage.save_games`).

**The turns already over are a file of their own**,
`data/codex_past_turns.json` -- `Codex.past_turns`, what **Full log**
pages back through (docs/design/codex.md, "Full log pages through the
turns"). The current turn's file is written on every action and a past
turn never changes, so the past ones are written only as a turn ends.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Mapping, Optional

from codex.game import CodexGame, GameStatus
from gamekit.storage import DATA_FOLDER

LOGGER = logging.getLogger(__name__)

TURN_LOG_FILE = DATA_FOLDER / "codex_turn_lines.json"
PAST_TURNS_FILE = DATA_FOLDER / "codex_past_turns.json"

# The files whose last write failed: only the first failure of a run is
# worth a WARNING.
_save_failing: set[Path] = set()


def entries(games: Mapping[str, CodexGame], lines: Mapping[str, list[str]],
            heads: Mapping[str, Mapping[int, list[str]]]) -> dict:
    """What the file holds for the cog's memory as it stands: per game
    being played, its turn, its lines -- where the cog has seen them --
    and its heads by turn. Copies, so a later change in memory is not
    already in what was last written."""
    kept: dict = {}
    for game_id in sorted(set(lines) | set(heads)):
        game = games.get(game_id)
        if game is None or game.status is not GameStatus.PLAYING or game.match_state is None:
            continue
        entry: dict = {"turn": game.match_state.get("turn", 1)}
        if game_id in lines:
            entry["lines"] = list(lines[game_id])
        if heads.get(game_id):
            entry["heads"] = {str(turn): list(said) for turn, said in sorted(heads[game_id].items())}
        kept[game_id] = entry
    return kept


def restored(games: Mapping[str, CodexGame], kept: Mapping[str, dict]
             ) -> tuple[dict[str, list[str]], dict[str, dict[int, list[str]]]]:
    """The cog's `turn_lines` and `turn_heads` from what the file held:
    a game's lines only where it is still being played on the turn they
    were written on, its heads where it is being played at all."""
    lines: dict[str, list[str]] = {}
    heads: dict[str, dict[int, list[str]]] = {}
    for game_id, entry in kept.items():
        game = games.get(game_id)
        if game is None or game.status is not GameStatus.PLAYING or game.match_state is None:
            continue
        if not isinstance(entry, dict):
            continue
        said = entry.get("lines")
        if isinstance(said, list) and entry.get("turn") == game.match_state.get("turn", 1):
            lines[game_id] = [str(line) for line in said]
        by_turn = entry.get("heads")
        if isinstance(by_turn, dict):
            heads[game_id] = {
                int(turn): [str(line) for line in head]
                for turn, head in by_turn.items()
                if str(turn).isdigit() and isinstance(head, list)
            }
    return lines, heads


def past_entries(games: Mapping[str, CodexGame], past: Mapping[str, list[dict]]) -> dict:
    """`past` as its file holds it, and as it is read back: per game
    being played, its turns that are over -- `turn`, `heading` and
    `lines`, in the model's tokens -- an entry of any other shape left
    out."""
    kept: dict = {}
    for game_id, turns in past.items():
        game = games.get(game_id)
        if game is None or game.status is not GameStatus.PLAYING or not isinstance(turns, list):
            continue
        kept[game_id] = [
            {"turn": one["turn"], "heading": str(one.get("heading") or ""),
             "lines": [str(line) for line in one["lines"]]}
            for one in turns
            if isinstance(one, dict) and isinstance(one.get("turn"), int) and isinstance(one.get("lines"), list)
        ]
    return kept


def load_turn_log(path: Optional[Path] = None) -> dict:
    """The file's entries, or nothing where there is no file or it
    cannot be read -- a log lost, which the turns say again from here."""
    path = TURN_LOG_FILE if path is None else path
    try:
        if not path.exists():
            return {}
        with path.open(encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, ValueError) as error:
        LOGGER.warning("Could not read the Codex turns' lines from %s: %s", path, error)
        return {}
    return data if isinstance(data, dict) else {}


def save_turn_log(kept: Mapping[str, dict], path: Optional[Path] = None) -> None:
    """Write `kept` out, and never raise doing it."""
    path = TURN_LOG_FILE if path is None else path
    temporary = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with temporary.open("w", encoding="utf-8") as file:
            json.dump(kept, file, indent=1)
        temporary.replace(path)
    except OSError as error:
        if path in _save_failing:
            LOGGER.info("Still could not save the Codex turns' lines: %s", error)
        else:
            LOGGER.warning("Could not save the Codex turns' lines to %s: %s", path, error)
        _save_failing.add(path)
        return
    if path in _save_failing:
        LOGGER.info("Saving the Codex turns' lines to %s again.", path)
        _save_failing.discard(path)
