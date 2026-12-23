"""
`StatsView`: `/codex stats`'s pages, one message stepped through with
**◀ ▶** (docs/design/codex.md, "The statistics").

As `ReplayView`, it reads no match and changes nothing, so it is no
`SafeView`: anybody who sees a public one may turn its pages, and each
turn edits the message through the click's own response, never the
channel's edit bucket.
"""

from __future__ import annotations

from typing import Optional

import discord

#: An interaction's token lasts 15 minutes; the view stops a little
#: before, while it can still take its buttons away.
STATS_TIMEOUT = 14 * 60
#: A page's most characters, under Discord's 2000 with room for its
#: heading, and its most lines.
PAGE_CHARACTERS = 1800
PAGE_LINES = 20


def stats_pages(lines: list[str]) -> list[str]:
    """`lines` in pages that each fit a message, no line split."""
    pages: list[list[str]] = [[]]
    for line in lines:
        page = pages[-1]
        if page and (len(page) >= PAGE_LINES or len("\n".join([*page, line])) > PAGE_CHARACTERS):
            page = []
            pages.append(page)
        page.append(line)
    return ["\n".join(page).strip("\n") for page in pages]


class StatsView(discord.ui.View):
    def __init__(self, title: str, pages: list[str]) -> None:
        super().__init__(timeout=STATS_TIMEOUT)
        self.title = title
        self.pages = pages
        self.index = 0
        #: The latest interaction, whose token takes the buttons away.
        self.interaction: Optional[discord.Interaction] = None
        self.refresh_buttons()

    def content(self) -> dict:
        """The page's message, as keywords for a send or an edit; no
        name in it pings anybody."""
        where = f" ({self.index + 1} of {len(self.pages)})" if len(self.pages) > 1 else ""
        return {
            "content": f"**{self.title}**{where}\n{self.pages[self.index]}",
            "allowed_mentions": discord.AllowedMentions.none(),
        }

    def refresh_buttons(self) -> None:
        self.previous.disabled = self.index == 0
        self.next.disabled = self.index == len(self.pages) - 1

    async def send(self, interaction: discord.Interaction, *, public: bool) -> None:
        """The first page, with buttons only where there is a second."""
        found = self.content()
        if len(self.pages) > 1:
            self.interaction = interaction
            found["view"] = self
        await interaction.response.send_message(ephemeral=not public, **found)

    async def show(self, interaction: discord.Interaction, index: int) -> None:
        self.index = max(0, min(index, len(self.pages) - 1))
        self.refresh_buttons()
        self.interaction = interaction
        await interaction.response.edit_message(view=self, **self.content())

    @discord.ui.button(emoji="◀", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.show(interaction, self.index - 1)

    @discord.ui.button(emoji="▶", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.show(interaction, self.index + 1)

    async def on_timeout(self) -> None:
        if self.interaction is None:
            return
        try:
            await self.interaction.edit_original_response(view=None)
        except discord.HTTPException:
            pass
