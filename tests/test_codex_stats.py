"""
`/codex stats` (docs/design/codex.md, "The statistics"): the finished
games counted off their records -- who won, who went first, never the
seat -- a game against oneself listed and not counted, and the three
commands' answers, pages and refusals through `codex_cog_fakes.Table`.
"""

from __future__ import annotations

import unittest

from codex import stats
from codex.game import CodexGame, GameStatus
from cogs.codex import stats as stats_cog
from cogs.codex_views import StatsView, stats_pages

from codex_cog_fakes import GUILD, Table, user

ANN, BO, CY, DEE = 1, 2, 3, 4
NAMES = {ANN: "ann", BO: "bo_b", CY: "cy", DEE: "dee"}


def finished(number, players, *, first, winner, variant="duel", turn=9, names=NAMES,
             specs=("bashing", "finesse", "bashing", "finesse"), status=GameStatus.FINISHED, guild=GUILD):
    """A finished game of `players` by seat; `first` and `winner` seats."""
    game = CodexGame(game_id=f"g{number}", game_number=number, guild_id=guild, variant=variant, status=status)
    for seat, player in enumerate(players, start=1):
        game.seats[seat - 1] = {"id": player, "name": names[player]}
        game.player_specs[seat] = [specs[seat - 1]]
    game.match_state = {"first": first, "winner": winner, "turn": turn}
    return game


class CountingTests(unittest.TestCase):
    def test_p1_is_who_went_first_not_seat_one(self) -> None:
        (game,) = stats.played_games([finished(3, [ANN, BO], first=2, winner=1)])
        self.assertEqual([(side.players[0].name, side.place, side.won) for side in game.sides],
                         [("bo_b", 1, False), ("ann", 2, True)])
        self.assertEqual(stats.game_line(game),
                         "**3**: ann (Bashing) [P2] beat bo_b (Finesse) [P1] on turn 9")

    def test_only_finished_games_newest_first(self) -> None:
        lobby = CodexGame(game_id="l", game_number=9)
        found = stats.played_games([
            finished(1, [ANN, BO], first=1, winner=1),
            finished(2, [ANN, BO], first=1, winner=None, status=GameStatus.ABANDONED),
            finished(4, [ANN, BO], first=1, winner=None, status=GameStatus.PLAYING),
            finished(3, [ANN, BO], first=1, winner=2), lobby,
        ])
        self.assertEqual([game.number for game in found], [3, 1])

    def test_a_game_against_oneself_is_listed_and_not_counted(self) -> None:
        found = stats.played_games([finished(1, [ANN, ANN], first=1, winner=2)])
        self.assertIn("not counted", stats.game_line(found[0]))
        self.assertEqual(stats.standings(found), [])
        self.assertEqual(stats.first_record(found).games, 0)

    def test_the_standings(self) -> None:
        rows = stats.standings(stats.played_games([
            finished(1, [ANN, BO], first=1, winner=1),
            finished(2, [ANN, BO], first=2, winner=1),
            finished(3, [BO, ANN], first=2, winner=1),
            finished(4, [ANN, BO, CY], first=3, winner=2, variant="free_for_all"),
        ]))
        self.assertEqual([(row.name, str(row.overall), str(row.as_first), str(row.as_second)) for row in rows],
                         [("ann", "2-2", "1-1", "1-0"), ("bo_b", "2-2", "0-1", "1-1"), ("cy", "0-1", "0-0", "0-0")])

    def test_a_free_for_all_in_turn_order(self) -> None:
        (game,) = stats.played_games([finished(4, [ANN, BO, CY], first=2, winner=1, variant="free_for_all")])
        self.assertEqual([side.players[0].name for side in game.sides], ["bo_b", "cy", "ann"])
        self.assertEqual(stats.game_line(game), "**4** (Free-for-all): ann (Bashing) [P3] beat "
                                                "bo_b (Finesse) [P1], cy (Bashing) [P2] on turn 9")

    def test_a_dragon_wins_and_loses_by_the_team(self) -> None:
        played = stats.played_games(
            [finished(5, [ANN, BO, CY, DEE], first=3, winner=1, variant="two_headed_dragon")])
        self.assertIn("ann (Bashing) and bo_b (Finesse) [P2] beat cy (Bashing) and dee (Finesse) [P1]",
                      stats.game_line(played[0]))
        self.assertEqual({row.name: str(row.overall) for row in stats.standings(played)},
                         {"ann": "1-0", "bo_b": "1-0", "cy": "0-1", "dee": "0-1"})
        self.assertEqual(stats.duels_between(played, ANN, CY), [])

    def test_a_renamed_player_is_one_row_under_the_newest_name(self) -> None:
        rows = stats.standings(stats.played_games([
            finished(1, [ANN, BO], first=1, winner=1, names={ANN: "old", BO: "bo"}),
            finished(2, [ANN, BO], first=1, winner=1, names={ANN: "new", BO: "bo"}),
        ]))
        self.assertEqual([(row.name, row.overall.won) for row in rows], [("new", 2), ("bo", 0)])

    def test_head_to_head(self) -> None:
        duels = stats.duels_between(stats.played_games([
            finished(1, [ANN, BO], first=1, winner=1),
            finished(2, [BO, ANN], first=1, winner=1),
            finished(3, [ANN, BO], first=2, winner=1),
            finished(4, [ANN, CY], first=1, winner=1),
        ]), ANN, BO)
        lines = stats.versus_lines(duels, ANN, BO)
        self.assertEqual(lines[0], "**ann 2-1 bo_b**")
        self.assertEqual(lines[1], "Going first: ann 1-0, bo_b 1-1")
        self.assertIn("Bashing 2-0 Finesse", lines)
        self.assertIn("Finesse 0-1 Bashing", lines)
        self.assertEqual(sum(line.startswith("**") and " beat " in line for line in lines), 3)


