"""
What TNP's Discord frontend needs beside the cog and its views: the
game's channel name and its category, and `TnpTokens`, the one resolver
from the model's tokens to the words a Discord message shows
(docs/design/tnp.md, "The lobby, the channel and the table").

The category is TNP's own, **TNP Games**, apart from D12 Ball's PBD
categories -- whose names `/debug`'s reset and the pin rollover match --
and from the Codex bot's (docs/design/codex.md, "The lobby and the
channel"). Nothing here decides a rule.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Optional

from botkit.channels import CHANNEL_NAME_MAX_LENGTH, get_or_create_category, slugify_channel_part
from discord_emoji_cache import ensure_cached_emojis
from tnp import tokens
from tnp.game import SEAT_NAMES

if TYPE_CHECKING:
    from tnp.catalog import Catalog
    from tnp.game import TnpGame

LOGGER = logging.getLogger(__name__)

#: A pool's amounts as emoji: the application emoji each kind asks for,
#: uploaded to fool-bot's application by hand from tnp/images/emoji/
#: (`scripts/render_tnp_emoji.py`), and what stands in until it is.
RESOURCE_EMOJI = {"material": ("tnp_material", "\N{NUT AND BOLT}"), "gold": ("tnp_gold", "\N{COIN}")}

#: What every command and click says while the data has not loaded.
UNAVAILABLE = "TNP isn't available right now: its data didn't load. The bot's log says why."

TNP_GAMES_CATEGORY_NAME = "TNP Games"
#: Where a finished or abandoned game's channel goes (step 8): out of
#: the way, its messages the game's record.
TNP_ARCHIVE_CATEGORY_NAME = "TNP Archive"
#: `tnp-<n>`, then the players: the number is what identifies the game.
CHANNEL_NAME_PATTERN = re.compile(r"^tnp-(\d+)(?:-|$)")


def lobby_channel_name(game: "TnpGame") -> str:
    """The lobby's channel, before anybody is named in it: `tnp-<n>`."""
    return f"tnp-{game.game_number}"


def channel_name(game: "TnpGame") -> str:
    """`tnp-<n>-<blue>-vs-<green>` once both seats are taken, each
    player's name slugged, capped at Discord's 100 characters; `tnp-<n>`
    while a seat is open."""
    prefix = lobby_channel_name(game)
    names = [slugify_channel_part(game.seats[seat]["name"] or "") for seat in SEAT_NAMES]
    if not all(names):
        return prefix
    return f"{prefix}-{'-vs-'.join(names)}"[:CHANNEL_NAME_MAX_LENGTH].rstrip("-")


async def tnp_games_category(guild):
    return await get_or_create_category(
        guild, TNP_GAMES_CATEGORY_NAME, "Create the category for TNP games.",
    )


async def tnp_archive_category(guild):
    return await get_or_create_category(
        guild, TNP_ARCHIVE_CATEGORY_NAME, "Create the category for finished TNP games.",
    )


def seat_word(seat: str) -> str:
    """"Blue", "Green": a seat as the rules name it (TNP 1.2)."""
    return seat.title()


def seat_label(game: "Optional[TnpGame]", seat: str) -> str:
    """A seat as a message names it: "**Blue** (alice)", or "**Blue**"
    where nobody sits there."""
    name = game.seats[seat]["name"] if game is not None else None
    return f"**{seat_word(seat)}** ({name})" if name else f"**{seat_word(seat)}**"


class TnpTokens:
    """
    The model's tokens as words on Discord, rendered once at the cog's
    door: a seat by its colour and its player, a unit, a facility or an
    upgrade by its name, a territory as "area 8" and a base by its name
    -- `tnp.tokens.plain`'s words, the seat's player added -- and a
    pool's amount by its emoji and its number (`RESOURCE_EMOJI`).
    """

    def __init__(self, catalog: "Optional[Catalog]") -> None:
        self.catalog = catalog
        self.emojis: dict[str, str] = {}
        self.checked_at: Optional[float] = None

    async def refresh(self, bot) -> None:
        """The uploaded emoji, asked for again while one is missing, at
        most once a cooldown. Never raises: a stand-in is drawn."""

        async def fetch() -> dict[str, str]:
            names = {name for name, _ in RESOURCE_EMOJI.values()}
            try:
                return {one.name: str(one) for one in await bot.fetch_application_emojis() if one.name in names}
            except Exception as error:
                LOGGER.warning("Could not load TNP's emoji: %s", error)
                return self.emojis

        self.emojis, self.checked_at = await ensure_cached_emojis(
            self.emojis, self.checked_at, len(RESOURCE_EMOJI), fetch)

    def render(self, text: str, game: "Optional[TnpGame]" = None) -> str:
        def resolve(kind: str, arguments: tuple[str, ...]) -> Optional[str]:
            if kind == "seat":
                return seat_label(game, arguments[0])
            if kind in RESOURCE_EMOJI:
                name, stand_in = RESOURCE_EMOJI[kind]
                return f"{self.emojis.get(name, stand_in)} {arguments[0]}"
            if self.catalog is None:
                return None
            return tokens.words(kind, arguments, self.catalog)

        return tokens.render(text, resolve)
