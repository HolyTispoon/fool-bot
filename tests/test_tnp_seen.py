"""
Each seat's open information on the table (`tnp.briefs.SeatInfo`), and
the units each seat has been seen with (`MatchState.seen`,
`tnp.turn.units_seen`): what March showed this turn, the most of each
unit any turn showed, and the dead a battle's outcome reports --
docs/design/tnp.md, "In the open, units seen, and `/tnp show_game`".
"""

from __future__ import annotations

import unittest

from tnp.briefs import map_brief
from tnp.turn import Seen, fold_seen, note_losses, shown_this_turn, units_seen

from tnp_battles import fight, stage
from tnp_games import opening, reload


def pile(seat: str, area: str, spot: str, **units: int) -> dict:
    return {"seat": seat, "area": area, "spot": spot, "units": dict(units)}


class ShownThisTurnTests(unittest.TestCase):
    def setUp(self) -> None:
        _, _, self.match = opening()

    def test_an_attack_shown_again_by_a_battle_there_is_the_same_units(self) -> None:
        """An attack's survivors stay in its area's defense spot (TNP 5.7),
        so a later battle there shows them again: at one area the most of
        each unit counts, never the two showings added."""
        self.match.revealed = [
            pile("blue", "8", "A", worker=1),
            pile("blue", "8", "defense", worker=3, mercenary=1),
            pile("blue", "9", "B", mercenary=2),
            pile("green", "8", "B", tank=1),
        ]
        self.assertEqual(shown_this_turn(self.match), {
            "blue": {"worker": 3, "mercenary": 3},
            "green": {"tank": 1},
        })

    def test_the_most_of_a_unit_and_its_turn_are_kept(self) -> None:
        match = self.match
        match.turn = 2
        match.revealed = [pile("blue", "8", "A", mercenary=4)]
        fold_seen(match)
        match.turn, match.revealed = 3, [pile("blue", "9", "A", mercenary=2, worker=1)]
        self.assertEqual(units_seen(match), {"blue": {
            "mercenary": Seen(most=4, turn=2, lost=0),
            "worker": Seen(most=1, turn=3, lost=0),
        }})

    def test_the_dead_add_up_and_the_record_is_saved(self) -> None:
        match = self.match
        note_losses(match, {"green": {"mercenary": 2}})
        note_losses(match, {"green": {"mercenary": 1}, "blue": {"tank": 1}})
        match = reload(match)
        self.assertEqual(units_seen(match)["green"]["mercenary"], Seen(most=0, turn=0, lost=3))
        self.assertEqual(units_seen(match)["blue"]["tank"], Seen(most=0, turn=0, lost=1))

    def test_nothing_seen_reads_empty(self) -> None:
        self.assertEqual(units_seen(self.match), {})


class OpenInformationTests(unittest.TestCase):
    def test_what_is_built_is_open_and_what_is_placed_is_not(self) -> None:
        """TNP 2.4: a seat's finished facilities and upgrades are open
        information; what its Infrastructure places is not, until
        Production and Trade finishes it."""
        _, _, match = opening()
        match.seat("blue").built.append("factory")
        match.seat("blue").queued.append("airport")
        match.seat("blue").plan = {"structures": ["airport"], "build": {"tank": 1}}
        blue = next(info for info in map_brief(match).seats if info.seat == "blue")
        self.assertEqual(blue.built, ("barracks", "base_defenses", "factory"))
        self.assertEqual(blue.pool["materials"], 5)

    def test_the_advanced_game_keeps_its_minerals_and_tech_facilities_hidden(self) -> None:
        _, _, match = opening(advanced=True)
        match.seat("green").tech.append("anything")
        green = next(info for info in map_brief(match).seats if info.seat == "green")
        self.assertEqual(set(green.pool), {"materials", "gold"})
        self.assertNotIn("anything", green.built)


class BattleLossesTests(unittest.TestCase):
    def test_the_outcome_counts_each_seat_s_dead(self) -> None:
        engine, match = stage({"tank": 3}, {"mercenary": 4})
        fight(engine, match)
        outcome = match.battle.outcome
        for seat, at_start in (("blue", {"tank": 3}), ("green", {"mercenary": 4})):
            left = {slug: row["count"] for slug, row in outcome["survivors"].get(seat, {}).items()}
            gone = {slug: row["count"] for slug, row in outcome["withdrawn"].get(seat, {}).items()}
            for slug, count in at_start.items():
                self.assertEqual(
                    outcome["lost"].get(seat, {}).get(slug, 0),
                    count - left.get(slug, 0) - gone.get(slug, 0),
                )


if __name__ == "__main__":
    unittest.main()
