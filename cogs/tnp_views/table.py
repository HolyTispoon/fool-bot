"""
`TableView`: the buttons under the table, the game's one public message
-- **My board**, which answers the clicker alone, ephemerally, with
each seat they hold: its player board, its pool and what it may do now
(docs/design/tnp.md, "Hidden information on Discord"), a watcher told
the table is not theirs; and **Units seen**, anyone's, the units the
game has shown of each seat (`tnp.turn.units_seen`), public by
construction and sent to the clicker alone, so a look spends nothing
from the channel's bucket. `MyBoardView` is **My board** alone, under a
turn's message that asks its players something.

Persistent, its custom id fixed and carrying the game id, re-armed at
startup. It saves nothing and changes nothing: what the panel shows is
`GameService`'s prompts and the model's briefs, filtered for the seat.
"""

from __future__ import annotations

import discord

from cogs.tnp_views.base import SafeView, send_ephemeral
from tnp.game import GameStatus


class TableView(SafeView):
    def __init__(self, cog, game_id: str) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        self.game_id = game_id
        board = discord.ui.Button(
            label="My board", style=discord.ButtonStyle.primary,
            custom_id=f"tnp:table:board:{game_id}",
        )
        board.callback = self.my_board
        self.add_item(board)
        seen = discord.ui.Button(
            label="Units seen", style=discord.ButtonStyle.secondary,
            custom_id=f"tnp:table:seen:{game_id}",
        )
        seen.callback = self.units_seen
        self.add_item(seen)

    async def units_seen(self, interaction: discord.Interaction) -> None:
        game = self.game()
        if game is None or game.status is GameStatus.LOBBY:
            await send_ephemeral(interaction, "This game has not started.")
            return
        await self.cog.send_units_seen(interaction, game)

    async def my_board(self, interaction: discord.Interaction) -> None:
        game = self.game()
        if game is None or game.status is not GameStatus.PLAYING:
            await send_ephemeral(interaction, "This game is not being played.")
            return
        seats = self.seats_of(interaction, game)
        if not seats:
            await send_ephemeral(interaction, "You are watching this game: the boards are its players' alone.")
            return
        await self.cog.send_panels(interaction, game, seats)


class MyBoardView(TableView):
    """**My board** alone, under each post that asks for a turn. Its
    custom id is the table's, so the one view armed for the game at
    startup answers every copy."""

    def __init__(self, cog, game_id: str) -> None:
        super().__init__(cog, game_id)
        self.remove_item(self.children[1])
