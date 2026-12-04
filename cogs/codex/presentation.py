"""
The board and the game's place: the board rendered off the event loop
(`codex/render.py` through `asyncio.to_thread`), the gate's one
forwarder, where the game is played -- its own channel, else a Discord
thread, else the channel the lobby was asked for in -- the turn message
posted -- for a new turn, or again at the foot of the channel on
`/codex resume` or an undo to the previous turn -- and a player's hand,
their whole deck and their codex sent to them alone.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import time
from typing import Optional

import discord

from codex import history
from codex.game import START_MESSAGES_KEPT, CodexGame, GameStatus
from codex.prompts import tech_is_owed
from codex.render import render_board_mapped, render_hand
from cogs.codex_helpers import (
    BOARD_IMAGE_FILENAME_PREFIX,
    channel_name,
    codex_games_category,
    elapsed_ms,
    mention_ids,
    pictures_size,
    seat_label,
)
from cogs.codex_views import (
    CodexBrowser,
    HandView,
    LobbyView,
    TurnMessageView,
    acknowledge,
    deck_caption,
    deck_file,
    drawn_acknowledged,
    hand_caption,
    hand_files,
    picture_file,
    revealed_caption,
    revealed_files,
    send_answer,
    send_ephemeral,
    side_label,
)

LOGGER = logging.getLogger(__name__)

#: What the board does not draw: the match's history, which changes with
#: every action whether or not anything on the table moved.
UNDRAWN_FIELDS = ("turn_snapshots", "journal", "events")


def board_key(match, layout: str, names) -> str:
    """What the board is drawn from, as one string: the match without
    its history (`UNDRAWN_FIELDS`), the layout and the seats' names. The
    card catalog is fixed, and the ATK and HP on the cards are the
    engine's reading of the match, so the same key is the same board."""
    position = {key: value for key, value in match.to_dict().items() if key not in UNDRAWN_FIELDS}
    return json.dumps([position, layout, sorted(names.items())], sort_keys=True, default=str)


#: How many boards' maps `board_map` keeps, across games: the publisher
#: asks for one as the bytes are handed to it, right after they are drawn.
BOARD_MAPS_KEPT = 32


