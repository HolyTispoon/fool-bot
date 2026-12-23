"""
`/codex stats`: this server's finished games counted -- `results`,
`standings` and `versus` (docs/design/codex.md, "The statistics").

What is counted and how it is worded is `codex.stats`'s; here is who
asked, about whom, and whether the channel sees it. Each answer is one
response, its pages turned through the clicks' own, so none of it
spends the channel's edit bucket.
"""

from __future__ import annotations

from typing import Optional

import discord
from discord import app_commands
from discord.utils import escape_markdown

from codex import stats
from cogs.codex_views import StatsView, send_ephemeral, stats_pages

NOTHING_FINISHED = "No Codex game has been finished in this server yet."
NOTHING_COUNTED = "No Codex game between different players has been finished in this server yet."
NOT_IN_ANY = "{player} has not finished a Codex game in this server."
SAME_PLAYER = "Pick two different players."
NEVER_MET = "{player} and {opponent} have not finished a Codex duel against each other in this server."


class StatsMixin:
    stats = app_commands.Group(
        name="stats",
        description="Who has won this server's Codex games.",
    )

    def finished_games(self, interaction: discord.Interaction) -> list[stats.PlayedGame]:
        """This server's finished games, the newest first."""
        guild_id = interaction.guild.id if interaction.guild else None
        return stats.played_games(game for game in self.games.values() if game.guild_id == guild_id)

    @stats.command(name="results", description="Who won each finished Codex game, and who went first.")
    @app_commands.describe(player="Only this player's games",
                           public="Post it in the channel for everyone, rather than to you alone")
    async def stats_results(self, interaction: discord.Interaction,
                            player: Optional[discord.User] = None, public: bool = False) -> None:
        played = self.finished_games(interaction)
        if not played:
            await send_ephemeral(interaction, NOTHING_FINISHED)
            return
        title = "Codex results"
        if player is not None:
            played = [game for game in played if game.side_of(player.id)]
            if not played:
                await send_ephemeral(interaction, NOT_IN_ANY.format(player=escape_markdown(player.display_name)))
                return
            title += f": {escape_markdown(stats.latest_name(played, player.id))}"
        lines = [stats.game_line(game, escape_markdown) for game in played]
        await StatsView(title, stats_pages(lines)).send(interaction, public=public)

    @stats.command(name="standings", description="Every player's Codex wins and losses, and their record going first.")
    @app_commands.describe(public="Post it in the channel for everyone, rather than to you alone")
    async def stats_standings(self, interaction: discord.Interaction, public: bool = False) -> None:
        played = self.finished_games(interaction)
        rows = stats.standings(played)
        if not rows:
            await send_ephemeral(interaction, NOTHING_COUNTED)
            return
        head, *body = stats.standings_lines(rows)
        # A backtick in a name would close the block early.
        first = stats.first_record(played)
        foot = f"\nWhoever went first won {first.won} of {first.games} duels." if first.games else ""
        pages = [f"```\n{head}\n{page}\n```{foot}" for page in stats_pages([line.replace("`", "'") for line in body])]
        await StatsView("Codex standings", pages).send(interaction, public=public)

    @stats.command(name="versus", description="Two players' Codex duels against each other: the score, by deck, and every game.")
    @app_commands.describe(opponent="The other player", player="The first player; you by default",
                           public="Post it in the channel for everyone, rather than to you alone")
    async def stats_versus(self, interaction: discord.Interaction, opponent: discord.User,
                           player: Optional[discord.User] = None, public: bool = False) -> None:
        player = player or interaction.user
        if player.id == opponent.id:
            await send_ephemeral(interaction, SAME_PLAYER)
            return
        duels = stats.duels_between(self.finished_games(interaction), player.id, opponent.id)
        if not duels:
            await send_ephemeral(interaction, NEVER_MET.format(
                player=escape_markdown(player.display_name), opponent=escape_markdown(opponent.display_name)))
            return
        lines = stats.versus_lines(duels, player.id, opponent.id, escape_markdown)
        await StatsView("Codex head to head", stats_pages(lines)).send(interaction, public=public)
