"""
The turn on Discord (docs/design/tnp.md, "The turn on Discord"): each
seat's panel, the answers it sends, and what a turn puts in the channel.

- **A panel** is one seat's, ephemeral, to its player alone: the seat's
  player board, the panel's words (`tnp.formatting`'s, off the prompt's
  options) and its controls (`cogs.tnp_views.panel_view`). A click is
  answered by redrawing the panel in place through the click's own
  response, which spends nothing from the channel's bucket; the board
  is drawn again only where the turn or the phase has moved since. A
  seat that has locked in its plan sees its attack board beside its
  player board until the reveal.
- **The table** is edited through the write gate (`BoardRefresher`,
  docs/design/rate-limits.md) as a seat locks in and as the map moves:
  who has locked in, and nothing of either plan.
- **What a turn posts** is the model's lines, one message an attack in
  March -- A's, then B's -- each with its one picture, both deployment
  boards on a message after each spot's attacks, and one for what
  follows, with both seats' player boards after Production, a message
  each; a lone lock-in posts nothing, the table
  saying it. A battle met in March is fought on its own message
  (`cogs/tnp/battles.py`), and a round's record is posted as it ends.

Every picture is drawn off the event loop (`asyncio.to_thread`).
Nothing here decides a rule.
"""

from __future__ import annotations

import asyncio
import io
import logging
from dataclasses import dataclass, field, replace
from typing import Any, Optional, Sequence

import discord

from cogs.tnp.battles import ROUND_FILENAME, battle_key, fighting
from cogs.tnp_views import (
    BATTLE_VIEWS, DEPLOYMENT, INFRASTRUCTURE, MyBoardView, PanelState, empty_steps, panel_view,
    send_ephemeral,
)
from cogs.tnp_helpers import seat_word
from tnp import tokens
from tnp.briefs import board_brief, deployment_brief, map_brief, production_boards, spots_brief
from tnp.catalog import Cost
from tnp.formatting import (
    battle_heading, board_caption, card_trade_lines, cards_lines, cost_text, map_caption,
    phase_heading, plan_summary_lines, pool_line, producing_line, token_text, trade_lines,
)
from tnp.flow.result import FollowOnStep
from tnp.game import GameStatus, RuleRefusal, TnpGame
from tnp.prompts import SIMULTANEOUS, Action, PendingPrompt, PromptKind, prompt_for
from tnp.components import PLAN
from tnp.turn import attack_spots, in_production, normal_plan, plan_cost, pool_after_plan
from tnp.render import render_attack, render_board, render_deployment, render_map, render_spots

LOGGER = logging.getLogger(__name__)

#: The map's file, and a board's: one name each, so an edit in place of
#: the table replaces the picture rather than adding one.
MAP_FILENAME = "tnp-map.png"
BOARD_FILENAME = "tnp-board-{seat}.png"
#: A seat's attack board, under its panel's Deployment step.
DEPLOYMENT_FILENAME = "tnp-deployment-{seat}.png"
#: Both seats' deployment boards, under a March message.
SPOTS_FILENAME = "tnp-spots.png"

#: Discord's limit on a message's text.
MESSAGE_LENGTH = 2000
#: An attack's picture's name (`render_attack`).
ATTACK_FILENAME = "tnp-attack-{spot}-{area}.png"

#: What a seat's panel says while its seat is asked a battle's question.
BATTLE_ELSEWHERE = "Your battle question is on the battle message in the channel"


@dataclass
class Post:
    """One message a result posts (`plan_posts`): a March attack spot's
    ("part"), a battle round's record ("round", with the battle as the
    round left it and which battle), or the rest ("rest")."""

    kind: str
    lines: list
    part: Optional[str] = None
    battle: Any = None
    key: Optional[str] = None
    #: The territory or base the attack it says resolved at.
    area: Optional[str] = None
    #: The attack pictured on it, by area: `(spot, area, map brief)` --
    #: one at most, since Discord shows several pictures on a message as
    #: a cramped grid (the author, 2026-12-18).
    pictures: dict = field(default_factory=dict)
    #: Both deployment boards as a March spot left them, on a "spots"
    #: post of their own, or `None`.
    spots: Any = None
    #: A seat's player board as Production left it, on a "board" post of
    #: its own, or `None`.
    board: Any = None