class PresentationMixin:
    async def render_match_png(self, game: CodexGame, match=None) -> bytes:
        """The board as WebP bytes (`render.WEBP_QUALITY`), drawn off
        the event loop -- or, where nothing it is drawn from has changed
        since the last one this game drew, that one's bytes. The name is
        the gate's: `BoardRefresher` looks this and `match_file_from_png`
        up on the cog by D12 Ball's names."""
        if match is None:
            match = self.service.load(game)
        names = self.seat_names(game)
        key = board_key(match, game.board_layout, names)
        drawn = self.boards_drawn.get(game.game_id)
        if drawn is not None and drawn[0] == key:
            # The table has not moved -- a click that only said
            # something -- so the board is the one already drawn, and
            # the gate edits the text alone (`BoardRefresher.write`).
            return drawn[1]
        webp, drawn_map = await asyncio.to_thread(
            render_board_mapped, match, game.board_layout, names, self.engine.catalog,
            stats=self.engine.board_reading,
        )
        self.boards_drawn[game.game_id] = (key, webp)
        self.board_maps[hashlib.sha256(webp).hexdigest()] = drawn_map
        while len(self.board_maps) > BOARD_MAPS_KEPT:
            del self.board_maps[next(iter(self.board_maps))]
        return webp

    def board_map(self, board: bytes) -> Optional[dict]:
        """Where the cards are on `board` (`render_board_mapped`), for
        the site's hover -- `None` for bytes this process did not draw
        lately, a board read back off a pin among them."""
        return self.board_maps.get(hashlib.sha256(board).hexdigest())

    def match_file_from_png(self, game: CodexGame, png: bytes) -> discord.File:
        return discord.File(
            io.BytesIO(png),
            filename=f"{BOARD_IMAGE_FILENAME_PREFIX}{game.game_number}-board.webp",
        )

    async def refresh_match_image(self, game: CodexGame, png: Optional[bytes] = None) -> None:
        """**The one forwarder** over the turn message's write gate: an
        edit in place, after an action, an undo of the turn, or **Swap
        view** -- and the site's current turn with it."""
        self.keep_turn_lines()
        if self.publisher is not None:
            self.publisher.current(game, board=png)
        channel = self.bot.get_channel(game.channel_id) if game.channel_id else None
        if channel is None:
            return
        await self.boards.refresh(channel, game, png)

    def bot_access(self) -> discord.PermissionOverwrite:
        """The bot's own place in a game's channel: it writes, deletes its
        own turn messages and pins each finished turn's, and manages the
        channel, to rename it at Start and archive it later."""
        return discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True,
            manage_channels=True, manage_messages=True, attach_files=True,
        )

    def channel_overwrites(self, guild: discord.Guild,
                           bot_member: discord.Member) -> dict:
        """
        A game's channel is open to the whole server, from the lobby to
        the end: anyone may read it and talk in it (the author,
        2026-10-08 -- the hands are ephemeral, so a watcher sees the
        table and nothing more, and may say what they think of it).
        """
        return {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
            ),
            bot_member: self.bot_access(),
        }

    async def create_game_channel(self, guild: discord.Guild, game: CodexGame) -> discord.TextChannel:
        """
        The game's channel, made when the lobby opens: `codex-<n>` under
        Codex Games, open to the server. The lobby is posted in it and
        the game is played in it. Every failure is a `ValueError`
        carrying the sentence to show.
        """
        bot_member = guild.me
        try:
            category = await codex_games_category(guild)
            return await guild.create_text_channel(
                name=channel_name(game),
                category=category,
                overwrites=self.channel_overwrites(guild, bot_member),
                reason=f"Codex game {game.game_number}",
            )
        except discord.Forbidden:
            raise ValueError(
                "I do not have permission to create the Codex Games category or its channels."
            )
        except discord.HTTPException as error:
            raise ValueError(f"Discord could not create the channel: {error}")

    async def open_game_place(self, interaction: discord.Interaction, game: CodexGame):
        """
        Where `/codex create_game`'s game is played, with its lobby posted
        there -- the first of three the bot may make and post in (the
        author, 2026-10-10):

        1. **a channel of its own**, `codex-<n>` under Codex Games
           (`create_game_channel`);
        2. where it may not, **a public thread of that name** in the
           channel the command was typed in;
        3. where it may make neither, **that channel itself** -- unless a
           Codex game or lobby is already open in it, since a channel
           holds one game at a time (`game_for_channel`).

        A place made whose lobby cannot be posted is deleted and the next
        tried. Returns `(place, venue, lobby message)`, the venue one of
        `codex.game.VENUES`; raises `ValueError` carrying the sentence to
        show when there is nowhere.
        """
        here = interaction.channel or self.bot.get_channel(interaction.channel_id)
        try:
            channel = await self.create_game_channel(interaction.guild, game)
        except ValueError as error:
            LOGGER.info("Codex game %s: no channel of its own, so a thread or here (%s)",
                        game.game_id, error)
        else:
            message = await self.post_lobby(channel, game)
            if message is not None:
                return channel, "channel", message
            await self.delete_place(channel, game)
        if isinstance(here, discord.TextChannel):
            try:
                thread = await here.create_thread(
                    name=channel_name(game),
                    type=discord.ChannelType.public_thread,
                    # A week, the longest: a game may sit a few days
                    # between turns, and a post wakes it either way.
                    auto_archive_duration=10080,
                    reason=f"Codex game {game.game_number}",
                )
            except discord.HTTPException as error:
                LOGGER.info("Codex game %s: no thread either, so here (%s)", game.game_id, error)
            else:
                message = await self.post_lobby(thread, game)
                if message is not None:
                    return thread, "thread", message
                await self.delete_place(thread, game)
        if here is None:
            raise ValueError("I could not create a channel or a thread for the game, "
                             "and I cannot find this channel to open it here.")
        if self.open_game_for_channel(here.id) is not None:
            raise ValueError(
                "I could not create a channel or a thread for the game, and a Codex game "
                "is already open in this channel: finish or abandon it first."
            )
        message = await self.post_lobby(here, game)
        if message is None:
            raise ValueError("I could not create a channel or a thread for the game, "
                             "nor post its lobby in this channel.")
        return here, "here", message

    async def post_lobby(self, place, game: CodexGame) -> Optional[discord.Message]:
        """The lobby posted in `place`, or `None` where Discord refused it."""
        try:
            return await place.send(self.lobby_text(game), view=LobbyView(self, game.game_id))
        except discord.HTTPException as error:
            LOGGER.info("Could not post the lobby of Codex game %s: %s", game.game_id, error)
            return None

    async def delete_place(self, place, game: CodexGame) -> None:
        """A channel or thread made for a lobby that could not be posted."""
        try:
            await place.delete(reason="The Codex lobby could not be posted")
        except discord.HTTPException as error:
            LOGGER.warning("Could not delete the empty place of Codex game %s: %s",
                           game.game_id, error)

    async def name_game_channel(self, channel, game: CodexGame) -> None:
        """
        At Start, the lobby's channel -- or thread -- is renamed for its
        players, `codex-<n>-<p1>-vs-<p2>` (a free-for-all's
        `codex-<n>-ffa-<p1>-<p2>-<p3>`, a dragon's
        `codex-<n>-<p1>-<p2>-vs-<p3>-<p4>`); its permissions stand. A
        channel the game was only opened in (venue "here") is not the
        bot's to rename. A failure is logged and the game goes on either
        way.
        """
        if game.venue == "here":
            return
        try:
            await channel.edit(
                name=channel_name(game), reason=f"Codex game {game.game_number} started",
            )
        except discord.HTTPException as error:
            LOGGER.warning("Could not rename the channel of Codex game %s: %s", game.game_id, error)

    # -- The turn's start ---------------------------------------------------

    def turn_start_owed(self, game: CodexGame, match) -> bool:
        """Whether the current turn's start is owed its pinned message:
        its main phase has opened (`history.opened`) and no message is
        pinned for it yet. A finished game owes none."""
        return (match.winner is None and history.opened(match)
                and match.turn not in game.start_message_ids)

    async def pin_turn_start(self, game: CodexGame, message) -> None:
        try:
            await message.pin(reason="The start of a turn of a Codex game")
        except discord.HTTPException as error:
            # Discord caps a channel's pins; past the cap the turn's
            # start still stands, unpinned.
            LOGGER.warning("Could not pin the start of a turn of Codex game %s: %s",
                           game.game_id, error)

    def note_turn_start(self, game: CodexGame, turn: int, message_id: int, png: bytes) -> None:
        """The record keeps the start's message, for the undos to delete,
        and the cog its board, for the turn's history entry."""
        game.start_message_ids[turn] = message_id
        for old in sorted(game.start_message_ids)[:-START_MESSAGES_KEPT]:
            del game.start_message_ids[old]
        self.service.save()
        self.turn_start_boards[game.game_id] = (turn, png, self.board_map(png))

    async def opening_png(self, game: CodexGame, match) -> bytes:
        """The board as the current turn's main phase opened
        (`GameService.turn_opening`) -- `match` itself where nothing has
        been done since, which the cache then draws once for the turn
        message too; the turn's opening still, where the start is pinned
        late, in a game already under way when the starts began to be
        pinned (2026-10-21)."""
        opening = self.service.turn_opening(game.game_id, match.turn)
        return await self.render_match_png(game, opening if opening is not None else match)

    async def post_turn_start(self, channel: discord.TextChannel, game: CodexGame, match) -> None:
        """
        **The turn's start**, posted and pinned where its main phase has
        opened before its message goes up -- a turn that owes no tech, the
        first two among them: the turn's heading and the board as the main
        phase opened, no lines and no buttons, pinging nobody (the turn
        message under it pings). So the pins are each turn's start, before
        any action of it (the author, 2026-10-21).
        """
        png = await self.opening_png(game, match)
        try:
            message = await channel.send(
                self.turn_header(game, match), file=self.match_file_from_png(game, png),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException as error:
            LOGGER.warning("Could not post the start of a turn of Codex game %s: %s", game.game_id, error)
            return
        self.note_turn_start(game, match.turn, message.id, png)
        await self.pin_turn_start(game, message)

    async def drop_stale_starts(self, channel, game: CodexGame, match) -> None:
        """
        After an undo: the start messages of turns the undo took back
        deleted, and their pins with them -- every turn after the
        restored one, and the restored turn's own where it is back
        before its main phase opened (its tech asked again), so the start
        is pinned afresh when it opens.
        """
        stale = [turn for turn in game.start_message_ids
                 if turn > match.turn or (turn == match.turn and not history.opened(match))]
        if not stale:
            return
        for turn in stale:
            message_id = game.start_message_ids.pop(turn)
            if channel is not None:
                await self.delete_table_message(channel, game, message_id)
        self.service.save()
        held = self.turn_start_boards.get(game.game_id)
        if held is not None and held[0] in stale:
            del self.turn_start_boards[game.game_id]

    async def turn_start_png(self, game: CodexGame, turn: int) -> Optional[bytes]:
        """The board pinned at `turn`'s start, for its history entry on
        the site: the bytes the pin carries where this process pinned it,
        its map put back where the cog has drawn past it; after a
        restart, drawn again off the model (`GameService.turn_opening`),
        the same bytes. `None` where neither is had."""
        held = self.turn_start_boards.get(game.game_id)
        if held is not None and held[0] == turn:
            _, png, drawn_map = held
            if drawn_map is not None:
                self.board_maps[hashlib.sha256(png).hexdigest()] = drawn_map
            return png
        opening = self.service.turn_opening(game.game_id, turn)
        if opening is None:
            return None
        return await self.render_match_png(game, opening)

    async def post_turn_message(self, channel: discord.TextChannel, game: CodexGame,
                                match=None, *, replace: bool = False,
                                ping: Optional[bool] = None,
                                follows_start: bool = False) -> discord.Message:
        """
        Post the turn's message **at the foot of the channel** -- the
        board as its picture, its text "**Turn 7** -- @perrytom (Bashing)"
        and the turn's lines, the game's buttons. Two ways:

        - **A new turn's** (`replace=False`): the one it follows stands
          above it as that turn's summary and becomes the record's
          `previous_turn_message_id`, what the undo to the previous turn
          puts back. The post pings the player whose turn it is, and
          only them.
        - **The same turn's again** (`replace=True`): on `/codex
          resume` -- which also brings the board back down when talk
          in the channel has pushed it out of sight -- and on an undo
          to the previous turn. The message it replaces is deleted. It pings
          nobody unless `ping`. An action edits the message in place
          instead, through the gate (`refresh_match_image`; the author,
          2026-10-12, going back on 2026-10-09's post-per-action).

        - **The same turn's under its start** (`follows_start`): the
          message the turn was handed over under became the turn's start
          as its main phase opened (`open_turn`), and stands above; it
          is neither the previous turn's nor deleted, and the post pings
          nobody, since the one it follows did.

        The turn message is never pinned: a pin is a system message of
        its own, which would land under the board, and every action edits
        the message after it. **Where the turn's main phase has opened
        and its start is not yet pinned, the start goes up first**
        (`post_turn_start`), so its pin's notice lands above the turn
        message. Posted under the gate's lock, so
        no edit of the gate's lands on a message on its way out, and
        handed to the gate after (`BoardRefresher.posted`) as the board
        it keeps. The record's new ids are saved through the service.
        """
        self.keep_turn_lines()
        if match is None:
            match = self.service.load(game)
        if ping is None:
            ping = not replace and not follows_start
        if self.turn_start_owed(game, match):
            await self.post_turn_start(channel, game, match)
        started = time.perf_counter()
        png = await self.render_match_png(game, match)
        drawn = elapsed_ms(started)
        text = self.turn_text(game, match)
        # The players whose turn it is: a dragon's two teammates, whom the
        # heading names and the post pings both (decision 13).
        pinged = mention_ids(game, self.engine.turn_seats(match))
        state = self.boards.state(game.game_id)
        async with state.lock:
            started = time.perf_counter()
            message = await channel.send(
                text,
                file=self.match_file_from_png(game, png),
                view=TurnMessageView(self, game.game_id),
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False,
                    users=[discord.Object(id=one) for one in pinged] if ping and pinged else False,
                ),
            )
            LOGGER.info("Codex game #%s: the board drawn in %d ms (%d KB), posted in %d ms",
                        game.game_number, drawn, len(png) // 1024, elapsed_ms(started))
            old = game.turn_message_id
            game.turn_message_id = message.id
            if not replace and not follows_start:
                game.previous_turn_message_id = old
            self.service.save()
            if replace and old is not None:
                await self.delete_table_message(channel, game, old)
        self.boards.posted(channel, game, message, png, text)
        if self.publisher is not None:
            # The bytes just posted: one already up is a live.json at most.
            self.publisher.current(game, match, png)
        return message

    async def delete_table_message(self, channel: discord.TextChannel, game: CodexGame,
                                   message_id: int) -> None:
        """A turn message deleted; one already gone is no matter."""
        try:
            await channel.get_partial_message(message_id).delete()
        except discord.NotFound:
            pass
        except discord.HTTPException as error:
            LOGGER.warning("Could not delete a turn message of Codex game %s: %s", game.game_id, error)

    async def send_hand_menu(self, interaction: discord.Interaction, game: CodexGame, match,
                             seat: int) -> None:
        """What **My hand** answers `seat` with: the panel for the
        active player, the hand for the other."""
        if seat in self.engine.turn_seats(match) and match.winner is None:
            await self.show_panel(interaction, game, match, seat, edit=False)
            return
        await self.send_hand(interaction, game, match, seat)

    async def show_board(self, interaction: discord.Interaction, game: CodexGame,
                         seat: int) -> None:
        """
        **Show board**, under a hand and on the panel: the turn message
        posted again at the foot of the channel, as `/codex resume` posts
        it -- the old one deleted -- and the hand menu
        `seat` would get from **My hand** sent afresh under it; the one
        clicked is deleted after, so one stands. Where the turn message
        is the channel's last message already, it is not posted again:
        two of the channel's requests for nothing (rate-limits.md). Runs
        inside the click's lock, as every click does.

        The repost pings the players whose turn it is **where somebody
        else pressed it**: the message it deletes is the one that pinged
        them, and a mention in a deleted message is lost to them (the
        author, 2026-10-18). Pressed by one of them, it pings nobody.
        """
        if game.status is not GameStatus.PLAYING:
            await send_ephemeral(interaction, "This game is not being played.")
            return
        await acknowledge(interaction)
        match = self.service.load(game)
        channel = (self.bot.get_channel(game.channel_id) if game.channel_id else None) \
            or interaction.channel
        if game.turn_message_id is None or getattr(channel, "last_message_id", None) != game.turn_message_id:
            await self.post_turn_message(channel, game, match, replace=True,
                                         ping=seat not in self.engine.turn_seats(match))
        await self.send_hand_menu(interaction, game, match, seat)
        try:
            await interaction.delete_original_response()
        except discord.HTTPException as error:
            LOGGER.info("Codex game #%s: the hand menu under Show board stays (%s)",
                        game.game_number, error)

    async def send_hand(self, interaction: discord.Interaction, game: CodexGame, match,
                        seat: int) -> None:
        """A player's hand pictured, **ephemeral to them alone** -- the
        first hidden thing the bot shows -- under the turn's lines so far
        (`with_turn_log`), with **My deck** under it."""
        async def draw() -> list[discord.File]:
            return [*await hand_files(self.engine, match, seat),
                    *await revealed_files(self.engine, match, seat)]

        started = time.perf_counter()
        files = await drawn_acknowledged(interaction, draw, private=True)
        drawn = elapsed_ms(started)
        started = time.perf_counter()
        caption = hand_caption(match, seat, side_label(game, match, seat))
        revealed = revealed_caption(self.engine, match, seat, game)
        # One picture as ever; two where Eyes of the Chancellor shows the
        # opponent's hand beneath (step 13), or a dragon's teammate's
        # always is (decision 13); none for an empty hand.
        pictures = {"file": files[0]} if len(files) == 1 else {"files": files} if files else {}
        await send_answer(
            interaction,
            self.with_turn_log(game, caption + (f"\n{revealed}" if revealed else "")),
            **pictures,
            view=HandView(self, game.game_id, seat),
            ephemeral=True,
        )
        LOGGER.info("Codex game #%s: the hand drawn in %d ms (%d KB), sent in %d ms",
                    game.game_number, drawn, pictures_size(files) // 1024, elapsed_ms(started))

    async def send_deck(self, interaction: discord.Interaction, game: CodexGame, match,
                        seat: int) -> None:
        """
        Every card `seat` owns, wherever it is (the engine's `own_deck`),
        pictured with each card's copies and its places counted,
        **ephemeral to them alone**. A message of its own rather than the
        panel's edit, so the hand, the panel or the tech picker it was
        pressed under stays up beside it.
        """
        async def draw():
            deck = self.engine.own_deck(match, seat)
            return deck, await deck_file(self.engine, deck)

        started = time.perf_counter()
        deck, file = await drawn_acknowledged(interaction, draw, private=True)
        drawn = elapsed_ms(started)
        started = time.perf_counter()
        await send_answer(
            interaction,
            deck_caption(deck, side_label(game, match, seat)),
            file=file,
            ephemeral=True,
        )
        LOGGER.info("Codex game #%s: the deck drawn in %d ms (%d KB), sent in %d ms",
                    game.game_number, drawn, pictures_size([file]) // 1024, elapsed_ms(started))

    async def send_teammate_tech(self, interaction: discord.Interaction, game: CodexGame, match,
                                 seat: int) -> None:
        """
        A two-headed dragon's teammate's tech choice while it stands,
        **read-only and to `seat` alone** (Rulebook p. 13; decision 13):
        the picks pictured as the confirmation pictures them, with nothing
        to press -- a teammate changes nothing of the other's. Sent after
        the clicker's own answer to **Tech**; where the teammate owes a
        choice they have not made, that they have not chosen yet (the
        author, 2026-10-15); nothing where they owe none.
        """
        mate = self.engine.team_sees(match, seat)
        if mate is None or match.winner is not None or not tech_is_owed(match, mate):
            return
        picks = self.engine.tech_picks_of(match, seat, mate)
        name = seat_label(game, mate)
        if picks is None:
            await send_answer(interaction, f"{name} has not chosen their tech yet.",
                              ephemeral=True)
            return
        listed = ", ".join(self.engine.catalog.name(slug) for slug in picks) or "nothing"
        kwargs: dict = {"ephemeral": True}
        if picks:
            cards = self.engine.catalog
            webp = await asyncio.to_thread(
                render_hand, picks, [True] * len(picks),
                [cards.cards[slug].cost or 0 for slug in picks], cards,
            )
            kwargs["file"] = picture_file(webp, "codex-tech")
        await send_answer(interaction, f"{name}'s tech: {listed}.", **kwargs)

    async def send_codex(self, interaction: discord.Interaction, game: CodexGame, match,
                         seat: int) -> None:
        """`seat`'s codex under its menu of views (`CodexBrowser`),
        **ephemeral to them alone** -- from **Codex** on the turn message,
        under the hand and on the panel. A message of its own, as
        `send_deck`'s is, so whatever it was pressed under stays up."""
        async def draw():
            mate = self.engine.team_sees(match, seat)
            view = CodexBrowser(self, game.game_id, seat, side=side_label(game, match, seat),
                                mate=None if game.test_game else mate,
                                mate_name=self.mate_name(game, mate))
            return view, await view.picture(match, "everything")

        started = time.perf_counter()
        view, file = await drawn_acknowledged(interaction, draw, private=True)
        drawn = elapsed_ms(started)
        started = time.perf_counter()
        await send_answer(
            interaction, view.caption("everything"), file=file, view=view, ephemeral=True,
        )
        LOGGER.info("Codex game #%s: the codex drawn in %d ms (%d KB), sent in %d ms",
                    game.game_number, drawn, pictures_size([file]) // 1024, elapsed_ms(started))
