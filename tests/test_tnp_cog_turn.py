"""
The simultaneous turn on Discord (step 6 of docs/tnp-bot.md), driven
with Discord faked (`codex_cog_fakes`' channel and interactions, every
request logged by route): two people plan Infrastructure and Deployment
on their own panels, lock in, watch March post attack spot A and then B
with the map as each left it -- a neutral territory taken by the one
ground unit a pile has, another by the unit its seat chooses, and a
harvest -- trade at Production and Trade, and reach turn 2 through
Cleanup. A restart mid-phase keeps both plans; nothing of a plan reaches
the channel before the reveal; and the requests a whole turn spends from
the channel's bucket are counted.

Saves go through `suppressed_cog_saves`; the map and the boards are
stood in for by bytes that change exactly when what they draw does.
"""

from __future__ import annotations

import hashlib
import json
import unittest
from contextlib import ExitStack
from unittest import mock

from codex_cog_fakes import FakeChannel, FakeInteraction, find_button, find_select, user
from cogs import d12ball_boards
from cogs.tnp import Tnp
from cogs.tnp import battles as tnp_battles
from cogs.tnp import core as tnp_core
from cogs.tnp import table as tnp_table
from cogs.tnp import turns as tnp_turns
from cogs.tnp_views import ConquerPanelView, LobbyView, MyBoardView, PlanPanelView, TableView, TradePanelView
from save_patches import suppressed_cog_saves
from tnp.game import TnpGame

GUILD, HUB_CHANNEL, GAME_CHANNEL = 1, 5, 20


def picture(catalog, brief, *where) -> bytes:
    """A map, a board or an attack as bytes that change exactly when what
    it draws does, so the gate's skip of an unchanged map counts as it
    would."""
    return hashlib.sha256(repr((brief, where)).encode()).digest()