class PageTests(unittest.TestCase):
    def test_every_line_is_on_one_page_and_every_page_fits(self) -> None:
        lines = [f"{number} " + "x" * 150 for number in range(50)]
        pages = stats_pages(lines)
        self.assertEqual("\n".join(pages).split("\n"), lines)
        self.assertTrue(all(len(page) <= 1800 for page in pages))


class CommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.table = Table()
        self.addCleanup(self.table.close)
        self.cog = self.table.cog
        self.ann, self.bo, self.cy = (user(one, NAMES[one]) for one in (ANN, BO, CY))

    def play(self, *games) -> None:
        self.cog.games.update({game.game_id: game for game in games})

    async def ask(self, command, *args):
        call = self.table.interaction(self.ann)
        await command.callback(self.cog, call, *args)
        return call

    async def test_nothing_finished(self) -> None:
        self.play(finished(1, [ANN, BO], first=1, winner=1, guild=GUILD + 1))
        self.assertEqual((await self.ask(self.cog.stats_results)).text(), stats_cog.NOTHING_FINISHED)
        self.assertEqual((await self.ask(self.cog.stats_standings)).text(), stats_cog.NOTHING_COUNTED)
        self.assertIn("have not finished", (await self.ask(self.cog.stats_versus, self.bo)).text())

    async def test_results_are_the_askers_alone_unless_public(self) -> None:
        self.play(finished(1, [ANN, BO], first=1, winner=1), finished(2, [BO, CY], first=1, winner=1))
        _, _, sent = (await self.ask(self.cog.stats_results)).last("response.send")
        self.assertTrue(sent["ephemeral"])
        self.assertNotIn("view", sent)
        self.assertIn("bo\\_b", sent["content"])
        self.assertFalse(sent["allowed_mentions"].users or sent["allowed_mentions"].everyone)
        _, _, sent = (await self.ask(self.cog.stats_results, self.ann, True)).last("response.send")
        self.assertFalse(sent["ephemeral"])
        self.assertIn("**1**", sent["content"])
        self.assertNotIn("**2**", sent["content"])

    async def test_the_pages_turn_through_the_click(self) -> None:
        self.play(*(finished(number, [ANN, BO], first=1, winner=1) for number in range(1, 46)))
        call = await self.ask(self.cog.stats_results)
        view = call.view()
        self.assertIsInstance(view, StatsView)
        self.assertTrue(view.previous.disabled)
        seen = [call.last("response.send")[2]["content"]]
        while not view.next.disabled:
            click = self.table.interaction(self.bo)
            await view.next.callback(click)
            seen.append(click.last("response.edit")[2]["content"])
        self.assertTrue(all(len(page) <= 2000 for page in seen))
        self.assertTrue(all(any(f"**{number}**:" in page for page in seen) for number in range(1, 46)))
        self.assertEqual(self.table.game_channel.requests, [])

    async def test_standings_and_versus(self) -> None:
        self.play(finished(1, [ANN, BO], first=2, winner=1), finished(2, [ANN, BO], first=2, winner=2))
        text = (await self.ask(self.cog.stats_standings)).text()
        self.assertIn("Whoever went first won 1 of 2 duels.", text)
        self.assertEqual(text.count("```"), 2)
        text = (await self.ask(self.cog.stats_versus, self.bo)).text()
        self.assertIn("**ann 1-1 bo\\_b**", text)
        text = (await self.ask(self.cog.stats_versus, self.ann, self.bo)).text()
        self.assertIn("**bo\\_b 1-1 ann**", text)
        self.assertEqual((await self.ask(self.cog.stats_versus, self.ann)).text(), stats_cog.SAME_PLAYER)


if __name__ == "__main__":
    unittest.main()
