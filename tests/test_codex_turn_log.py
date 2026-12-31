"""
The Codex cog's file of each turn's lines (`cogs/codex/turn_log.py`):
what is kept, what is read back -- a game's lines only on the turn they
were written on, and only for a game being played -- and a write that
never raises (docs/design/codex.md, "The turn's lines after a restart").
"""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from codex.game import GameStatus
from cogs.codex.turn_log import entries, load_turn_log, past_entries, restored, save_turn_log


def game(turn: int, status: GameStatus = GameStatus.PLAYING):
    return SimpleNamespace(status=status, match_state={"turn": turn})


class TurnLogTests(unittest.TestCase):
    def test_what_is_kept_is_read_back(self) -> None:
        games = {"a": game(3)}
        lines = {"a": ["one", "two"]}
        heads = {"a": {2: ["head two"], 3: ["head three"]}}
        kept = json.loads(json.dumps(entries(games, lines, heads)))
        self.assertEqual(kept, {"a": {"turn": 3, "lines": ["one", "two"],
                                      "heads": {"2": ["head two"], "3": ["head three"]}}})
        self.assertEqual(restored(games, kept), (lines, heads))

    def test_what_is_kept_is_a_copy(self) -> None:
        lines = {"a": ["one"]}
        kept = entries({"a": game(1)}, lines, {})
        lines["a"].append("two")
        self.assertEqual(kept["a"]["lines"], ["one"])

    def test_lines_of_another_turn_are_not_read_back(self) -> None:
        """Written before a turn's end that the restart came between:
        not the next turn's lines. Its heads still are, by turn."""
        kept = entries({"a": game(3)}, {"a": ["old"]}, {"a": {3: ["head"]}})
        lines, heads = restored({"a": game(4)}, kept)
        self.assertEqual(lines, {})
        self.assertEqual(heads, {"a": {3: ["head"]}})

    def test_only_games_being_played_are_kept(self) -> None:
        games = {"a": game(1, GameStatus.FINISHED), "b": game(1), "c": game(1, GameStatus.ABANDONED)}
        lines = {"a": ["x"], "b": ["y"], "c": ["z"], "gone": ["w"]}
        self.assertEqual(set(entries(games, lines, {})), {"b"})
        kept = {game_id: {"turn": 1, "lines": said} for game_id, said in lines.items()}
        self.assertEqual(restored(games, kept)[0], {"b": ["y"]})

    def test_past_turns_are_read_back_as_written(self) -> None:
        """Of the games being played, and only what is a turn."""
        games = {"a": game(3), "b": game(3, GameStatus.FINISHED)}
        turn = {"turn": 1, "heading": "**Turn 1**", "lines": ["one"]}
        kept = json.loads(json.dumps(past_entries(games, {"a": [turn], "b": [turn], "gone": [turn]})))
        self.assertEqual(kept, {"a": [turn]})
        self.assertEqual(past_entries(games, kept), kept)
        self.assertEqual(past_entries(games, {"a": [turn, "x", {"turn": 2}]}), kept)
        self.assertEqual(past_entries(games, {"a": "x"}), {})

    def test_the_file_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "data" / "codex_turn_lines.json"
            self.assertEqual(load_turn_log(path), {})
            save_turn_log({"a": {"turn": 1, "lines": ["one"]}}, path)
            self.assertEqual(load_turn_log(path), {"a": {"turn": 1, "lines": ["one"]}})
            path.write_text("{not json", encoding="utf-8")
            with self.assertLogs("cogs.codex.turn_log", "WARNING"):
                self.assertEqual(load_turn_log(path), {})

    def test_a_write_that_fails_does_not_raise(self) -> None:
        """Nor warns again on every click: the first failure of a run
        is a WARNING, the ones behind it INFO, and a write that
        succeeds again says so."""
        with tempfile.TemporaryDirectory() as folder:
            blocked = Path(folder) / "file"
            blocked.write_text("", encoding="utf-8")
            path = blocked / "codex_turn_lines.json"
            with self.assertLogs("cogs.codex.turn_log", "INFO") as logs:
                save_turn_log({}, path)
                save_turn_log({}, path)
            self.assertEqual([record.levelname for record in logs.records], ["WARNING", "INFO"])
            blocked.unlink()
            blocked.mkdir()
            with self.assertLogs("cogs.codex.turn_log", "INFO") as logs:
                save_turn_log({}, path)
                save_turn_log({}, path)
            self.assertEqual(len(logs.records), 1)
            self.assertIn("again", logs.records[0].getMessage())
            self.assertEqual(load_turn_log(path), {})


if __name__ == "__main__":
    unittest.main()
