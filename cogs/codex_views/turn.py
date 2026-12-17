"""
`TurnPanelView`, the active player's control panel (docs/codex-bot.md,
decision 4; docs/design/codex.md, "The panel"): **one ephemeral message
edited in place by its own interactions**, the cards in the hand
pictured above it, the main phase's actions under it. The view for
`MAIN_ACTION` and `CHOOSE_DEFENDER`, for the three choices an attack
asks inside itself -- obliterate's tie, sparkshot's neighbour and
overpower's excess -- and for the questions an effect asks as it
resolves: a target (`TARGET`), Appel Stomp's place (`APPEL_STOMP_TOP`),
the upkeep's order (`UPKEEP_ORDER`) and which hero gains a kill's levels
(`LEVEL_GAIN`), each buttons for what the prompt offers.

Every control is built from the prompt's options and nothing else --
`MainActionOptions` for the actions, `DefenderOptions` for the defender
-- and every click answers through `SafeView.apply`, so the driver
refuses whatever the options did not offer. **The main phase is rows
of buttons, not menus** (the author, 2026-10-09): a card in the hand
is a button, a building is a button, each hero is one button on a row of
their own that summons it or opens its levels, and **Attack...** opens the
attackers as buttons.
The modes are the view's own and change nothing: **Attack...** opens
what may attack, **Hire worker** the hand's cards to hire with, **Level
up...** the levels a hero may reach, a button each, **Undo**
the undos `history.undo_targets` says are open
(`GameService.undo_targets`) under the fine undo's menu, the points of
the turn `history.undo_points` offers (`Codex.undo_choices`, each with
its label); a mode's question, and the attacker over
the defender's buttons, go under the prompt's ask (`caption`), where the
menus' placeholders used to carry them.

`UndoConfirmView` is the one public prompt of a turn besides the turn
message: the opponent's agreement to an undo to the previous turn,
which unwinds their turn as well (decision 11).
"""

from __future__ import annotations

import asyncio

import discord

from codex import effects, history
from codex.engine import ARRIVED, EXHAUSTED, TECH_BUILDINGS, building_name
from codex.formatting import deck_name, ref_label, ref_name, team_name
from codex.game import by_variant
from codex.prompts import Action, PromptKind
from cogs.codex_helpers import card_name, seat_label
from cogs.codex_views.base import (
    SafeView, acknowledge, drawn_acknowledged, edit_clicked, kept_pictures, send_ephemeral,
)

#: How long a panel answers clicks: a turn, generously. An expired panel
#: is reopened from **My hand**, which makes a fresh one.
PANEL_TIMEOUT = 3600

#: A Discord select holds at most this many options.
SELECT_LIMIT = 25

#: A message carries five rows of components, five buttons a row.
ROWS = 5
BUTTONS_PER_ROW = 5

#: The hand's buttons take at most this many rows, so the board's row
#: -- what may be built, the tower, the abilities -- always has two
#: left after the actions row and the hand.
HAND_ROWS = 2

NOT_YOUR_PANEL = "This panel is the active player's: only they can act from it."


#: Discord's longest button label.
BUTTON_LABEL_MAX = 80
#: The fewest characters of an owner's name a label keeps, however long
#: the rest: past that the end of the label gives way instead.
MIN_OWNER_CHARS = 8


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


#: The undo to the previous turn's button: it asks whoever's turn is
#: unwound -- a duel's opponent, a free-for-all's seat before, a
#: two-headed dragon's other team (decision 15).
PREVIOUS_TURN_LABEL = "To the start of the previous turn (asks your opponent)"
PREVIOUS_TURN_LABEL_TABLE = "To the start of the previous turn (asks the player before you)"
PREVIOUS_TURN_LABEL_DRAGON = "To the start of the previous turn (asks the other team)"


def previous_turn_label(variant: str) -> str:
    """The undo to the previous turn's label for `variant`, the record's
    or the match's."""
    return by_variant(variant, duel=PREVIOUS_TURN_LABEL, free_for_all=PREVIOUS_TURN_LABEL_TABLE,
                      dragon=PREVIOUS_TURN_LABEL_DRAGON)

#: What the fine undo's menu asks.
UNDO_MENU = "To before an action of this turn..."

#: The button that takes back the end of the turn before, for the
#: player who ended it (`history.end_of_turn_owner`).
END_OF_TURN = "Take back the end of my turn"

#: What the player who ended the turn before is told where its end may
#: no longer be taken back.
OPPONENT_STARTED = "Your opponent has already started their turn."


#: The same, where the turn taken back was a two-headed dragon's team's.
OTHER_TEAM_STARTED = "The other team has already started their turn."


def opponent_started(game, match) -> str:
    """`OPPONENT_STARTED`, naming the seat that has started its turn
    where there are several, or the other team in a dragon
    (docs/codex-multiplayer.md, decision 15)."""
    return by_variant(
        match.variant, duel=OPPONENT_STARTED, dragon=OTHER_TEAM_STARTED,
        free_for_all=f"{seat_label(game, match.active)} has already started their turn.",
    )


def undo_menu(choices, callback, row: int | None = None) -> discord.ui.Select | None:
    """
    The fine undo's menu: the points of this turn `history.undo_points`
    offers, each with its label (`Codex.undo_choices`), newest first and
    at most a select's worth -- or `None` with nothing to offer. An
    option's value names the point and the journal's length it was
    offered at, so a pick from a menu the turn has moved on from is
    refused by the model (`history.undo_to`).
    """
    if not choices:
        return None
    menu = discord.ui.Select(
        placeholder=UNDO_MENU, row=row,
        options=[
            discord.SelectOption(label=_cut(label, 100), value=f"{point.index}:{point.of}")
            for point, label in reversed(list(choices)[-SELECT_LIMIT:])
        ],
    )
    menu.callback = callback
    return menu


def undo_pick(menu: discord.ui.Select) -> tuple[int, int]:
    """The point a menu's pick names: its index, and the journal's
    length it was offered at."""
    index, of = menu.values[0].split(":")
    return int(index), int(of)


def building_label(building: str) -> str:
    """A building in a menu: "Tech II", or the add-on's own name."""
    if building in TECH_BUILDINGS:
        return building_name(building)
    return card_name(building)


def hand_numbers(options) -> dict[str, int]:
    """Each slug's number in the panel's picture -- its first place in
    the hand, counted from 1, as `render_hand` numbers it."""
    numbers: dict[str, int] = {}
    for index, row in enumerate(options.hand, start=1):
        numbers.setdefault(row.slug, index)
    return numbers


def concede_button(callback, game, row: int | None = None) -> list[discord.ui.Button]:
    """**Concede**, under the hand menus and nowhere public: the
    clicker's own side given up behind a second click
    (`Codex.ask_concede`). None in a free-for-all, which has no
    conceding (Rulebook p. 14) -- a list, so a caller adds what there
    is."""
    if game is not None and game.is_free_for_all:
        return []
    button = discord.ui.Button(label="Concede", style=discord.ButtonStyle.danger, row=row)
    button.callback = callback
    return [button]


class PanelButton(discord.ui.Button):
    """A button on the panel, carrying `choice` -- what it answers with
    off the prompt's options: `("play", slug)`, `("build", building)`,
    `("repair",)`, `("attack", ref)`, `("ability", effect, source)`, `("summon", hero)`,
    `("open_level", hero)`, `("level", hero, levels)`, `("level_gain", ref)`,
    `("hire", slug)`, `("defend", ref)`, `("target", key)`,
    `("detect", ref)`, `("obliterate", ref)`, `("sparkshot", ref)`,
    `("overpower", ref)`, or `None` for a button that is not one choice
    among several -- so a test finds it by what it chooses rather than
    by its label."""

    def __init__(self, choice: tuple | None = None, **kwargs) -> None:
        super().__init__(**kwargs)
        self.choice = choice