@dataclass(frozen=True)
class PostPlan:
    """What a result posts, and the battle around it: `battle` the
    battle being fought at the end, `(key, its round's lines so far)`;
    `ended` the battle the record held that is over now; `settled`
    whether a battle's outcome went on the map."""

    posts: list
    battle: Optional[tuple] = None
    ended: Optional[str] = None
    settled: bool = False

#: What **Lock in plan** warns of, by the step left empty.
EMPTY_WARNINGS = {
    INFRASTRUCTURE: "Your plan builds and places nothing: your pool stays as it is.",
    DEPLOYMENT: "Your plan deploys nothing: no attack and no defense, and every unit stays at your base "
                "this turn.",
}


class TurnMixin:
    # -- Words the views ask for -----------------------------------------

    def area_words(self, area: str) -> str:
        return tokens.plain(tokens.area(area), self.catalog)

    def cost_words(self, materials: int, gold: int) -> str:
        return cost_text(Cost(materials, gold))

    def token_words(self, kind: str, count: int) -> str:
        return token_text(kind, int(count))

    # -- The table, through the gate ---------------------------------------

    def map_picture(self, match):
        """The map's brief where a run stops (`Batching.picture`): public
        by construction, so it may be drawn under a post."""
        return map_brief(match, map_caption(match))

    def spots_picture(self, match):
        """Both seats' deployment boards where a run stops in March:
        public by construction (`spots_brief`)."""
        if match is None or match.phase != "march":
            return None
        return spots_brief(self.engine, match, map_caption(match))

    def production_boards(self, match) -> tuple:
        """Both seats' player boards where a run stops at Production,
        public there (TNP 5.9); none at any other stop."""
        return () if match is None else production_boards(self.engine, match, board_caption(match))

    async def spots_file(self, brief) -> discord.File:
        png = await asyncio.to_thread(render_spots, self.catalog, brief)
        return discord.File(io.BytesIO(png), filename=SPOTS_FILENAME)

    async def draw_map(self, brief) -> bytes:
        return await asyncio.to_thread(render_map, self.catalog, brief)

    async def render_match_png(self, game: TnpGame) -> bytes:
        """The table's map as it stands -- the gate's render, drawn when
        the gate writes."""
        return await self.draw_map(self.map_picture(self.service.load(game)))

    def match_file_from_png(self, game: TnpGame, png: bytes) -> discord.File:
        return discord.File(io.BytesIO(png), filename=MAP_FILENAME)

    def table_text_or_none(self, game: TnpGame) -> Optional[str]:
        """The table's words for the gate, or `None` -- the text left
        as it is -- where the match no longer loads."""
        try:
            return self.table_text(game, self.service.load(game))
        except Exception:
            LOGGER.exception("TNP game %s: the table's text could not be read.", game.game_id)
            return None

    def game_channel(self, game: TnpGame, fallback=None):
        return self.bot.get_channel(game.channel_id) or fallback

    # -- A seat's panel ------------------------------------------------------

    async def send_panels(self, interaction: discord.Interaction, game: TnpGame,
                          seats: Sequence[str]) -> None:
        """
        Each seat the clicker holds -- both, in a test game -- as an
        ephemeral message of its own: the seat's board, drawn for that
        seat alone, the panel's words and its controls. The click is
        acknowledged privately first, since a board drawn and uploaded
        can outlast Discord's three seconds.
        """
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True, thinking=True)
        await self.tokens.refresh(self.bot)
        match = self.service.load(game)
        for seat in seats:
            prompt = prompt_for(self.engine, game, match, seat)
            state = PanelState()
            state = replace(state, drawn=self.panel_picture_key(match, seat, prompt, state))
            await interaction.followup.send(
                self.panel_text(game, match, seat, prompt, state),
                files=await self.panel_files(match, seat, prompt, state),
                view=panel_view(self, game.game_id, seat, prompt, state) or discord.utils.MISSING,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )

    def deploying(self, prompt: Optional[PendingPrompt], state: PanelState) -> bool:
        """Whether the panel shows the seat's attack board: its plan's
        Deployment step."""
        return prompt is not None and prompt.kind is PromptKind.PLAN and state.step == DEPLOYMENT and not state.confirm

    def panel_picture_key(self, match, seat: str, prompt: Optional[PendingPrompt], state: PanelState) -> tuple:
        """What the panel's picture is drawn from: the turn and phase, and
        while a plan is asked the step, the plan saved and the pile being
        changed -- **a plan's every change goes on its picture**, a
        click that changes none of these draws nothing again."""
        key = (match.turn, match.phase)
        if prompt is not None and prompt.kind is PromptKind.PLAN:
            plan = match.seat(seat).plan
            key += (self.deploying(prompt, state), repr(plan),
                    state.pile if self.deploying(prompt, state) else None, state.targets)
        return key

    async def panel_files(self, match, seat: str, prompt: Optional[PendingPrompt],
                          state: PanelState) -> list[discord.File]:
        """The pictures under a seat's panel: its attack board in the
        plan's Deployment step; its player board **and** its attack board
        once it has locked in its plan, until the reveal -- the whole plan
        it is waiting on, its own alone, since the panel is ephemeral
        (the author, 2026-12-22); its player board otherwise."""
        if self.deploying(prompt, state):
            return [await self.deployment_file(match, seat, self.picked_spot(seat, prompt, state))]
        board = await self.board_file(match, seat)
        if prompt is None and match.phase == PLAN and match.seat(seat).locked:
            return [board, await self.deployment_file(match, seat)]
        return [board]

    async def deployment_file(self, match, seat: str, picked: Optional[str] = None) -> discord.File:
        brief = deployment_brief(self.engine, match, seat, picked, board_caption(match))
        png = await asyncio.to_thread(render_deployment, self.catalog, brief)
        return discord.File(io.BytesIO(png), filename=DEPLOYMENT_FILENAME.format(seat=seat))

    def picked_spot(self, seat: str, prompt: PendingPrompt, state: PanelState) -> Optional[str]:
        """The attack board's name of the pile the panel is changing."""
        view = panel_view(self, "", seat, prompt, state)
        pile = getattr(view, "state", state).pile
        return view.spot_label(pile) if pile else None

    async def board_file(self, match, seat: str) -> discord.File:
        return await self.board_brief_file(board_brief(self.engine, match, seat, board_caption(match)))

    async def board_brief_file(self, brief) -> discord.File:
        png = await asyncio.to_thread(render_board, self.catalog, brief)
        return discord.File(io.BytesIO(png), filename=BOARD_FILENAME.format(seat=brief.seat))

    def panel_text(self, game: TnpGame, match, seat: str, prompt: Optional[PendingPrompt],
                   state: PanelState = PanelState()) -> str:
        """
        A seat's panel in words: a refusal first where the last click
        was refused, whose board it is, its pool, what it is producing,
        and what it is asked
        -- the prompt's ask and its options in words, a trade's as saved
        so far; a plan's panel only its hand in the advanced game, its
        picture and buttons saying the rest. **That seat's alone**: it reads the
        seat's own prompt and nothing of the other seat's.
        """
        lines = []
        if state.notice:
            lines.append(f"**Not done:** {state.notice}")
        if state.confirm and prompt is not None and prompt.kind is PromptKind.PLAN:
            empty = empty_steps(prompt.options.plan)
            lines.append("**Before you lock in:** " + " ".join(EMPTY_WARNINGS[one] for one in empty)
                         + " Once you lock in, the plan cannot be changed this turn.")
        lines += [
            f"{phase_heading(match)} -- your board, **{seat_word(seat)}**.",
            # The pool less what the plan costs, as the board shows it.
            self.render_text(pool_line(pool_after_plan(self.engine, match, seat)), game),
        ]
        producing = producing_line(*in_production(match, seat))
        if producing:
            lines.append(self.render_text(producing, game))
        if prompt is None:
            if match.seat(seat).locked:
                lines.append("You have locked in your production and deployment choices. The game awaits the other player.")
                lines += [self.render_text(line, game) for line in self.locked_plan_lines(match, seat)]
            elif fighting(match):
                lines.append("A battle is being fought; the other seat is asked on its message.")
            else:
                lines.append("Nothing is asked of you now.")
            return "\n".join(lines)
        if prompt.kind is PromptKind.PLAN:
            # The heading, the pool and the production: the picture shows the plan and
            # the buttons what may be built, placed and deployed, and
            # the attack board how deployment works. The advanced game's
            # hand is said, since no picture shows it.
            lines += [self.render_text(line, game) for line in cards_lines(prompt.options)]
            return fit("\n".join(lines))
        lines.append(self.render_text(prompt.ask, game))
        said: list[str] = []
        if prompt.kind is PromptKind.TRADE:
            said = card_trade_lines(prompt.options) if prompt.options.advanced else trade_lines(prompt.options)
        elif prompt.kind is PromptKind.TACTIC:
            said = [
                "Your tactic cards: " + ", ".join(
                    tokens.card(one.card) + ("" if one.card in prompt.options.applies else " (its units are not here)")
                    for one in prompt.options.cards
                ) + ".",
                "Nothing of your choice is shown until both seats have chosen.",
            ]
        elif prompt.kind in BATTLE_VIEWS:
            link = self.battle_link(game)
            said = [f"{BATTLE_ELSEWHERE}" + (f": {link}" if link else ".")]
        lines += [self.render_text(line, game) for line in said]
        return fit("\n".join(lines))

    def locked_plan_lines(self, match, seat: str) -> list[str]:
        """A locked seat's plan in words -- each attack and defense, and
        what its Infrastructure costs (TNP 5.2, 5.3) -- beside the two boards a locked panel shows."""
        state = match.seat(seat)
        if match.phase != PLAN or not state.plan:
            return []
        plan = normal_plan(state.plan)
        cost = plan_cost(self.engine, plan, state)
        return plan_summary_lines(state.plan, attack_spots(match, seat),
                                  {"materials": cost.materials, "gold": cost.gold})

    async def answer_panel(self, interaction: discord.Interaction, view, action: Optional[Action],
                           state: PanelState) -> None:
        """
        A panel's click: `action` answered through the service, or with
        none the panel shown again in `state`; then the panel redrawn in
        place by the click's own response -- a refusal at its head --
        and, where the answer did something in public, that posted and
        the table edited (`present`).
        """
        game = view.game()
        if game is None or game.status is not GameStatus.PLAYING:
            await send_ephemeral(interaction, "This game is not being played.")
            return
        result = None
        if action is not None:
            try:
                result = self.service.apply_action(game.game_id, action)
            except RuleRefusal as refused:
                state = replace(state, notice=str(refused))
            else:
                if result.refused:
                    notice = result.refusal + (f" ({result.cite})" if result.cite else "")
                    state = replace(state, notice=notice)
        match = self.service.load(game) if result is None or result.refused else result.match
        seat = view.seat
        prompt = prompt_for(self.engine, game, match, seat)
        if prompt is not None and prompt.kind is not view.prompt.kind:
            # A new question: nothing of the last one's choices carries.
            state = PanelState(notice=state.notice, drawn=state.drawn)
        now = self.panel_picture_key(match, seat, prompt, state)
        new_view = panel_view(self, game.game_id, seat, prompt, replace(state, drawn=now))
        text = self.panel_text(game, match, seat, prompt, state)
        fields = dict(content=text, view=new_view, allowed_mentions=discord.AllowedMentions.none())
        if state.drawn != now:
            # What the picture shows has moved -- the turn, the phase, the
            # plan's step, the plan itself or the pile being changed: it
            # is drawn again, through the click's own webhook.
            await interaction.response.defer()
            await interaction.edit_original_response(
                attachments=await self.panel_files(match, seat, prompt, state), **fields,
            )
        else:
            await interaction.response.edit_message(**fields)
        if result is not None and not result.refused:
            await self.present(self.game_channel(game, interaction.channel), game, result, action)

    # -- What a turn posts ----------------------------------------------------

    def plan_posts(self, game: TnpGame, result) -> "PostPlan":
        """
        A result's lines as the messages they are posted in, and where a
        battle's round stands:

        - the groups a March attack closed (`Narration.part`, "A" then
          "B", and `Narration.area`) one message an attack, with its one
          picture -- the map around the area it resolved at, with the
          piles revealed there -- and after a spot's attacks both
          deployment boards as it left them, a message of their own:
          Discord shows several pictures on one message as a cramped
          grid (the author, 2026-12-18);
        - **a battle round's record** where a round ended (a group closed
          at `END_ROUND`): what the round said before this click, kept on
          the record, and what it said in it, with the battle as the round
          left it -- the battle's outcome on the map (`SETTLE_BATTLE`'s
          own group) joined to its last round;
        - **both seats' player boards as Production left them**, a message
          each after its lines (the author, 2026-12-21): the one moment a
          board is public (`production_boards`);
        - everything else -- March's end, Production, the trades, Cleanup
          -- one message after them, which where it opens the next turn
          carries the map and becomes the table (`open_table`);
        - and **while a battle is on at the end**, the lines of its round
          so far, for the battle message, rather than a post.
        """
        prior = game.battle_post or {}
        log_key, log = prior.get("key"), list(prior.get("lines") or [])
        posts: list[Post] = []
        spots: dict = {}
        settled = False
        for group in result.groups:
            lines = [line for line in group.lines if line]
            picture = group.picture
            if group.step is FollowOnStep.END_ROUND and picture is not None and picture.battle is not None:
                if picture.key != log_key:
                    log_key, log = picture.key, []
                posts.append(Post(
                    "round", [battle_heading(picture.battle), *log, *lines],
                    battle=picture.battle, key=picture.key,
                ))
                log = []
                continue
            if group.step is FollowOnStep.SETTLE_BATTLE:
                settled = True
                if posts:
                    posts[-1].lines += lines
                elif lines:
                    posts.append(Post("rest", lines))
                continue
            last = posts[-1] if posts else None
            if last is not None and last.kind == "part" and last.part == group.part and last.area is None:
                # The reveal's lines, or a spot's with no territory yet,
                # lead into the spot's first attack.
                last.area = group.area
            if last is None or last.kind == "round" or last.part != group.part or (
                    group.area is not None and last.area != group.area):
                last = Post("part" if group.part is not None else "rest", [], part=group.part,
                            area=group.area)
                posts.append(last)
            last.lines += lines
            if group.step is FollowOnStep.PRODUCE and picture is not None:
                posts += [Post("board", [BOARD_POST_CAPTION.format(seat=tokens.seat(board.seat))], board=board)
                          for board in picture.boards]
                continue
            if group.part is not None and picture is not None and picture.spots is not None:
                # Both deployment boards as the spot left them, on a
                # message of their own after the spot's attacks.
                spots[group.part] = picture.spots
            if group.part is not None and group.area is not None and picture is not None:
                # The latest picture of the territory the attack resolved
                # at: one picture a message.
                last.pictures = {group.area: (group.part, group.area, picture.map)}
        tail = [line for line in result.narration if line]
        match = result.match
        battle = None
        if fighting(match):
            key = battle_key(match)
            battle = (key, (log if key == log_key else []) + tail)
        elif tail:
            if posts and posts[-1].kind == "rest":
                posts[-1].lines += tail
            else:
                posts.append(Post("rest", tail))
        posts = with_spots([post for post in posts if post.lines], spots)
        ended = prior.get("key") if prior.get("key") and (battle is None or battle[0] != prior.get("key")) else None
        return PostPlan(posts, battle, ended, settled)

    def lone_lock(self, result, action: Optional[Action]) -> bool:
        """A seat locking in while the other is still asked the same: the
        table says so, and nothing is posted."""
        return (
            action is not None and action.kind in SIMULTANEOUS and action.choice == "lock"
            and not result.groups
            and any(prompt.kind is action.kind for prompt in result.prompts)
        )

    def closing_lines(self, game: TnpGame, result) -> list[str]:
        """What a post ends on: where the questions now asked are
        answered -- **My board**, under the post itself (`present`), or
        for a battle's, the battle message."""
        if not result.prompts:
            return []
        ping = " ".join(f"<@{user_id}>" for user_id in self.asked_players(game, result))
        ping = f"{ping} " if ping else ""
        if fighting(result.match):
            link = self.battle_link(game)
            where = f"the battle message ({link})" if link else "the battle message"
            return [f"{ping}{self.render_text(result.prompts[0].ask, game)} Answer on {where}."]
        closing = f"{ping}Open **My board** to take your turn."
        if len(result.prompts) == 1 and result.prompts[0].kind not in SIMULTANEOUS:
            return [self.render_text(result.prompts[0].ask, game), closing]
        return [closing]

    def handed_over(self, game: TnpGame, result, asked_before: Optional[str]) -> bool:
        """Whether a battle click passed the question to another person:
        the seat asked now is held by somebody other than whoever held
        the seat asked before -- never in a test game, one person in both
        seats."""
        if asked_before is None or not result.prompts:
            return False
        before = game.seats.get(asked_before, {}).get("id")
        return any(one != before for one in self.asked_players(game, result))

    def asked_players(self, game: TnpGame, result) -> list[int]:
        """The people asked something now, each once -- one person in both
        seats of a test game pinged once. The only mentions TNP makes: a
        post that ends on a question pings whoever must answer it (the
        author, 2026-11-06), and nothing else pings anyone."""
        found: list[int] = []
        for prompt in result.prompts:
            user_id = game.seats.get(prompt.asked_seat, {}).get("id")
            if user_id is not None and user_id not in found:
                found.append(user_id)
        return found

    async def present(self, channel, game: TnpGame, result, action: Optional[Action] = None, *,
                      clicked=None, fresh_battle: bool = False,
                      asked_before: Optional[str] = None) -> None:
        """
        What a result puts in public, in order: the battle message clicked
        redrawn through the click's own webhook (`clicked`); the posts,
        A then B, a round's record, then the rest (`plan_posts`), each its
        own send with its pictures; a battle that has just opened -- or,
        with `fresh_battle`, one being fought -- posted as its own
        message; the questions now asked named at the foot, whoever must
        answer pinged; and the table edited through the gate, unless only
        a battle moved. A save says nothing and moves nothing. A failed
        send is logged and the rest goes on -- the turn is saved.
        """
        if channel is None or result.refused:
            return
        quiet = self.lone_lock(result, action)
        plan = self.plan_posts(game, result)
        posts = [] if quiet else plan.posts
        match = result.match
        prior = game.battle_post or {}
        # The round records' pictures, drawn once each: the last of a
        # battle's is also its message's final picture.
        pngs: dict[int, bytes] = {}
        for index, post in enumerate(posts):
            if post.kind == "round":
                pngs[index] = await self.battle_png(post.battle)
        final = None
        if plan.ended is not None:
            for index, post in enumerate(posts):
                if post.kind == "round" and post.key == plan.ended:
                    final = (post, pngs[index])
        # The battle message: the clicked one redrawn, or a battle's end
        # put on it; a new battle's posted after the posts.
        new_battle = plan.battle is not None and (
            fresh_battle or prior.get("key") != plan.battle[0] or prior.get("id") is None
        )
        if plan.battle is not None:
            self.note_battle(game, key=plan.battle[0], lines=plan.battle[1])
        elif prior.get("key"):
            self.note_battle(game, key=None, lines=())
        if final is not None:
            post, png = final
            if clicked is not None:
                # The record's lines less its heading, which the
                # battle message has of its own.
                await self.edit_clicked_battle(clicked, game, match, post.lines[1:], picture=True,
                                               battle=post.battle, png=png)
            else:
                await self.edit_battle_message(channel, game, match, post.lines[1:], post.battle, png,
                                               message_id=prior.get("id"))
        elif plan.ended is not None:
            # Over with no round's end -- a base nobody defended once its
            # emergency defense was declined: its controls taken off.
            await self.close_battle_message(channel, clicked, game, prior.get("id"))
        elif plan.battle is not None and not new_battle:
            if clicked is not None:
                await self.edit_clicked_battle(clicked, game, match, plan.battle[1],
                                               picture=result.board_changed or bool(posts))
            else:
                await self.edit_battle_message(channel, game, match, plan.battle[1])
        pinged: list[int] = []
        view = None
        # A new turn opened -- Production and Trade and Cleanup done, the
        # next Infrastructure asked: the post that says so carries the map
        # (the author, 2026-12-18) and becomes the table (`open_table`).
        opening = None
        if (match is not None and match.winner is None and match.phase == PLAN
                and posts and posts[-1].kind == "rest"):
            opening = len(posts) - 1
        table_opened = False
        closing: list[str] = []
        # The ping goes on the last post with words of the turn's: a
        # spot's deployment boards, or Production's boards, may follow it.
        asking = next((index for index in range(len(posts) - 1, -1, -1)
                       if posts[index].kind not in ("spots", "board")), None)
        if asking is not None and not new_battle:
            closing = self.closing_lines(game, result)
            if closing:
                if asking != opening:
                    posts[asking].lines += closing
                pinged = self.asked_players(game, result)
                if not fighting(match):
                    view = MyBoardView(self, game.game_id)
        for index, post in enumerate(posts):
            if index == opening:
                table_opened = await self.open_table(
                    channel, game, match, post.lines, "\n".join(closing) or None, pinged)
                continue
            text = "\n".join(self.render_text(line, game) for line in post.lines)
            files = []
            if post.kind == "round":
                files = [self.battle_file(pngs[index], ROUND_FILENAME.format(round=post.battle.round))]
            after = []
            if post.spots is not None:
                after = [await self.spots_file(post.spots)]
            if post.board is not None:
                after = [await self.board_brief_file(post.board)]
            await self.post(channel, game, text, list(post.pictures.values()),
                            pinged if index == asking else (), files=files, after=after,
                            view=view if index == asking else None)
        if new_battle:
            await self.post_battle_message(channel, game, match, plan.battle[1],
                                           self.asked_players(game, result))
        elif plan.battle is not None and not posts and self.handed_over(game, result, asked_before):
            # The battle's question passed to somebody else inside the
            # round, and no post of this click pings them already.
            await self.ping_the_asked(channel, game, result)
        table_moved = quiet or plan.settled or any(post.kind != "round" for post in posts) or (
            result.board_changed and plan.battle is None and plan.ended is None
        )
        if match is not None and match.winner is not None:
            # The win was announced in the lines above, once: the table
            # becomes the final message, and the channel is archived.
            await self.finish_game(channel, game)
        elif table_moved and not table_opened:
            await self.boards.refresh(channel, game)

    async def attack_file(self, spot: str, area: str, brief) -> discord.File:
        """One attack's picture: the map around `area`, with the piles
        revealed there (`render_attack`), drawn off the event loop."""
        png = await asyncio.to_thread(render_attack, self.catalog, brief, area, spot)
        return discord.File(io.BytesIO(png), filename=ATTACK_FILENAME.format(spot=spot, area=area))

    async def post(self, channel, game: TnpGame, text: str, pictures=(), pinged=(), files=(),
                   after=(), view=None) -> None:
        """One message, with its attacks' pictures where it has any,
        `files` drawn already (a round's battle) before them and `after`
        (both deployment boards, a player board) after them -- and where the text is
        longer than Discord takes, the rest in the messages after it, the
        pictures and `view`'s buttons on the last. `pinged` are the users
        its mentions may ping; every other mention is inert."""
        chunks = split_text(text)
        drawn = list(files)
        for index, chunk in enumerate(chunks):
            extra: dict = {}
            if index == len(chunks) - 1:
                files = drawn + [await self.attack_file(*picture) for picture in pictures] + list(after)
                if files:
                    extra["files"] = files
                if view is not None:
                    extra["view"] = view
            mentions = discord.AllowedMentions.none()
            if pinged:
                mentions = discord.AllowedMentions(
                    everyone=False, roles=False,
                    users=[discord.Object(id=user_id) for user_id in pinged],
                )
            try:
                await channel.send(chunk, allowed_mentions=mentions, **extra)
            except discord.HTTPException as error:
                LOGGER.error("Could not post a turn's lines in TNP game %s: %s", game.game_id, error)
                return


