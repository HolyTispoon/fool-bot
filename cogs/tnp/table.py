"""
The game's channel, its table and each seat's panel (docs/design/tnp.md,
"The lobby, the channel and the table" and "Hidden information on
Discord"):

- **The channel** is the game's own, under TNP Games, open to the whole
  server from the lobby to the end, as Codex's is: what is hidden is
  never in it, so a watcher sees the table and nothing more.
- **The table** is the one public message: the map (`tnp.briefs.map_brief`,
  public by construction -- each seat's open information beside it), the
  turn and the phase, and who has locked in (`tnp.formatting.table_lines`),
  with **My board** and **Units seen** under it. **The latest message
  with the map is the table** (the author, 2026-12-21): the post that
  opens a turn (`open_table`), and a public `/tnp show_game`, each take
  over from the one before, which stands as it was.
- **A panel** is one seat's, ephemeral, to its player alone, and its
  controls: `cogs/tnp/turns.py`.

Every picture is drawn off the event loop (`asyncio.to_thread`).
"""

from __future__ import annotations

import asyncio
import io
import logging
from typing import Optional

import discord
from discord import app_commands

from cogs.game_auth import may_act_in_game
from cogs.tnp_helpers import UNAVAILABLE, channel_name, lobby_channel_name, tnp_games_category
from cogs.tnp.turns import MAP_FILENAME
from cogs.tnp_views import LobbyView, TableView, send_ephemeral
from tnp.briefs import map_brief
from tnp.components import PLAN
from tnp.formatting import map_caption, phase_heading, seen_lines, table_lines
from tnp.game import GameStatus, RuleRefusal, TnpGame
from tnp.render import render_map
from tnp.turn import units_seen

LOGGER = logging.getLogger(__name__)

#: The longest text a turn's table opens with, short of Discord's 2,000
#: so the table's own words have room to change under it.
TABLE_LENGTH = 1800