class PanelView(SafeView):
    """What the panel's views share: the prompt they were built from,
    the seat it asks, and the one gate -- that seat's player alone."""

    def __init__(self, cog, game_id: str, prompt, match) -> None:
        super().__init__(timeout=PANEL_TIMEOUT)
        self.cog = cog
        self.game_id = game_id
        self.prompt = prompt
        self.seat = prompt.asked_player
        self.match = match

    #: A click behind one still putting its pictures up is deferred
    #: before it waits, so Discord does not forget it
    #: (`botkit.views.GameLockedView`).
    acknowledges_while_waiting = True

    def label(self, ref: str, seat: int | None = None, note: str = "") -> str:
        return ref_label(self.cog.engine, self.match, self.seat if seat is None else seat, ref, note)

    async def mine(self, interaction: discord.Interaction):
        """`(game, match)` for a click by this panel's player, or
        `(None, None)` -- told why -- for anybody else's."""
        game, match = await self.require_match(interaction)
        if game is None:
            return None, None
        # `seats_of`, so the one person holding both seats of a test game
        # acts from either side's panel.
        if self.seat not in game.seats_of(interaction.user.id):
            await send_ephemeral(interaction, NOT_YOUR_PANEL)
            return None, None
        return game, match

    async def act(self, interaction: discord.Interaction, action: Action) -> None:
        """
        Answer through the service; the panel is edited in place. Where
        the answer puts something in public, the click is deferred and
        the turn message brought up to date first -- edited through the
        gate, or, at the turn's end or its opening, a turn message posted
        -- so the panel's turn lines include what the click said; where
        it puts nothing in public, the panel is edited and the channel is
        left alone (docs/design/codex.md, "The turn message, edited").
        Where a turn message was posted, the panel is sent afresh under
        it and the one clicked deleted, so it is never left above the
        table (`answer_panel`'s `fresh`).
        """
        game, match = await self.mine(interaction)
        if game is None:
            return
        if match.is_dragon and "player" not in action.arguments:
            # In a dragon every action names its seat, since both
            # teammates may have a prompt of one kind open (decision 8).
            action = Action(action.kind, action.choice, {**action.arguments, "player": self.seat})
        result = await self.apply(interaction, game, action)
        if result is None:
            return
        if not self.cog.goes_public(result):
            await self.cog.answer_panel(interaction, game, self.seat, result, action.kind)
            await self.cog.present(game, result)
            return
        # The acknowledgement and the board go out together: the defer
        # is a round trip of its own that the board's write does not
        # wait on, and the panel is edited after both -- or, where the
        # click posted a turn message (its turn opened or ended), sent
        # afresh under it, since an ephemeral message stays where it was
        # first sent and the one clicked is above the new post.
        posted = game.turn_message_id
        await asyncio.gather(acknowledge(interaction), self.cog.present(game, result))
        await self.cog.answer_panel(interaction, game, self.seat, result, action.kind,
                                    fresh=game.turn_message_id != posted)

    async def refuse(self, interaction: discord.Interaction, reason: str) -> None:
        """
        A click the driver refused. In a two-headed dragon the panel is
        edited in place to the prompt as it now stands, the hand under it
        and the reason above: the other teammate's click moved the team
        on, and this panel, which the bot can reach only through its own
        player's click, stood as it was (decision 13). Elsewhere, said
        privately, as ever.
        """
        game, match = self.load_match()
        if match is None or not match.is_dragon:
            await super().refuse(interaction, reason)
            return
        standing = (self.prompt.kind is PromptKind.TECH_CHOICE
                    and self.seat not in self.cog.engine.turn_seats(match))
        await self.cog.show_panel(interaction, game, match, self.seat, edit=True, note=reason,
                                  standing=standing)

    async def open_deck(self, interaction: discord.Interaction) -> None:
        """**My deck**: every card this panel's player owns, in an
        ephemeral message of its own; the panel stays as it is."""
        game, match = await self.mine(interaction)
        if game is None:
            return
        await self.cog.send_deck(interaction, game, match, self.seat)

    async def open_codex(self, interaction: discord.Interaction) -> None:
        """**Codex**: this panel's player's codex, in an ephemeral
        message of its own; the panel stays as it is."""
        game, match = await self.mine(interaction)
        if game is None:
            return
        await self.cog.send_codex(interaction, game, match, self.seat)

    async def open_board(self, interaction: discord.Interaction) -> None:
        """**Show board**: the turn message posted again at the foot of
        the channel and this panel sent afresh under it, this one
        deleted (`Codex.show_board`)."""
        game, match = await self.mine(interaction)
        if game is None:
            return
        await self.cog.show_board(interaction, game, self.seat)

    async def open_concede(self, interaction: discord.Interaction) -> None:
        """**Concede**: the second click asked in an ephemeral message
        of its own (`Codex.ask_concede`); the panel stays as it is."""
        game, match = await self.mine(interaction)
        if game is None:
            return
        await self.cog.ask_concede(interaction, game)

    async def show(self, interaction: discord.Interaction, view: discord.ui.View,
                   content: str | None = None) -> None:
        """Change the panel's mode in place: the click's own response."""
        if content is None:
            await edit_clicked(interaction, view=view)
        else:
            await edit_clicked(interaction, content=content, view=view)