class Turn:
    """A server, the game's channel and the cog, a game started through
    the real lobby: Alice in Blue, Bob in Green."""

    def __init__(self) -> None:
        self.stack = ExitStack()
        self.stack.enter_context(suppressed_cog_saves())
        self.stack.enter_context(mock.patch.object(d12ball_boards, "BOARD_REFRESH_INTERVAL", 0))
        for module, name in (
            (tnp_table, "render_map"), (tnp_turns, "render_map"), (tnp_turns, "render_board"),
            (tnp_turns, "render_attack"), (tnp_turns, "render_deployment"), (tnp_turns, "render_spots"),
            (tnp_battles, "render_battle"),
        ):
            self.stack.enter_context(mock.patch.object(module, name, side_effect=picture))
        self.bot = mock.MagicMock()
        self.hub = FakeChannel(HUB_CHANNEL)
        self.channel = FakeChannel(GAME_CHANNEL)
        self.bot.get_channel.side_effect = {HUB_CHANNEL: self.hub, GAME_CHANNEL: self.channel}.get
        self.guild = mock.MagicMock(id=GUILD)
        self.guild.categories = []
        self.guild.create_category = mock.AsyncMock(return_value=mock.MagicMock())
        self.guild.create_text_channel = mock.AsyncMock(return_value=self.channel)
        self.blue, self.green = user(101, "Alice"), user(202, "Bob")
        self.who = {"blue": self.blue, "green": self.green}
        self.cog = Tnp(self.bot)

    async def load(self, games=None) -> None:
        with mock.patch.object(tnp_core, "load_games", return_value=games or {}):
            await self.cog.cog_load()

    def close(self) -> None:
        self.cog.boards.shutdown()
        self.stack.close()

    @property
    def game(self) -> TnpGame:
        (game,) = self.cog.games.values()
        return game

    def match(self):
        return self.cog.service.load(self.game)

    def interaction(self, who, channel=None) -> FakeInteraction:
        return FakeInteraction(who, channel or self.channel, self.guild)

    async def started(self) -> TnpGame:
        await self.cog.create_game.callback(self.cog, self.interaction(self.blue, self.hub), False)
        game = self.game
        await LobbyView(self.cog, game.game_id).children[1].callback(self.interaction(self.green))
        start = next(item for item in LobbyView(self.cog, game.game_id).children if ":start:" in item.custom_id)
        await start.callback(self.interaction(self.blue))
        return game

    async def my_board(self, seat: str):
        """**My board**, by the seat's player: its panel's view."""
        call = self.interaction(self.who[seat])
        await TableView(self.cog, self.game.game_id).children[0].callback(call)
        return call.view(), call

    async def choose(self, view, placeholder: str, *values: str):
        select = find_select(view, placeholder)
        call = self.interaction(self.who[view.seat])
        call.data = {"custom_id": select.custom_id, "component_type": 3, "values": list(values)}
        await view._scheduled_task(select, call)
        return call.view(), call

    async def press(self, view, label: str):
        item = find_button(view, label)
        call = self.interaction(self.who[view.seat])
        call.data = {"custom_id": item.custom_id, "component_type": 2}
        await view._scheduled_task(item, call)
        return call.view(), call

    async def click(self, view, choice: tuple):
        """A button by the answer it names (`choice`)."""
        item = find_button(view, choice)
        call = self.interaction(self.who[view.seat])
        call.data = {"custom_id": item.custom_id, "component_type": 2}
        await view._scheduled_task(item, call)
        return call.view(), call

    def has(self, view, choice: tuple) -> bool:
        return any(getattr(item, "choice", None) == choice for item in view.children)

    async def build(self, view, unit: str, count: int):
        """① Infrastructure: `count` of `unit` built, its button pressed
        once a unit -- **Clear** first where the plan already holds more."""
        if not self.has(view, ("build", unit)):
            view, _ = await self.click(view, ("step", "infrastructure"))
        plan = self.match().seat(view.seat).plan or {}
        if (plan.get("build") or {}).get(unit, 0) > count:
            view, _ = await self.click(view, ("clear",))
            plan = self.match().seat(view.seat).plan or {}
        call = None
        for _ in range(count - (plan.get("build") or {}).get(unit, 0)):
            view, call = await self.click(view, ("build", unit))
        return view, call

    async def deploy(self, view, pile: str, units: dict, target=None):
        """② Deployment: a pile -- an attack spot, "base", or the next
        defense spot ("defense") -- its territory from the menu, then each
        unit's button pressed once a unit."""
        if not self.has(view, ("step", "deployment")) or view.state.step != "deployment":
            view, _ = await self.click(view, ("step", "deployment"))
        view, call = await self.click(view, ("pile", "d:new" if pile == "defense" else pile))
        if target is not None:
            placeholder = "Attack" if pile not in ("defense", "base") else "Defense"
            view, call = await self.choose(view, placeholder, target)
        for unit, count in units.items():
            for _ in range(count):
                view, call = await self.click(view, ("unit", unit))
        return view, call

    async def lock(self, view):
        """**Lock in plan**, and **Lock in anyway** where it warns."""
        view, call = await self.click(view, ("lock",))
        if view is not None and self.has(view, ("lock", "anyway")):
            view, call = await self.click(view, ("lock", "anyway"))
        return view, call

    def public(self, since: int = 0) -> str:
        """Every text the game's channel was sent or edited to since a mark."""
        return "\n".join(
            str(kwargs.get("content")) for kind, _, kwargs in self.channel.requests[since:]
            if kind in ("send", "edit") and kwargs.get("content")
        )


async def plan_blue(turn: Turn):
    """Blue: two Workers built; attack A at area 14 with three Workers
    and a Mercenary, two kinds of ground unit, so March asks which is
    revealed; attack B at area 13 with a Mercenary."""
    view, _ = await turn.my_board("blue")
    view, _ = await turn.build(view, "worker", 2)
    view, _ = await turn.deploy(view, "A", {"worker": 3, "mercenary": 1}, target="14")
    view, call = await turn.deploy(view, "B", {"mercenary": 1}, target="13")
    return view, call


async def plan_green(turn: Turn):
    """Green: attack A at area 15 with its three Workers, taken and
    harvested at once; its three Mercenaries defending its base."""
    view, _ = await turn.my_board("green")
    view, _ = await turn.deploy(view, "A", {"worker": 3}, target="15")
    view, call = await turn.deploy(view, "base", {"mercenary": 3})
    return view, call


class TnpTurnTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.turn = Turn()
        await self.turn.load()
        await self.turn.started()

    async def asyncTearDown(self) -> None:
        self.turn.close()

    async def test_infrastructure_says_the_heading_and_pool_alone(self) -> None:
        view, _ = await self.turn.my_board("blue")
        view, call = await self.turn.build(view, "worker", 2)
        # The pool less what the plan costs, as the board shows it;
        # nothing is paid until both seats lock in.
        self.assertEqual(call.text(), (
            "**Turn 1**: Infrastructure and Deployment -- your board, **Blue**.\n"
            "Current pool: \N{NUT AND BOLT} 3 · \N{COIN} 0\n"
            "Currently producing: 2 Workers"
        ))
        self.assertEqual(self.turn.match().seat("blue").pool["materials"], 5)

    async def test_a_plan_is_saved_click_by_click_on_the_seat_s_own_panel(self) -> None:
        turn = self.turn
        view, call = await plan_blue(turn)
        self.assertIsInstance(view, PlanPanelView)
        plan = turn.match().seat("blue").plan
        self.assertEqual(plan["build"], {"worker": 2})
        self.assertEqual(plan["attacks"]["A"], {"target": "14", "units": {"worker": 3, "mercenary": 1}})
        self.assertEqual(plan["attacks"]["B"], {"target": "13", "units": {"mercenary": 1}})
        # The panel's words are its heading and pool alone: the attack
        # board shows the plan, and how deployment works under it.
        self.assertEqual(call.text(), (
            "**Turn 1**: Infrastructure and Deployment -- your board, **Blue**.\n"
            "Current pool: \N{NUT AND BOLT} 3 · \N{COIN} 0\n"
            "Currently producing: 2 Workers"
        ))
        # Every change was answered by the panel redrawn in place, its
        # picture with it -- in Deployment, the seat's attack board: the
        # channel heard nothing of it.
        self.assertEqual(call.last()[0], "original.edit")
        self.assertEqual([one.filename for one in call.last()[2]["attachments"]], ["tnp-deployment-blue.png"])
        self.assertNotIn("Worker", turn.public())

    async def test_each_step_has_its_own_picture_and_a_change_redraws_it(self) -> None:
        turn = self.turn
        view, _ = await turn.my_board("blue")
        view, call = await turn.build(view, "worker", 1)
        self.assertEqual([one.filename for one in call.last()[2]["attachments"]], ["tnp-board-blue.png"])
        # A click that changes nothing the picture shows draws nothing.
        view, call = await turn.click(view, ("step", "infrastructure"))
        self.assertEqual(call.last()[0], "response.edit")
        view, call = await turn.click(view, ("step", "deployment"))
        self.assertEqual([one.filename for one in call.last()[2]["attachments"]], ["tnp-deployment-blue.png"])

    async def test_the_model_refuses_what_the_rules_do_not_allow_and_keeps_the_plan(self) -> None:
        turn = self.turn
        view, _ = await turn.my_board("blue")
        view, _ = await turn.build(view, "worker", 4)
        self.assertEqual(turn.match().seat("blue").plan["build"], {"worker": 4})
        # Four Workers and a Mercenary is five from a Barracks of four.
        view, call = await turn.click(view, ("build", "mercenary"))
        self.assertIn("**Not done:**", call.text())
        self.assertIn("TNP 2.4", call.text())
        self.assertEqual(turn.match().seat("blue").plan["build"], {"worker": 4})

    async def test_an_attack_asks_its_target_first(self) -> None:
        turn = self.turn
        view, _ = await turn.my_board("blue")
        view, _ = await turn.click(view, ("step", "deployment"))
        view, _ = await turn.click(view, ("pile", "B"))
        self.assertFalse(turn.has(view, ("unit", "worker")))
        select = find_select(view, "Attack B's target")
        # The territories with a path now come first.
        paths = [option.description is None for option in select.options]
        self.assertEqual(paths, sorted(paths, reverse=True))
        self.assertIsNone(turn.match().seat("blue").plan)

    async def test_a_unit_button_adds_one_to_the_spot_shown_and_clear_empties_it(self) -> None:
        """The author, 2026-12-22: a unit's button adds one to the spot
        shown, and **Clear** the spot starts it again, its territory
        kept."""
        turn = self.turn
        view, _ = await turn.my_board("blue")
        view, _ = await turn.deploy(view, "A", {"worker": 2}, target="14")
        self.assertEqual(turn.match().seat("blue").plan["attacks"]["A"], {"target": "14", "units": {"worker": 2}})
        label = find_button(view, ("unit", "worker")).label
        self.assertIn("· 2 here ·", label)
        view, _ = await turn.click(view, ("clear", "pile"))
        self.assertEqual(turn.match().seat("blue").plan["attacks"], {})
        self.assertEqual(view.state.pile, "A")
        view, _ = await turn.click(view, ("unit", "worker"))
        self.assertEqual(turn.match().seat("blue").plan["attacks"]["A"], {"target": "14", "units": {"worker": 1}})

    async def test_deployment_help_says_how_deployment_works_to_the_clicker(self) -> None:
        """**Deployment help** under the Deployment step: the author's
        words, privately, with the panel and the plan left as they are."""
        turn = self.turn
        view, _ = await turn.my_board("blue")
        view, _ = await turn.click(view, ("step", "deployment"))
        _, call = await turn.click(view, ("help",))
        kind, _, kwargs = call.last()
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIsNone(kwargs.get("view"))
        self.assertTrue(call.text().startswith("**How deployment works**\n**Attack A and B** One attack each"))
        self.assertIn("**Battle** If your forces meet", call.text())
        self.assertIn("Smart Mines", call.text())
        self.assertNotIn("{unit:", call.text())
        self.assertIsNone(turn.match().seat("blue").plan)

    async def test_a_territory_goes_into_one_spot(self) -> None:
        """TNP 2.5: a target whose card is in another spot is not
        offered."""
        turn = self.turn
        view, _ = await turn.my_board("blue")
        view, _ = await turn.deploy(view, "A", {"worker": 1}, target="14")
        view, _ = await turn.click(view, ("pile", "B"))
        offered = {option.value for option in find_select(view, "Attack B's target").options}
        self.assertNotIn("14", offered)
        self.assertIn("13", offered)

    async def test_lock_in_with_a_step_empty_warns_first(self) -> None:
        turn = self.turn
        view, _ = await turn.my_board("blue")
        view, _ = await turn.build(view, "worker", 1)
        view, call = await turn.click(view, ("lock",))
        self.assertIn("**Before you lock in:** Your plan deploys nothing", call.text())
        self.assertFalse(turn.match().seat("blue").locked)
        view, call = await turn.click(view, ("back",))
        self.assertEqual(view.state.step, "deployment")
        view, call = await turn.click(view, ("lock",))
        view, call = await turn.click(view, ("lock", "anyway"))
        self.assertTrue(turn.match().seat("blue").locked)

    async def test_somebody_else_s_panel_answers_nobody_else(self) -> None:
        turn = self.turn
        view, _ = await turn.my_board("blue")
        item = find_button(view, ("build", "worker"))
        call = turn.interaction(turn.green)
        call.data = {"custom_id": item.custom_id, "component_type": 2}
        await view._scheduled_task(item, call)
        self.assertIn("its seat's player's alone", call.text())
        self.assertIsNone(turn.match().seat("blue").plan)

    async def test_a_lone_lock_in_edits_the_table_and_posts_nothing(self) -> None:
        turn = self.turn
        view, _ = await plan_blue(turn)
        mark = len(turn.channel.requests)
        view, call = await turn.lock(view)
        requests = turn.channel.since(mark)
        self.assertEqual([kind for kind, _, _ in requests], ["edit"])
        (_, message_id, kwargs) = requests[0]
        self.assertEqual(message_id, turn.game.table_message_id)
        self.assertIn("**Blue** (Alice) has locked in.", kwargs["content"])
        self.assertIn("**Green** (Bob) is planning.", kwargs["content"])
        # The map has not moved: the edit is the text alone.
        self.assertNotIn("attachments", kwargs)
        self.assertIn("You have locked in your production and deployment choices.", call.text())
        # The locked panel still says what the plan builds and costs.
        self.assertIn("Your plan:", call.text())
        self.assertIn("Currently producing: 2 Workers\n", call.text())
        self.assertIn("- It costs ", call.text())
        # Under it, its player board and its attack board, to Blue alone.
        self.assertEqual([one.filename for one in call.last()[2]["attachments"]],
                         ["tnp-board-blue.png", "tnp-deployment-blue.png"])
        self.assertIsNone(view)
        self.assertNotIn("Worker", turn.public())
        self.assertNotIn("tnp-deployment-blue.png", [
            getattr(one, "filename", None) for _, _, kwargs in turn.channel.requests
            for one in kwargs.get("attachments", []) + kwargs.get("files", []) + [kwargs.get("file")]
        ])

    async def test_a_whole_turn_from_infrastructure_to_cleanup(self) -> None:
        """
        The stop of step 6: Infrastructure and Deployment, March posting
        attack A then B -- area 14 taken by the unit Blue reveals and
        harvested, area 15 taken and harvested at once, area 13 taken --
        Production and Trade with both seats trading, Cleanup, and turn 2,
        through the panels alone. The requests the channel's bucket spent
        are counted.
        """
        turn = self.turn
        mark = len(turn.channel.requests)
        blue, _ = await plan_blue(turn)
        green, _ = await plan_green(turn)
        before_reveal = turn.public(mark)
        await turn.lock(blue)
        reveal = len(turn.channel.requests)
        _, call = await turn.lock(green)

        # March stops at area 14: Blue's pile holds two kinds of ground unit.
        sends = [one for one in turn.channel.since(reveal) if one[0] == "send"]
        self.assertEqual(len(sends), 2)
        first = sends[0][2]
        self.assertIn("Both seats have locked in.", first["content"])
        self.assertIn("reveal a ground unit from attack A to take area 14", first["content"])
        # Attack A's one picture so far, area 14, where March stopped, and
        # after it both deployment boards as everybody sees them there,
        # each a message of its own.
        self.assertEqual([one.filename for one in first["files"]], ["tnp-attack-A-14.png"])
        self.assertEqual([one.filename for one in sends[1][2]["files"]], ["tnp-spots.png"])
        self.assertFalse(sends[1][2]["allowed_mentions"].users)
        # The one asked is pinged, and nobody else may be.
        self.assertIn("<@101> Open **My board** to take your turn.", first["content"])
        # The button is under the post that asks, and under no other.
        self.assertIsInstance(first["view"], MyBoardView)
        self.assertEqual([one.label for one in first["view"].children], ["My board"])
        self.assertNotIn("view", sends[1][2])
        self.assertEqual([one.id for one in first["allowed_mentions"].users], [101])

        conquer, _ = await turn.my_board("blue")
        self.assertIsInstance(conquer, ConquerPanelView)
        answered = len(turn.channel.requests)
        await turn.click(conquer, ("reveal", "worker"))
        sends = [one[2]["content"] for one in turn.channel.since(answered) if one[0] == "send"]
        files = [[one.filename for one in kwargs.get("files", [])]
                 for kind, _, kwargs in turn.channel.since(answered) if kind == "send"]
        # A message an attack, each with its one picture -- A's two, B's
        # one -- the deployment boards on a message after each spot's
        # attacks, and after Production each seat's board: Discord shows several pictures
        # on one message as a cramped grid.
        self.assertEqual(files, [
            ["tnp-attack-A-14.png"], ["tnp-attack-A-15.png"], ["tnp-spots.png"],
            ["tnp-attack-B-13.png"], ["tnp-spots.png"], [],
            ["tnp-board-blue.png"], ["tnp-board-green.png"],
        ])
        # The rest of area 14's attack, area 15's, then B, then March's
        # end with Production.
        self.assertEqual(len(sends), 8)
        self.assertIn("**Blue** (Alice) reveals a Worker in attack A and takes area 14.", sends[0])
        self.assertIn("3 Worker harvest area 14: 3 blue minerals", sends[0])
        self.assertNotIn("area 15", sends[0])
        self.assertIn("**Green** (Bob) reveals a Worker in attack A and takes area 15.", sends[1])
        self.assertIn("harvest area 15: 3 blue minerals", sends[1])
        self.assertEqual(sends[2], "Both deployment boards in attack A.")
        self.assertIn("attack B", sends[3])
        self.assertIn("takes area 13", sends[3])
        self.assertEqual(sends[4], "Both deployment boards in attack B.")
        self.assertIn("March is over.", sends[5])
        self.assertIn("Production", sends[5])
        self.assertEqual(sends[6:], ["**Blue** (Alice)'s base after Production.",
                                     "**Green** (Bob)'s base after Production."])
        # Both seats are asked to trade: both pinged, on the message with
        # March's end alone, the boards after it pinging nobody.
        self.assertIn("<@101> <@202> Open **My board** to take your turn.", sends[5])
        self.assertEqual(["view" in one[2] for one in turn.channel.since(answered) if one[0] == "send"],
                         [False] * 5 + [True, False, False])
        pings = [one[2]["allowed_mentions"] for one in turn.channel.since(answered) if one[0] == "send"]
        self.assertEqual([one.id for one in pings[5].users], [101, 202])
        self.assertFalse(any(one.users for one in pings[:5] + pings[6:]))
        match = turn.match()
        self.assertEqual(match.phase, "trade")
        self.assertEqual({area: match.controller(area) for area in ("13", "14", "15")},
                         {"13": "blue", "14": "blue", "15": "green"})

        blue_trade, _ = await turn.my_board("blue")
        self.assertIsInstance(blue_trade, TradePanelView)
        blue_trade, call = await turn.click(blue_trade, ("materials", "All"))
        self.assertIn("Your trade: 3 blue minerals for materials -- gaining 6 materials.", call.text())
        await turn.click(blue_trade, ("lock",))
        green_trade, _ = await turn.my_board("green")
        green_trade, _ = await turn.click(green_trade, ("gold", "All"))
        traded = len(turn.channel.requests)
        _, call = await turn.click(green_trade, ("lock",))
        (last,) = [one[2]["content"] for one in turn.channel.since(traded) if one[0] == "send"]
        # The message that opens turn 2 carries the map and is the table
        # from then on: its buttons, and the old one left alone.
        ((_, opened_id, opened),) = [one for one in turn.channel.since(traded) if one[0] == "send"]
        self.assertEqual(opened["file"].filename, "tnp-map.png")
        self.assertIs(type(opened["view"]), TableView)
        self.assertEqual([one.id for one in opened["allowed_mentions"].users], [101, 202])
        self.assertEqual(turn.game.table_message_id, opened_id)
        self.assertEqual(turn.channel.since(traded)[-1][0], "send")
        self.assertTrue(last.endswith("<@101> <@202> Open **My board** to take your turn."), last)
        self.assertIn("**Blue** (Alice) trades 3 blue minerals for 6 materials.", last)
        self.assertIn("**Green** (Bob) trades 3 blue minerals for 3 gold.", last)
        self.assertIn("**Turn 2**: Infrastructure and Deployment", last)
        self.assertNotIn("Turn 2: Infrastructure", last)
        self.assertIn("**Blue** (Alice) is planning.", last)
        # The clicker's panel is turn 2's plan, its board drawn again.
        self.assertIsInstance(call.view(), PlanPanelView)
        self.assertEqual(call.last()[0], "original.edit")
        self.assertIn("attachments", call.last()[2])

        match = turn.match()
        self.assertEqual((match.turn, match.phase), (2, "plan"))
        self.assertEqual(match.seat("blue").pool["materials"], 5 - 2 + 6)
        self.assertEqual(match.seat("green").pool["gold"], 3)
        self.assertEqual(match.seat("blue").available.get("worker"), 3 + 2)

        # Nothing of either plan was in public before the reveal.
        for word in ("Worker", "Mercenary", "area 13", "area 14", "area 15"):
            self.assertNotIn(word, before_reveal)

        # The whole turn's spend from the channel's bucket: every send
        # and every edit through the channel, from the first plan click
        # to turn 2.
        kinds = [kind for kind, _, _ in turn.channel.since(mark)]
        self.assertEqual(kinds.count("send"), 11)
        self.assertEqual(kinds.count("edit"), 4)
        self.assertEqual(len(kinds), 15)

        # Turn 2's first lock-in edits the new table: the trades that
        # ended turn 1 stay above its words, and whoever is asked below.
        locked = len(turn.channel.requests)
        plan, _ = await turn.my_board("blue")
        await turn.lock(plan)
        for task in turn.cog.boards.pending_tasks():
            await task
        ((kind, edited, edit),) = turn.channel.since(locked)
        self.assertEqual((kind, edited), ("edit", opened_id))
        self.assertIn("trades 3 blue minerals for 6 materials.", edit["content"])
        self.assertIn("**Blue** (Alice) has locked in.", edit["content"])
        self.assertIn("Open **My board** to take your turn.", edit["content"])
        # Once the turn has moved on, nobody is asked for a plan.
        moved = turn.match()
        moved.phase = "march"
        self.assertNotIn("to take your turn", turn.cog.table_text(turn.game, moved))
        # And what the table opened with is on the record, for a restart.
        self.assertEqual(TnpGame.from_dict(turn.game.to_dict()).table_post, turn.game.table_post)

    async def test_production_shows_both_boards_where_nobody_trades(self) -> None:
        """With nothing to trade the turn runs on to the next one in the
        same call: the boards go up as Production left them, before the
        post that opens turn 2."""
        turn = self.turn
        blue, _ = await turn.my_board("blue")
        blue, _ = await turn.build(blue, "mercenary", 1)
        await turn.lock(blue)
        green, _ = await turn.my_board("green")
        self.assertNotIn("after Production", turn.public())
        mark = len(turn.channel.requests)
        await turn.lock(green)
        boards = [call.args[1] for call in tnp_turns.render_board.call_args_list][-2:]
        self.assertEqual([one.seat for one in boards], ["blue", "green"])
        self.assertEqual([one.available["mercenary"] for one in boards], [4, 3])
        self.assertFalse(any(one.queued or one.queued_units for one in boards))
        sends = [one[2] for one in turn.channel.since(mark) if one[0] == "send"]
        names = [[one.filename for one in sent.get("files", [])] or [sent["file"].filename]
                 for sent in sends[-3:]]
        self.assertEqual(names, [["tnp-board-blue.png"], ["tnp-board-green.png"], ["tnp-map.png"]])
        self.assertEqual((turn.match().turn, turn.match().phase), (2, "plan"))


class TnpTurnRestartTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_restart_mid_phase_keeps_both_plans(self) -> None:
        turn = Turn()
        try:
            await turn.load()
            await turn.started()
            await plan_blue(turn)
            await plan_green(turn)
            saved = {
                game_id: TnpGame.from_dict(json.loads(json.dumps(game.to_dict())))
                for game_id, game in turn.cog.games.items()
            }
            turn.cog.boards.shutdown()
            turn.cog = Tnp(turn.bot)
            await turn.load(saved)
            self.assertEqual(turn.match().seat("blue").plan["attacks"]["A"],
                             {"target": "14", "units": {"worker": 3, "mercenary": 1}})
            self.assertEqual(turn.match().seat("green").plan["defense"], {"green_base": {"mercenary": 3}})
            blue, _ = await turn.my_board("blue")
            self.assertIsInstance(blue, PlanPanelView)
            green, _ = await turn.my_board("green")
            # And the plans lock in as saved.
            await turn.lock(blue)
            await turn.lock(green)
            self.assertEqual(turn.match().phase, "march")
        finally:
            turn.close()


if __name__ == "__main__":
    unittest.main()