class TableMixin:
    # -- The channel -------------------------------------------------------

    def channel_overwrites(self, guild: discord.Guild) -> dict:
        """
        The game's channel is open to the whole server, from the lobby to
        the end: anyone may read it, talk in it and take the free seat.
        The bot writes, renames the channel at Start, and manages its own
        messages.
        """
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
            ),
        }
        if guild.me is not None:
            overwrites[guild.me] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True,
                manage_channels=True, manage_messages=True, attach_files=True,
            )
        return overwrites

    async def create_game_channel(self, guild: discord.Guild, game: TnpGame) -> discord.TextChannel:
        """`tnp-<n>` under TNP Games; every failure a `ValueError`
        carrying the sentence to show."""
        try:
            category = await tnp_games_category(guild)
            return await guild.create_text_channel(
                name=lobby_channel_name(game),
                category=category,
                overwrites=self.channel_overwrites(guild),
                reason=f"TNP game {game.game_number}",
            )
        except discord.Forbidden:
            raise ValueError(
                "I do not have permission to create the TNP Games category or its channels "
                "(that needs **Manage Channels**)."
            )
        except discord.HTTPException as error:
            raise ValueError(f"Discord could not create the channel: {error}")

    async def open_game_place(self, interaction: discord.Interaction, game: TnpGame):
        """
        Where the game is played, with its lobby posted there: **a
        channel of its own** (`create_game_channel`), or where the bot may
        not make one, **a public thread** named `tnp-<n>` in the channel
        the lobby was asked for in -- the hub's channel, for the hub's
        button (the author, 2026-11-06). A week's auto-archive, the
        longest: a post wakes it, and so does any click or `/tnp` command
        (`wake_thread`). A place made whose lobby cannot be posted is
        deleted and the next tried. Returns `(place, venue, message)`;
        raises `ValueError` with the sentence to show where there is
        nowhere.
        """
        try:
            channel = await self.create_game_channel(interaction.guild, game)
        except ValueError as error:
            LOGGER.info("TNP game %s: no channel of its own, so a thread (%s)", game.game_id, error)
        else:
            message = await self.post_lobby(channel, game)
            if message is not None:
                return channel, "channel", message
            await self.delete_place(channel, game)
        here = interaction.channel or self.bot.get_channel(interaction.channel_id)
        if isinstance(here, discord.TextChannel):
            try:
                thread = await here.create_thread(
                    name=lobby_channel_name(game),
                    type=discord.ChannelType.public_thread,
                    auto_archive_duration=10080,
                    reason=f"TNP game {game.game_number}",
                )
            except discord.HTTPException as error:
                LOGGER.info("TNP game %s: no thread either (%s)", game.game_id, error)
            else:
                message = await self.post_lobby(thread, game)
                if message is not None:
                    return thread, "thread", message
                await self.delete_place(thread, game)
        raise ValueError(
            "I could not create a channel or a thread for the game: that needs "
            "**Manage Channels**, or **Create Public Threads** in this channel."
        )

    async def post_lobby(self, place, game: TnpGame) -> Optional[discord.Message]:
        """The lobby posted in `place`, or `None` where Discord refused it."""
        try:
            return await place.send(
                self.lobby_text(game), view=LobbyView(self, game.game_id),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException as error:
            LOGGER.info("Could not post the lobby of TNP game %s: %s", game.game_id, error)
            return None

    async def delete_place(self, place, game: TnpGame) -> None:
        """A channel or thread made for a lobby that could not be posted."""
        try:
            await place.delete(reason="The TNP lobby could not be posted")
        except discord.HTTPException as error:
            LOGGER.warning("Could not delete the empty place of TNP game %s: %s",
                           game.game_id, error)

    async def wake_thread(self, thread, game: Optional[TnpGame]) -> None:
        """
        A game's thread taken out of the archive before a click or a
        command on it is answered, where Discord archived it after a week
        idle: a message in an archived thread cannot be edited, the
        click's own answer among them (`cogs/codex/ending.py`'s
        `wake_thread`). One request, and only then. An open game's or
        lobby's alone; a failure is logged and the click goes on.
        """
        if not (isinstance(thread, discord.Thread) and thread.archived and game is not None
                and game.venue == "thread"
                and game.status in (GameStatus.LOBBY, GameStatus.PLAYING)):
            return
        try:
            await thread.edit(archived=False)
        except discord.HTTPException as error:
            LOGGER.warning("Could not take the thread of TNP game %s out of the archive: %s",
                           game.game_id, error)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Every `/tnp` command first wakes the archived thread it is
        typed in, where a TNP game is open there (`wake_thread`). Never
        refuses."""
        thread = interaction.channel
        if isinstance(thread, discord.Thread) and thread.archived:
            await self.wake_thread(thread, self.game_for_channel(thread.id))
        return True

    async def name_game_channel(self, channel, game: TnpGame) -> None:
        """At Start, the channel -- or the thread -- renamed
        `tnp-<n>-<blue>-vs-<green>`; its permissions stand. A failure is
        logged and the game goes on."""
        try:
            await channel.edit(name=channel_name(game), reason=f"TNP game {game.game_number} started")
        except discord.HTTPException as error:
            LOGGER.warning("Could not rename the channel of TNP game %s: %s", game.game_id, error)

    # -- The table -----------------------------------------------------------

    def table_words(self, game: TnpGame, match) -> str:
        """The table's own words: the model's lines, rendered."""
        return "\n".join(
            self.render_text(line, game) for line in table_lines(self.engine, game, match)
        )

    def table_text(self, game: TnpGame, match) -> str:
        """The whole of the table's message: where a turn's post opened
        it (`TnpGame.table_post`), the lines that ended the last turn
        first, and while this turn's plans are being made, who is asked
        for them last."""
        post = game.table_post or {}
        parts = [self.render_text(line, game) for line in post.get("lines") or []]
        parts.append(self.table_words(game, match))
        if (post.get("closing") and match.winner is None
                and (match.turn, match.phase) == (post.get("turn"), PLAN)):
            parts.append(post["closing"])
        return "\n".join(parts)

    def adopt_table(self, channel, game: TnpGame, message, png: bytes, text: str,
                    post: Optional[dict] = None) -> None:
        """A message just posted with the map, taken as the table: its id
        and its words on the record, the old table's pending write
        dropped, and the gate told what is already up."""
        game.table_message_id = message.id
        game.table_post = post
        self.service.save()
        self.boards.forget(game)
        self.boards.posted(channel, game, message, png, text)

    async def open_table(self, channel, game: TnpGame, match, lines, closing, pinged) -> bool:
        """
        The post that opens a turn, as the new table: the lines that
        ended the last turn, the table's words, who is asked, the map and
        the table's buttons, in one send. Lines too many for one message
        go up before it. A failure is logged, and the old table stands.
        """
        heading = phase_heading(match).replace("**", "")
        # The table's own first line says the turn and the phase.
        lines = [line for line in lines if line.rstrip(".") != heading]
        early: list[str] = []
        before = game.table_post
        try:
            while True:
                post = {"turn": match.turn, "lines": lines, "closing": closing}
                game.table_post = post
                text = self.table_text(game, match)
                if len(text) <= TABLE_LENGTH or not lines:
                    break
                early.append(lines[0])
                lines = lines[1:]
        finally:
            game.table_post = before
        if early:
            await self.post(channel, game, "\n".join(self.render_text(line, game) for line in early))
        png = await self.draw_map(self.map_picture(match))
        try:
            message = await channel.send(
                text,
                file=discord.File(io.BytesIO(png), filename=MAP_FILENAME),
                view=TableView(self, game.game_id),
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=[discord.Object(id=one) for one in pinged],
                ),
            )
        except discord.HTTPException as error:
            LOGGER.error("Could not post the turn's table in TNP game %s: %s", game.game_id, error)
            return False
        self.adopt_table(channel, game, message, png, text, post)
        return True

    async def post_table_message(self, channel, game: TnpGame, match):
        """A table sent with its own words alone."""
        png = await asyncio.to_thread(render_map, self.catalog, map_brief(match, map_caption(match)))
        text = self.table_words(game, match)
        message = await channel.send(
            text,
            file=discord.File(io.BytesIO(png), filename=MAP_FILENAME),
            view=TableView(self, game.game_id),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return message, png, text

    async def post_table(self, channel, game: TnpGame) -> Optional[discord.Message]:
        """
        The table posted in the game's channel, its id saved on the
        record so a restart re-arms **My board**. One send. A failure is
        logged at ERROR -- the game can't be played until somebody runs
        `/tnp resume` -- and the game is otherwise left as it is.
        """
        match = self.service.load(game)
        try:
            message, png, text = await self.post_table_message(channel, game, match)
        except discord.HTTPException as error:
            LOGGER.error("Could not post the table of TNP game %s; it needs /tnp resume: %s",
                         game.game_id, error)
            return None
        self.adopt_table(channel, game, message, png, text)
        return message

    # -- Units seen and /tnp show_game ----------------------------------------

    async def send_units_seen(self, interaction: discord.Interaction, game: TnpGame) -> None:
        """**Units seen**, to the clicker alone: the model's lines over
        `units_seen`, public by construction."""
        try:
            match = self.service.load(game)
        except Exception:
            LOGGER.exception("TNP game %s: the units seen could not be read.", game.game_id)
            await send_ephemeral(interaction, "This game's position could not be read.")
            return
        text = "\n".join(self.render_text(line, game) for line in seen_lines(units_seen(match)))
        await send_ephemeral(interaction, text[:2000])

    @app_commands.command(name="show_game", description="Show this channel's TNP game: the map, the table and its buttons.")
    @app_commands.describe(public="Post it in the channel for everybody (default: yes; turn off to see it alone).")
    async def show_game(self, interaction: discord.Interaction, public: bool = True) -> None:
        """
        The table as it stands, to whoever asks -- the map with each
        seat's open information, the table's lines, **My board** and
        **Units seen** -- anyone's, since all of it is public. Public by
        default (the author, 2026-12-18), ephemeral with `public` off;
        either way the interaction's own response, so it spends nothing
        from the channel's bucket. **A public one becomes the table**
        (the author, 2026-12-21); an ephemeral one cannot be edited
        through the channel and is only a look.
        """
        service = self.service
        if service is None:
            await send_ephemeral(interaction, UNAVAILABLE)
            return
        game = self.game_for_channel(interaction.channel_id)
        if game is None or game.status is not GameStatus.PLAYING:
            await send_ephemeral(interaction, "No TNP game is being played in this channel.")
            return
        await interaction.response.defer(ephemeral=not public, thinking=True)
        match = service.load(game)
        png = await asyncio.to_thread(render_map, self.catalog, map_brief(match, map_caption(match)))
        text = self.table_words(game, match)
        message = await interaction.followup.send(
            text,
            file=discord.File(io.BytesIO(png), filename=MAP_FILENAME),
            view=TableView(self, game.game_id),
            ephemeral=not public,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        if public and game.status is GameStatus.PLAYING:
            channel = self.game_channel(game, interaction.channel)
            self.adopt_table(channel, game, message, png, text)
            # A click answered while this was drawn and sent wrote to the
            # old table: a pass that writes only if something moved.
            await self.boards.refresh(channel, game)

    # -- /tnp resume ---------------------------------------------------------

    @app_commands.command(name="resume", description="Put a TNP game's table back up in its channel.")
    async def resume(self, interaction: discord.Interaction) -> None:
        """
        In a game's channel, a player's or a game helper's: the step the
        bot owes run where there is one (`GameService.resume`, off the
        one reading), and a fresh table posted, its **My board** re-armed
        -- for a table that was never posted or was deleted. The old
        table, if any, stands as it was.
        """
        service = self.service
        if service is None:
            await send_ephemeral(interaction, UNAVAILABLE)
            return
        game = self.game_for_channel(interaction.channel_id)
        if game is None or game.status is not GameStatus.PLAYING:
            await send_ephemeral(interaction, "No TNP game is being played in this channel.")
            return
        if not may_act_in_game(interaction.user, game):
            await send_ephemeral(interaction, "Only this game's players, or a helper, may resume it.")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            found, result = service.resume(game.game_id)
        except RuleRefusal as refused:
            await interaction.followup.send(str(refused), ephemeral=True)
            return
        channel = self.bot.get_channel(game.channel_id) or interaction.channel
        # The step the bot owed, where it said something, posted as a
        # turn's lines are -- and a battle being fought put up afresh on a
        # message of its own -- before the fresh table.
        before = game.table_message_id
        await self.present(channel, game, result, fresh_battle=True)
        # A step that opened a turn has posted the table already.
        up = game.table_message_id != before or await self.post_table(channel, game) is not None
        said = "The table is back up." if up else "I could not post the table."
        await interaction.followup.send(f"Found {found}. {said}", ephemeral=True)
