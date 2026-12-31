"""
A Codex turn through the cog, with Discord faked (docs/codex-bot.md,
step 4): the active player's panel, opened from **My hand**, with the
turn's lines over it; the turn message edited in place through the gate
once per action, and the panel edited in place; the turn's end -- the
old message standing without its buttons, the new one posted, the
finished turn pinned, the panel of the player whose turn ended become
the tech picker; the
tech choice answered while the other player's panel is open; a stale
panel refused with the driver's words; and the two undos.

**The requests per click are counted here** (`tests/codex_cog_fakes.py`
logs every request by route): the channel's bucket against the
interaction's own webhook, which spends nothing from it
(docs/design/rate-limits.md; docs/design/codex.md, "The turn on
Discord").
"""

from __future__ import annotations

import datetime
import unittest
from types import SimpleNamespace
from unittest import mock

import discord

from codex import history
from codex.flow.driver import STALE_CLICK
from codex.game import GameStatus
from codex.prompts import PendingPrompt, PromptKind
from codex_cog_fakes import Table, find_select
from codex_cog_fakes import labels as buttons
from codex_positions import hero_in_play, put
from cogs.codex.core import TURN_LOG_HEADING
from cogs.codex_helpers import card_name
from cogs.codex_views.turn import END_OF_TURN, OPPONENT_STARTED, UNDO_MENU
from cogs.codex_views import (
    NOT_YOUR_PANEL,
    CodexBrowser,
    ConcedeConfirmView,
    HandView,
    PatrolView,
    FullLogView,
    RematchView,
    TechChoiceView,
    TechSavedView,
    TechConfirmView,
    TechGateView,
    TurnMessageView,
    TurnPanelView,
    UndoConfirmView,
    UndoView,
    acknowledge_privately,
    hand_numbers,
    picks_listed,
)

CHANNEL_REQUESTS = ("send", "edit", "pin", "unpin", "delete")


#: A click whose panel is drawn again, on the click's own webhook:
#: deferred -- before the picture is drawn, and while the turn message is
#: brought up to date where the click put something in public -- then
#: the panel clicked edited in place (`TurnsMixin.put_panel`).
PANEL_EDITED = ["response.defer", "original.edit"]

#: A click that posted a turn message -- the turn's end, or its main
#: phase opened: deferred, then the panel sent afresh under the new post
#: and the one clicked deleted, since an ephemeral message stays where it
#: was first sent (`TurnsMixin.answer_panel`'s `fresh`).
PANEL_SENT_UNDER = ["response.defer", "followup.send", "original.delete"]

#: **My deck** and **Codex**: the click deferred as a private message
#: before the picture is drawn, the picture its follow-up
#: (`acknowledge_privately`).
PRIVATELY_DEFERRED = ["response.defer", "followup.send"]
#: That defer's arguments: the "thinking" message the clicker alone sees.
#: Made public, it would be a placeholder posted in the game's channel.
PRIVATE_DEFER = {"ephemeral": True, "thinking": True}


def channel_requests(table: Table, mark: int) -> list[tuple[str, int]]:
    return [(kind, message_id) for kind, message_id, _ in table.game_channel.since(mark)
            if kind in CHANNEL_REQUESTS]


def edited(table: Table, message_id: int) -> list[tuple[str, int]]:
    """The turn message edited in place through the gate: the one
    request of the channel's an action spends."""
    return [("edit", message_id)]


def playable(view) -> list[str]:
    return [row.slug for row in view.prompt.options.playable if row.allowed]


def menus(view) -> list[discord.ui.Select]:
    return [item for item in view.children if isinstance(item, discord.ui.Select)]