class TurnPanelView(PanelView):
    """
    The main phase, from `MainActionOptions`, as rows of buttons (the
    author, 2026-10-09): the actions row -- **Hire worker**,
    **Attack...**, then a button per hero that summons it or opens the
    levels it may reach -- then the hand, a button per card numbered
    as the picture numbers it and disabled where it may not be played,
    then the board's row -- **Build** per building that may be built,
    **Repair base (3 gold)** in a free-for-all, green where the engine
    allows it and greyed with why not after the refused builds where it
    does not (Rulebook p. 14; `MainActionOptions.repair`, `None` and so
    no button elsewhere),
    the next tech building up disabled with why where it may not,
    **Detect...** where there is a tower, and each ability, disabled
    with its reason where it may not be used and its card is neither
    exhausted nor arrived this turn -- and always last, in this order, **My deck**, **Codex**,
    **Show board**, **Undo...** and **End main phase** (the author, 2026-10-09). A control the engine says no to is disabled with its
    reason as its label. **Attack...** turns the panel into what may
    attack, one button each, and **Back**; **Hire worker** into the
    hand, a button per card; **Level up...** into the levels the hero
    may reach, a button each with its cost, and **Back**. For `CHOOSE_DEFENDER`, a button per legal
    defender, each with what it is as far as attacking it goes, then
    what may not be attacked, disabled, and **Cancel**.
    """

    def __init__(self, cog, game_id: str, prompt, match, mode: str = "actions",
                 undo_targets: dict | None = None, undo_points=(), building: str | None = None,
                 spec: str | None = None, slug: str | None = None,
                 back_to: discord.ui.View | None = None) -> None:
        super().__init__(cog, game_id, prompt, match)
        self.mode = mode
        #: The view **Back** puts up again where the panel was opened
        #: from another view than this one's actions -- the patrol lock's
        #: **Undo...**, which keeps the patrol made so far.
        self.back_to = back_to
        #: The spec choice's building, and the Tech II spec chosen so far
        #: where a tech lab waits on its own (`build_spec`).
        self.building = building
        self.spec = spec
        #: The card the boost choice is about (`build_boost`), or the hero
        #: the level choice is (`build_level`).
        self.slug = slug
        options = prompt.options
        if prompt.kind is PromptKind.CHOOSE_DEFENDER:
            self.build_defenders(options)
        elif prompt.kind is PromptKind.OBLITERATE_CHOICE:
            self.build_obliterate(options)
        elif prompt.kind is PromptKind.SPARKSHOT_TARGET:
            self.build_sparkshot(options)
        elif prompt.kind is PromptKind.OVERPOWER_TARGET:
            self.build_overpower(options)
        elif prompt.kind is PromptKind.TARGET:
            self.build_target(options)
        elif prompt.kind is PromptKind.APPEL_STOMP_TOP:
            self.build_appel(options)
        elif prompt.kind is PromptKind.UPKEEP_ORDER:
            self.build_upkeep(options)
        elif prompt.kind is PromptKind.LEVEL_GAIN:
            self.build_level_gain(options)
        elif prompt.kind is PromptKind.DIVIDE_DAMAGE:
            self.build_divide(options)
        elif prompt.kind is PromptKind.MODE_CHOICE:
            self.build_mode(options)
        elif prompt.kind is PromptKind.STASH:
            self.build_stash(options)
        elif prompt.kind is PromptKind.CHOOSE_NUMBER:
            self.build_number(options)
        elif prompt.kind is PromptKind.OATH:
            self.build_oath(options)
        elif mode == "attack":
            self.build_attack(options)
        elif mode == "hire":
            self.build_hire(options)
        elif mode == "detect":
            self.build_detect(options)
        elif mode == "undo":
            self.build_undo(undo_targets or {}, undo_points)
        elif mode == "spec":
            self.build_spec(options)
        elif mode == "boost":
            self.build_boost(options)
        elif mode == "level":
            self.build_level(options)
        else:
            self.build_actions(options)

    # -- The actions -------------------------------------------------------

    def build_actions(self, options) -> None:
        """The actions row with the heroes on it, the hand's rows, then
        the board's row and the three that always end the panel -- each
        group starting a row of its own, five buttons a row. **Hire
        worker** and every **Build** are green, **Attack...** red (the
        author, 2026-10-09)."""
        hire = options.hire
        actions = [
            self.make_button(
                "Hire worker" if hire.allowed else f"Hire a worker: {hire.why_not}",
                discord.ButtonStyle.success, self.open_hire, disabled=not hire.allowed,
            ),
            self.make_button(
                "Attack..." if options.attackers or options.pacified else "Attack: nothing can attack",
                discord.ButtonStyle.danger, self.open_attack,
                disabled=not (options.attackers or options.pacified),
            ),
        ] + [self.hero_button(hero) for hero in options.heroes]
        # The hand, every card once in the hand's order (`playable`), by
        # its number in the picture: a card that may not be played now
        # is there and disabled, as the picture greys it.
        numbers = hand_numbers(options)
        hand = [
            self.make_button(
                f"{numbers.get(row.slug, '?')}. {card_name(row.slug)} ({row.cost} gold)",
                discord.ButtonStyle.primary if row.allowed else discord.ButtonStyle.secondary,
                self._answer(self.open_boost, row.slug) if row.boostable
                else self._answer(self.play, row.slug),
                disabled=not row.allowed, choice=("play", row.slug),
            )
            for row in options.playable
        ] or [self.make_button("Your hand is empty", discord.ButtonStyle.secondary, None,
                               disabled=True)]
        board = [
            self.make_button(
                f"Build {building_label(row.building)} ({row.cost} gold)"
                + ("..." if row.specs else ""),
                discord.ButtonStyle.success,
                self._answer(self.open_spec, row.building) if row.specs
                else self._answer(self.build, row.building),
                choice=("build", row.building),
            )
            for row in options.buildings if row.allowed
        ]
        # The next tech building up, refused, says why -- "not enough
        # workers (needs 8)", "Tech I is destroyed" (the author,
        # 2026-10-11) -- and so does an add-on the player does not have,
        # "Build Heroes' Hall (2 gold): not enough gold" (2026-12-17),
        # after everything that may be done, so a full row gives them up
        # first.
        refused_builds = [
            self.make_button(
                f"Build {building_label(row.building)} ({row.cost} gold): {row.why_not}",
                discord.ButtonStyle.secondary, None, disabled=True,
            )
            for row in options.buildings if not row.allowed and row.next_up
        ]
        repair = options.repair
        if repair is not None:
            # The base's own repair, a free-for-all's (Rulebook p. 14):
            # green among what may be built, or greyed with its reason
            # among the refused builds, which a full row gives up first.
            button = self.make_button(
                f"Repair base ({repair.cost} gold)" if repair.allowed
                else f"Repair base ({repair.cost} gold): {repair.why_not}",
                discord.ButtonStyle.success if repair.allowed else discord.ButtonStyle.secondary,
                self.repair if repair.allowed else None,
                disabled=not repair.allowed, choice=("repair",),
            )
            (board if repair.allowed else refused_builds).append(button)
        if not board and not refused_builds:
            board = [self.make_button("Nothing can be built now", discord.ButtonStyle.secondary,
                                      None, disabled=True)]
        detect = options.detect
        if detect.tower:
            # Only a player with a finished tower is offered its
            # detection at all; the engine says whether it may be used.
            board.append(self.make_button(
                "Detect..." if detect.allowed else f"Detect: {detect.why_not}",
                discord.ButtonStyle.secondary, self.open_detect, disabled=not detect.allowed,
            ))
        board += [
            self.make_button(
                self.ability_label(ability), discord.ButtonStyle.primary,
                self._answer(self.ability, ability.effect, ability.source),
                choice=("ability", ability.effect, ability.source),
            )
            for ability in options.abilities if ability.allowed
        ]
        board += refused_builds
        # An ability the engine says no to is there and disabled with its
        # reason, after every one that may be used, so a full row gives
        # these up first -- except a card's that is exhausted or arrived
        # this turn, which the board already shows (the author, 2026-10-11).
        board += [
            self.make_button(
                self.ability_refused_label(ability), discord.ButtonStyle.secondary,
                None, disabled=True,
            )
            for ability in options.abilities
            if not ability.allowed and ability.why_not not in (EXHAUSTED, ARRIVED)
        ]
        # **My deck**, **Codex**, **Show board**, **Undo...**, **End
        # main phase** and **Concede** are always the panel's last
        # buttons, in that order (the author, 2026-10-09; Codex
        # 2026-10-10; Show board 2026-10-15; Concede, off the turn
        # message, 2026-10-18), after the board's row, and always placed
        # -- Concede, as everywhere, not in a free-for-all.
        last = [
            self.make_button("My deck", discord.ButtonStyle.secondary, self.open_deck),
            self.make_button("Codex", discord.ButtonStyle.secondary, self.open_codex),
            self.make_button("Show board", discord.ButtonStyle.secondary, self.open_board),
            self.make_button("Undo...", discord.ButtonStyle.secondary, self.open_undo),
            self.make_button("End main phase", discord.ButtonStyle.danger, self.end_main),
        ]
        game = self.cog.games.get(self.game_id)
        if game is not None and not game.is_free_for_all:
            last.append(self.make_button("Concede", discord.ButtonStyle.danger, self.open_concede))
        row = self.place(actions, 0)
        row = self.place(hand, row, until=row + HAND_ROWS)
        self.place(board, row, last=last)

    def hero_button(self, hero) -> PanelButton:
        """**Summon Jaina (2 gold)**, or **Level up Jaina...**, which opens
        the levels up to her last (the author, 2026-10-15; a level a click
        before) -- or, one level short of it, **Level up Jaina to max
        level (1 gold)**, which buys it at once, the picker having nothing
        else to show -- disabled with its reason where the engine says no:
        the hero limit, the runes, the gold, the maximum."""
        name = card_name(hero.slug)
        if hero.action == "summon":
            return self.make_button(
                f"Summon {name} ({hero.cost} gold)" if not hero.why_not
                else f"Summon {name}: {hero.why_not}",
                discord.ButtonStyle.primary, self._answer(self.summon, hero.slug),
                disabled=bool(hero.why_not), choice=("summon", hero.slug),
            )
        if hero.action == "level" and not hero.why_not and hero.max_levels:
            if self.cog.engine.catalog.heroes[hero.slug].max_level - hero.level == 1:
                return self.make_button(
                    f"Level up {name} to max level ({hero.cost} gold)",
                    discord.ButtonStyle.primary, self._answer(self.level, hero.slug, 1),
                    choice=("level", hero.slug, 1),
                )
            return self.make_button(
                f"Level up {name}...", discord.ButtonStyle.primary,
                self._answer(self.open_level, hero.slug), choice=("open_level", hero.slug),
            )
        return self.make_button(f"{name}: {hero.why_not or 'nothing to do'}",
                                discord.ButtonStyle.secondary, None, disabled=True)

    def make_button(self, label: str, style, callback, *, disabled: bool = False,
                    choice: tuple | None = None) -> PanelButton:
        """A button not yet placed: `place` gives it its row."""
        button = PanelButton(choice, label=_cut(label, BUTTON_LABEL_MAX), style=style, disabled=disabled)
        if callback is not None:
            button.callback = callback
        return button

    def place(self, buttons: list, row: int, until: int = ROWS, last: list = ()) -> int:
        """
        Add `buttons` five a row from `row`, before row `until`; the next
        free row. What does not fit is left out: a message carries five
        rows, and the groups placed first have the earlier claim. `last`
        goes after them, in its order, and is never left out: buttons of
        `buttons` give up their places to it where they would fill the
        rows.
        """
        until = min(until, ROWS)
        if last:
            room = max(until - row, 0) * BUTTONS_PER_ROW
            buttons = list(buttons)[: max(room - len(last), 0)] + list(last)
        placed = 0
        for button in buttons:
            at = row + placed // BUTTONS_PER_ROW
            if at >= until:
                break
            button.row = at
            self.add_item(button)
            placed += 1
        return row + -(-placed // BUTTONS_PER_ROW)

    def button(self, label: str, style, callback, *, row: int, disabled: bool = False) -> None:
        """A button placed on `row` at once."""
        button = self.make_button(label, style, callback, disabled=disabled)
        button.row = row
        self.add_item(button)

    def choices(self, items, label, callback, kind: str, empty: str) -> list:
        """A button per `ref` in `items`, labelled by `label(ref)`,
        answering `callback(interaction, ref)` and carrying `(kind, ref)`
        -- or, with nothing to offer, one disabled button saying why, so
        the panel keeps its shape."""
        return [
            self.make_button(label(ref), discord.ButtonStyle.primary,
                             self._answer(callback, ref), choice=(kind, ref))
            for ref in items
        ] or [self.make_button(empty, discord.ButtonStyle.secondary, None, disabled=True)]

    def choices_on(self, items, seats, label, callback, kind: str, empty: str) -> list:
        """`choices` where each ref is on a seat of its own -- `seats`,
        one per ref, the options' parallel tuple: labelled `label(ref, seat)`, answering
        `callback(interaction, ref, seat)` -- the seat sent only where the
        options named several, as a mirror game's two copies of one hero
        share a ref."""
        several = len(set(seats)) > 1
        return [
            self.make_button(label(ref, seat), discord.ButtonStyle.primary,
                             self._answer(callback, ref, seat if several else None),
                             choice=(kind, ref))
            for ref, seat in zip(items, seats)
        ] or [self.make_button(empty, discord.ButtonStyle.secondary, None, disabled=True)]

    def _answer(self, callback, *args):
        async def run(interaction: discord.Interaction) -> None:
            await callback(interaction, *args)
        return run

    def caption(self) -> str:
        """What the panel says under the prompt's ask (`panel_caption`
        reads it): the attacker, for the defender's question, and what a
        mode of the view's own asks -- the menus' placeholders used to
        carry both. Empty where the ask says it all."""
        options = self.prompt.options
        if self.prompt.kind is PromptKind.CHOOSE_DEFENDER:
            return f"**{self.label(options.attacker)} attacks.**"
        if self.prompt.kind is PromptKind.OBLITERATE_CHOICE:
            return f"**Obliterate {options.left}**: which unit goes?"
        if self.prompt.kind is PromptKind.SPARKSHOT_TARGET:
            if options.left > 1 or options.placed:
                return f"**Sparkshot**: {options.left} of its damage left to place."
            return ""
        if self.prompt.kind is PromptKind.OVERPOWER_TARGET:
            return f"**Overpower** carries {options.excess} over."
        if self.mode == "detect":
            return "**Detect with your tower**: which of theirs?"
        if self.mode == "hire":
            return ("Pick a card to trash in order to **hire a worker** for "
                    f"{self.prompt.options.hire.cost} gold.")
        if self.mode == "attack":
            return "Choose an eligible card to attack with."
        if self.mode == "boost":
            return f"**{card_name(self.slug)}**: pay its boost?"
        if self.mode == "level":
            hero = self.hero_row()
            if hero is None:
                return ""
            return (f"**Level up {card_name(hero.slug)}** from level {hero.level}, "
                    f"{hero.cost} gold a level: to which level?")
        if self.mode == "spec":
            row = self.build_row()
            if row is not None and row.lab_specs:
                return "**Build Tech II**: choose a spec."
            what = "Tech II" if self.building == "tech2" else "your tech lab"
            return f"**Build {what}**: which spec does it unlock?"
        return ""

    async def open_mode(self, interaction: discord.Interaction, mode: str) -> None:
        """Change the panel's mode in place -- the click's own response
        -- with the mode's question under the prompt's ask. **Attack...**
        pictures the player's own side of the board in place of the
        hand, what may attack being on the table (the author,
        2026-10-12), and so carries no turn lines; **Back** puts the
        hand up again."""
        game, match = await self.mine(interaction)
        if game is None:
            return
        view = TurnPanelView(self.cog, self.game_id, self.prompt, self.match, mode=mode)
        caption = view.caption()
        if mode == "attack":
            side = await drawn_acknowledged(
                interaction, lambda: self.cog.side_file(game, match, self.seat, self.seat),
                private=False,
            )
            await edit_clicked(
                interaction,
                content=self.cog.panel_caption(game, self.prompt, caption, hand=False),
                attachments=kept_pictures([side], interaction.message),
                view=view,
            )
            return
        await self.show(interaction, view,
                        self.cog.panel_caption(game, self.prompt, caption) if caption else None)

    async def summon(self, interaction: discord.Interaction, hero: str) -> None:
        await self.act(interaction, Action(PromptKind.MAIN_ACTION, "summon", {"hero": hero}))

    def ability_label(self, ability) -> str:
        """An ability's button: what offers it, by its name alone
        (`ref_name`), what it costs and what it does, in the card's own
        words (`codex.effects.EFFECTS`): "Orpal Gloor: sacrifice a
        non-Demon unit to put a -1/-1 rune on a unit"; one that costs
        nothing says only what it does."""
        if ability.effect == "stop_the_music":
            return f"Sacrifice {card_name(effects.HARMONY)}: stop the music"
        name = ref_name(self.cog.engine, self.match, self.seat, ability.source)
        return f"{name}: {self.ability_does(ability)}"

    def ability_refused_label(self, ability) -> str:
        """A refused ability's button, its reason before its cost and what
        it does so the cut to 80 characters never takes the reason:
        "Garth Torken (no target): sacrifice a Skeleton to draw a card"
        -- the source by its name alone, as `ability_label`'s."""
        name = ref_name(self.cog.engine, self.match, self.seat, ability.source)
        return f"{name} ({ability.why_not}): {self.ability_does(ability)}"

    def ability_does(self, ability) -> str:
        """An ability's cost and what it does, the same on its button
        whether it may be used or not: "sacrifice a Skeleton to draw a
        card" (the author, 2026-11-16); one that costs nothing, only
        what it does."""
        says = self.ability_says(ability)
        return f"{ability.pays} to {says}" if ability.pays else says

    @staticmethod
    def ability_says(ability) -> str:
        """What an ability does, in the card's own words."""
        if ability.effect == "stop_the_music":
            return "stop the music"
        effect = effects.EFFECTS[ability.effect]
        return effect.says or effect.parts[0].says

    # -- Levelling a hero up (UMR p. 6) --------------------------------------

    def hero_row(self):
        return next((hero for hero in self.prompt.options.heroes if hero.slug == self.slug), None)

    async def open_level(self, interaction: discord.Interaction, hero: str) -> None:
        """**Level up Jaina...**: the panel turns into the levels she may
        reach, the shape **Attack...** has (the author, 2026-10-15)."""
        game, _ = await self.mine(interaction)
        if game is None:
            return
        view = TurnPanelView(self.cog, self.game_id, self.prompt, self.match, mode="level", slug=hero)
        await self.show(interaction, view, self.cog.panel_caption(game, self.prompt, view.caption()))

    def build_level(self, options) -> None:
        """A button per level up to the hero's last, each with what it
        costs -- those up to `max_levels` above where it stands to be
        bought, the ones past them that the gold does not reach there,
        greyed out (the author, 2026-10-15) -- a level that starts a band
        or is the hero's last saying so off the card; **Back** on a row of
        its own."""
        hero = self.hero_row()
        row = 0
        if hero is not None and hero.action == "level" and not hero.why_not:
            card = self.cog.engine.catalog.heroes[hero.slug]
            bands = {band.min_level for band in card.bands}
            buttons = []
            for levels in range(1, card.max_level - hero.level + 1):
                level = hero.level + levels
                label = f"Level {level} ({levels * hero.cost} gold)"
                if level == card.max_level:
                    label += ": max level"
                elif level in bands:
                    label += ": new band"
                affordable = levels <= hero.max_levels
                buttons.append(self.make_button(
                    label,
                    discord.ButtonStyle.primary if affordable else discord.ButtonStyle.secondary,
                    self._answer(self.level, hero.slug, levels) if affordable else None,
                    disabled=not affordable, choice=("level", hero.slug, levels),
                ))
            row = self.place(buttons, 0, until=ROWS - 1)
        self.button("Back", discord.ButtonStyle.secondary, self.back, row=row)

    async def level(self, interaction: discord.Interaction, hero: str, levels: int) -> None:
        """The levels the button names, a gold each, in one action."""
        await self.act(interaction, Action(
            PromptKind.MAIN_ACTION, "level", {"levels": levels, "hero": hero},
        ))

    async def ability(self, interaction: discord.Interaction, effect: str, source: str) -> None:
        await self.act(interaction, Action(
            PromptKind.MAIN_ACTION, "ability", {"ability": effect, "source": source},
        ))

    async def play(self, interaction: discord.Interaction, slug: str, boost: bool = False) -> None:
        arguments = {"slug": slug}
        if boost:
            arguments["boost"] = True
        await self.act(interaction, Action(PromptKind.MAIN_ACTION, "play", arguments))

    # -- Boost (UMR p. 16) ---------------------------------------------------

    async def open_boost(self, interaction: discord.Interaction, slug: str) -> None:
        """A card with a boost the player can pay: the panel asks whether
        to pay it, the shape **Attack...** has."""
        game, _ = await self.mine(interaction)
        if game is None:
            return
        view = TurnPanelView(self.cog, self.game_id, self.prompt, self.match, mode="boost", slug=slug)
        await self.show(interaction, view, self.cog.panel_caption(game, self.prompt, view.caption()))

    def build_boost(self, options) -> None:
        """**Play** and **Play boosted**, each with what it costs, as the
        card's row in the options says, and **Back**."""
        row = next((one for one in options.playable if one.slug == self.slug), None)
        if row is not None and row.allowed:
            name = card_name(row.slug)
            self.button(f"Play {name} ({row.cost} gold)", discord.ButtonStyle.primary,
                        self._answer(self.play, row.slug), row=0)
            boosted = self.make_button(
                f"Play {name} boosted ({row.cost + row.boost} gold)" if row.boostable
                else f"Boost: {row.boost_why_not}",
                discord.ButtonStyle.success, self._answer(self.play, row.slug, True),
                disabled=not row.boostable, choice=("boost", row.slug),
            )
            boosted.row = 0
            self.add_item(boosted)
        self.button("Back", discord.ButtonStyle.secondary, self.back, row=1)

    async def repair(self, interaction: discord.Interaction) -> None:
        """**Repair base**: 3 gold for 1 HP off the base, as often a
        turn as the gold goes -- a free-for-all's (Rulebook p. 14)."""
        await self.act(interaction, Action(PromptKind.MAIN_ACTION, "repair"))

    async def build(self, interaction: discord.Interaction, building: str,
                    spec: str | None = None, lab_spec: str | None = None) -> None:
        arguments = {"building": building}
        if spec is not None:
            arguments["spec"] = spec
        if lab_spec is not None:
            arguments["lab_spec"] = lab_spec
        await self.act(interaction, Action(PromptKind.MAIN_ACTION, "build", arguments))

    # -- The spec a building chooses (UMR pp. 8-9) ----------------------------

    def build_row(self):
        return next((row for row in self.prompt.options.buildings
                     if row.building == self.building), None)

    async def open_spec(self, interaction: discord.Interaction, building: str) -> None:
        """Build Tech II in a standard game, or Build Tech lab where the
        Tech II's spec is chosen: the panel turns into the spec choice,
        a button per spec the options offer, and **Back** -- the shape
        Attack... has."""
        game, _ = await self.mine(interaction)
        if game is None:
            return
        view = TurnPanelView(self.cog, self.game_id, self.prompt, self.match,
                             mode="spec", building=building)
        await self.show(interaction, view, self.cog.panel_caption(game, self.prompt, view.caption()))

    def build_spec(self, options) -> None:
        """
        A button per spec the building may choose; where a tech lab
        waits on its spec, the Tech II's first -- marked once chosen --
        and then a row for the lab's, a different one, whose button
        builds. **Back** on the last row.
        """
        row = self.build_row()
        if row is None:
            self.button("Back", discord.ButtonStyle.secondary, self.back, row=0)
            return
        name = "Tech II" if row.building == "tech2" else "Tech lab"
        if not row.lab_specs:
            buttons = [
                self.make_button(
                    f"{name}: {deck_name((spec,))}", discord.ButtonStyle.primary,
                    self._answer(self.build, row.building, spec),
                    choice=("spec", row.building, spec),
                )
                for spec in row.specs
            ]
            at = self.place(buttons, 0, until=ROWS - 1)
            self.button("Back", discord.ButtonStyle.secondary, self.back, row=at)
            return
        firsts = [
            self.make_button(
                f"Tech II: {deck_name((spec,))}",
                discord.ButtonStyle.success if spec == self.spec else discord.ButtonStyle.primary,
                self._answer(self.choose_tech2_spec, spec), choice=("spec", "tech2", spec),
            )
            for spec in row.specs
        ]
        at = self.place(firsts, 0, until=ROWS - 2)
        labs = [
            self.make_button(
                f"Tech lab: {deck_name((spec,))}", discord.ButtonStyle.primary,
                self._answer(self.build, row.building, self.spec, spec),
                disabled=self.spec is None or spec == self.spec,
                choice=("lab_spec", spec),
            )
            for spec in row.lab_specs
        ]
        at = self.place(labs, at, until=ROWS - 1)
        self.button("Back", discord.ButtonStyle.secondary, self.back, row=at)

    async def choose_tech2_spec(self, interaction: discord.Interaction, spec: str) -> None:
        """The Tech II's spec, marked; the lab's row is pressed next. The
        panel's own edit -- nothing is applied until the lab's button."""
        game, _ = await self.mine(interaction)
        if game is None:
            return
        await self.show(interaction, TurnPanelView(
            self.cog, self.game_id, self.prompt, self.match, mode="spec",
            building=self.building, spec=spec,
        ))

    async def attack(self, interaction: discord.Interaction, ref: str) -> None:
        await self.act(interaction, Action(PromptKind.MAIN_ACTION, "attack", {"attacker": ref}))

    async def end_main(self, interaction: discord.Interaction) -> None:
        await self.act(interaction, Action(PromptKind.MAIN_ACTION, "end_main"))

    # -- Attacking: with what ------------------------------------------------

    async def open_attack(self, interaction: discord.Interaction) -> None:
        await self.open_mode(interaction, "attack")

    def build_attack(self, options) -> None:
        """What may attack, one button each (the engine's `attackers`),
        and **Back**; the defender is asked next, in the same panel. A
        unit Moment's Peace holds back (`pacified`) is there greyed, with
        why, ahead of them (the author, 2026-10-29)."""
        held = [
            self.make_button(f"{self.label(ref)}: {card_name('moments_peace')}", discord.ButtonStyle.secondary,
                             None, disabled=True)
            for ref in options.pacified
        ]
        attackers = held + [
            self.make_button(self.label(ref), discord.ButtonStyle.primary,
                             self._answer(self.attack, ref), choice=("attack", ref))
            for ref in options.attackers
        ]
        row = self.place(attackers, 0, until=ROWS - 1)
        self.button("Back", discord.ButtonStyle.secondary, self.back, row=row)

    # -- Hiring: which card goes -------------------------------------------

    async def open_hire(self, interaction: discord.Interaction) -> None:
        await self.open_mode(interaction, "hire")

    def build_hire(self, options) -> None:
        """The hand, a button per card by its number in the picture
        (`hand_numbers`): the one hired with is trashed unseen (UMR
        p. 6). **Back** on the row after."""
        numbers = hand_numbers(options)
        cards = [
            self.make_button(
                f"{numbers.get(row.slug, '?')}. {card_name(row.slug)}",
                discord.ButtonStyle.primary, self._answer(self.hire, row.slug),
                choice=("hire", row.slug),
            )
            for row in options.playable
        ] or [self.make_button("There is no card in hand to hire with",
                               discord.ButtonStyle.secondary, None, disabled=True)]
        row = self.place(cards, 0, until=ROWS - 1)
        self.button("Back", discord.ButtonStyle.secondary, self.back, row=row)

    async def hire(self, interaction: discord.Interaction, slug: str) -> None:
        await self.act(interaction, Action(PromptKind.MAIN_ACTION, "hire", {"slug": slug}))

    # -- The tower's detection ---------------------------------------------

    async def open_detect(self, interaction: discord.Interaction) -> None:
        await self.open_mode(interaction, "detect")

    def build_detect(self, options) -> None:
        """What the tower may detect, a button each as the engine offers
        it (UMR p. 9) -- whose it is where it may be several opponents',
        as the defenders' buttons say -- and **Back**."""
        detect = options.detect
        engine, others = self.cog.engine, self.cog.engine.opponents(self.match, self.seat)
        # Each candidate on its own side (`DetectOption.seats`): a mirror
        # game's two copies of one hero share a ref.
        seats = detect.seats or tuple(engine.holder_of(self.match, ref, others)
                                      for ref in detect.candidates)
        several = len(set(seats)) > 1
        candidates = self.choices_on(
            detect.candidates, seats,
            lambda ref, seat: self.owned(seat, self.label(ref, seat)) if several
            else self.label(ref, seat),
            self.detect,
            "detect", "Nothing of theirs is hidden",
        )
        row = self.place(candidates, 0, until=ROWS - 1)
        self.button("Back", discord.ButtonStyle.secondary, self.back, row=row)

    async def detect(self, interaction: discord.Interaction, ref: str,
                     against: int | None = None) -> None:
        arguments = {"card": ref} if against is None else {"card": ref, "against": against}
        await self.act(interaction, Action(PromptKind.MAIN_ACTION, "detect", arguments))

    async def back(self, interaction: discord.Interaction) -> None:
        game, match = await self.mine(interaction)
        if game is None:
            return
        if self.back_to is not None:
            await self.show(interaction, self.back_to)
            return
        await self.cog.show_panel(interaction, game, match, self.seat, edit=True)

    # -- The defender ------------------------------------------------------

    def build_defenders(self, options) -> None:
        """The legal defenders, a button each labelled with what the
        target is as far as attacking it goes (`DefenderOptions.notes`,
        the model's: its patrol slot, "flying", a toll) -- a building
        green, so the buildings read apart from the units and heroes (the
        author, 2026-10-15) -- then what the attacker may not attack,
        grey and disabled, with why not where its note does not say it
        (`DefenderOptions.barred`, the author, 2026-10-31), and
        **Cancel**. The disabled ones come last, so a full panel gives
        them up first. Against several opponents -- a free-for-all, a
        dragon team's two -- every button says whose it is, "ann's Base
        (20 HP)", since several bases read alike (the author,
        2026-10-22); a duel's one opponent goes unnamed."""
        engine = self.cog.engine
        notes = options.notes or ("",) * len(options.defenders)
        seats = options.seats
        if not seats and options.defenders:
            # A duel's rows name no seat: they are all its one opponent's.
            # Asked only where there is a row to label -- a table with
            # nothing to attack has no seats either, and several opponents,
            # which `sole_opponent` refuses (the review of 2026-10-15).
            seats = (engine.sole_opponent(self.match, self.seat),) * len(options.defenders)
        named = len(engine.opponents(self.match, self.seat)) > 1

        def labelled(ref: str, side: int, note: str) -> str:
            label = self.label(ref, side, note)
            return self.owned(side, label) if named else label

        defenders = [
            self.make_button(
                labelled(ref, side, note),
                discord.ButtonStyle.success if engine.is_building_ref(self.match, side, ref)
                else discord.ButtonStyle.primary,
                # On a table the same ref can stand on two sides: the click
                # names the side the options offered it on.
                self._answer(self.defend, ref, side if options.seats else None),
                choice=("defend", ref),
            )
            for ref, note, side in zip(options.defenders, notes, seats)
        ]
        defenders += [
            self.make_button(
                labelled(one.ref, one.seat, ", ".join(filter(None, (one.note, one.why_not)))),
                discord.ButtonStyle.secondary, None, disabled=True,
            )
            for one in options.barred
        ]
        defenders = defenders or [self.make_button("Nothing can be attacked", discord.ButtonStyle.secondary,
                                                   None, disabled=True)]
        row = self.place(defenders, 0, until=ROWS - 1)
        self.button("Cancel the attack", discord.ButtonStyle.secondary, self.cancel_attack, row=row)

    async def defend(self, interaction: discord.Interaction, ref: str,
                     against: int | None = None) -> None:
        arguments = {"defender": ref} if against is None else {"defender": ref, "against": against}
        await self.act(interaction, Action(PromptKind.CHOOSE_DEFENDER, "", arguments))

    async def cancel_attack(self, interaction: discord.Interaction) -> None:
        await self.act(interaction, Action(PromptKind.CHOOSE_DEFENDER, "cancel"))

    # -- The choices inside an attack ----------------------------------------

    def build_obliterate(self, options) -> None:
        """Which of the equally low-tech units obliterate takes, a
        button each."""
        other = self.cog.engine.defending_seat(self.match)
        self.place(self.choices(
            options.units, lambda ref: self.label(ref, other), self.obliterate,
            "obliterate", "Nothing to obliterate",
        ), 0)

    async def obliterate(self, interaction: discord.Interaction, ref: str) -> None:
        await self.act(interaction, Action(PromptKind.OBLITERATE_CHOICE, "", {"unit": ref}))

    def build_sparkshot(self, options) -> None:
        """Which patroller beside the one attacked takes sparkshot's 1, a
        button each; how much is left to place is the caption's."""
        other = self.cog.engine.defending_seat(self.match)
        self.place(self.choices(
            options.patrollers, lambda ref: self.label(ref, other), self.sparkshot,
            "sparkshot", "No patroller is beside it",
        ), 0)

    async def sparkshot(self, interaction: discord.Interaction, ref: str) -> None:
        await self.act(interaction, Action(PromptKind.SPARKSHOT_TARGET, "", {"patroller": ref}))

    def build_overpower(self, options) -> None:
        """Where overpower's excess goes, a button each; how much it is
        is the caption's."""
        other = self.cog.engine.defending_seat(self.match)
        self.place(self.choices(
            options.targets, lambda ref: self.label(ref, other), self.overpower,
            "overpower", "Nothing can take it",
        ), 0)

    async def overpower(self, interaction: discord.Interaction, ref: str) -> None:
        await self.act(interaction, Action(PromptKind.OVERPOWER_TARGET, "", {"target": ref}))

    # -- The questions an effect asks -----------------------------------------

    def target_label(self, row) -> str:
        """A target in the menu: whose -- yours, or its seat's player by
        name, an opponent's or a teammate's alike, since "their" says
        nothing at a table of several (in a test game, whose seats are
        one person's, the side's team, as `side_label` names it) --
        what, and what it costs -- its resist -- or why it is forced
        (the flagbearer)."""
        if row.ref.startswith(("hand:", "codex:", "discard:", "deck:")):
            return self.label(row.ref, row.seat)
        label = self.label(row.ref, row.seat)
        if row.resist:
            label += f", resist: pay {row.resist} gold"
        if row.flagbearer:
            label += ", flagbearer"
        return self.owned(row.seat, label)

    def whose(self, seat: int) -> str:
        """Whose a thing on `seat` is, before its name on a button:
        "Your", or the seat's player's -- "ann's" -- or, in a test game,
        whose seats are all one person's, the side's team's."""
        if seat == self.seat:
            return "Your"
        game = self.cog.games.get(self.game_id)
        if game is not None and game.test_game:
            return f"{team_name(self.match.player(seat).specs)}'s"
        return f"{seat_label(game, seat)}'s"

    def owned(self, seat: int, label: str) -> str:
        """`label` after whose it is -- "ann's Base (20 HP)" -- the
        owner's name shortened, never the thing, where the two would
        pass a button's 80 characters: a display name may be 32 and a
        card's name 34, and what is cut off the end is the damage or
        the target's note."""
        whose = self.whose(seat)
        room = BUTTON_LABEL_MAX - len(label) - 1
        if len(whose) > room and whose.endswith("'s"):
            name = whose[:-2]
            keep = max(room - 3, MIN_OWNER_CHARS)
            if keep < len(name):
                whose = name[:keep].rstrip() + "…'s"
        return f"{whose} {label}"

    def build_target(self, options) -> None:
        """What the part being resolved may choose, a button each as the
        engine offers it -- the flagbearers alone where the rule forces
        one -- under the ask, which says what the part does; and
        **Cancel** where the model offers it. An opponent's thing is red,
        your own (and a teammate's) blurple."""
        foes = self.cog.engine.opponents(self.match, self.seat)
        targets = [
            self.make_button(
                self.target_label(row),
                discord.ButtonStyle.danger if row.seat in foes else discord.ButtonStyle.primary,
                self._answer(self.target, row.key), choice=("target", row.key),
            )
            for row in options.targets
        ] or [self.make_button("Nothing can be chosen", discord.ButtonStyle.secondary,
                               None, disabled=True)]
        last = options.cancellable or options.done
        row = self.place(targets, 0, until=ROWS - 1 if last else ROWS)
        if options.done:
            # A repair's Done chooses nothing at all (`resolve.may_repair_nothing`).
            repair = effects.EFFECTS[options.effect].parts[options.part].does == "repair"
            self.button("Repair nothing" if repair else "Done", discord.ButtonStyle.success,
                        self.done_choosing, row=row)
        if options.cancellable:
            self.button("Cancel", discord.ButtonStyle.secondary, self.cancel_cast, row=row)

    async def done_choosing(self, interaction: discord.Interaction) -> None:
        """**Done**: the part chooses nothing more -- "up to", "you may"."""
        await self.act(interaction, Action(PromptKind.TARGET, "done"))

    # -- Divided damage and "choose one" (step 11) -----------------------------

    def build_divide(self, options) -> None:
        """A button per target chosen, each adding a point of the damage
        to it, with what it has so far -- red where it is an opponent's,
        as `build_target`'s; **Cancel** where offered."""
        foes = self.cog.engine.opponents(self.match, self.seat)
        buttons = []
        for key, amount in options.split:
            seat, _, ref = key.partition(":")
            buttons.append(self.make_button(
                f"+1 to {self.label(ref, int(seat))} (has {amount})",
                discord.ButtonStyle.danger if int(seat) in foes else discord.ButtonStyle.primary,
                self._answer(self.divide, key), choice=("divide", key),
            ))
        row = self.place(buttons, 0, until=ROWS - 1 if options.cancellable else ROWS)
        if options.cancellable:
            self.button("Cancel", discord.ButtonStyle.secondary, self.cancel_divide, row=row)

    async def divide(self, interaction: discord.Interaction, key: str) -> None:
        await self.act(interaction, Action(PromptKind.DIVIDE_DAMAGE, "", {"target": key}))

    async def cancel_divide(self, interaction: discord.Interaction) -> None:
        await self.act(interaction, Action(PromptKind.DIVIDE_DAMAGE, "cancel"))

    def build_mode(self, options) -> None:
        """A button per mode, in the card's words; **Cancel** where offered."""
        buttons = [
            self.make_button(says[0].upper() + says[1:], discord.ButtonStyle.primary,
                             self._answer(self.mode_choice, key), choice=("mode", key))
            for key, says in options.modes
        ]
        row = self.place(buttons, 0, until=ROWS - 1 if options.cancellable else ROWS)
        if options.cancellable:
            self.button("Cancel", discord.ButtonStyle.secondary, self.cancel_mode, row=row)

    async def mode_choice(self, interaction: discord.Interaction, key: str) -> None:
        await self.act(interaction, Action(PromptKind.MODE_CHOICE, "", {"mode": key}))

    async def cancel_mode(self, interaction: discord.Interaction) -> None:
        await self.act(interaction, Action(PromptKind.MODE_CHOICE, "cancel"))

    def build_stash(self, options) -> None:
        """Stash (step 13): a button per card of the hand to keep through
        the draw, as the picture above numbers it, and **Keep none**."""
        buttons = [
            self.make_button(f"Keep {card_name(slug)}", discord.ButtonStyle.primary,
                             self._answer(self.stash, slug), choice=("stash", slug))
            for slug in options.hand
        ]
        row = self.place(buttons, 0, until=ROWS - 1)
        self.button("Keep none", discord.ButtonStyle.secondary, self.stash_none, row=row)

    async def stash(self, interaction: discord.Interaction, slug: str) -> None:
        await self.act(interaction, Action(PromptKind.STASH, "keep", {"slug": slug}))

    async def stash_none(self, interaction: discord.Interaction) -> None:
        await self.act(interaction, Action(PromptKind.STASH, "none"))

    def build_number(self, options) -> None:
        """Reputable Newsman's number (step 13): a menu, since twenty-one
        numbers do not fit two rows of buttons."""
        menu = discord.ui.Select(
            placeholder="Choose a number",
            options=[discord.SelectOption(label=str(number), value=str(number))
                     for number in range(options.least, options.most + 1)],
            row=0,
        )

        async def chosen(interaction: discord.Interaction) -> None:
            await self.act(interaction, Action(PromptKind.CHOOSE_NUMBER, "",
                                               {"number": int(menu.values[0])}))

        menu.callback = chosen
        self.add_item(menu)

    def build_oath(self, options) -> None:
        """Oathkeeper's two oaths, a button each in the card's words."""
        buttons = [
            self.make_button(_cut(f"\"{words}\"", 80), discord.ButtonStyle.primary,
                             self._answer(self.oath, key), choice=("oath", key))
            for key, words in options.oaths
        ]
        self.place(buttons, 0)

    async def oath(self, interaction: discord.Interaction, key: str) -> None:
        await self.act(interaction, Action(PromptKind.OATH, "", {"oath": key}))

    async def target(self, interaction: discord.Interaction, key: str) -> None:
        await self.act(interaction, Action(PromptKind.TARGET, "", {"target": key}))

    async def cancel_cast(self, interaction: discord.Interaction) -> None:
        """Take the spell or ability back, as the model offers it: its
        gold, its card, its exhaust, and anything it already did."""
        await self.act(interaction, Action(PromptKind.TARGET, "cancel"))

    def build_appel(self, options) -> None:
        self.button("On top of my draw pile", discord.ButtonStyle.primary, self.appel_top, row=0)
        self.button("Into my discard pile", discord.ButtonStyle.secondary, self.appel_discard, row=0)

    async def appel_top(self, interaction: discord.Interaction) -> None:
        await self.act(interaction, Action(PromptKind.APPEL_STOMP_TOP, "top"))

    async def appel_discard(self, interaction: discord.Interaction) -> None:
        await self.act(interaction, Action(PromptKind.APPEL_STOMP_TOP, "discard"))

    UPKEEP_LABELS = {
        "healing": "Heal first",
        "starlet": "Star-Crossed Starlet takes her damage first",
        "debt": "Pay Promise of Payment's debt first",
        "draw": "Draw the add-on's card first",
        "owl": "Take Gemscout Owl's gold first",
        "galina": "Take Galina Glimmer's gold first",
        "doom": "Vandy's doomed units die first",
    }

    def upkeep_label(self, effect: str) -> str:
        """An upkeep effect's button: the plain ones by their own words,
        the rest by the card or hero whose it is -- a hero's fading by
        the hero, a forecast by the card in the future (step 12)."""
        if effect in self.UPKEEP_LABELS:
            return self.UPKEEP_LABELS[effect]
        kind, _, ident = effect.partition(":")
        if kind == "fade_hero":
            return f"{self.label(f'hero:{ident}')} first"
        if kind == "forecast":
            return f"{self.label(f'future:{ident}')} first"
        if ident:
            return f"{self.label(f'unit:{ident}')} first"
        return effect

    def build_upkeep(self, options) -> None:
        for effect in options.effects:
            self.button(
                self.upkeep_label(effect), discord.ButtonStyle.primary,
                self._upkeep(effect), row=0,
            )

    def _upkeep(self, effect: str):
        async def run(interaction: discord.Interaction) -> None:
            await self.act(interaction, Action(PromptKind.UPKEEP_ORDER, "", {"first": effect}))
        return run

    def build_level_gain(self, options) -> None:
        """Which hero gains the kill's two levels, a button each (UMR
        p. 10)."""
        # Each hero on its own side: the dead hero's controller may have
        # several opponents, and a hero lent to one is named there.
        seats = options.seats or (options.owner,) * len(options.heroes)
        self.place(self.choices_on(
            options.heroes, seats, lambda ref, seat: self.label(ref, seat), self.level_gain,
            "level_gain", "No hero is in play",
        ), 0)

    async def level_gain(self, interaction: discord.Interaction, ref: str,
                         seat: int | None = None) -> None:
        arguments = {"hero": ref} if seat is None else {"hero": ref, "seat": seat}
        await self.act(interaction, Action(PromptKind.LEVEL_GAIN, "", arguments))

    # -- Undo ----------------------------------------------------------------

    async def open_undo(self, interaction: discord.Interaction) -> None:
        await _open_undo(self, interaction)

    def build_undo(self, targets: dict, points=()) -> None:
        """The undos open on this position: the fine undo's menu over
        the turn's actions (`undo_menu`, where any point is open), the
        two `history.undo_targets` names, and **Back**."""
        self.points_menu = undo_menu(points, self.undo_point, row=0)
        row = 0
        if self.points_menu is not None:
            self.add_item(self.points_menu)
            row = 1
        if history.TURN_START in targets:
            self.button("To the start of my turn", discord.ButtonStyle.danger,
                        self.undo_turn_start, row=row)
        if history.PREVIOUS_TURN in targets:
            self.button(previous_turn_label(self.match.variant),
                        discord.ButtonStyle.danger, self.undo_previous_turn, row=row)
        if not targets:
            self.button("Nothing to undo", discord.ButtonStyle.secondary, None, row=row, disabled=True)
        self.button("Back", discord.ButtonStyle.secondary, self.back, row=row + 1)

    async def undo_point(self, interaction: discord.Interaction) -> None:
        game, _ = await self.mine(interaction)
        if game is None:
            return
        index, of = undo_pick(self.points_menu)
        await self.cog.undo_to(interaction, game, self.seat, index, of)

    async def undo_turn_start(self, interaction: discord.Interaction) -> None:
        game, _ = await self.mine(interaction)
        if game is None:
            return
        await self.cog.undo_to_turn_start(interaction, game, self.seat)

    async def undo_previous_turn(self, interaction: discord.Interaction) -> None:
        game, match = await self.mine(interaction)
        if game is None:
            return
        await self.cog.ask_undo_to_previous_turn(interaction, game, self.seat, match.turn)


async def _open_undo(panel: PanelView, interaction: discord.Interaction,
                    back_to: discord.ui.View | None = None) -> None:
    """**Undo...** on any panel -- the main phase's or the patrol lock's:
    the panel turned to the undos `history.undo_targets` says are open,
    in place, with **Back** to `back_to` or, without one, to whatever
    the position asks."""
    game, _ = await panel.mine(interaction)
    if game is None:
        return
    targets = panel.cog.service.undo_targets(game.game_id)
    points = panel.cog.undo_choices(game)
    await panel.show(interaction, TurnPanelView(
        panel.cog, panel.game_id, panel.prompt, panel.match, mode="undo",
        undo_targets=targets, undo_points=points, back_to=back_to,
    ))


class UndoView(SafeView):
    """
    **Undo** on the turn message: the undos open, sent to the active
    player alone -- the fine undo's menu over the turn's actions and the
    two `history.undo_targets` says are open, the same as the panel's
    undo mode -- with **Take back the end of my turn** for the player
    who ended the turn before, while this one has done nothing but open
    (`end_of_turn`), the one undo open to a player whose turn it is not. It holds the seat and the turn it was opened on, so a
    click after the game has moved on is refused rather than undoing a
    turn it was not opened on. Not persistent: after a restart, **Undo**
    again.
    """

    acknowledges_while_waiting = True  # as the panel's (`PanelView`)

    def __init__(self, cog, game_id: str, seat: int, turn: int, targets: dict, points=(),
                 *, end_of_turn: bool = False) -> None:
        super().__init__(timeout=PANEL_TIMEOUT)
        self.cog = cog
        self.game_id = game_id
        self.seat = seat
        self.turn = turn
        self.points_menu = undo_menu(points, self.undo_point)
        if self.points_menu is not None:
            self.add_item(self.points_menu)
        game = cog.games.get(game_id)
        if end_of_turn:
            button = discord.ui.Button(label=END_OF_TURN, style=discord.ButtonStyle.danger)
            button.callback = self.undo_end_of_turn
            self.add_item(button)
        for label, target, callback in (
            ("To the start of my turn", history.TURN_START, self.undo_turn_start),
            (previous_turn_label(game.variant if game is not None else "duel"),
             history.PREVIOUS_TURN, self.undo_previous_turn),
        ):
            if target in targets:
                button = discord.ui.Button(label=label, style=discord.ButtonStyle.danger)
                button.callback = callback
                self.add_item(button)
        if not targets and not end_of_turn:
            self.add_item(discord.ui.Button(
                label="Nothing to undo", style=discord.ButtonStyle.secondary, disabled=True,
            ))

    async def mine(self, interaction: discord.Interaction):
        """`(game, match)` for the seat's own click on the turn it was
        opened on, or `(None, None)`, told why."""
        game, match = await self.require_match(interaction)
        if game is None:
            return None, None
        if self.seat not in game.seats_of(interaction.user.id):
            await send_ephemeral(interaction, NOT_YOUR_PANEL)
            return None, None
        if match.turn != self.turn or self.seat not in self.cog.engine.turn_seats(match):
            await edit_clicked(
                interaction,
                content="The game has moved on since: press **Undo** on the turn message again.",
                view=None,
            )
            return None, None
        return game, match

    async def undo_point(self, interaction: discord.Interaction) -> None:
        game, _ = await self.mine(interaction)
        if game is None:
            return
        index, of = undo_pick(self.points_menu)
        await self.cog.undo_to(interaction, game, self.seat, index, of)

    async def undo_turn_start(self, interaction: discord.Interaction) -> None:
        game, _ = await self.mine(interaction)
        if game is None:
            return
        await self.cog.undo_to_turn_start(interaction, game, self.seat)

    async def undo_previous_turn(self, interaction: discord.Interaction) -> None:
        game, match = await self.mine(interaction)
        if game is None:
            return
        await self.cog.ask_undo_to_previous_turn(interaction, game, self.seat, match.turn)

    async def undo_end_of_turn(self, interaction: discord.Interaction) -> None:
        """**Take back the end of my turn**: the seat's own while it is
        not their turn, so `mine`'s check is not this one's -- the turn
        it was opened on, and the model's `end_of_turn_owner`, which the
        cog asks again."""
        game, match = await self.require_match(interaction)
        if game is None:
            return
        if self.seat not in game.seats_of(interaction.user.id):
            await send_ephemeral(interaction, NOT_YOUR_PANEL)
            return
        if match.turn != self.turn:
            await edit_clicked(
                interaction,
                content="The game has moved on since: press **Undo** on the turn message again.",
                view=None,
            )
            return
        await self.cog.undo_end_of_turn(interaction, game, self.seat)


class UndoConfirmView(SafeView):
    """
    The opponent's agreement to an undo to the previous turn, posted
    publicly: **Agree** is the opponent's -- or a game helper's, behind
    the helper's confirmation -- and never the asker's; **Refuse** is
    either player's. It holds the turn it was asked on, so a game that
    has moved on since refuses it. Not persistent: after a restart the
    asker asks again.
    """

    acknowledges_while_waiting = True  # as the panel's (`PanelView`)

    def __init__(self, cog, game_id: str, asker: int, turn: int, opponent: int,
                 agreeing: tuple[int, ...] = ()) -> None:
        super().__init__(timeout=PANEL_TIMEOUT)
        self.cog = cog
        self.game_id = game_id
        self.asker = asker
        self.turn = turn
        #: The seat whose agreement is asked: the previous turn's owner
        #: when the undo was asked (`history.previous_turn_owner`).
        self.opponent = opponent
        #: Every seat whose player may agree: that seat, and in a
        #: two-headed dragon its teammate -- either player of the team
        #: whose turn is unwound (decision 15).
        self.agreeing = tuple(agreeing) or (opponent,)
        agree = discord.ui.Button(label="Agree: undo my turn too", style=discord.ButtonStyle.danger)
        agree.callback = self.agree
        refuse = discord.ui.Button(label="Refuse", style=discord.ButtonStyle.secondary)
        refuse.callback = self.refuse_undo
        self.add_item(agree)
        self.add_item(refuse)

    async def agree(self, interaction: discord.Interaction) -> None:
        game, match = await self.require_match(interaction)
        if game is None:
            return
        seats = game.seats_of(interaction.user.id)
        # The opponent's seat first: in a test game one person holds both,
        # and agrees with themselves.
        seat = next((one for one in self.agreeing if one in seats), seats[0] if seats else None)
        # Whose agreement it is: the duel's opponent, the other team's
        # two -- or, across an extra turn one seat took alone, that seat,
        # named as a free-for-all's is.
        team = match.is_dragon and len(self.agreeing) > 1
        if seat == self.asker or (match.is_dragon and seat is not None and seat not in self.agreeing
                                  and seat in self.cog.engine.turn_seats(match)):
            await send_ephemeral(
                interaction,
                ("Your opponent" if match.is_duel else "The other team" if team
                 else "The player whose turn it was")
                + " has to agree to this: it undoes their turn too.",
            )
            return
        if seat not in self.agreeing and not self.may_act_for(interaction, game, self.opponent):
            await send_ephemeral(
                interaction,
                ("Only the opponent" if match.is_duel else "Only the other team's players"
                 if team else "Only the player whose turn it was")
                + ", or a helper with Manage Channels, can agree to this.",
            )
            return
        if match.turn != self.turn or self.asker not in self.cog.engine.turn_seats(match):
            await edit_clicked(
                interaction, content="That undo was asked on a turn the game has moved on from.", view=None,
            )
            return
        await self.cog.undo_to_previous_turn(interaction, game, seat)

    async def refuse_undo(self, interaction: discord.Interaction) -> None:
        game, _ = await self.require_match(interaction)
        if game is None:
            return
        seats = game.seats_of(interaction.user.id)
        if not seats:
            await send_ephemeral(interaction, "Only the players can refuse this.")
            return
        self.stop()
        name = game.seat_name(seats[0]) or "A player"
        await edit_clicked(
            interaction, content=f"The undo to the start of the previous turn was refused by {name}.",
            view=None,
        )


__all__ = [
    "NOT_YOUR_PANEL", "OTHER_TEAM_STARTED", "PANEL_TIMEOUT", "PanelButton", "PanelView", "TurnPanelView",
    "UNDO_MENU", "UndoConfirmView", "UndoView", "building_label", "hand_numbers", "undo_menu",
    "undo_pick",
]