#: The words over both deployment boards, posted after a spot's attacks.
SPOTS_CAPTION = "Both deployment boards in attack {part}."


#: The words over a seat's player board, posted after Production.
BOARD_POST_CAPTION = "{seat}'s base after Production."


def with_spots(posts: list, spots: dict) -> list:
    """`posts` with both deployment boards, as each spot left them, on a
    message of their own after that spot's last attack."""
    out: list = []
    for index, post in enumerate(posts):
        out.append(post)
        following = posts[index + 1] if index + 1 < len(posts) else None
        if post.kind == "part" and post.part in spots and (
                following is None or following.kind != "part" or following.part != post.part):
            out.append(Post("spots", [SPOTS_CAPTION.format(part=post.part)], part=post.part,
                            spots=spots.pop(post.part)))
    return out


def fit(text: str) -> str:
    """A panel's text cut to Discord's length."""
    return text if len(text) <= MESSAGE_LENGTH else text[: MESSAGE_LENGTH - 1] + "…"


def split_text(text: str) -> list[str]:
    """Text in messages of at most Discord's length, split at lines."""
    chunks, current = [], ""
    for line in text.split("\n"):
        while len(line) > MESSAGE_LENGTH:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:MESSAGE_LENGTH])
            line = line[MESSAGE_LENGTH:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > MESSAGE_LENGTH:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or [""]


__all__ = ["BATTLE_ELSEWHERE", "BOARD_FILENAME", "MAP_FILENAME", "Post", "PostPlan", "TurnMixin", "split_text"]