def cards_pictured(call) -> int:
    """How many cards the codex picture a panel edit carries has room
    for: its columns times its rows -- every place filled for the
    standard game's Tech I (six), Tech II & III (eighteen) and spells
    (twelve)."""
    from PIL import Image

    from codex.render import CODEX_CARD

    (picture,) = call.last("original.edit")[2]["attachments"]
    picture.fp.seek(0)
    with Image.open(picture.fp) as image:
        width, height = image.size
    picture.fp.seek(0)
    return ((width - 14) // (CODEX_CARD[0] + 14)) * ((height - 14) // (CODEX_CARD[1] + 14))


async def pick_tech(table: Table, picker, count=None, who=None):
    """Picks made the way the picker takes them, one card a click (the
    author, 2026-10-10): the first card its first menu offers, `count`
    times -- the prompt's most by default -- each the picker's own
    edit. The last click is returned, whose view is the picker with
    every pick made."""
    count = picker.prompt.options.maximum if count is None else count
    call, view = None, picker
    for _ in range(count):
        call = await table.choose(view, "Choose", view.menus[0].options[0].value, who=who)
        view = call.view()
    return call


class TurnTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.table = Table()
        self.addCleanup(self.table.close)
        self.game = await self.table.started()

    def assertNothingWentWrong(self, call) -> None:
        for kind, args, kwargs in call.answers:
            text = kwargs.get("content") or (args[0] if args else "") or ""
            self.assertNotIn("Something went wrong", text)

    def assertPrivatelyDeferred(self, call) -> None:
        """Acknowledged privately before its picture, which is the
        follow-up (`acknowledge_privately`)."""
        self.assertEqual([answer[0] for answer in call.answers], PRIVATELY_DEFERRED)
        self.assertEqual(call.answers[0][2], PRIVATE_DEFER)

    async def attack(self, view, ref: str):
        """**Attack...** turns the panel into what may attack; then the
        attacker's own button."""
        opened = (await self.table.press(view, "Attack...")).view()
        return await self.table.press(opened, ("attack", ref))

    async def end_turn(self, patrol: str | None = None):
        """End the active player's main phase and lock the patrol --
        `patrol`, a ref, as squad leader -- from a fresh panel."""
        _, view = await self.table.panel()
        call = await self.table.press(view, "End main phase")
        view = call.view()
        if patrol is not None:
            view = (await self.table.choose(view, "Who patrols", patrol)).view()
        lock = await self.table.press(view, "Lock in patrol zone")
        self.assertNothingWentWrong(lock)
        return lock


class PanelTests(TurnTestCase):
    async def test_my_hand_opens_the_panel_for_the_active_player(self) -> None:
        call, view = await self.table.panel()
        self.assertEqual([answer[0] for answer in call.answers], PRIVATELY_DEFERRED)
        self.assertEqual(call.answers[0][2], PRIVATE_DEFER)
        kind, _, kwargs = call.last()
        self.assertTrue(kwargs["ephemeral"])
        self.assertIsInstance(view, TurnPanelView)
        self.assertTrue(kwargs["files"][0].filename.startswith("codex-hand-"))
        # The other player's My hand is their hand, with My deck and
        # Codex to press.
        theirs = await self.table.turn_button("hand", self.table.waiting)
        self.assertEqual([answer[0] for answer in theirs.answers], PRIVATELY_DEFERRED)
        self.assertEqual(theirs.answers[0][2], PRIVATE_DEFER)
        self.assertEqual([item.label for item in theirs.view().children],
                         ["My deck", "Codex", "Show board", "Concede"])
        self.assertTrue(theirs.last()[2]["file"].filename.startswith("codex-hand-"))

    async def test_an_empty_hand_is_no_picture(self) -> None:
        """No cards in hand, no picture -- on the panel or the other
        player's My hand -- rather than a card-sized "No cards in hand"
        (the author, 2026-10-13)."""
        match = self.table.match
        for player in match.players:
            player.hand = []
        self.table.cog.service.persist(self.game, match)
        call, _ = await self.table.panel()
        self.assertNothingWentWrong(call)
        self.assertNotIn("files", call.last()[2])
        theirs = await self.table.turn_button("hand", self.table.waiting)
        self.assertNothingWentWrong(theirs)
        kwargs = theirs.last()[2]
        self.assertNotIn("file", kwargs)
        self.assertNotIn("files", kwargs)

    async def test_the_turns_lines_are_over_the_panel_and_the_hand(self) -> None:
        """The turn's lines so far, quoted, at the head of the panel and
        of the other player's hand (the author, 2026-10-12: "add the
        turn log to the ephemeral message with the hand") -- the turn
        message's lines, so what the opponent did reads beside the hand."""
        _, view = await self.table.panel()
        call = await self.table.press(view, ("play", playable(view)[0]))
        self.assertNothingWentWrong(call)
        lines = [self.table.cog.render_text(line, self.game)
                 for line in self.table.cog.turn_lines[self.game.game_id]]
        self.assertTrue(any("plays" in line for line in lines), lines)
        log = "\n".join([TURN_LOG_HEADING, *("> " + line for line in lines)])
        self.assertTrue(call.last("original.edit")[2]["content"].startswith(log + "\n\n"))
        theirs = await self.table.turn_button("hand", self.table.waiting)
        text = theirs.last()[1][0]
        self.assertTrue(text.startswith(log + "\n\n"), text)
        self.assertIn("Your hand", text.partition("\n\n")[2])

    async def test_no_other_ephemeral_message_carries_the_turns_lines(self) -> None:
        """Only the hand message carries the turn's lines (the author,
        2026-10-12: "Not in any other ephemeral messages"): a panel
        pictured with a side of the board -- the defender -- does not,
        nor the deck or the codex opened beside the hand."""
        self.assertTrue(self.table.cog.turn_lines.get(self.game.game_id))
        _, view = await self.table.panel()
        for which in ("My deck", "Codex"):
            call = await self.table.press(view, which)
            self.assertNothingWentWrong(call)
            self.assertNotIn(TURN_LOG_HEADING, call.text(), which)
        defender = PendingPrompt(PromptKind.CHOOSE_DEFENDER, "Choose a defender.", self.table.match.active)
        self.assertNotIn(TURN_LOG_HEADING, self.table.cog.panel_caption(self.game, defender))
        hand = PendingPrompt(PromptKind.MAIN_ACTION, "Your main phase.", self.table.match.active)
        self.assertIn(TURN_LOG_HEADING, self.table.cog.panel_caption(self.game, hand))

    async def test_an_unmoved_board_is_not_drawn_again(self) -> None:
        """The board is drawn again only where what it is drawn from has
        changed -- not the match's history -- so a click that only says
        something costs the gate a text edit and no drawing."""
        cog = self.table.cog
        match = self.table.match
        # The class's own, under the table's stand-in for the pictures.
        draw_board = type(cog).render_match_png
        with mock.patch("cogs.codex.presentation.render_board_mapped",
                        return_value=(b"board", {"regions": []})) as draw:
            await draw_board(cog, self.game, match)
            match.journal.append({"action": {"kind": "said only"}})
            self.assertEqual(await draw_board(cog, self.game, match), b"board")
            self.assertEqual(draw.call_count, 1)
            match.player(match.active).gold += 1
            await draw_board(cog, self.game, match)
            self.assertEqual(draw.call_count, 2)

    async def test_a_long_turn_folds_its_earliest_lines_on_the_panel(self) -> None:
        """Past Discord's 2000 characters the earliest lines fold into
        "and n more", as on the turn message; the panel's own words are
        never cut. Where this process has not seen the turn's lines --
        after a restart -- the panel is its own words alone."""
        cog = self.table.cog
        cog.turn_lines[self.game.game_id] = [f"Line {n} " + "x" * 90 for n in range(40)]
        call, _ = await self.table.panel()
        text = call.last()[2].get("content") or call.last()[1][0]
        self.assertLessEqual(len(text), 2000)
        self.assertIn("more*", text)
        self.assertIn("Line 39 ", text)
        self.assertNotIn("Line 0 ", text)
        cog.turn_lines.pop(self.game.game_id)
        call, _ = await self.table.panel()
        own = call.last()[2].get("content") or call.last()[1][0]
        self.assertNotIn(TURN_LOG_HEADING, own)
        self.assertTrue(text.endswith(own), text[-80:])

    async def full_log(self):
        """**Full log** pressed on the turn message by the player whose
        turn it is not: the click, and the view its message carries."""
        view = TurnMessageView(self.table.cog, self.game.game_id)
        call = await self.table.press(view, "Full log", who=self.table.waiting)
        self.assertNothingWentWrong(call)
        self.assertTrue(call.last()[2]["ephemeral"])
        self.assertIsInstance(call.last()[2]["view"], FullLogView)
        return call, call.last()[2]["view"]

    async def step(self, view, emoji: str) -> str:
        """One of the log's page buttons pressed: the page it turned to."""
        button = next(one for one in view.steps if str(one.emoji) == emoji)
        call = self.table.interaction(self.table.waiting)
        await view._scheduled_task(button, call)
        self.assertNothingWentWrong(call)
        self.assertEqual(call.last()[2]["content"], view.text)
        return view.text

    async def test_full_log_shows_what_the_turn_message_folds(self) -> None:
        """**Full log** on the turn message: every line the turn has said,
        nothing folded, to the clicker alone, in as many pages as
        Discord's 2000 characters need, spending nothing public."""
        cog = self.table.cog
        cog.turn_lines[self.game.game_id] = [f"Line {n} " + "x" * 90 for n in range(40)]
        self.assertIn("more*", cog.turn_text(self.game))
        mark = len(self.table.game_channel.requests)
        _, view = await self.full_log()
        texts = [view.text]
        while not view.steps[-1].disabled:
            texts.append(await self.step(view, "▶"))
        self.assertEqual(len(self.table.game_channel.requests), mark)
        self.assertGreater(len(texts), 1)
        for text in texts:
            self.assertLessEqual(len(text), 2000)
        whole = "\n".join(texts)
        self.assertNotIn("more*", whole)
        for n in range(40):
            self.assertIn(f"Line {n} ", whole)
        # **Post in channel**: the whole of the turn being read, in
        # public, one channel message a page, and once.
        posted = await self.table.press(view, "Post in channel", who=self.table.waiting)
        self.assertNothingWentWrong(posted)
        self.assertTrue(view.post_button.disabled)
        public = self.table.game_channel.requests[mark:]
        self.assertEqual([request[2].get("content") or request[1][0] for request in public], texts)

    async def test_full_log_pages_through_the_turns(self) -> None:
        """**Full log** holds every turn of the game, before a restart and
        after one. It opens on the turn before while the current one has
        said nothing, and on the current one once it has spoken."""
        game_id = self.game.game_id
        first = self.table.match.turn
        for said in ("Said first.", "Said second."):
            self.table.cog.turn_lines[game_id].append(said)
            await self.end_turn()
        self.assertEqual(self.table.match.turn, first + 2)
        self.table.cog.turn_lines[game_id] = []
        await self.table.cog.refresh_match_image(self.game)
        for restart in (False, True):
            if restart:
                self.table.restart()
            _, view = await self.full_log()
            self.assertTrue(view.text.startswith(f"**Turn {first + 1}**"), view.text)
            self.assertIn("Said second.", view.text)
            last = await self.step(view, "▶")
            self.assertTrue(last.startswith(f"**Turn {first + 2}**"), last)
            self.assertIn("Nothing has happened in this turn yet", last)
            self.assertNotIn("restarted", last)
            self.assertTrue(view.steps[-1].disabled)
            await self.step(view, "◀")
            back = await self.step(view, "◀")
            self.assertTrue(back.startswith(f"**Turn {first}**"), back)
            self.assertIn("Said first.", back)
            self.assertTrue(view.steps[0].disabled)
        # The turn being read is the one posted, whatever is current.
        mark = len(self.table.game_channel.requests)
        await self.table.press(view, "Post in channel", who=self.table.waiting)
        (public,) = self.table.game_channel.requests[mark:]
        self.assertIn("Said first.", public[2].get("content") or public[1][0])
        self.table.cog.turn_lines[game_id] = ["Said third."]
        self.assertIn("Said third.", await self.step(view, "⏭"))
        _, view = await self.full_log()
        self.assertIn("Said third.", view.text)

    async def test_a_turn_taken_back_is_not_paged_to_twice(self) -> None:
        """After an undo to the turn before, that turn is the current one
        and its old log is gone from the pages; ending again replaces it."""
        cog, game_id = self.table.cog, self.game.game_id
        first = self.table.match.turn
        cog.turn_lines[game_id].append("Taken back.")
        await self.end_turn()
        self.assertIn(first, [one["turn"] for one in cog.logged_turns(self.game)][:-1])
        result = cog.service.undo_to_previous_turn(game_id)
        self.assertEqual(result.match.turn, first)
        cog.turn_lines[game_id] = ["Played again."]
        turns = cog.logged_turns(self.game)
        self.assertEqual([one["turn"] for one in turns], [first])
        await self.end_turn()
        self.assertEqual([one["turn"] for one in cog.past_turns[game_id]], [first])
        self.assertIn("Played again.", cog.past_turns[game_id][0]["lines"])
        self.assertNotIn("Taken back.", cog.past_turns[game_id][0]["lines"])

    async def test_the_turns_lines_outlive_a_restart(self) -> None:
        """The turn's lines are written to disk with the turn message
        (`keep_turn_lines`), so after a restart the turn message's text
        and the panel's log are still the turn's. A restart with no file
        to read them back from says the log was lost."""
        cog = self.table.cog
        cog.turn_lines[self.game.game_id] = [f"Line {n} " + "x" * 90 for n in range(40)]
        await cog.refresh_match_image(self.game)
        self.table.restart()
        cog = self.table.cog
        self.assertEqual(cog.turn_lines[self.game.game_id][0], "Line 0 " + "x" * 90)
        self.assertIn("Line 39 ", cog.turn_text_or_none(self.game))
        call, _ = await self.table.panel()
        self.assertIn(TURN_LOG_HEADING, call.last()[2].get("content") or call.last()[1][0])
        _, view = await self.full_log()
        self.assertIn("Line 0 ", view.text)
        self.table.restart(lose_turn_log=True)
        self.assertNotIn(self.game.game_id, self.table.cog.turn_lines)
        _, view = await self.full_log()
        self.assertIn("restarted", view.text)

    async def test_my_deck_answers_beside_the_hand_the_panel_and_the_tech_picker(self) -> None:
        """**My deck** -- on the turn message, under the other player's
        hand, on the panel, on the tech picker and its confirmation --
        answers with a message
        of its own, ephemeral, the deck pictured, and spends nothing
        public; the panel it was pressed on is left as it is."""
        seat = self.table.match.active
        _, view = await self.table.panel()
        mark = len(self.table.game_channel.requests)
        call = await self.table.press(view, "My deck")
        self.assertNothingWentWrong(call)
        # Deferred privately before the picture is drawn, so the draw
        # and the upload never outlast Discord's three seconds.
        self.assertEqual([answer[0] for answer in call.answers], PRIVATELY_DEFERRED)
        self.assertEqual(call.answers[0][2], PRIVATE_DEFER)
        kwargs = call.last()[2]
        self.assertTrue(kwargs["ephemeral"])
        self.assertNotIn("view", kwargs)
        self.assertTrue(kwargs["file"].filename.startswith("codex-deck-"))
        deck = self.table.cog.engine.own_deck(self.table.match, seat)
        self.assertEqual(call.text(), f"Total cards in deck: {deck.size}.")
        self.assertEqual(channel_requests(self.table, mark), [])

        # On the turn message, for either player, whoever's turn it is.
        for who in (self.table.active, self.table.waiting):
            public = await self.table.turn_button("deck", who)
            self.assertNothingWentWrong(public)
            self.assertPrivatelyDeferred(public)
            self.assertTrue(public.last()[2]["ephemeral"])
            self.assertTrue(public.last()[2]["file"].filename.startswith("codex-deck-"))
        self.assertEqual(channel_requests(self.table, mark), [])

        theirs = (await self.table.turn_button("hand", self.table.waiting)).view()
        under = await self.table.press(theirs, "My deck")
        self.assertPrivatelyDeferred(under)
        self.assertTrue(under.last()[2]["file"].filename.startswith("codex-deck-"))

        await self.end_turn()
        picker = (await self.table.turn_button("tech", self.table.waiting)).view()
        self.assertIsInstance(picker, TechChoiceView)
        call = await self.table.press(picker, "My deck")
        self.assertNothingWentWrong(call)
        self.assertPrivatelyDeferred(call)
        self.assertTrue(call.last()[2]["file"].filename.startswith("codex-deck-"))

    async def test_codex_answers_beside_the_hand_and_the_panel(self) -> None:
        """**Codex** -- on the panel and under the other player's hand --
        answers as the turn message's does: the clicker's codex in a
        message of its own, ephemeral, whole, and spends nothing
        public; the panel it was pressed on is left as it is."""
        _, view = await self.table.panel()
        mark = len(self.table.game_channel.requests)
        call = await self.table.press(view, "Codex")
        self.assertNothingWentWrong(call)
        self.assertEqual([answer[0] for answer in call.answers], PRIVATELY_DEFERRED)
        self.assertEqual(call.answers[0][2], PRIVATE_DEFER)
        kwargs = call.last()[2]
        self.assertTrue(kwargs["ephemeral"])
        self.assertIsInstance(kwargs["view"], CodexBrowser)
        self.assertTrue(kwargs["file"].filename.startswith("codex-everything-"))
        self.assertEqual(channel_requests(self.table, mark), [])

        theirs = (await self.table.turn_button("hand", self.table.waiting)).view()
        call = await self.table.press(theirs, "Codex")
        self.assertNothingWentWrong(call)
        self.assertPrivatelyDeferred(call)
        self.assertIsInstance(call.last()[2]["view"], CodexBrowser)
        self.assertNotEqual(call.last()[2]["view"].seat, self.table.match.active)
        self.assertEqual(channel_requests(self.table, mark), [])

    async def test_an_action_edits_the_turn_message_and_the_panel_in_place(self) -> None:
        """**The count per click**: the turn message edited in place
        through the gate -- one of the channel's -- and, on the click's
        own webhook, the defer and the panel clicked edited in place
        (the author, 2026-10-12, going back on posting both again). The
        message keeps its buttons."""
        _, view = await self.table.panel()
        old = self.game.turn_message_id
        mark = len(self.table.game_channel.requests)
        call = await self.table.press(view, ("play", playable(view)[0]))
        self.assertNothingWentWrong(call)
        self.assertEqual([answer[0] for answer in call.answers], PANEL_EDITED)
        self.assertIsInstance(call.view(), TurnPanelView)
        self.assertEqual(self.game.turn_message_id, old)
        self.assertEqual(channel_requests(self.table, mark), edited(self.table, old))
        written = self.table.game_channel.since(mark)[0][2]
        self.assertIsInstance(written["view"], TurnMessageView)
        self.assertIn("plays", written["content"])

    async def test_what_an_actions_panel_costs_is_logged(self) -> None:
        """One INFO line for the panel a click puts up, with what its
        picture cost to draw and the panel to send; the console's answer
        to "slow" (docs/design/codex.md, "The board on Discord")."""
        _, view = await self.table.panel()
        with self.assertLogs("cogs.codex", level="INFO") as logs:
            call = await self.table.press(view, ("play", playable(view)[0]))
        self.assertNothingWentWrong(call)
        lines = [line for line in logs.output if "Codex game #" in line]
        self.assertEqual(len(lines), 1)
        self.assertRegex(
            lines[0],
            r"the panel's picture drawn in \d+ ms \(\d+ KB\); the panel edited in place in \d+ ms$",
        )

    async def test_a_choice_that_changes_nothing_public_spends_nothing(self) -> None:
        """Ending the main phase moves nothing a board draws and says
        nothing: the panel turns to the patrol lock, and the channel
        hears nothing."""
        _, view = await self.table.panel()
        mark = len(self.table.game_channel.requests)
        call = await self.table.press(view, "End main phase")
        self.assertIsInstance(call.view(), PatrolView)
        self.assertEqual(channel_requests(self.table, mark), [])

    async def test_a_click_by_anybody_else_is_refused_privately(self) -> None:
        _, view = await self.table.panel()
        before = self.table.match.to_dict()
        call = await self.table.press(view, "End main phase", who=self.table.waiting)
        kind, args, kwargs = call.last()
        self.assertEqual(kind, "response.send")
        self.assertTrue(kwargs["ephemeral"])
        self.assertEqual(args[0], NOT_YOUR_PANEL)
        self.assertEqual(self.table.match.to_dict(), before)

    async def test_a_stale_panel_is_refused_with_the_drivers_words(self) -> None:
        _, first = await self.table.panel()
        _, second = await self.table.panel()
        await self.table.press(first, "End main phase")
        call = await self.table.press(second, ("play", playable(second)[0]))
        kind, args, kwargs = call.last()
        self.assertTrue(kwargs["ephemeral"])
        self.assertEqual(args[0], STALE_CLICK[PromptKind.MAIN_ACTION])
        self.assertEqual(self.table.match.phase, "patrol")

    async def test_the_main_phase_is_rows_of_buttons(self) -> None:
        """No menu in the main phase (the author, 2026-10-09): the hand a
        button per card, numbered as the picture numbers it and disabled
        where it may not be played; a building a button; **Attack...**
        turning the panel into what may attack, one button each, with
        **Back** -- and spending nothing public to open."""
        match = self.table.match
        seat = match.active
        attacker = put(match, seat, "older_brother")
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        self.assertFalse([item for item in view.children if isinstance(item, discord.ui.Select)])
        options = view.prompt.options
        numbers = hand_numbers(options)
        cards = [item for item in view.children if (item.choice or ("",))[0] == "play"]
        self.assertEqual([item.choice[1] for item in cards], [row.slug for row in options.playable])
        self.assertEqual([item.disabled for item in cards],
                         [not row.allowed for row in options.playable])
        for item in cards:
            self.assertTrue(item.label.startswith(f"{numbers[item.choice[1]]}. "), item.label)
        builds = [item.choice[1] for item in view.children if (item.choice or ("",))[0] == "build"]
        self.assertEqual(builds, [row.building for row in options.buildings if row.allowed])
        # My deck, Codex, Show board, Undo..., End main phase and Concede
        # are the panel's last buttons, in that order (the author,
        # 2026-10-09; Codex 2026-10-10; Show board 2026-10-15; Concede
        # 2026-10-18).
        self.assertEqual([item.label for item in view.children[-6:]],
                         ["My deck", "Codex", "Show board", "Undo...", "End main phase", "Concede"])
        self.assertEqual(view.children[-1].row, max(item.row for item in view.children))
        mark = len(self.table.game_channel.requests)
        opened = await self.table.press(view, "Attack...")
        # The side of the board drawn for it, so acknowledged first.
        self.assertEqual([answer[0] for answer in opened.answers], PANEL_EDITED)
        self.assertEqual(channel_requests(self.table, mark), [])
        attacking = opened.view()
        self.assertEqual([item.choice for item in attacking.children if item.choice],
                         [("attack", attacker.ref)])
        back = (await self.table.press(attacking, "Back")).view()
        self.assertIs(back.prompt.kind, PromptKind.MAIN_ACTION)
        self.assertTrue([item for item in back.children if (item.choice or ("",))[0] == "play"])

    async def test_a_unit_moments_peace_holds_back_is_greyed_with_why(self) -> None:
        """A unit that would attack but for the opponent's Moment's Peace
        is on **Attack...** greyed, with the card's name, and never
        chosen (the author, 2026-10-29); **Attack...** opens for it
        though nothing else may attack."""
        match = self.table.match
        seat = match.active
        held = put(match, seat, "older_brother")
        for foe in self.table.cog.engine.opponents(match, seat):
            match.player(foe).peace = True
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        attacking = (await self.table.press(view, "Attack...")).view()
        greyed = [item for item in attacking.children if item.label.endswith(": Moment's Peace")]
        self.assertEqual(len(greyed), 1, [item.label for item in attacking.children])
        self.assertTrue(greyed[0].label.startswith(card_name(held.slug)), greyed[0].label)
        self.assertTrue(greyed[0].disabled)
        self.assertEqual([item.choice for item in attacking.children if item.choice], [])

    async def test_the_next_tech_building_says_why_it_waits(self) -> None:
        """A refused next tech building is on the board's row, disabled
        with why; one further up is not."""
        match = self.table.match
        seat = match.active
        match.player(seat).workers = 5
        match.player(seat).gold = 9
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        labels = [item.label for item in view.children]
        waiting = [item for item in view.children if item.label.startswith("Build Tech")]
        self.assertEqual([item.label for item in waiting],
                         ["Build Tech I (1 gold): needs 6 workers"], labels)
        self.assertTrue(waiting[0].disabled)
        self.assertNotIn("Nothing can be built now", labels)

    async def test_a_panel_edited_in_place_keeps_its_hand_picture(self) -> None:
        """**Back** from hiring puts the main phase up again over the
        same hand: the picture the message already carries is kept, not
        uploaded again (`kept_pictures`); a message carrying some other
        picture gets the file."""
        call, view = await self.table.panel()
        uploaded = call.last()[2]["files"][0].filename
        hiring = (await self.table.press(view, "Hire worker")).view()
        back = await self.table.press(hiring, "Back")
        self.assertEqual([answer[0] for answer in back.answers], PANEL_EDITED)
        (kept,) = back.last("original.edit")[2]["attachments"]
        self.assertNotIsInstance(kept, discord.File)
        self.assertEqual(kept.filename, uploaded)
        # A message carrying some other picture gets this one uploaded.
        stale = self.table.interaction(self.table.active)
        stale.message.attachments = [SimpleNamespace(filename="codex-hand-000000000000.webp")]
        await self.table.cog.show_panel(stale, self.game, self.table.match, self.table.match.active,
                                        edit=True)
        (fresh,) = stale.last("original.edit")[2]["attachments"]
        self.assertIsInstance(fresh, discord.File)
        self.assertEqual(fresh.filename, uploaded)

    async def test_hire_offers_the_hand_as_buttons(self) -> None:
        """**Hire worker** turns the panel into the hand, a button per
        card numbered as the picture, under the question the menu's
        placeholder used to carry, with **Back**."""
        _, view = await self.table.panel()
        opened = await self.table.press(view, "Hire worker")
        self.assertEqual([answer[0] for answer in opened.answers], ["response.edit"])
        self.assertIn("Pick a card to trash", opened.last()[2]["content"])
        hiring = opened.view()
        options = view.prompt.options
        numbers = hand_numbers(options)
        cards = [item for item in hiring.children if getattr(item, "choice", None)]
        self.assertEqual([item.choice for item in cards],
                         [("hire", row.slug) for row in options.playable])
        for item in cards:
            self.assertTrue(item.label.startswith(f"{numbers[item.choice[1]]}. "), item.label)
        back = (await self.table.press(hiring, "Back")).view()
        self.assertIs(back.prompt.kind, PromptKind.MAIN_ACTION)

    async def test_level_up_opens_the_levels_to_choose_from(self) -> None:
        """**Level up...** opens every level up to the hero's last, a
        button each with its cost and those the gold does not reach
        greyed out, and one click on a level buys every level up to it
        (the author, 2026-10-15)."""
        match = self.table.match
        seat = match.active
        hero_in_play(match, seat)
        match.player(seat).gold = 3
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        slug = match.player(seat).hero.slug
        opened = await self.table.press(view, ("open_level", slug))
        self.assertNothingWentWrong(opened)
        self.assertEqual(self.table.match.player(seat).hero.level, 1)
        self.assertIn("to which level", opened.last()[2]["content"])
        picker = opened.view()
        card = self.table.cog.engine.catalog.heroes[slug]
        levels = [item for item in picker.children if (item.choice or ("",))[0] == "level"]
        self.assertEqual([item.choice for item in levels],
                         [("level", slug, n) for n in range(1, card.max_level)])
        for item in levels:
            n = item.choice[2]
            self.assertTrue(item.label.startswith(f"Level {1 + n} ({n} gold)"), item.label)
            # Three gold buys three levels; the rest are there, greyed out.
            self.assertEqual(item.disabled, n > 3, item.label)
        back = (await self.table.press(picker, "Back")).view()
        self.assertEqual(back.mode, "actions")
        call = await self.table.press(picker, ("level", slug, 2))
        self.assertNothingWentWrong(call)
        self.assertEqual(self.table.match.player(seat).hero.level, 3)
        self.assertEqual(self.table.match.player(seat).gold, 1)
        self.assertEqual(call.view().mode, "actions")

    async def test_one_level_short_of_the_max_levels_at_once(self) -> None:
        """A hero one level short of their max skips the picker: the hero's
        button buys the last level (the author, 2026-10-15)."""
        match = self.table.match
        seat = match.active
        slug = match.player(seat).heroes[0].slug
        last = self.table.cog.engine.catalog.heroes[slug].max_level
        hero_in_play(match, seat, level=last - 1)
        match.player(seat).gold = 3
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        self.assertFalse([item for item in view.children
                          if (item.choice or ("",))[0] == "open_level"])
        button = next(item for item in view.children if item.choice == ("level", slug, 1))
        self.assertEqual(button.label, f"Level up {card_name(slug)} to max level (1 gold)")
        call = await self.table.press(view, ("level", slug, 1))
        self.assertNothingWentWrong(call)
        self.assertEqual(self.table.match.player(seat).hero.level, last)
        self.assertEqual(self.table.match.player(seat).gold, 2)

    async def test_a_level_that_starts_a_band_says_so(self) -> None:
        """The level picker marks the level that starts a band, and the
        hero's last, off the card."""
        match = self.table.match
        seat = match.active
        hero_in_play(match, seat)
        match.player(seat).gold = 20
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        slug = match.player(seat).hero.slug
        card = self.table.cog.engine.catalog.heroes[slug]
        picker = (await self.table.press(view, ("open_level", slug))).view()
        labels = {item.choice[2] + 1: item.label for item in picker.children
                  if (item.choice or ("",))[0] == "level"}
        self.assertEqual(sorted(labels), list(range(2, card.max_level + 1)))
        self.assertTrue(labels[card.max_level].endswith(": max level"))
        for band in card.bands[1:]:
            if band.min_level != card.max_level:
                self.assertTrue(labels[band.min_level].endswith(": new band"))

    async def test_a_big_hand_leaves_the_boards_row(self) -> None:
        """Five rows of five: the hand takes two rows at most, under the
        actions row with the heroes on it, so what may be built is still on
        the panel under a hand of more cards than fit, and no row holds
        more than five."""
        match = self.table.match
        seat = match.active
        match.player(seat).hand = list(self.table.cog.engine.catalog.cards)[:18]
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        rows: dict[int, list] = {}
        for item in view.children:
            rows.setdefault(item.row, []).append(item)
        self.assertLessEqual(max(rows), 4)
        self.assertTrue(all(len(items) <= 5 for items in rows.values()), {r: len(i) for r, i in rows.items()})
        cards = [item for item in view.children if (item.choice or ("",))[0] == "play"]
        self.assertEqual(len(cards), 10)
        self.assertEqual([item.row for item in view.children if (item.choice or ("",))[0] == "summon"], [0])
        self.assertTrue([item for item in view.children
                         if item.label.startswith(("Build ", "Nothing can be built"))])
        self.assertEqual([item.label for item in view.children[-6:]],
                         ["My deck", "Codex", "Show board", "Undo...", "End main phase", "Concede"])

    async def test_the_last_five_are_never_crowded_out(self) -> None:
        """A board's row fuller than its room gives buttons up, never My
        deck, Codex, Show board, Undo... or End main phase, which stay
        last in that order."""
        view = TurnPanelView.__new__(TurnPanelView)
        discord.ui.View.__init__(view)
        buttons = [view.make_button(str(n), discord.ButtonStyle.primary, None) for n in range(8)]
        last = [view.make_button(label, discord.ButtonStyle.secondary, None)
                for label in ("My deck", "Codex", "Show board", "Undo...", "End main phase")]
        view.place(buttons, 4, last=last)
        self.assertEqual(view.children, last)

    async def test_an_attack_asks_its_defender_in_the_same_panel(self) -> None:
        """The attacker first, then the legal defenders, each with what
        it is as far as attacking it goes; Cancel takes the attacker
        back."""
        match = self.table.match
        seat = match.active
        attacker = put(match, seat, "older_brother")
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        # Attack... pictures the player's own side, what may attack being
        # on the table, and carries no turn lines (the author, 2026-10-12).
        opened = await self.table.press(view, "Attack...")
        edit = opened.last()[2]
        self.assertTrue(edit["attachments"][0].filename.startswith("codex-side-"))
        self.assertNotIn(TURN_LOG_HEADING, edit["content"])
        call = await self.table.press(opened.view(), ("attack", attacker.ref))
        defending = call.view()
        self.assertIsInstance(defending, TurnPanelView)
        self.assertIs(defending.prompt.kind, PromptKind.CHOOSE_DEFENDER)
        self.assertTrue(call.last()[2]["attachments"][0].filename.startswith("codex-side-"))
        labels = [item.label for item in defending.children if getattr(item, "choice", None)]
        self.assertTrue(labels)
        self.assertFalse([item for item in defending.children if isinstance(item, discord.ui.Select)])
        # No patrol, so nothing beside a name but a building's HP left,
        # and a building is green (the author, 2026-10-15).
        self.assertFalse([label for label in labels if "patrol" in label])
        styles = {item.label: item.style for item in defending.children if getattr(item, "choice", None)}
        self.assertEqual(styles["Base (20 HP)"], discord.ButtonStyle.success)
        cancelled = await self.table.press(defending, "Cancel the attack")
        self.assertIs(cancelled.view().prompt.kind, PromptKind.MAIN_ACTION)
        self.assertIsNone(self.table.match.attacking)

    async def test_what_may_not_be_attacked_is_shown_disabled(self) -> None:
        """Each button describes its target -- its patrol slot, flying --
        and never the attacker; what the attacker may not attack follows,
        grey and disabled: the flier, which says why itself, and the base
        behind the squad leader, which says nothing more, since the
        squad leader is offered beside it (the author, 2026-10-31)."""
        match = self.table.match
        seat = match.active
        other = self.table.cog.engine.sole_opponent(match, seat)
        attacker = put(match, seat, "older_brother")
        put(match, other, "older_brother", patrol="squad_leader")
        put(match, other, "eggship")
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        opened = await self.table.press(view, "Attack...")
        defending = (await self.table.press(opened.view(), ("attack", attacker.ref))).view()
        buttons = [item for item in defending.children if isinstance(item, discord.ui.Button)]
        self.assertEqual(
            [(item.label, item.disabled) for item in buttons],
            [("Older Brother 2/2 (squad leader)", False), ("Eggship 4/3 (flying)", True),
             ("Base (20 HP)", True), ("Cancel the attack", False)],
        )
        self.assertEqual(buttons[1].style, discord.ButtonStyle.secondary)

    async def test_the_hand_never_reaches_the_channel(self) -> None:
        """Every line the channel is sent or edited to is the header, the
        cog's caption, or a line of the model's narration -- which is
        public (docs/design/codex.md, "What the narration may say"):
        nothing of a hand, a hire's card or a tech choice. The lobby, in
        the same channel since the game is played where it was opened,
        is the lobby's own text."""
        _, view = await self.table.panel()
        view = (await self.table.press(view, ("play", playable(view)[0]))).view()
        view = (await self.table.press(view, "Hire worker")).view()
        hire = await self.table.press(view, ("hire", view.prompt.options.hand[0].slug))
        self.assertNothingWentWrong(hire)
        await self.end_turn()
        tech = await self.table.turn_button("tech", self.table.waiting)
        picker = tech.view()
        await pick_tech(self.table, picker)
        rendered = {self.table.cog.render_text(line, self.game) for line in self.table.said}
        lobby = self.game.message_id
        texts = [kwargs["content"] for kind, message_id, kwargs in self.table.game_channel.requests
                 if kind in ("send", "edit") and kwargs.get("content") and message_id != lobby]
        for text in texts:
            for line in text.split("\n"):
                with self.subTest(line=line):
                    self.assertTrue(
                        line.startswith("**Turn ") or line.startswith("*") or line in rendered,
                        line,
                    )


class ShowBoardTests(TurnTestCase):
    """**Show board**, under a hand and on the panel: the turn message
    posted again at the foot of the channel, the old one deleted -- the
    player whose turn it is pinged where somebody else pressed it
    (2026-10-18) -- and the hand menu sent afresh under it, the one
    pressed deleted after (the author, 2026-10-15)."""

    async def test_the_panel_reposts_the_board_and_comes_back_under_it(self) -> None:
        _, view = await self.table.panel()
        old = self.game.turn_message_id
        mark = len(self.table.game_channel.requests)
        call = await self.table.press(view, "Show board")
        self.assertNothingWentWrong(call)
        new = self.game.turn_message_id
        self.assertNotEqual(new, old)
        self.assertEqual(channel_requests(self.table, mark), [("send", new), ("delete", old)])
        sent = self.table.game_channel.since(mark)[0][2]
        self.assertFalse(sent["allowed_mentions"].users)
        self.assertIsInstance(sent["view"], TurnMessageView)
        # The fresh panel after the post, the one pressed deleted after it.
        self.assertEqual([answer[0] for answer in call.answers],
                         ["response.defer", "followup.send", "original.delete"])
        fresh = call.view()
        self.assertIsInstance(fresh, TurnPanelView)
        self.assertIs(fresh.prompt.kind, PromptKind.MAIN_ACTION)
        self.assertTrue(call.last("followup.send")[2]["ephemeral"])

    async def test_the_other_players_hand_comes_back_under_the_board(self) -> None:
        hand = (await self.table.turn_button("hand", self.table.waiting)).view()
        self.assertIsInstance(hand, HandView)
        mark = len(self.table.game_channel.requests)
        call = await self.table.press(hand, "Show board")
        self.assertNothingWentWrong(call)
        self.assertEqual([kind for kind, _ in channel_requests(self.table, mark)], ["send", "delete"])
        # The post it deleted pinged the active player; this one pings
        # them again, and only them.
        sent = self.table.game_channel.since(mark)[0][2]
        self.assertEqual([user.id for user in sent["allowed_mentions"].users], [self.table.active.id])
        self.assertEqual([answer[0] for answer in call.answers],
                         ["response.defer", "followup.send", "original.delete"])
        self.assertIsInstance(call.view(), HandView)
        kwargs = call.last("followup.send")[2]
        self.assertTrue(kwargs["ephemeral"])
        self.assertTrue(kwargs["file"].filename.startswith("codex-hand-"))

    async def test_a_board_at_the_foot_already_is_not_posted_again(self) -> None:
        """Where the turn message is the channel's last message, the
        channel is sent nothing: the hand menu alone comes again."""
        self.table.game_channel.last_message_id = self.game.turn_message_id
        _, view = await self.table.panel()
        mark = len(self.table.game_channel.requests)
        call = await self.table.press(view, "Show board")
        self.assertNothingWentWrong(call)
        self.assertEqual(channel_requests(self.table, mark), [])
        self.assertIsInstance(call.view(), TurnPanelView)


class BusyGameTests(TurnTestCase):
    """
    A click on the panel that arrives while the click ahead of it still
    holds the game's lock -- putting its pictures up, which can take
    longer than the three seconds Discord waits -- is deferred before it
    waits, and every answer after that is made on a click answered
    already: an edit in place through the webhook, a message a
    follow-up, no second defer (`acknowledges_while_waiting`; the 10062
    on **Level up** of 2026-10-11).
    """

    async def test_the_clicks_age_is_logged_before_it_is_acknowledged(self) -> None:
        """How late the acknowledgement is goes to the console before the
        defer is sent, so a defer that fails with a 10062 still leaves
        the line that says the click was past Discord's three seconds."""
        call = self.table.interaction(self.table.active)
        call.created_at = discord.utils.utcnow() - datetime.timedelta(seconds=4)
        with self.assertLogs("cogs.codex_views.base", "INFO") as logged:
            await acknowledge_privately(call)
        (line,) = logged.output
        self.assertRegex(line, r"acknowledged (39|4\d)\d\d ms after Discord took it")
        self.assertEqual([answer[0] for answer in call.answers], ["response.defer"])

    async def test_an_edit_in_place_goes_through_the_webhook(self) -> None:
        _, view = await self.table.panel()
        before, call = await self.table.press_while_busy(view, "Undo...")
        self.assertNothingWentWrong(call)
        self.assertEqual(before, ["response.defer"])
        self.assertEqual([answer[0] for answer in call.answers], ["response.defer", "original.edit"])
        self.assertIsInstance(call.view(), TurnPanelView)

    async def test_an_action_is_deferred_once(self) -> None:
        _, view = await self.table.panel()
        mark = len(self.table.game_channel.requests)
        before, call = await self.table.press_while_busy(view, ("play", playable(view)[0]))
        self.assertNothingWentWrong(call)
        self.assertEqual(before, ["response.defer"])
        self.assertEqual([answer[0] for answer in call.answers], PANEL_EDITED)
        self.assertTrue(channel_requests(self.table, mark))

    async def test_my_deck_is_a_follow_up(self) -> None:
        """Deferred by the lock while it waited -- a plain defer -- and
        left as it is: the picture its follow-up, no second defer."""
        _, view = await self.table.panel()
        before, call = await self.table.press_while_busy(view, "My deck")
        self.assertNothingWentWrong(call)
        self.assertEqual(before, ["response.defer"])
        self.assertEqual([answer[0] for answer in call.answers], ["response.defer", "followup.send"])
        self.assertEqual(call.answers[0][2], {})
        self.assertTrue(call.last()[2]["ephemeral"])

    async def test_the_turn_message_and_the_hand_defer_while_the_game_is_busy(self) -> None:
        """**My deck** and **Codex** on the turn message and under the
        other player's hand, pressed while another click holds the game:
        acknowledged before they wait (`acknowledges_while_waiting`), so
        the wait never runs into Discord's three seconds, and answered as
        a follow-up."""
        turn_message = TurnMessageView(self.table.cog, self.game.game_id)
        theirs = (await self.table.turn_button("hand", self.table.waiting)).view()
        for view in (turn_message, theirs):
            for which in ("My deck", "Codex"):
                before, call = await self.table.press_while_busy(view, which, who=self.table.waiting)
                self.assertNothingWentWrong(call)
                self.assertEqual(before, ["response.defer"], (type(view).__name__, which))
                self.assertEqual([answer[0] for answer in call.answers],
                                 ["response.defer", "followup.send"])
                self.assertEqual(call.answers[0][2], {})
                self.assertTrue(call.last()[2]["ephemeral"])

    async def test_concede_is_a_follow_up(self) -> None:
        _, view = await self.table.panel()
        _, call = await self.table.press_while_busy(view, "Concede")
        self.assertNothingWentWrong(call)
        self.assertEqual([answer[0] for answer in call.answers], ["response.defer", "followup.send"])
        self.assertIsInstance(call.view(), ConcedeConfirmView)
        self.assertTrue(call.last()[2]["ephemeral"])

    async def test_the_undos_answer_on_a_click_answered_already(self) -> None:
        first = self.table.active
        await self.end_turn()
        _, view = await self.table.panel()
        view = (await self.table.press(view, "Undo")).view()
        _, asked = await self.table.press_while_busy(view, "To the start of the previous turn")
        self.assertNothingWentWrong(asked)
        confirmation = self.table.game_channel.requests[-1][2]["view"]
        self.assertIsInstance(confirmation, UndoConfirmView)
        _, agreed = await self.table.press_while_busy(confirmation, "Agree", who=first)
        self.assertNothingWentWrong(agreed)
        self.assertEqual(agreed.answers[0][0], "response.defer")
        self.assertEqual(agreed.answers[1][0], "original.edit")
        self.assertIsNone(agreed.answers[1][2]["view"])
        self.assertEqual(self.table.match.turn, 1)

    async def test_a_click_on_a_game_nobody_holds_is_not_deferred_first(self) -> None:
        _, view = await self.table.panel()
        call = await self.table.press(view, "Undo...")
        self.assertEqual([answer[0] for answer in call.answers], ["response.edit"])


class TurnEndTests(TurnTestCase):
    async def test_the_lock_ends_the_turn_and_rolls_the_message_over(self) -> None:
        old = self.game.turn_message_id
        ending = self.table.active
        mark = len(self.table.game_channel.requests)
        lock = await self.end_turn()

        # The panel becomes the tech picker, with no note above it and
        # no turn lines -- it pictures the codex, not the hand -- sent
        # under the next turn's message, the one clicked deleted.
        kinds = [answer[0] for answer in lock.answers]
        self.assertEqual(kinds, PANEL_SENT_UNDER)
        _, args, sent = lock.last("followup.send")
        caption = args[0]
        self.assertTrue(sent["ephemeral"])
        self.assertNotIn("turn is over", caption)
        self.assertTrue(caption.startswith("Before your next turn, you must tech "), caption)
        self.assertIsInstance(sent["view"], TechChoiceView)
        self.assertEqual(sent["view"].seat, self.game.seat_of(ending.id))

        # The channel: the old message's last edit, without its buttons,
        # standing as the turn's summary, unpinned; then, since turn 2
        # owes no tech and its main phase has opened, its start --
        # heading and board, pinned, so the pin's notice lands above the
        # turn message -- and the turn message posted under it. Four
        # requests.
        new = self.game.turn_message_id
        self.assertNotEqual(new, old)
        start = self.game.start_message_ids[2]
        self.assertEqual(
            channel_requests(self.table, mark),
            [("edit", old), ("send", start), ("pin", start), ("send", new)],
        )
        posted = self.table.game_channel.since(mark)[1][2]
        self.assertEqual(posted["content"].split("\n"), [posted["content"]])
        self.assertTrue(posted["content"].startswith("**Turn 2**"))
        self.assertTrue(posted["file"].filename.startswith("codex-"))
        self.assertNotIn("view", posted)
        self.assertFalse(posted["allowed_mentions"].users)
        last_edit = self.table.game_channel.since(mark)[0][2]
        self.assertIsNone(last_edit["view"])
        self.assertIn("draws", last_edit["content"])
        self.assertIn("**Turn 1**", last_edit["content"])
        self.assertIsInstance(self.table.game_channel.views[new], TurnMessageView)
        # The model's heading, rendered: the turn, its player as a
        # mention -- which the post pings -- and their deck.
        match = self.table.match
        player_id = self.game.player_1_id if match.active == 1 else self.game.player_2_id
        heading = f"**Turn 2**: <@{player_id}> ({match.active_player.specs[0].title()})"
        self.assertTrue(self.table.game_channel.texts[new].startswith(heading + "\n"))
        self.assertEqual(self.table.game_channel.texts[new].count("**Turn 2**"), 1)
        mentioned = self.table.game_channel.since(mark)[3][2]["allowed_mentions"].users
        self.assertEqual([user.id for user in mentioned], [player_id])
        self.assertEqual(self.game.previous_turn_message_id, old)
        # The pins are each turn's start -- the first turn's, posted at
        # Start, and this one's -- never a finished turn nor the current
        # turn message.
        self.assertEqual(self.table.game_channel.pinned, {self.game.start_message_ids[1], start})

    async def reach_turn_three(self):
        """Two turns ended, the first player's tech picked and saved
        during the second: the third turn waits on its confirmation."""
        first = self.table.active
        lock = await self.end_turn()
        picker = lock.answers[1][2]["view"]
        picked = await pick_tech(self.table, picker)
        saved = await self.table.press(picked.view(), "Save tech")
        self.assertNothingWentWrong(saved)
        self.assertIn("Saved", saved.text())

        await self.end_turn()
        self.assertIs(self.table.active, first)
        self.assertEqual(self.table.match.phase, "ready")
        return first, picker

    async def test_a_turn_that_waits_on_its_tech_says_so_and_confirms_from_my_hand(self) -> None:
        """From turn 3 on, the new turn opens on its player's tech
        confirmation: the turn message says it waits on them, and My hand
        opens the confirmation at once -- the picks pictured alone, with
        no hand and no turn lines (the author, 2026-10-10 and
        2026-10-12: "need to see what's confirmed there") -- and Confirm
        runs the ready phase and turns the panel into the turn's
        actions."""
        first, picker = await self.reach_turn_three()
        text = self.table.game_channel.texts[self.game.turn_message_id]
        self.assertIn("*The turn waits on them to confirm their tech.*", text)
        self.assertNotIn("**Tech**", text)
        self.assertIn("**Turn 3**", text)
        self.assertEqual(text.count("<@"), 1, text)

        call, view = await self.table.panel(first)
        self.assertNothingWentWrong(call)
        self.assertEqual([answer[0] for answer in call.answers], PRIVATELY_DEFERRED)
        names = [file.filename for file in call.last()[2]["files"]]
        self.assertEqual(len(names), 1)
        self.assertTrue(names[0].startswith("codex-tech-"))
        self.assertTrue(call.text().startswith("Your tech: ") or "\nYour tech: " in call.text(), call.text())
        self.assertNotIn(TURN_LOG_HEADING, call.text())
        self.assertIsInstance(view, TechConfirmView)
        confirmed = await self.table.press(view, "Confirm")
        self.assertNothingWentWrong(confirmed)
        self.assertIsInstance(confirmed.view(), TurnPanelView)
        self.assertEqual(self.table.match.phase, "main")
        text = self.table.game_channel.texts[self.game.turn_message_id]
        self.assertNotIn("waits on", text)
        self.assertIn("2 tech cards", text)

    async def test_confirming_the_tech_pins_the_turns_start(self) -> None:
        """A turn that waited on its tech opens on Confirm: the message it
        was handed over under becomes its start -- the heading and the
        board as the main phase opened, no lines, no buttons -- and is
        pinned, and the turn message is posted again under it with the
        lines, pinging nobody (the author, 2026-10-21). Three of the
        channel's requests."""
        first, _ = await self.reach_turn_three()
        handed_over = self.game.turn_message_id
        previous = self.game.previous_turn_message_id
        self.assertNotIn(3, self.game.start_message_ids)
        view = (await self.table.turn_button("tech", first)).view()
        mark = len(self.table.game_channel.requests)
        confirmed = await self.table.press(view, "Confirm")
        self.assertNothingWentWrong(confirmed)
        new = self.game.turn_message_id
        self.assertEqual(self.game.start_message_ids[3], handed_over)
        self.assertEqual(
            channel_requests(self.table, mark), [("edit", handed_over), ("pin", handed_over), ("send", new)],
        )
        made_start = self.table.game_channel.since(mark)[0][2]
        self.assertIsNone(made_start["view"])
        self.assertTrue(made_start["content"].startswith("**Turn 3**"))
        self.assertNotIn("\n", made_start["content"])
        self.assertIn(handed_over, self.table.game_channel.pinned)
        self.assertNotIn(new, self.table.game_channel.pinned)
        posted = self.table.game_channel.since(mark)[2][2]
        self.assertFalse(posted["allowed_mentions"].users)
        self.assertIn("2 tech cards", self.table.game_channel.texts[new])
        self.assertIsInstance(self.table.game_channel.views[new], TurnMessageView)
        # The turn before stays the one an undo to it puts back.
        self.assertEqual(self.game.previous_turn_message_id, previous)
        # The panel became the turn's actions, and an action edits the
        # new turn message, not the start.
        played = await self.table.press(confirmed.view(), ("play", playable(confirmed.view())[0]))
        self.assertNothingWentWrong(played)
        edits = [message_id for kind, message_id in channel_requests(self.table, mark) if kind == "edit"]
        self.assertEqual(edits[-1], new)

    async def test_undoing_to_a_turns_tech_takes_its_start_back(self) -> None:
        """An undo to the start of a turn that opened on its tech asks the
        tech again: the start pinned when it was confirmed is deleted, and
        pinned afresh when it is confirmed again."""
        first, _ = await self.reach_turn_three()
        confirmed = await self.table.press((await self.table.turn_button("tech", first)).view(), "Confirm")
        self.assertNothingWentWrong(confirmed)
        start = self.game.start_message_ids[3]
        await self.table.cog.undo_to_turn_start(self.table.interaction(first), self.game, self.table.match.active)
        self.assertEqual(self.table.match.phase, "ready")
        self.assertNotIn(3, self.game.start_message_ids)
        self.assertIn(start, self.table.game_channel.deleted)
        picker = (await self.table.turn_button("tech", first)).view()
        self.assertIsInstance(picker, TechChoiceView)
        picked = await pick_tech(self.table, picker, who=first)
        again = await self.table.press(picked.view(), "Save tech", who=first)
        self.assertNothingWentWrong(again)
        self.assertIn(self.game.start_message_ids[3], self.table.game_channel.pinned)
        self.assertNotEqual(self.game.start_message_ids[3], start)

    async def test_tech_on_the_turn_message_opens_the_turns_tech(self) -> None:
        """**Tech** pressed by the player whose turn waits on their tech
        opens the confirmation at once; once it is confirmed, the turn's
        actions come up with the hand pictured, as My hand sends them."""
        first, _ = await self.reach_turn_three()
        call = await self.table.turn_button("tech", first)
        self.assertNothingWentWrong(call)
        self.assertEqual([answer[0] for answer in call.answers], PRIVATELY_DEFERRED)
        self.assertEqual(call.answers[0][2], PRIVATE_DEFER)
        view = call.view()
        self.assertIsInstance(view, TechConfirmView)
        confirmed = await self.table.press(view, "Confirm")
        self.assertNothingWentWrong(confirmed)
        # The turn's main phase opened on the click, its turn message
        # posted again under its start: the panel goes up under that.
        self.assertEqual([answer[0] for answer in confirmed.answers], PANEL_SENT_UNDER)
        panel = confirmed.last("followup.send")[2]
        self.assertTrue(panel["files"][0].filename.startswith("codex-hand-"))
        self.assertIsInstance(panel["view"], TurnPanelView)
        self.assertEqual(self.table.match.phase, "main")

    async def test_tech_picked_in_the_ready_phase_begins_the_turn(self) -> None:
        """Change, then Save tech: the pick was made just now, so it is
        not confirmed again -- the turn's actions come up on the save
        (the author, 2026-10-10)."""
        first, _ = await self.reach_turn_three()
        view = (await self.table.turn_button("tech", first)).view()
        changed = await self.table.press(view, "Change")
        self.assertNothingWentWrong(changed)
        self.assertIsInstance(changed.view(), TechChoiceView)
        picked = await pick_tech(self.table, changed.view())
        saved = await self.table.press(picked.view(), "Save tech")
        self.assertNothingWentWrong(saved)
        self.assertEqual([answer[0] for answer in saved.answers], PANEL_SENT_UNDER)
        self.assertIsInstance(saved.last("followup.send")[2]["view"], TurnPanelView)
        self.assertEqual(self.table.match.phase, "main")
        self.assertIn("2 tech cards", self.table.game_channel.texts[self.game.turn_message_id])

    async def test_the_tech_choice_is_answerable_while_the_other_panel_is_open(self) -> None:
        await self.end_turn()
        _, active_panel = await self.table.panel()
        tech = await self.table.turn_button("tech", self.table.waiting)
        picker = tech.view()
        self.assertIsInstance(picker, TechChoiceView)
        picked = await pick_tech(self.table, picker)
        mark = len(self.table.game_channel.requests)
        saved = await self.table.press(picked.view(), "Save tech")
        self.assertNothingWentWrong(saved)
        self.assertIsNotNone(self.table.match.player(picker.seat).tech_choice)
        # Saved privately and said nowhere: a tech choice is announced in
        # its owner's ready phase alone (the author, 2026-10-08).
        self.assertEqual(channel_requests(self.table, mark), [])
        # The active player's panel, opened before, still acts.
        played = await self.table.press(active_panel, ("play", playable(active_panel)[0]))
        self.assertNothingWentWrong(played)
        self.assertEqual([answer[0] for answer in played.answers], PANEL_EDITED)

    async def test_a_saved_tech_choice_is_its_picks_and_change(self) -> None:
        """Once tech is saved the panel is the picks alone -- no codex,
        no menus, no Save tech -- with **Change**, which opens the picker
        in place on the saved picks; **Tech** reopens the saved view
        (the author, 2026-10-12)."""
        await self.end_turn()
        picker = (await self.table.turn_button("tech", self.table.waiting)).view()
        picked = await pick_tech(self.table, picker)
        saved = await self.table.press(picked.view(), "Save tech")
        self.assertNothingWentWrong(saved)
        chosen = list(self.table.match.player(picker.seat).tech_choice)
        panel = saved.view()
        self.assertIsInstance(panel, TechSavedView)
        self.assertIn("Saved", saved.text())
        self.assertIn(f"Your tech: {picks_listed(chosen)}.", saved.text())
        labels = [getattr(item, "label", None) for item in panel.children]
        self.assertEqual(labels, ["Change", "My deck"])

        again = (await self.table.turn_button("tech", self.table.waiting)).view()
        self.assertIsInstance(again, TechSavedView)

        changed = await self.table.press(again, "Change")
        self.assertNothingWentWrong(changed)
        repicker = changed.view()
        self.assertIsInstance(repicker, TechChoiceView)
        self.assertEqual(repicker.picks, chosen)
        cleared = await self.table.press(repicker, "Clear")
        repicked = await pick_tech(self.table, cleared.view())
        resaved = await self.table.press(repicked.view(), "Save tech")
        self.assertNothingWentWrong(resaved)
        self.assertIsInstance(resaved.view(), TechSavedView)

    async def test_the_basic_tech_picker_shows_the_whole_codex(self) -> None:
        """The basic game's codex is one spec's twelve, shown whole,
        always: the picker opens on every card, with no Show menu and no
        **Whole codex** (the author, 2026-10-20: "with 1v1 basic game,
        always show ALL the codex")."""
        await self.end_turn()
        picker = (await self.table.turn_button("tech", self.table.waiting)).view()
        self.assertIsInstance(picker, TechChoiceView)
        self.assertEqual(picker.view, "everything")
        self.assertEqual(picker.prompt.options.views, ("everything",))
        codex = picker.prompt.options.codex
        self.assertEqual([option.value for menu in picker.menus for option in menu.options],
                         [slug for slug, left in codex if left])
        self.assertNotIn(picker.views, picker.children)
        self.assertFalse(any((getattr(item, "placeholder", None) or "") == "Show..."
                             for item in picker.children))
        labels = [item.label for item in picker.children if isinstance(item, discord.ui.Button)]
        self.assertNotIn("Whole codex", labels)
        picked = (await pick_tech(self.table, picker, who=self.table.waiting)).view()
        self.assertEqual(len(picked.picks), picker.prompt.options.maximum)
        self.assertNotIn(picked.views, picked.children)

    async def test_a_second_copy_is_the_same_card_picked_again(self) -> None:
        """A card is offered once, and picked again while the codex has
        another copy: the caption names it once, with its count; Clear
        starts over (the author, 2026-10-10)."""
        await self.end_turn()
        picker = (await self.table.turn_button("tech", self.table.waiting)).view()
        engine = self.table.cog.engine
        slug, copies = next(row for row in picker.prompt.options.codex if row[1] > 1)
        once = await self.table.choose(picker, "Choose", slug, who=self.table.waiting)
        self.assertIn(slug, [option.value for option in once.view().menus[0].options])
        twice = await self.table.choose(once.view(), "Choose", slug, who=self.table.waiting)
        self.assertEqual(twice.view().picks, [slug, slug])
        self.assertIn(f"Your pick: {engine.catalog.name(slug)} ×2.", twice.text())
        cleared = await self.table.press(twice.view(), "Clear", who=self.table.waiting)
        self.assertEqual(cleared.view().picks, [])
        self.assertTrue(cleared.view().menus)

    async def test_the_picker_captions_the_picks_alone(self) -> None:
        """The ask is the count alone, and the caption the picks alone:
        the deck's count was taken out, **My deck** shows it (the
        author, 2026-10-10, 2026-10-11, 2026-10-12)."""
        await self.end_turn()
        picker = (await self.table.turn_button("tech", self.table.waiting)).view()
        self.assertEqual(picker.prompt.ask, "Before your next turn, you must tech 2 cards.")
        self.assertEqual(picker.caption(), "Your pick: no cards.")
        self.assertNotIn("Showing", picker.caption())
        self.assertTrue(all(option.description is None for menu in picker.menus for option in menu.options))

    async def test_an_undo_to_the_turn_start_clears_the_picks_and_redoes_the_ready_phase(self) -> None:
        """The turn's tech confirmed and the main phase open, an undo to
        the turn's start puts the hand-over back with the picks made
        during the other's turn cleared (the author, 2026-11-05): the
        picker comes up empty, the discard pile is as it was before the
        confirm, the turn message tells the player to choose again, and
        Save tech runs the ready phase again -- its lines once in the
        turn message, after the undone line (the author, 2026-10-10)."""
        first, _ = await self.reach_turn_three()
        seat = self.game.seat_of(first.id)
        texts = self.table.game_channel.texts
        _, view = await self.table.panel(first)
        panel = (await self.table.press(view, "Confirm")).view()
        self.assertIsInstance(panel, TurnPanelView)
        player = self.table.match.player(seat)
        teched = list(player.teched)
        self.assertEqual(len(teched), 2)
        discard, codex = list(player.discard), dict(player.codex)
        opened = history.position(self.table.match)
        self.assertEqual(texts[self.game.turn_message_id].count("tech card"), 1)

        undo = (await self.table.press(panel, "Undo")).view()
        call = await self.table.press(undo, "To the start of my turn")
        self.assertNothingWentWrong(call)
        picker = call.view()
        self.assertIsInstance(picker, TechChoiceView)
        self.assertEqual(picker.picks, [])
        match = self.table.match
        self.assertEqual(match.phase, "ready")
        player = match.player(seat)
        self.assertIsNone(player.tech_choice)
        self.assertEqual(len(player.discard), len(discard) - 2)
        self.assertEqual(sum(player.codex.values()), sum(codex.values()) + 2)
        text = texts[self.game.turn_message_id]
        self.assertIn(history.UNDONE, text)
        self.assertNotIn("tech card", text)
        self.assertIn(self.table.cog.render_text(history.tech_again(seat), self.game), text)

        picked = await pick_tech(self.table, picker, who=first)
        self.assertEqual(sorted(picked.view().picks), sorted(teched))
        saved = await self.table.press(picked.view(), "Save tech", who=first)
        self.assertNothingWentWrong(saved)
        self.assertEqual(self.table.match.phase, "main")
        self.assertEqual(history.position(self.table.match), opened)
        text = texts[self.game.turn_message_id]
        self.assertEqual(text.count("tech card"), 1)
        self.assertLess(text.index(history.UNDONE), text.index("tech card"))

    async def test_ten_workers_allow_teching_nothing(self) -> None:
        """At ten workers the ask allows none ("... tech 0-2 cards.") and
        **Tech nothing** saves an empty choice (UMR p. 5)."""
        match = self.table.match
        waiting = match.active  # the one whose tech the turn's end owes
        match.player(waiting).workers = 10
        self.table.cog.service.persist(self.game, match)
        await self.end_turn()
        picker = (await self.table.turn_button("tech", self.table.waiting)).view()
        self.assertEqual(picker.prompt.ask, "Before your next turn, you must tech 0-2 cards.")
        self.assertNotIn("--", picker.prompt.ask)
        save = next(item for item in picker.children if getattr(item, "label", None) == "Save tech")
        self.assertTrue(save.disabled)
        skipped = await self.table.press(picker, "Tech nothing", who=self.table.waiting)
        self.assertNothingWentWrong(skipped)
        self.assertEqual(self.table.match.player(waiting).tech_choice, [])

    async def test_tech_is_the_other_players_alone(self) -> None:
        call = await self.table.turn_button("tech", self.table.active)
        self.assertTrue(call.last()[2]["ephemeral"])
        self.assertNotIn("view", call.last()[2])


class WholeGameTests(TurnTestCase):
    async def test_two_players_finish_a_game_through_the_panel(self) -> None:
        """
        A whole game of the vanilla engine, every click a panel's or the
        turn message's, under a simple policy -- summon, play the first
        playable card, build the next tech building, attack the first
        legal defender, lock an empty patrol, tech the first two -- to a
        destroyed base. **Every click is held to the budget**: two
        channel requests at most (the turn message posted again, the old
        one deleted), three where the click opened the turn's main phase
        (the turn message's edit into the turn's start, its pin, the turn
        message's post under it), none for a tech choice, four at the
        turn's end (the old message's last edit, and for a turn that owes
        no tech its start's post and pin before the new one's post), two
        at the game's end (the last edit and the winner's line) -- and
        **whatever a
        click puts in the channel, its panel comes after**, sent afresh
        under it and the one clicked deleted. The panel's pictures are
        stood in for -- and the stand-ins are checked to have been used,
        since a stub by dotted name that misses the cog draws every
        picture for real and fails nothing; drawing them is not the
        subject here.
        """
        table = self.table
        budget = {"click": 2, "opening": 3, "turn": 4, "end": 2}
        with mock.patch("cogs.codex_views.turn_message.render_hand", return_value=b"hand"), \
                mock.patch("cogs.codex.core.render_codex", return_value=b"codex") as codex_pictures, \
                mock.patch("cogs.codex.core.render_hand", return_value=b"hand") as hand_pictures:
            for _ in range(200):
                if table.match.winner is not None:
                    break
                call, view = await table.panel()
                while table.match.winner is None:
                    turn = table.match.turn
                    mark = len(table.game_channel.requests)
                    call = await self.policy(view)
                    self.assertNothingWentWrong(call)
                    requests = channel_requests(table, mark)
                    spent = len(requests)
                    match = table.match
                    opening = any(kind == "pin" for kind, _ in requests)
                    allowed = (budget["end"] if match.winner else budget["turn"] if match.turn != turn
                               else budget["opening"] if opening else budget["click"])
                    self.assertLessEqual(spent, allowed)
                    kinds = [answer[0] for answer in call.answers]
                    # Public or not, the click is acknowledged before its
                    # panel is drawn, and the panel edited after -- or,
                    # where the click posted a turn message (the turn's
                    # end, its main phase opened), sent under it and the
                    # one clicked deleted. A panel that closes, asking
                    # nothing -- the game's end, a Lock with no tech to
                    # pick -- is edited where it stands.
                    closes = call.answers[1][2].get("view") is None
                    posted = not closes and (match.turn != turn or opening)
                    self.assertEqual(kinds, PANEL_SENT_UNDER if posted else PANEL_EDITED)
                    if match.turn != turn:
                        # The tech picker the Lock sent: its owner's
                        # clicks, each held to the click's budget.
                        picker = call.view()
                        if isinstance(picker, TechChoiceView) and match.winner is None:
                            mark = len(table.game_channel.requests)
                            await self.policy(picker)
                            self.assertEqual(channel_requests(table, mark), [])
                        break
                    view = call.view()
        self.assertIsNotNone(table.match.winner)
        sent = [kwargs for kind, _, kwargs in table.game_channel.requests if kind == "send"]
        self.assertIn("wins", sent[-1]["content"])
        self.assertTrue(hand_pictures.called)
        self.assertTrue(codex_pictures.called)

    async def policy(self, view):
        table = self.table
        if isinstance(view, TechGateView):
            # Opened in place, spending nothing public: then answered.
            opened = await table.press(view, "Tech")
            self.assertEqual([answer[0] for answer in opened.answers], ["response.edit"])
            return await self.policy(opened.view())
        if isinstance(view, TechConfirmView):
            return await table.press(view, "Confirm")
        if isinstance(view, TechChoiceView):
            # Choosing redraws the picker in place and spends nothing
            # public; only the save is said.
            who = table.seated(view.seat)
            picked = (await pick_tech(table, view, who=who)).view()
            return await table.press(picked, "Save tech", who=who)
        if isinstance(view, PatrolView):
            return await table.press(view, "Lock in patrol zone")
        options = view.prompt.options
        if view.prompt.kind is PromptKind.CHOOSE_DEFENDER:
            return await table.press(view, ("defend", options.defenders[0]))
        # The three questions an attack asks inside itself: the panel's
        # buttons, whichever it is.
        if view.prompt.kind is PromptKind.OBLITERATE_CHOICE:
            return await table.press(view, ("obliterate", options.units[0]))
        if view.prompt.kind is PromptKind.SPARKSHOT_TARGET:
            return await table.press(view, ("sparkshot", options.patrollers[0]))
        if view.prompt.kind is PromptKind.OVERPOWER_TARGET:
            return await table.press(view, ("overpower", options.targets[0]))
        # The questions an effect asks as it resolves (step 6).
        if view.prompt.kind is PromptKind.TARGET:
            return await table.press(view, ("target", options.targets[0].key))
        if view.prompt.kind is PromptKind.APPEL_STOMP_TOP:
            return await table.press(view, "Into my discard pile")
        if view.prompt.kind is PromptKind.UPKEEP_ORDER:
            return await table.press(view, "Heal first")
        if view.prompt.kind is PromptKind.LEVEL_GAIN:
            return await table.press(view, ("level_gain", options.heroes[0]))
        for hero in options.heroes:
            if hero.action == "summon" and hero.allowed:
                return await table.press(view, ("summon", hero.slug))
        cards = [row for row in options.playable if row.allowed]
        if cards:
            return await table.press(view, ("play", cards[0].slug))
        tech = [row for row in options.buildings if row.allowed and row.building.startswith("tech")]
        if tech:
            return await table.press(view, ("build", tech[0].building))
        if options.attackers:
            return await self.attack(view, options.attackers[0])
        return await table.press(view, "End main phase")


class SideShownTests(unittest.TestCase):
    def test_a_target_pictures_the_side_its_targets_are_on(self) -> None:
        from codex.prompts import PendingPrompt
        from cogs.codex.turns import side_shown

        def asked(*seats):
            rows = tuple(SimpleNamespace(seat=seat) for seat in seats)
            return PendingPrompt(PromptKind.TARGET, "", 1, SimpleNamespace(targets=rows))

        self.assertIsNone(side_shown(asked(2, 2, 1), (2,)))
        self.assertEqual(side_shown(asked(2), (2,)), 2)
        self.assertEqual(side_shown(asked(1, 1), (2,)), 1)
        self.assertEqual(side_shown(PendingPrompt(PromptKind.CHOOSE_DEFENDER, "", 2, None), (1,)), 1)


class EffectPanelTests(TurnTestCase):
    """The questions an effect asks, in the same panel (step 6): a
    target, Appel Stomp's place and the upkeep's order as buttons, and
    the abilities as buttons on the board's row."""

    def stage(self):
        match = self.table.match
        seat = match.active
        return match, seat, 2 if seat == 1 else 1

    async def test_a_target_is_a_button_in_the_panel(self) -> None:
        match, seat, other = self.stage()
        hero_in_play(match, seat)
        first = put(match, other, "older_brother", patrol="elite")
        put(match, other, "iron_man", patrol="squad_leader")
        match.player(seat).hand = ["spark"]
        match.player(seat).gold = 1
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        call = await self.table.press(view, ("play", "spark"))
        self.assertNothingWentWrong(call)
        asking = call.view()
        self.assertIs(asking.prompt.kind, PromptKind.TARGET)
        # Pictured with the opponent's side of the board, not the hand
        # (the author, 2026-10-09).
        (picture,) = call.last("original.edit")[2]["attachments"]
        self.assertTrue(picture.filename.startswith("codex-side-"), picture.filename)
        # The ask says what the part does; the buttons are the targets.
        self.assertIn("deal 1 damage to a patroller", call.text().lower())
        self.assertFalse([item for item in asking.children if isinstance(item, discord.ui.Select)])
        old = self.game.turn_message_id
        mark = len(self.table.game_channel.requests)
        call = await self.table.press(asking, ("target", f"{other}:{first.ref}"))
        self.assertNothingWentWrong(call)
        self.assertIs(call.view().prompt.kind, PromptKind.MAIN_ACTION)
        self.assertEqual(self.table.match.player(other).instance(first.id).damage, 1)
        self.assertEqual(channel_requests(self.table, mark), edited(self.table, old))

    async def test_targets_on_both_sides_picture_both_sides(self) -> None:
        """Wither may take either side's unit or hero: the panel pictures
        both sides stacked, the chooser's own nearer (the author,
        2026-10-09)."""
        match, seat, other = self.stage()
        hero_in_play(match, seat)
        put(match, seat, "older_brother")
        put(match, other, "iron_man")
        match.player(seat).hand = ["wither"]
        match.player(seat).gold = 2
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        call = await self.table.press(view, ("play", "wither"))
        self.assertNothingWentWrong(call)
        self.assertIs(call.view().prompt.kind, PromptKind.TARGET)
        self.assertEqual({row.seat for row in call.view().prompt.options.targets}, {seat, other})
        (picture,) = call.last("original.edit")[2]["attachments"]
        self.assertTrue(picture.filename.startswith("codex-sides-"), picture.filename)

    async def test_a_spell_is_cancelled_from_its_targets(self) -> None:
        match, seat, other = self.stage()
        hero_in_play(match, seat)
        put(match, other, "older_brother", patrol="elite")
        put(match, other, "iron_man", patrol="squad_leader")
        match.player(seat).hand = ["spark"]
        match.player(seat).gold = 1
        match.turn_snapshots[-1] = history.position(match)
        match.journal = []
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        asking = (await self.table.press(view, ("play", "spark"))).view()
        call = await self.table.press(asking, "Cancel")
        self.assertNothingWentWrong(call)
        self.assertIs(call.view().prompt.kind, PromptKind.MAIN_ACTION)
        self.assertEqual(self.table.match.player(seat).hand, ["spark"])
        self.assertEqual(self.table.match.player(seat).gold, 1)

    async def test_a_target_in_the_hand_is_pictured_to_its_owner_alone(self) -> None:
        """Sanatorium's units come from the hand (step 11): the question is
        the hand's cards, pictured as a hand is, in the ephemeral panel --
        and nothing of the hand reaches the channel until a card is put
        into play, which names it."""
        match, seat, _ = self.stage()
        house = put(match, seat, "sanatorium")
        match.player(seat).hand = ["older_brother", "tenderfoot"]
        match.player(seat).gold = 1
        self.table.cog.service.persist(self.game, match)
        mark = len(self.table.game_channel.requests)
        _, view = await self.table.panel()
        call = await self.table.press(view, ("ability", "sanatorium", house.ref))
        self.assertNothingWentWrong(call)
        asking = call.view()
        self.assertIs(asking.prompt.kind, PromptKind.TARGET)
        self.assertTrue(all(row.ref.startswith("hand:") for row in asking.prompt.options.targets))
        (picture,) = call.last("original.edit")[2]["attachments"]
        self.assertTrue(picture.filename.startswith("codex-choices-"), picture.filename)
        # An edit of the panel clicked, which is ephemeral: never the channel.
        self.assertEqual(call.answers[0][0], "response.defer")
        # The channel heard only the cost and the draw, never the hand.
        channel = [kwargs.get("content") or "" for kind, _, kwargs in self.table.game_channel.requests[mark:]]
        for text in channel:
            self.assertNotIn("Tenderfoot", text)
            self.assertNotIn("Older Brother", text)
        call = await self.table.press(asking, ("target", f"{seat}:hand:tenderfoot"))
        self.assertNothingWentWrong(call)
        done = call.view()
        self.assertIs(done.prompt.kind, PromptKind.TARGET)
        call = await self.table.press(done, "Done")
        self.assertNothingWentWrong(call)
        self.assertIs(call.view().prompt.kind, PromptKind.MAIN_ACTION)
        self.assertIn("tenderfoot", [card.slug for card in self.table.match.player(seat).play])

    async def test_choose_one_and_divided_damage_are_buttons(self) -> None:
        """Murkwood Allies' "choose one" is a button per mode, and Ember
        Sparks' divided damage a button per target adding a point (step
        11) -- the side given Calamandra for the one, and Cinderblast
        Dragon playing the other free."""
        from codex.components import HeroState

        match, seat, other = self.stage()
        match.player(seat).specs = ("feral",)
        match.player(seat).heroes = [HeroState(slug="calamandra_moss", zone="play")]
        match.player(seat).hand = ["murkwood_allies"]
        match.player(seat).gold = 5
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        call = await self.table.press(view, ("play", "murkwood_allies"))
        self.assertNothingWentWrong(call)
        modes = call.view()
        self.assertIs(modes.prompt.kind, PromptKind.MODE_CHOICE)
        call = await self.table.press(modes, ("mode", "frogs"))
        self.assertNothingWentWrong(call)
        frogs = [card for card in self.table.match.player(seat).play if card.slug == "frog"]
        self.assertEqual(len(frogs), 4)

        match = self.table.match
        dragon = put(match, seat, "cinderblast_dragon")
        first = put(match, other, "older_brother", patrol="squad_leader")
        second = put(match, other, "tenderfoot", patrol="elite")
        match.player(seat).hand = ["ember_sparks"]
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        view = (await self.attack(view, dragon.ref)).view()
        view = (await self.table.press(view, ("defend", first.ref))).view()
        view = (await self.table.press(view, ("target", f"{seat}:hand:ember_sparks"))).view()
        view = (await self.table.press(view, ("target", f"{other}:{first.ref}"))).view()
        view = (await self.table.press(view, ("target", f"{other}:{second.ref}"))).view()
        call = await self.table.press(view, "Done")
        self.assertNothingWentWrong(call)
        split = call.view()
        self.assertIs(split.prompt.kind, PromptKind.DIVIDE_DAMAGE)
        call = await self.table.press(split, ("divide", f"{other}:{second.ref}"))
        self.assertNothingWentWrong(call)
        self.assertIsNone(self.table.match.player(other).instance(second.id))

    async def test_an_ability_is_a_button_on_the_boards_row(self) -> None:
        match, seat, _ = self.stage()
        song = put(match, seat, "harmony")
        put(match, seat, "dancer")
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        call = await self.table.press(view, ("ability", "stop_the_music", song.ref))
        self.assertNothingWentWrong(call)
        slugs = [card.slug for card in self.table.match.player(seat).play]
        self.assertEqual(slugs, ["angry_dancer"])

    async def test_the_combat_choices_and_the_detection_are_buttons(self) -> None:
        """The three questions an attack asks inside itself, and the
        tower's detection, as buttons carrying their choice, with what
        the menus' placeholders said as the panel's caption."""
        from dataclasses import replace

        from codex.engine import DetectOption
        from codex.prompts import (
            ObliterateOptions, OverpowerOptions, PendingPrompt, SparkshotOptions,
        )

        match, seat, other = self.stage()
        mine = put(match, seat, "older_brother")
        first = put(match, other, "iron_man", patrol="squad_leader")
        second = put(match, other, "granfalloon_flagbearer", patrol="elite")
        self.table.cog.service.persist(self.game, match)
        cog, game_id = self.table.cog, self.game.game_id

        def built(kind, options):
            return TurnPanelView(cog, game_id, PendingPrompt(kind, "", seat, options), match)

        def choices(view):
            return [item.choice for item in view.children if getattr(item, "choice", None)]

        view = built(PromptKind.OBLITERATE_CHOICE,
                     ObliterateOptions(mine.ref, (first.ref, second.ref), left=2))
        self.assertEqual(choices(view), [("obliterate", first.ref), ("obliterate", second.ref)])
        self.assertEqual(view.caption(), "**Obliterate 2**: which unit goes?")
        view = built(PromptKind.SPARKSHOT_TARGET,
                     SparkshotOptions(mine.ref, first.ref, (second.ref,), left=2))
        self.assertEqual(choices(view), [("sparkshot", second.ref)])
        self.assertIn("2 of its damage left", view.caption())
        view = built(PromptKind.OVERPOWER_TARGET,
                     OverpowerOptions(mine.ref, first.ref, 3, (second.ref, "base")))
        self.assertEqual(choices(view), [("overpower", second.ref), ("overpower", "base")])
        self.assertEqual(view.caption(), "**Overpower** carries 3 over.")
        self.assertFalse([item for item in view.children if isinstance(item, discord.ui.Select)])
        # Detect... turns the panel into what the tower may detect, one
        # button each, with Back and the question in the text.
        _, panel = await self.table.panel()
        options = replace(panel.prompt.options, detect=DetectOption(True, (first.ref,), "", True))
        panel = TurnPanelView(cog, game_id, replace(panel.prompt, options=options), match)
        opened = await self.table.press(panel, "Detect...")
        self.assertIn("Detect with your tower", opened.last()[2]["content"])
        self.assertEqual(choices(opened.view()), [("detect", first.ref)])
        self.assertIn("Back", [item.label for item in opened.view().children])

    async def test_an_opponents_target_is_red_and_your_own_blurple(self) -> None:
        """Whose a target is reads from its colour: the opponent's red,
        your own blurple -- on a part's buttons and on divided damage's --
        and from its label: yours, or its player's by name."""
        from codex.engine import TargetRow
        from codex.prompts import DivideOptions, PendingPrompt, TargetOptions

        match, seat, other = self.stage()
        cog, game_id = self.table.cog, self.game.game_id
        rows = (TargetRow(f"{seat}:base", seat, "base"), TargetRow(f"{other}:base", other, "base"))
        options = TargetOptions(seat, "brick_thief", "unit:1", 1, "repair", rows)
        view = TurnPanelView(cog, game_id, PendingPrompt(PromptKind.TARGET, "", seat, options), match)
        styles = {item.label: item.style for item in view.children if getattr(item, "choice", None)}
        self.assertEqual(styles, {"Your Base (20 HP)": discord.ButtonStyle.primary,
                                  f"{self.game.seat_name(other)}'s Base (20 HP)": discord.ButtonStyle.danger})
        options = DivideOptions(seat, "brick_thief", "unit:1", 2,
                                ((f"{seat}:base", 1), (f"{other}:base", 1)))
        view = TurnPanelView(cog, game_id, PendingPrompt(PromptKind.DIVIDE_DAMAGE, "", seat, options), match)
        self.assertEqual([item.style for item in view.children if getattr(item, "choice", None)],
                         [discord.ButtonStyle.primary, discord.ButtonStyle.danger])

    async def test_a_repairs_done_is_repair_nothing(self) -> None:
        """A repair that may choose nothing says so on its button; any
        other part's is **Done**."""
        from codex.engine import TargetRow
        from codex.prompts import PendingPrompt, TargetOptions

        match, seat, other = self.stage()
        cog, game_id = self.table.cog, self.game.game_id
        rows = (TargetRow(f"{other}:base", other, "base"),)

        def labels(effect, part):
            options = TargetOptions(seat, effect, "unit:1", part, "", rows, done=True)
            view = TurnPanelView(cog, game_id, PendingPrompt(PromptKind.TARGET, "", seat, options), match)
            return [item.label for item in view.children]

        self.assertIn("Repair nothing", labels("brick_thief", 1))
        self.assertNotIn("Done", labels("brick_thief", 1))
        self.assertIn("Done", labels("brick_thief", 0))

    async def test_appel_stomp_and_the_upkeep_are_buttons(self) -> None:
        match, seat, _ = self.stage()
        match.resolving = [{"kind": "appel_top", "seat": seat}]
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        call = await self.table.press(view, "On top of my draw pile")
        self.assertNothingWentWrong(call)
        self.assertEqual(self.table.match.player(seat).deck[-1], "appel_stomp")

        match = self.table.match
        put(match, seat, "helpful_turtle")
        put(match, seat, "starcrossed_starlet", damage=1)
        match.enter_phase("upkeep")
        match.resolving = [{"kind": "upkeep_order", "seat": seat}]
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        self.assertIs(view.prompt.kind, PromptKind.UPKEEP_ORDER)
        call = await self.table.press(view, "Heal first")
        self.assertNothingWentWrong(call)
        self.assertEqual(self.table.match.phase, "main")


class TestGameTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        """A test game: one person in both seats, through the real lobby."""
        from cogs.codex_views import LobbyView

        self.table = Table()
        self.addCleanup(self.table.close)
        call = self.table.interaction(self.table.basher, self.table.lobby_channel)
        await self.table.cog.lobby.callback(self.table.cog, call, test_game=True)
        (self.game,) = self.table.cog.games.values()
        self.table.game = self.game
        await self.table.choose_mode(self.game, "basic")
        lobby = LobbyView(self.table.cog, self.game.game_id)
        await self.table.pick_heroes(lobby, self.table.basher, "bashing", menu="heroes1")
        await self.table.pick_heroes(lobby, self.table.basher, "finesse", menu="heroes2")
        click = self.table.interaction(self.table.basher)
        await next(item for item in lobby.children if ":start:" in item.custom_id).callback(click)
        # Both seats are the one person's: a press defaulting to the
        # panel's seat finds them either way.
        self.table.fencer = self.table.basher

    async def lock(self, view):
        ended = await self.table.press(view, "End main phase", who=self.table.basher)
        return await self.table.press(ended.view(), "Lock in patrol zone", who=self.table.basher)

    async def test_a_target_of_the_other_side_is_named_by_its_team(self) -> None:
        """Both seats are the one person's, so the other side's thing
        carries its team's name rather than theirs."""
        from codex.engine import TargetRow
        from codex.formatting import team_name
        from codex.prompts import TargetOptions

        match = self.table.match
        seat = match.active
        other = self.table.cog.engine.sole_opponent(match, seat)
        rows = (TargetRow(f"{seat}:base", seat, "base"), TargetRow(f"{other}:base", other, "base"))
        options = TargetOptions(seat, "brick_thief", "unit:1", 1, "repair", rows)
        view = TurnPanelView(self.table.cog, self.game.game_id,
                             PendingPrompt(PromptKind.TARGET, "", seat, options), match)
        labels = [item.label for item in view.children if getattr(item, "choice", None)]
        self.assertEqual(labels, ["Your Base (20 HP)", f"{team_name(match.player(other).specs)}'s Base (20 HP)"])
        self.assertNotIn("basher", labels[1])

    async def test_one_person_plays_both_sides_from_the_panel(self) -> None:
        """A test game seats one person in both seats, and its tech is
        chosen in each side's own ready phase (the author, 2026-10-09):
        the Lock closes the panel naming the side My hand opens next and
        sends no picker, Tech says where the choice is made, the second
        side's first turn opens on its actions with no tech to choose,
        and from a side's second turn on My hand is its picker, whose
        Save runs the ready phase and becomes the turn's actions."""
        table, game = self.table, self.game
        # The engine picks who goes first (UMR p. 3); the sides are
        # named by their decks, since both are the one person.
        first = table.match.active
        second = table.cog.engine.opponents(table.match, first)[0]
        side = {seat: table.match.player(seat).specs[0].title() for seat in range(1, len(table.match.players) + 1)}

        # Turn 1: the Lock closes the panel -- edited in place with
        # nothing to press; no picker follows it.
        _, view = await table.panel(table.basher)
        self.assertEqual(view.seat, first)
        ended = await self.lock(view)
        self.assertEqual([answer[0] for answer in ended.answers], PANEL_EDITED)
        self.assertIsNone(ended.last("original.edit")[2]["view"])
        self.assertIn(f"{side[first]}'s turn is over", ended.text())
        self.assertIn(f"**My hand** opens {side[second]}'s turn.", ended.text())
        self.assertTrue(table.match.player(first).tech_owed)
        self.assertEqual(table.cog.service.standing(game, table.match), ())

        # Tech is not where a test game's choice is made.
        tech = await table.turn_button("tech", table.basher)
        self.assertTrue(tech.last()[2]["ephemeral"])
        self.assertNotIn("view", tech.last()[2])
        self.assertIn("My hand", tech.text())

        # Turn 2, the second side's first: no tech to choose, the
        # actions at once.
        self.assertEqual((table.match.active, table.match.phase), (second, "main"))
        _, view = await table.panel(table.basher)
        self.assertIsInstance(view, TurnPanelView)
        self.assertEqual(view.seat, second)
        ended = await self.lock(view)
        self.assertIn(f"{side[second]}'s turn is over", ended.text())
        self.assertIn(f"opens {side[first]}'s turn, its tech choice first.", ended.text())

        # Turn 3, the first side's second: the picker is the pending
        # prompt, in the ready phase; the turn message says so.
        self.assertEqual((table.match.active, table.match.phase), (first, "ready"))
        text = table.game_channel.texts[game.turn_message_id]
        self.assertIn("**Turn 3**", text)
        self.assertIn("to choose their tech", text)
        call, gate = await table.panel(table.basher)
        self.assertIsInstance(gate, TechGateView)
        # The ask and the gate's caption are one line (the author,
        # 2026-10-20).
        self.assertRegex(call.text(), r"To start your turn, you must tech \d+ cards?\. Click \*Tech\* to open the tech menu\.")
        picker = (await table.press(gate, "Tech")).view()
        self.assertIsInstance(picker, TechChoiceView)
        self.assertEqual(picker.seat, first)
        picked = await pick_tech(table, picker)
        old = game.turn_message_id
        mark = len(table.game_channel.requests)
        saved = await table.press(picked.view(), "Save tech")
        for kind, args, kwargs in saved.answers:
            self.assertNotIn("Something went wrong", kwargs.get("content") or (args[0] if args else "") or "")
        # The pick is the choice: the ready phase ran, and the panel is
        # the turn's actions, under the turn message posted again.
        self.assertIsInstance(saved.view(), TurnPanelView)
        self.assertEqual((table.match.active, table.match.phase), (first, "main"))
        text = table.game_channel.texts[game.turn_message_id]
        self.assertIn("2 tech cards", text)
        self.assertNotIn("waits on", text)
        self.assertEqual([answer[0] for answer in saved.answers], PANEL_SENT_UNDER)
        # The turn opened on the save: the message it was handed over
        # under became its start, pinned, and the turn message was
        # posted again under it.
        self.assertEqual(game.start_message_ids[3], old)
        self.assertEqual(channel_requests(table, mark),
                         [("edit", old), ("pin", old), ("send", game.turn_message_id)])


class GameOverTests(TurnTestCase):
    async def test_a_destroyed_base_ends_the_game_in_public(self) -> None:
        """The turn message's last edit, without its buttons, standing as
        every finished turn's does -- unpinned, since the pins are each
        turn's start -- and one public line naming the winner with the
        final board."""
        match = self.table.match
        seat = match.active
        match.player(self.table.cog.engine.opponents(match, seat)[0]).base_hp = 1
        attacker = put(match, seat, "older_brother")
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        defending = (await self.attack(view, attacker.ref)).view()
        mark = len(self.table.game_channel.requests)
        call = await self.table.press(defending, ("defend", "base"))
        self.assertNothingWentWrong(call)
        self.assertEqual(self.table.match.winner, seat)
        requests = self.table.game_channel.since(mark)
        # The message requests the end spends -- the last edit, the
        # winner's line -- then the channel's own move to Codex Archive,
        # a request of the channel's route, not of the messages' edit
        # bucket.
        self.assertEqual([kind for kind, _, _ in requests], ["edit", "send", "channel.edit"])
        self.assertIsNone(requests[0][2]["view"])
        self.assertIn("wins", requests[1][2]["content"])
        self.assertTrue(requests[1][2]["file"].filename.startswith("codex-"))
        self.assertIsInstance(requests[1][2]["view"], RematchView)
        self.assertIn("category", requests[2][2])
        self.assertIs(self.game.status, GameStatus.FINISHED)
        self.assertEqual(self.game.final_message_id, requests[1][1])
        # The panel closes under the winner's line.
        self.assertEqual([answer[0] for answer in call.answers], PANEL_EDITED)
        self.assertEqual(call.text(), "The game is over.")


class UndoTests(TurnTestCase):
    async def test_undo_to_the_start_of_the_turn_puts_everything_back(self) -> None:
        start = history.position(self.table.match)
        message = self.game.turn_message_id
        before_text = self.table.game_channel.texts[message]
        _, view = await self.table.panel()
        view = (await self.table.press(view, ("play", playable(view)[0]))).view()
        view = (await self.table.press(view, "Undo")).view()
        played = self.game.turn_message_id
        mark = len(self.table.game_channel.requests)
        call = await self.table.press(view, "To the start of my turn")
        self.assertNothingWentWrong(call)

        # The position, the panel and the turn message, all restored:
        # the message posted again, the panel sent under it.
        self.assertEqual(history.position(self.table.match), start)
        self.assertEqual([answer[0] for answer in call.answers], PANEL_EDITED)
        panel = call.view()
        self.assertIsInstance(panel, TurnPanelView)
        self.assertEqual(
            [row.slug for row in panel.prompt.options.hand],
            self.table.match.active_player.hand,
        )
        self.assertEqual(channel_requests(self.table, mark), edited(self.table, played))
        self.assertEqual(
            self.table.game_channel.texts[self.game.turn_message_id],
            before_text + "\n" + history.UNDONE,
        )

    async def test_the_previous_turn_undo_waits_for_the_opponent(self) -> None:
        first = self.table.active
        old = self.game.turn_message_id
        await self.end_turn()
        second = self.table.active
        current = self.game.turn_message_id
        _, view = await self.table.panel()
        view = (await self.table.press(view, "Undo")).view()
        mark = len(self.table.game_channel.requests)
        asked = await self.table.press(view, "To the start of the previous turn")
        self.assertNothingWentWrong(asked)

        # A public question for the opponent; nothing undone yet.
        (kind, confirm_id, kwargs), = self.table.game_channel.since(mark)
        self.assertEqual(kind, "send")
        confirmation = kwargs["view"]
        self.assertIsInstance(confirmation, UndoConfirmView)
        self.assertIn(f"<@{first.id}>", kwargs["content"])
        self.assertEqual(self.table.match.turn, 2)

        # The asker cannot agree for their opponent.
        own = await self.table.press(confirmation, "Agree", who=second)
        self.assertTrue(own.last()[2]["ephemeral"])
        self.assertEqual(self.table.match.turn, 2)

        taken_start = self.game.start_message_ids[2]
        mark = len(self.table.game_channel.requests)
        agreed = await self.table.press(confirmation, "Agree", who=first)
        self.assertNothingWentWrong(agreed)
        match = self.table.match
        self.assertEqual((match.turn, match.active), (1, self.game.seat_of(first.id)))
        # The question answered in place; the start pinned for the turn
        # taken back deleted; the restored turn's message posted at the
        # foot of the channel with its buttons -- its own start, from
        # Start, still standing; this turn's and the previous turn's
        # standing one deleted; a fresh panel under it for the player
        # whose turn it is again.
        self.assertEqual(agreed.answers[0][0], "response.edit")
        self.assertIsNone(agreed.answers[0][2]["view"])
        restored = self.game.turn_message_id
        self.assertEqual(
            channel_requests(self.table, mark),
            [("delete", taken_start), ("send", restored), ("delete", current), ("delete", old)],
        )
        self.assertEqual(list(self.game.start_message_ids), [1])
        self.assertIsNone(self.game.previous_turn_message_id)
        self.assertIsInstance(self.table.game_channel.views[restored], TurnMessageView)
        self.assertTrue(self.table.game_channel.texts[restored].endswith(history.UNDONE))
        self.assertEqual(agreed.answers[-1][0], "followup.send")
        self.assertIsInstance(agreed.answers[-1][2]["view"], TurnPanelView)

    async def test_a_helper_agrees_behind_a_confirmation(self) -> None:
        from codex_cog_fakes import user

        await self.end_turn()
        _, view = await self.table.panel()
        view = (await self.table.press(view, "Undo")).view()
        mark = len(self.table.game_channel.requests)
        await self.table.press(view, "To the start of the previous turn")
        confirmation = self.table.game_channel.since(mark)[0][2]["view"]
        helper = user(909, "helper", helper=True)
        asked = await self.table.press(confirmation, "Agree", who=helper)
        self.assertEqual(self.table.match.turn, 2)
        confirm_view = asked.answers[0][2]["view"]
        confirmed = await self.table.press(confirm_view, "Confirm", who=helper)
        self.assertNothingWentWrong(confirmed)
        self.assertEqual(self.table.match.turn, 1)

    async def test_an_undo_starts_the_other_players_tech_over(self) -> None:
        """The player whose tech stands picks and saves it; the active
        player undoes to the start of their turn: the picks are cleared,
        and the turn message calls on the other player to choose again,
        in words that say nothing of whether they had picked (the
        author, 2026-10-10)."""
        first = self.table.active
        lock = await self.end_turn()
        picker = lock.answers[1][2]["view"]
        picked = await pick_tech(self.table, picker)
        await self.table.press(picked.view(), "Save tech")
        seat = picker.seat
        self.assertIsNotNone(self.table.match.player(seat).tech_choice)

        _, view = await self.table.panel()
        view = (await self.table.press(view, "Undo")).view()
        call = await self.table.press(view, "To the start of my turn")
        self.assertNothingWentWrong(call)
        self.assertIsNone(self.table.match.player(seat).tech_choice)
        line = self.table.cog.render_text(history.tech_again(seat), self.game)
        self.assertIn(f"<@{first.id}>", line)
        self.assertTrue(self.table.game_channel.texts[self.game.turn_message_id].endswith(
            history.UNDONE + "\n" + line))
        again = (await self.table.turn_button("tech", first)).view()
        self.assertIsInstance(again, TechChoiceView)
        self.assertEqual(again.picks, [])

    async def test_the_patrol_lock_offers_undo(self) -> None:
        """Past **End main phase** the patrol lock carries **Undo...**
        too: to the start of the turn, which reopens the main phase with
        the card played taken back."""
        start = history.position(self.table.match)
        _, view = await self.table.panel()
        view = (await self.table.press(view, ("play", playable(view)[0]))).view()
        patrol = (await self.table.press(view, "End main phase")).view()
        self.assertIsInstance(patrol, PatrolView)
        undo = (await self.table.press(patrol, "Undo...")).view()
        self.assertIn("To the start of my turn", buttons(undo))
        call = await self.table.press(undo, "To the start of my turn")
        self.assertNothingWentWrong(call)
        self.assertEqual(history.position(self.table.match), start)
        self.assertEqual(self.table.match.phase, "main")
        self.assertIsInstance(call.view(), TurnPanelView)

    async def test_back_from_the_patrols_undo_keeps_the_patrol_made_so_far(self) -> None:
        _, view = await self.table.panel()
        view = (await self.table.press(view, ("play", playable(view)[0]))).view()
        patrol = (await self.table.press(view, "End main phase")).view()
        ref = patrol.prompt.options.candidates[0]
        patrol = (await self.table.choose(patrol, "Who patrols", ref)).view()
        undo = (await self.table.press(patrol, "Undo...")).view()
        back = (await self.table.press(undo, "Back")).view()
        self.assertIsInstance(back, PatrolView)
        self.assertEqual(back.assignment, patrol.assignment)
        self.assertIn(ref, back.assignment.values())
        self.assertEqual(self.table.match.phase, "patrol")

    async def test_the_turn_messages_undo_puts_everything_back(self) -> None:
        """**Undo** on the public turn message: the undos open, to the
        active player alone, with no panel open; the turn's start
        restored as from the panel."""
        start = history.position(self.table.match)
        _, view = await self.table.panel()
        await self.table.press(view, ("play", playable(view)[0]))
        call = await self.table.turn_button("undo", self.table.active)
        kind, _, kwargs = call.last()
        self.assertEqual(kind, "response.send")
        self.assertTrue(kwargs["ephemeral"])
        undo = call.view()
        self.assertIsInstance(undo, UndoView)
        self.assertEqual([item.label for item in undo.children], ["To the start of my turn"])
        mark = len(self.table.game_channel.requests)
        undone = await self.table.press(undo, "To the start of my turn")
        self.assertNothingWentWrong(undone)
        self.assertEqual(history.position(self.table.match), start)
        self.assertIsInstance(undone.view(), TurnPanelView)
        self.assertTrue(self.table.game_channel.texts[self.game.turn_message_id].endswith(history.UNDONE))
        self.assertTrue(channel_requests(self.table, mark))

    async def test_the_turn_messages_undo_asks_for_the_previous_turn(self) -> None:
        first = self.table.active
        await self.end_turn()
        undo = (await self.table.turn_button("undo", self.table.active)).view()
        mark = len(self.table.game_channel.requests)
        asked = await self.table.press(undo, "To the start of the previous turn")
        self.assertNothingWentWrong(asked)
        (kind, _, kwargs), = self.table.game_channel.since(mark)
        self.assertIsInstance(kwargs["view"], UndoConfirmView)
        self.assertIn(f"<@{first.id}>", kwargs["content"])
        self.assertEqual(self.table.match.turn, 2)

    async def test_the_turn_messages_undo_is_the_active_players(self) -> None:
        before = self.table.match.to_dict()
        call = await self.table.turn_button("undo", self.table.waiting)
        kind, args, kwargs = call.last()
        self.assertTrue(kwargs["ephemeral"])
        self.assertEqual(args[0], "Only the player whose turn it is can undo.")
        self.assertEqual(self.table.match.to_dict(), before)

    async def test_the_player_who_ended_the_turn_takes_its_end_back(self) -> None:
        """**Undo** on the turn message, pressed by the player who just
        ended their turn while the other has done nothing: their turn
        again, on its patrol, with nobody's consent (the author,
        2026-10-13) -- posted as the undo to the previous turn is."""
        first = self.table.active
        old = self.game.turn_message_id
        await self.end_turn()
        current = self.game.turn_message_id
        call = await self.table.turn_button("undo", first)
        self.assertTrue(call.last()[2]["ephemeral"])
        undo = call.view()
        self.assertIsInstance(undo, UndoView)
        self.assertEqual([item.label for item in undo.children], [END_OF_TURN])
        taken_start = self.game.start_message_ids[2]
        mark = len(self.table.game_channel.requests)
        taken = await self.table.press(undo, END_OF_TURN, who=first)
        self.assertNothingWentWrong(taken)
        match = self.table.match
        self.assertEqual((match.turn, match.active, match.phase), (1, self.game.seat_of(first.id), "patrol"))
        restored = self.game.turn_message_id
        # The start pinned for the turn taken back is deleted with it.
        self.assertEqual(
            channel_requests(self.table, mark),
            [("delete", taken_start), ("send", restored), ("delete", current), ("delete", old)],
        )
        self.assertTrue(self.table.game_channel.texts[restored].endswith(history.UNDONE_END))
        self.assertEqual(taken.answers[0][0], "response.edit")
        self.assertIsInstance(taken.answers[-1][2]["view"], PatrolView)

    async def test_the_end_of_the_turn_closes_with_the_next_turns_first_action(self) -> None:
        first = self.table.active
        await self.end_turn()
        undo = (await self.table.turn_button("undo", first)).view()
        _, view = await self.table.panel()
        await self.table.press(view, ("play", playable(view)[0]))
        before = self.table.match.to_dict()
        call = await self.table.press(undo, END_OF_TURN, who=first)
        self.assertEqual(call.last()[2]["content"], OPPONENT_STARTED)
        self.assertEqual(self.table.match.to_dict(), before)
        call = await self.table.turn_button("undo", first)
        self.assertEqual(call.last()[1][0], OPPONENT_STARTED)

    async def test_an_undo_opened_on_a_turn_since_ended_is_refused(self) -> None:
        undo = (await self.table.turn_button("undo", self.table.active)).view()
        await self.end_turn()
        before = self.table.match.to_dict()
        call = await self.table.press(undo, "To the start of my turn")
        kind, _, kwargs = call.last()
        self.assertEqual(kind, "response.edit")
        self.assertIn("moved on", kwargs["content"])
        self.assertEqual(self.table.match.to_dict(), before)

    async def test_the_undo_choices_are_the_models(self) -> None:
        """On the first turn only the start of this turn is open."""
        _, view = await self.table.panel()
        undo = (await self.table.press(view, "Undo")).view()
        labels = buttons(undo)
        self.assertIn("To the start of my turn", labels)
        self.assertFalse(any(label.startswith("To the start of the previous") for label in labels))
        self.assertEqual(set(self.table.cog.service.undo_targets(self.game.game_id)), {history.TURN_START})
        # No action yet to go back to before: no menu.
        self.assertEqual(menus(undo), [])

    async def hire_then_play(self):
        """Two actions from a fresh panel -- a worker hired, then the first
        playable card -- returning the panel, the position after the hire
        and the turn message's text then."""
        _, view = await self.table.panel()
        hire = (await self.table.press(view, "Hire worker")).view()
        view = (await self.table.press(hire, ("hire", hire.prompt.options.hand[0].slug))).view()
        after_hire = history.position(self.table.match)
        hired_text = self.table.game_channel.texts[self.game.turn_message_id]
        slug = playable(view)[0]
        view = (await self.table.press(view, ("play", slug))).view()
        return view, after_hire, hired_text, slug

    async def test_undo_to_a_point_of_the_turn_keeps_what_came_before(self) -> None:
        """The fine undo from the panel: the menu names the play by its
        number and first line, with the card's name plain; picking it
        puts the position back to after the hire, posts the turn message
        again with the hire's line kept and the undone line under it,
        and sends the panel under that -- the turn-start undo's cost."""
        view, after_hire, hired_text, slug = await self.hire_then_play()
        played = self.game.turn_message_id
        undo = (await self.table.press(view, "Undo")).view()
        (menu,) = menus(undo)
        self.assertEqual(menu.placeholder, UNDO_MENU)
        (option,) = menu.options
        self.assertTrue(option.label.startswith("2. "), option.label)
        self.assertIn(card_name(slug), option.label)
        self.assertNotIn("**", option.label)
        self.assertNotIn("{", option.label)
        mark = len(self.table.game_channel.requests)
        call = await self.table.choose(undo, UNDO_MENU, option.value)
        self.assertNothingWentWrong(call)
        self.assertEqual(history.position(self.table.match), after_hire)
        self.assertEqual([answer[0] for answer in call.answers], PANEL_EDITED)
        self.assertIsInstance(call.view(), TurnPanelView)
        self.assertEqual(channel_requests(self.table, mark), edited(self.table, played))
        self.assertEqual(
            self.table.game_channel.texts[self.game.turn_message_id],
            hired_text + "\n" + history.UNDONE_SOME,
        )

    async def test_the_turn_messages_undo_offers_the_points_too(self) -> None:
        _, after_hire, _, _ = await self.hire_then_play()
        undo = (await self.table.turn_button("undo", self.table.active)).view()
        (menu,) = menus(undo)
        self.assertEqual(len(menu.options), 1)
        call = await self.table.choose(undo, UNDO_MENU, menu.options[0].value)
        self.assertNothingWentWrong(call)
        self.assertEqual(history.position(self.table.match), after_hire)
        self.assertIsInstance(call.view(), TurnPanelView)

    async def test_a_menu_the_turn_has_moved_on_from_is_refused(self) -> None:
        """A point picked from a menu built before another action was
        taken: refused in the model's words, nothing undone."""
        view, _, _, _ = await self.hire_then_play()
        undo = (await self.table.press(view, "Undo")).view()
        (menu,) = menus(undo)
        _, fresh = await self.table.panel()
        await self.table.press(fresh, "End main phase")
        before = self.table.match.to_dict()
        call = await self.table.choose(undo, UNDO_MENU, menu.options[0].value)
        kind, args, kwargs = call.last()
        self.assertTrue(kwargs["ephemeral"])
        self.assertIn("moved on", args[0])
        self.assertEqual(self.table.match.to_dict(), before)


if __name__ == "__main__":
    unittest.main()


class CarrionCurseTests(unittest.IsolatedAsyncioTestCase):
    """Carrion Curse looks at the opponent's hand (step 12): what it sees
    is pictured to the caster alone, in the ephemeral panel -- the whole
    hand, the units among it shown but not offered -- and the channel
    hears none of it until a card is discarded."""

    BLACK = ("demonology", "disease", "necromancy")
    PURPLE = ("past", "present", "future")

    async def asyncSetUp(self) -> None:
        self.table = Table()
        self.addCleanup(self.table.close)
        self.game = await self.table.started(teams=(self.BLACK, self.PURPLE))

    async def test_the_look_reaches_the_caster_alone(self) -> None:
        match = self.table.match
        match.active = 1
        hero_in_play(match, 1, slug="orpal_gloor")
        match.player(1).hand = ["carrion_curse"]
        match.player(1).gold = 3
        match.player(2).hand = ["now", "argonaut", "undo"]
        self.table.cog.service.persist(self.game, match)
        mark = len(self.table.game_channel.requests)
        _, view = await self.table.panel()
        call = await self.table.press(view, ("play", "carrion_curse"))
        self.assertNothingWentWrong(call)
        asking = call.view()
        self.assertIs(asking.prompt.kind, PromptKind.TARGET)
        self.assertEqual(asking.prompt.options.shown, ("now", "argonaut", "undo"))
        self.assertEqual({row.ref for row in asking.prompt.options.targets}, {"hand:now", "hand:undo"})
        (picture,) = call.last("original.edit")[2]["attachments"]
        self.assertTrue(picture.filename.startswith("codex-choices-"), picture.filename)
        # An edit of the panel clicked, which is ephemeral: never the channel.
        self.assertEqual(call.answers[0][0], "response.defer")
        channel = [kwargs.get("content") or "" for _, _, kwargs in self.table.game_channel.requests[mark:]]
        for text in channel:
            for name in ("Now", "Argonaut", "Undo"):
                self.assertNotIn(name, text)
        call = await self.table.press(asking, ("target", "2:hand:now"))
        self.assertNothingWentWrong(call)
        view = call.view()
        if view.prompt.kind is PromptKind.TARGET:
            call = await self.table.press(view, "Done")
            self.assertNothingWentWrong(call)
        self.assertEqual(sorted(self.table.match.player(2).hand), ["argonaut", "undo"])
        self.assertIn("now", self.table.match.player(2).discard)

    async def test_the_discarded_card_is_told_on_its_owners_panel_alone(self) -> None:
        """A card an effect discarded is named on its owner's panels
        through their turn, and nowhere in the channel."""
        match = self.table.match
        match.active = 2
        match.player(2).hand = ["argonaut"]
        match.player(2).discards_untold = [{"slug": "now", "by": "{card:carrion_curse}"}]
        self.table.cog.service.persist(self.game, match)
        mark = len(self.table.game_channel.requests)
        call, view = await self.table.panel()
        _, args, kwargs = call.last()
        self.assertTrue(kwargs.get("ephemeral"))
        self.assertIn("**Carrion Curse** made you discard **Now!**.", args[0])
        channel = [kwargs.get("content") or "" for _, _, kwargs in self.table.game_channel.requests[mark:]]
        self.assertFalse(any("Now" in text for text in channel))
        call = await self.table.press(view, "End main phase")
        self.assertNothingWentWrong(call)
        texts = [kwargs.get("content") or (args[0] if args else "") or "" for _, args, kwargs in call.answers]
        self.assertTrue(any("**Carrion Curse** made you discard **Now!**." in text for text in texts))
        channel = [kwargs.get("content") or "" for _, _, kwargs in self.table.game_channel.requests[mark:]]
        self.assertFalse(any("Now!" in text for text in channel))

    def assertNothingWentWrong(self, call) -> None:
        for kind, args, kwargs in call.answers:
            text = kwargs.get("content") or (args[0] if args else "") or ""
            self.assertNotIn("Something went wrong", text)


class RefusedAbilityTests(unittest.IsolatedAsyncioTestCase):
    """An ability the engine says no to is on the panel, disabled with its
    reason, after the ones that may be used -- Vir's on an empty draw
    pile say so rather than vanishing."""

    PURPLE = ("past", "present", "future")
    BLACK = ("demonology", "disease", "necromancy")

    async def asyncSetUp(self) -> None:
        self.table = Table()
        self.addCleanup(self.table.close)
        self.game = await self.table.started(teams=(self.PURPLE, self.BLACK))

    async def test_vir_on_an_empty_draw_pile_says_why(self) -> None:
        match = self.table.match
        match.active = 1
        hero_in_play(match, 1, slug="vir_garbarean")
        match.player(1).deck = []
        match.player(1).gold = 3
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        refused = [item for item in view.children
                   if item.label.startswith("Vir Garbarean")
                   and "(your draw pile is empty): " in item.label]
        self.assertEqual(len(refused), 2, [item.label for item in view.children])
        self.assertTrue(all(item.disabled for item in refused))
        self.assertFalse([item for item in view.children if (item.choice or ("",))[0] == "ability"])
        self.assertEqual([item.label for item in view.children[-6:]],
                         ["My deck", "Codex", "Show board", "Undo...", "End main phase", "Concede"])
        # An exhausted card's ability is left off: the board shows it.
        match = self.table.match
        hero_in_play(match, 1, slug="vir_garbarean", level=5)
        match.player(1).hero_of("vir_garbarean").exhausted = True
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        self.assertFalse([item for item in view.children if "exhausted" in item.label],
                         [item.label for item in view.children])
        # And one that arrived this turn without haste, the same.
        match = self.table.match
        vir = match.player(1).hero_of("vir_garbarean")
        vir.exhausted, vir.arrived_this_turn = False, True
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        self.assertFalse([item for item in view.children if "arrived" in item.label],
                         [item.label for item in view.children])
        self.assertEqual(len([item for item in view.children
                              if "(your draw pile is empty): " in item.label]), 2)
        # With a card on the pile, both are buttons again.
        match = self.table.match
        match.player(1).deck = ["argonaut"]
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        self.assertEqual(
            sorted(item.choice[1] for item in view.children if (item.choice or ("",))[0] == "ability"),
            ["vir_garbarean", "vir_garbarean_exchange"])


class AbilityLabelTests(unittest.IsolatedAsyncioTestCase):
    """An ability's button names its source by name alone -- no ATK/HP,
    no damage, which cut it short on a phone -- then its cost and what
    it does; a sacrifice before the arrow is its cost, and one that costs
    nothing says only what it does (the author, 2026-11-16)."""

    PURPLE = ("past", "present", "future")
    BLACK = ("demonology", "disease", "necromancy")

    async def asyncSetUp(self) -> None:
        self.table = Table()
        self.addCleanup(self.table.close)
        self.game = await self.table.started(teams=(self.PURPLE, self.BLACK))

    def abilities(self, view) -> list[str]:
        return [item.label for item in view.children if (item.choice or ("",))[0] == "ability"]

    async def test_a_hero_by_name_alone(self) -> None:
        match = self.table.match
        match.active = 2
        hero_in_play(match, 2, slug="orpal_gloor", level=4, damage=1)
        hero_in_play(match, 2, slug="garth_torken", level=4, damage=1)
        put(match, 2, "skeleton")
        match.player(2).gold = 3
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        self.assertEqual(sorted(self.abilities(view)), [
            "Garth Torken: pay 1 gold to summon a Skeleton",
            "Garth Torken: sacrifice a Skeleton to draw a card",
            "Orpal Gloor: sacrifice a non-Demon unit to put a -1/-1 rune on a unit",
        ])

    async def test_a_refused_ability_keeps_its_cost(self) -> None:
        match = self.table.match
        match.active = 2
        hero_in_play(match, 2, slug="garth_torken", level=4, damage=1)
        match.player(2).gold = 0
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        self.assertIn("Garth Torken (no target): sacrifice a Skeleton to draw a card",
                      [item.label for item in view.children if item.disabled],
                      [item.label for item in view.children])

    async def test_a_free_ability_says_only_what_it_does(self) -> None:
        match = self.table.match
        match.active = 1
        hero_in_play(match, 1, slug="vir_garbarean", damage=1)
        match.player(1).deck = ["argonaut"]
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        self.assertIn("Vir Garbarean: look at the top card of your draw pile", self.abilities(view))


class EyesOfTheChancellorTests(unittest.IsolatedAsyncioTestCase):
    """Eyes of the Chancellor (step 13): "Opponents play with their hands
    revealed" -- the opponent's hand pictured under the Eyes' controller's
    own, in My hand and /codex hand, to them alone; the hand's owner sees
    nothing new, and the channel hears none of it."""

    WHITE = ("discipline", "ninjutsu", "strength")
    BLUE = ("law", "peace", "truth")

    async def asyncSetUp(self) -> None:
        self.table = Table()
        self.addCleanup(self.table.close)
        self.game = await self.table.started(teams=(self.WHITE, self.BLUE))

    async def test_the_reveal_reaches_the_eyes_controller_alone(self) -> None:
        match = self.table.match
        match.active = 1
        put(match, 2, "eyes_of_the_chancellor")
        match.player(1).hand = ["smoker", "snapback", "grappling_hook"]
        self.table.cog.service.persist(self.game, match)
        mark = len(self.table.game_channel.requests)
        # Blue's My hand, the waiting player's: their own hand, and white's.
        call = await self.table.turn_button("hand", self.table.seated(2))
        _, args, kwargs = call.last()
        self.assertTrue(kwargs["ephemeral"])
        self.assertEqual([item.filename.split("-")[1] for item in kwargs["files"]], ["hand", "revealed"])
        self.assertIn("revealed by Eyes of the Chancellor: 3 cards", args[0])
        # White's own panel shows nothing of blue's hand.
        call = await self.table.turn_button("hand", self.table.seated(1))
        for _, _, sent in call.answers:
            for item in sent.get("files") or ([sent["file"]] if "file" in sent else []):
                self.assertFalse(item.filename.startswith("codex-revealed"), item.filename)
        channel = [sent.get("content") or "" for _, _, sent in self.table.game_channel.requests[mark:]]
        for text in channel:
            for name in ("Smoker", "Snapback", "Grappling Hook"):
                self.assertNotIn(name, text)

    async def test_the_panel_of_the_eyes_controller_shows_both_hands(self) -> None:
        match = self.table.match
        put(match, match.active, "eyes_of_the_chancellor")
        other = 2 if match.active == 1 else 1
        match.player(other).hand = ["smoker", "snapback"]
        self.table.cog.service.persist(self.game, match)
        call, view = await self.table.panel()
        files = call.last()[2]["files"]
        self.assertEqual(len(files), 2)
        self.assertTrue(files[1].filename.startswith("codex-revealed-hand"))
        self.assertIn("revealed by Eyes of the Chancellor: 2 cards", call.last()[1][0])

    async def test_a_stash_is_kept_through_the_panel(self) -> None:
        match = self.table.match
        match.active = 2
        hero_in_play(match, 2, slug="bigby_hayes")
        match.player(2).hand = ["arrest", "jail"]
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel(self.table.seated(2))
        view = (await self.table.press(view, "End main phase")).view()
        call = await self.table.press(view, "Lock in patrol zone")
        stash = call.view()
        self.assertIs(stash.prompt.kind, PromptKind.STASH)
        call = await self.table.press(stash, ("stash", "jail"))
        self.assertIn("jail", self.table.match.player(2).hand)
        self.assertEqual(len(self.table.match.player(2).hand), 4)


class StandardTechPickerTests(TurnTestCase):
    """The tech picker over a standard game's codex of three specs, the
    one its Show menu narrows."""

    async def asyncSetUp(self) -> None:
        self.table = Table()
        self.addCleanup(self.table.close)
        self.game = await self.table.started(teams=(StandardGamePanelTests.RED,
                                                    StandardGamePanelTests.GREEN))

    async def test_the_tech_picker_is_narrowed_by_its_show_menu(self) -> None:
        """
        **Show...** on the picker narrows the menu and the picture to one
        view -- a tech level, the spells -- and the picks are kept across
        views: one picked under Tech I stays picked while Tech II is
        shown, both are saved. Each card is offered once, one pick a
        click (the author, 2026-10-10). Each change of view is the
        picker's own edit and spends nothing public (the author,
        2026-10-09: the whole codex at once is too much to pick from).
        """
        from codex.engine import TECH1_SPELLS_VIEW

        await self.end_turn()
        engine = self.table.cog.engine
        mark = len(self.table.game_channel.requests)
        tech = await self.table.turn_button("tech", self.table.waiting)
        picker = tech.view()
        self.assertIsInstance(picker, TechChoiceView)
        self.assertEqual(picker.view, TECH1_SPELLS_VIEW)
        codex = picker.prompt.options.codex
        self.assertEqual([option.value for menu in picker.menus for option in menu.options],
                         [slug for slug, _ in engine.codex_view_rows(codex, TECH1_SPELLS_VIEW)])
        self.assertTrue(all((menu.min_values, menu.max_values) == (1, 1) for menu in picker.menus))
        self.assertTrue(picker.menus[0].placeholder.startswith("Choose your first card of 2"))

        # The picture is drawn for real here, and its width counts the
        # cards shown (`render_codex` lays one column per card, up to
        # `CODEX_COLUMNS`): what the player is sent, rather than what the
        # renderer was asked for.
        shown = await self.table.choose(picker, "Show", "tech1", who=self.table.waiting)
        self.assertNothingWentWrong(shown)
        self.assertEqual([answer[0] for answer in shown.answers], PANEL_EDITED)
        narrowed = shown.view()
        tech1 = engine.codex_view_rows(codex, "tech1")
        self.assertEqual([option.value for option in narrowed.menus[0].options],
                         [slug for slug, _ in tech1])
        self.assertEqual(cards_pictured(shown), len(tech1))
        self.assertLess(len(tech1), len(codex))

        first = narrowed.menus[0].options[0].value
        picked = (await self.table.choose(narrowed, "Choose", first, who=self.table.waiting)).view()
        self.assertEqual(picked.picks, [first])
        self.assertTrue(picked.menus[0].placeholder.startswith("Choose your second card of 2"))

        # Tech II shown: the Tech I pick is kept, unseen.
        switched = await self.table.choose(picked, "Show", "tech2", who=self.table.waiting)
        later = switched.view()
        self.assertEqual(later.picks, picked.picks)
        self.assertEqual(cards_pictured(switched), len(engine.codex_view_rows(codex, "tech2")))
        self.assertIn("Your pick: " + engine.catalog.name(first), switched.text())
        second = later.menus[0].options[0].value
        both = (await self.table.choose(later, "Choose", second, who=self.table.waiting)).view()
        self.assertEqual(both.picks, [first, second])

        # Every pick made: the menu is closed, and says so.
        full = (await self.table.choose(both, "Show", "spells", who=self.table.waiting)).view()
        self.assertEqual(full.menus, [])
        self.assertTrue(any(getattr(item, "disabled", False) and "cards chosen" in (item.placeholder or "")
                            for item in full.children))
        self.assertEqual(full.picks, both.picks)

        saved = await self.table.press(full, "Save tech", who=self.table.waiting)
        self.assertNothingWentWrong(saved)
        self.assertEqual(self.table.match.player(picker.seat).tech_choice, both.picks)
        self.assertEqual(channel_requests(self.table, mark), [])


class StandardGamePanelTests(unittest.IsolatedAsyncioTestCase):
    """A standard game through the panel (step 10): the heroes on the actions row, one
    button per hero, and Build Tech II turning the panel into the spec
    choice -- each click held to the request budget."""

    RED = ("fire", "anarchy", "blood")
    GREEN = ("feral", "growth", "balance")

    async def asyncSetUp(self) -> None:
        self.table = Table()
        self.addCleanup(self.table.close)
        self.game = await self.table.started(teams=(self.RED, self.GREEN))

    async def test_the_heroes_row_summons_each_hero_by_its_own_button(self) -> None:
        match = self.table.match
        seat = match.active
        match.player(seat).gold = 10
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        heroes = [item for item in view.children if (item.choice or ("",))[0] == "summon"]
        self.assertEqual(len(heroes), 3)
        self.assertEqual({item.row for item in heroes}, {0})
        first = heroes[0].choice[1]
        old = self.game.turn_message_id
        mark = len(self.table.game_channel.requests)
        call = await self.table.press(view, ("summon", first))
        self.assertEqual([answer[0] for answer in call.answers], PANEL_EDITED)
        self.assertEqual(channel_requests(self.table, mark), edited(self.table, old))
        self.assertTrue(self.table.match.player(seat).hero_of(first).in_play)
        after = [item for item in call.view().children if (item.choice or ("",))[0] == "summon"]
        self.assertTrue(all(item.disabled for item in after))
        self.assertTrue(all("Hero limit is 1" in item.label for item in after))

    async def test_the_tech_picker_offers_the_whole_standard_codex(self) -> None:
        """Three specs' codex is more cards than one menu holds: shown
        whole, it is split over as many menus as it needs, each card in
        exactly one, none cut short (the author, 2026-10-10)."""
        from codex.prompts import tech_prompt, with_options

        match = self.table.match
        seat = match.active
        engine = self.table.cog.engine
        prompt = with_options(engine, self.game, match, tech_prompt(engine, seat, match))
        picker = TechChoiceView(self.table.cog, self.game.game_id, prompt, match, view="everything")
        offered = [option.value for menu in picker.menus for option in menu.options]
        self.assertGreater(len(prompt.options.codex), 25)
        self.assertGreater(len(picker.menus), 1)
        self.assertEqual(offered, [slug for slug, _ in prompt.options.codex])
        self.assertTrue(all(len(menu.options) <= 25 for menu in picker.menus))
        self.assertLessEqual(max(item.row for item in picker.children), 4)

    async def test_the_tech_picker_opens_on_tech_i_and_the_spells(self) -> None:
        """Before a Tech II building the picker opens on every Tech I
        card and every spell, with **Whole codex** a click away, which
        offers every card and a button back (the author, 2026-10-20)."""
        from codex.engine import TECH1_SPELLS_VIEW
        from codex.prompts import tech_prompt, with_options

        match = self.table.match
        seat = match.active
        engine = self.table.cog.engine
        catalog = engine.catalog
        prompt = with_options(engine, self.game, match, tech_prompt(engine, seat, match))
        self.assertEqual(prompt.options.opening, TECH1_SPELLS_VIEW)
        self.assertEqual(prompt.options.views[0], TECH1_SPELLS_VIEW)
        picker = TechChoiceView(self.table.cog, self.game.game_id, prompt, match)
        offered = [option.value for menu in picker.menus for option in menu.options]
        expected = [slug for slug, _ in prompt.options.codex
                    if catalog.cards[slug].is_spell or catalog.cards[slug].tech_level == 1]
        self.assertEqual(offered, expected)
        self.assertTrue(any(catalog.cards[slug].is_spell for slug in offered))
        labels = [item.label for item in picker.children if isinstance(item, discord.ui.Button)]
        self.assertIn("Whole codex", labels)
        self.assertLessEqual(max(item.row for item in picker.children), 4)
        whole = await self.table.press(picker, "Whole codex")
        widened = whole.view()
        self.assertEqual(widened.view, "everything")
        self.assertEqual([option.value for menu in widened.menus for option in menu.options],
                         [slug for slug, _ in prompt.options.codex])
        labels = [item.label for item in widened.children if isinstance(item, discord.ui.Button)]
        self.assertIn("Tech I & Spells", labels)
        self.assertNotIn("Whole codex", labels)

    async def test_the_tech_picker_opens_on_the_tech_ii_spec(self) -> None:
        """Once a Tech II building is built with a spec, the picker opens
        on every Tech I card, that spec's Tech II and III and every spell;
        it is still built, destroyed or not."""
        from codex.components import BuildingState
        from codex.engine import tech2_spec_view
        from codex.formatting import codex_view_name
        from codex.prompts import tech_prompt, with_options

        match = self.table.match
        seat = match.active
        engine = self.table.cog.engine
        catalog = engine.catalog
        player = match.player(seat)
        spec = player.specs[1]
        player.buildings["tech2"] = BuildingState(hp=5, under_construction=False, destroyed=True)
        player.tech2_spec = spec
        prompt = with_options(engine, self.game, match, tech_prompt(engine, seat, match))
        self.assertEqual(prompt.options.opening, tech2_spec_view(spec))
        picker = TechChoiceView(self.table.cog, self.game.game_id, prompt, match)
        offered = [catalog.cards[option.value] for menu in picker.menus for option in menu.options]
        later = [card for card in offered if not card.is_spell and (card.tech_level or 0) >= 2]
        self.assertTrue(later)
        self.assertTrue(all(card.spec.lower() == spec.lower() for card in later))
        self.assertEqual({card.slug for card in offered if card.tech_level == 1},
                         {slug for slug, left in prompt.options.codex
                          if left and catalog.cards[slug].tech_level == 1})
        self.assertEqual({card.spec for card in offered if card.is_spell},
                         {catalog.cards[slug].spec for slug, _ in prompt.options.codex
                          if catalog.cards[slug].is_spell})
        self.assertTrue(codex_view_name(prompt.options.opening).endswith("Tech II & III, Spells"))

    async def test_build_tech_ii_asks_its_spec_in_the_panel(self) -> None:
        match = self.table.match
        seat = match.active
        player = match.player(seat)
        player.gold, player.workers = 10, 8
        built = player.buildings
        from codex.components import BuildingState

        built["tech1"] = BuildingState(hp=5, under_construction=False)
        self.table.cog.service.persist(self.game, match)
        _, view = await self.table.panel()
        mark = len(self.table.game_channel.requests)
        opened = await self.table.press(view, ("build", "tech2"))
        self.assertEqual([answer[0] for answer in opened.answers], ["response.edit"])
        self.assertEqual(channel_requests(self.table, mark), [])
        choice = opened.view()
        specs = [item.choice[2] for item in choice.children if (item.choice or ("",))[0] == "spec"]
        self.assertEqual(specs, list(self.table.match.player(seat).specs))
        back = await self.table.press(choice, "Back")
        self.assertIs(back.view().prompt.kind, PromptKind.MAIN_ACTION)
        old = self.game.turn_message_id
        mark = len(self.table.game_channel.requests)
        chosen = await self.table.press(choice, ("spec", "tech2", specs[1]))
        self.assertEqual([answer[0] for answer in chosen.answers], PANEL_EDITED)
        self.assertEqual(channel_requests(self.table, mark), edited(self.table, old))
        self.assertEqual(self.table.match.player(seat).tech2_spec, specs[1])
