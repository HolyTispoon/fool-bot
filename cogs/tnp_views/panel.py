"""
A seat's panel: the controls under its board, ephemeral, to its player
alone (docs/design/tnp.md, "The turn on Discord"). One view a prompt
kind of the turn's -- `PlanPanelView` (Infrastructure and Deployment,
and in the advanced game the cards put into play),
`TradePanelView` (Production and Trade's trade), `ConquerPanelView` and
`HarvestPanelView` (March's two questions), and the advanced game's
`TacticPanelView` (Tactical Command's card, chosen in secret) -- each
built from
`PendingPrompt.options` and nothing else, and `panel_view` the one
mapping from a prompt to its view.

**Buttons, not menus** (the author, 2026-11-06), but for the one list
too long for a row: an attack's target, or a defense spot's territory,
whose menu puts the territories with a path now first. **The plan is two
steps**, Infrastructure and Deployment, each with its own picture -- the
player board, then the seat's attack board -- and **Lock in** asks once
more where a step is empty.

**Every change is an answer through the service.** A plan or a trade is
saved on the match with each change (`save`), checked as it is saved,
and locked in by **Lock in** (`lock`), so a restart keeps it and the
model refuses what the rules do not allow -- the panel shows the
refusal and keeps what was saved. What a panel holds itself is only
which step and pile are being changed and a choice not yet an answer
(the unit a deployment count is for, a spot's territory before any unit is in it,
a harvest's tokens before **Take**).

Not persistent: a panel answers clicks for `PANEL_TIMEOUT`, and after
that or a restart **My board** opens a fresh one over the plan saved on
the match. No view saves.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from typing import Callable, Mapping, Optional

import discord

from cogs.tnp_views.base import SafeView, send_ephemeral
from tnp.formatting import TOKEN_WORDS, deployment_guide, deployment_help
from tnp.prompts import Action, PendingPrompt, PromptKind
from tnp.turn import area_order, base_of

#: How long a panel answers clicks: a phase, generously. An expired
#: panel is reopened from **My board**, which makes a fresh one over the
#: plan saved on the match.
PANEL_TIMEOUT = 3600

#: Discord's limits: a menu's options, a button's label, a row's buttons.
MENU_OPTIONS = 25
LABEL_LENGTH = 80
ROW_BUTTONS = 5

#: The plan's steps: two, and in the advanced game a third, the cards
#: put into play (TNP 8.3, 8.4).
INFRASTRUCTURE, DEPLOYMENT, TECHS = "infrastructure", "deployment", "techs"
STEP_LABELS = {INFRASTRUCTURE: "① Infrastructure", DEPLOYMENT: "② Deployment", TECHS: "③ Techs"}

#: A defense spot the panel is filling, before any unit is in it.
NEW_DEFENSE = "d:new"


@dataclass(frozen=True)
class PanelState:
    """What a panel holds that is not yet an answer."""

    #: The plan's step being changed: `INFRASTRUCTURE` or `DEPLOYMENT`.
    step: str = INFRASTRUCTURE
    #: The unit a deployment count is for.
    unit: Optional[str] = None
    #: The pile being changed in Deployment: an attack spot's letter,
    #: "base", "d:<area>" for a defended territory, or `NEW_DEFENSE`.
    pile: Optional[str] = None
    #: A pile's territory chosen before any unit is in it, by pile.
    targets: tuple = ()
    #: Whether the pile's territory menu is up.
    choosing: bool = False
    #: Which page of a row of buttons is shown, by row.
    pages: tuple = ()
    #: **Lock in** pressed with a step empty: the warning is up.
    confirm: bool = False
    #: The token kind a trade's two counts are for.
    kind: Optional[str] = None
    #: A harvest's tokens chosen so far, by kind, before **Take**.
    taken: tuple = ()
    #: A refusal to show above the panel, once.
    notice: Optional[str] = None
    #: What the panel's picture was drawn from (`Tnp.panel_picture_key`).
    drawn: tuple = ()

    def target(self, pile: str) -> Optional[str]:
        return dict(self.targets).get(pile)

    def page(self, row: str) -> int:
        return dict(self.pages).get(row, 0)


def _label(text: str) -> str:
    return text if len(text) <= LABEL_LENGTH else text[: LABEL_LENGTH - 1] + "…"


def _with(pairs: tuple, key, value) -> tuple:
    found = dict(pairs)
    if value is None:
        found.pop(key, None)
    else:
        found[key] = value
    return tuple(sorted(found.items()))


def full_plan(plan: Optional[Mapping]) -> dict:
    """A saved plan with every part present, copied."""
    plan = copy.deepcopy(dict(plan or {}))
    for part, empty in (("build", {}), ("structures", []), ("attacks", {}), ("defense", {})):
        plan.setdefault(part, empty)
    return plan


def empty_steps(plan: Optional[Mapping]) -> list[str]:
    """The plan's steps with nothing in them, which **Lock in** warns of."""
    plan = full_plan(plan)
    empty = []
    if not any(plan["build"].values()) and not plan["structures"]:
        empty.append(INFRASTRUCTURE)
    if not plan["attacks"] and not plan["defense"]:
        empty.append(DEPLOYMENT)
    return empty


@dataclass(frozen=True)
class Choice:
    """One button a row may show: its label, its callback, its style and
    the answer it names (`find_button` reads `choice` in the tests)."""

    label: str
    callback: Callable
    style: discord.ButtonStyle = discord.ButtonStyle.secondary
    choice: tuple = ()
    disabled: bool = False


class PanelView(SafeView):
    """A seat's controls: the clicker must hold the seat."""

    def __init__(self, cog, game_id: str, seat: str, prompt: PendingPrompt,
                 state: PanelState) -> None:
        super().__init__(timeout=PANEL_TIMEOUT)
        self.cog = cog
        self.game_id = game_id
        self.seat = seat
        self.prompt = prompt
        self.options = prompt.options
        self.state = state

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await super().interaction_check(interaction):
            return False
        game = self.game()
        if game is None or self.seat not in game.seats_of(interaction.user.id):
            await send_ephemeral(interaction, "This panel is its seat's player's alone.")
            return False
        return True

    def name(self, slug: str) -> str:
        return self.cog.catalog.name(slug)

    def area_name(self, area: str) -> str:
        return self.cog.area_words(area)

    def button(self, label: str, style: discord.ButtonStyle, callback, *, row: int,
               choice: tuple = (), disabled: bool = False) -> discord.ui.Button:
        item = discord.ui.Button(label=_label(label), style=style, row=row, disabled=disabled)
        item.choice = choice

        async def pressed(interaction: discord.Interaction) -> None:
            await callback(interaction)

        item.callback = pressed
        self.add_item(item)
        return item

    def label(self, text: str, row: int) -> None:
        """A word on a row, as a button nobody can press."""
        self.button(text, discord.ButtonStyle.secondary, self.on_nothing, row=row, disabled=True)

    def buttons(self, choices: list[Choice], rows: tuple[int, ...], key: str, *,
                fixed: tuple = ()) -> None:
        """`choices` across `rows`, a page at a time where they do not
        fit, the last place a **▶** to the next page; `fixed` after them
        on every page."""
        room = ROW_BUTTONS * len(rows) - len(fixed)
        pages, shown = 1, choices
        if len(choices) > room:
            per = room - 1
            pages = -(-len(choices) // per)
            page = self.state.page(key) % pages
            shown = choices[page * per:(page + 1) * per]
        shown = [*shown, *fixed]
        for index, one in enumerate(shown):
            self.button(one.label, one.style, one.callback, row=rows[index // ROW_BUTTONS],
                        choice=one.choice, disabled=one.disabled)
        if pages > 1:
            page = self.state.page(key) % pages
            self.button(f"▶ {page + 1}/{pages}", discord.ButtonStyle.secondary, self.pager(key, pages),
                        row=rows[-1], choice=("page", key))

    def pager(self, key: str, pages: int):
        async def turned(interaction) -> None:
            page = (self.state.page(key) + 1) % pages
            await self.answer(interaction, None, replace(self.state, pages=_with(self.state.pages, key, page)))
        return turned

    def counter_row(self, caption: str, current: int, most: int, apply, row: int, *,
                    all_label: str = "All", choice: tuple = ()) -> None:
        """A count's row: what it is now, then −1, +1, all of it, none."""
        self.label(caption, row)

        def set_to(value: int):
            async def pressed(interaction) -> None:
                await apply(interaction, max(0, min(most, value)))
            return pressed

        for text, value, off in (
            ("−1", current - 1, current <= 0), ("+1", current + 1, current >= most),
            (all_label, most, current >= most), ("0", 0, current <= 0),
        ):
            self.button(text, discord.ButtonStyle.secondary, set_to(value), row=row,
                        choice=(*choice, text), disabled=off)

    async def on_nothing(self, interaction) -> None:
        await self.answer(interaction, None)

    async def answer(self, interaction: discord.Interaction, action: Optional[Action],
                     state: Optional[PanelState] = None) -> None:
        """An answer through the service, or with `action` `None` the
        panel shown again with `state` -- either way the panel redrawn
        in place, through the click's own response."""
        await self.cog.answer_panel(interaction, self, action, replace(state or self.state, notice=None))


# -- Infrastructure and Deployment -------------------------------------------------


class PlanPanelView(PanelView):
    """
    The plan (TNP 5.2, 5.3), in two steps. **① Infrastructure**: a button
    a unit to build, each press one more, a button a facility or
    upgrade to place or take back. **② Deployment**: a button a pile --
    each attack spot, the base's, the three defense spots -- its
    territory from a menu, a button a unit at the base, each press one
    more in the pile shown, and **Clear** that pile. **Clear** empties the step shown; **Lock in plan** locks the
    whole plan, asking once more where a step is empty. Every change
    saves the whole plan.
    """

    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.plan = full_plan(self.options.plan)
        if self.state.confirm:
            empty = empty_steps(self.plan)
            self.button(f"Back to {STEP_LABELS[empty[0]]}" if empty else "Back",
                        discord.ButtonStyle.primary, self.on_back, row=0, choice=("back",))
            self.button("Lock in anyway", discord.ButtonStyle.success, self.on_lock_anyway, row=0,
                        choice=("lock", "anyway"))
            return
        steps = [INFRASTRUCTURE, DEPLOYMENT] + ([TECHS] if getattr(self.options, "advanced", False) else [])
        step = self.state.step if self.state.step in steps else INFRASTRUCTURE
        self.state = replace(self.state, step=step)
        for one in steps:
            self.button(STEP_LABELS[one],
                        discord.ButtonStyle.primary if one == step else discord.ButtonStyle.secondary,
                        self.stepper(one), row=0, choice=("step", one))
        self.button(f"Clear {STEP_LABELS[step][2:]}", discord.ButtonStyle.danger, self.on_clear, row=0,
                    choice=("clear",))
        self.button("Lock in plan", discord.ButtonStyle.success, self.on_lock, row=0, choice=("lock",))
        if step == INFRASTRUCTURE:
            self.infrastructure()
        elif step == TECHS:
            self.cards_into_play()
        else:
            self.deployment()

    # -- What the plan holds ---------------------------------------------

    def defended(self) -> list[str]:
        """The territories the plan defends, in number order: defense
        spots 1, 2 and 3."""
        return sorted((area for area in self.plan["defense"] if area != base_of(self.seat)), key=area_order)

    def spot_label(self, pile: str) -> str:
        """The attack board's name of a pile: "A", "1", "base"."""
        if pile == "base":
            return "base"
        if pile.startswith("d:"):
            defended = self.defended()
            if pile[2:] in defended:
                return str(defended.index(pile[2:]) + 1)
            return str(len(defended) + 1)
        return pile

    def pile_units(self, pile: str) -> dict:
        if pile == "base":
            return dict(self.plan["defense"].get(base_of(self.seat), {}))
        if pile.startswith("d:"):
            return dict(self.plan["defense"].get(pile[2:], {}))
        return dict((self.plan["attacks"].get(pile) or {}).get("units", {}))

    def pile_area(self, pile: str) -> Optional[str]:
        """The territory a pile's card names: saved, or chosen and not
        yet an answer."""
        if pile == "base":
            return base_of(self.seat)
        if pile == NEW_DEFENSE:
            return self.state.target(pile)
        if pile.startswith("d:"):
            return pile[2:]
        attack = self.plan["attacks"].get(pile)
        return attack["target"] if attack else self.state.target(pile)

    def left(self, slug: str) -> int:
        """How many of a unit are at the base and in no pile."""
        going = sum(attack["units"].get(slug, 0) for attack in self.plan["attacks"].values())
        going += sum(units.get(slug, 0) for units in self.plan["defense"].values())
        return max(0, int(self.options.available.get(slug, 0)) - going)

    # -- ① Infrastructure ------------------------------------------------

    def infrastructure(self) -> None:
        """A button a unit the board builds now, **each press one more**
        (the author, 2026-12-18: "the 'worker' button should just add
        workers"), greyed at the most its supply and facility allow, and
        a button a facility or upgrade to place or take back. **Clear
        Infrastructure** is how a count goes back down: it empties the
        step."""
        build = list(self.options.build)
        if build:
            self.buttons([
                Choice(
                    self.name(one.unit) + (f" · {self.plan['build'][one.unit]}"
                                           if self.plan["build"].get(one.unit) else ""),
                    self.build_one(one.unit),
                    discord.ButtonStyle.primary if self.plan["build"].get(one.unit) else discord.ButtonStyle.secondary,
                    ("build", one.unit),
                    disabled=int(self.plan["build"].get(one.unit, 0)) >= one.most,
                )
                for one in build
            ], rows=(1, 2), key="build")
        placed = set(self.plan["structures"])
        structures = [
            Choice(
                ("✓ " if one.structure in placed else "")
                + f"{self.name(one.structure)} · {self.cog.cost_words(one.materials, one.gold)}",
                self.structure_toggle(one.structure),
                discord.ButtonStyle.success if one.structure in placed else discord.ButtonStyle.secondary,
                ("structure", one.structure),
            )
            for one in self.options.structures
        ]
        if structures:
            self.buttons(structures, rows=(3, 4), key="structures")

    def build_one(self, unit: str):
        """One more of `unit` in the plan, saved; the model refuses what
        the pool or the facility's cap cannot take."""
        async def pressed(interaction) -> None:
            plan = copy.deepcopy(self.plan)
            plan["build"][unit] = int(plan["build"].get(unit, 0)) + 1
            await self.answer(interaction, self.save(plan))
        return pressed

    def structure_toggle(self, structure: str):
        async def pressed(interaction) -> None:
            plan = copy.deepcopy(self.plan)
            if structure in plan["structures"]:
                plan["structures"] = [one for one in plan["structures"] if one != structure]
            else:
                plan["structures"] = [*plan["structures"], structure]
            await self.answer(interaction, self.save(plan))
        return pressed

    # -- ② Deployment ----------------------------------------------------

    def territories_to_defend(self, pile: Optional[str] = None) -> list[str]:
        """The held territories a defense spot may take: joined to the
        base (`options.defenses`), and whose card is in no other spot
        (`options.cards`, TNP 2.5)."""
        own = pile[2:] if pile and pile.startswith("d:") else None
        return [
            area for area in self.options.defenses
            if area != base_of(self.seat) and (area == own or area not in self.options.cards)
        ]

    def piles(self) -> tuple[list[str], list[str]]:
        """The board's piles, as its two rows: the attack spots and the
        base's; then the defense spots -- each defended territory, and one
        spot more while fewer than three are defended and a territory is
        left to defend."""
        defended = self.defended()
        defenses = [f"d:{area}" for area in defended]
        kept = len(self.options.stranded) + len(defended)
        if kept < self.options.defense_spots and self.territories_to_defend():
            defenses.append(NEW_DEFENSE)
        return [*self.options.spots, "base"], defenses

    async def on_help(self, interaction) -> None:
        """**Deployment help**: how deployment works, in the author's
        words (`tnp.formatting.deployment_guide`), to the clicker alone;
        the panel stays as it is."""
        guide = deployment_guide(self.options.spots, self.options.defense_spots, self.options.stranded,
                                 self.options.base_only)
        await send_ephemeral(interaction, self.cog.render_text(deployment_help(guide), self.game()))

    def pile_button_label(self, pile: str) -> str:
        if pile == "base":
            return "Base defense"
        area = self.pile_area(pile)
        if pile.startswith("d:"):
            spot = self.spot_label(pile)
            return f"Defense {spot} · {self.area_name(area)}" if area else f"Defense {spot} · empty"
        return f"Attack {pile} · {self.area_name(area)}" if area else f"Attack {pile}"

    def deployment(self) -> None:
        attacks, defenses = self.piles()
        every = attacks + defenses
        pile = self.state.pile if self.state.pile in every else every[0]
        self.state = replace(self.state, pile=pile)
        for row, group in ((1, attacks), (2, defenses)):
            for one in group:
                self.button(self.pile_button_label(one),
                            discord.ButtonStyle.primary if one == pile else discord.ButtonStyle.secondary,
                            self.pile_picker(one), row=row, choice=("pile", one))
        self.button("Deployment help", discord.ButtonStyle.secondary, self.on_help, row=1, choice=("help",))
        if pile != "base" and (self.pile_area(pile) is None or self.state.choosing):
            self.territory_menu(pile, row=3)
            return
        units = [
            slug for slug, count in self.options.available.items()
            if count and (pile == "base" or slug not in self.options.base_only)
        ]
        here = self.pile_units(pile)
        fixed = []
        if pile != "base":
            fixed.append(Choice("Change territory…", self.on_choose_territory, choice=("territory",)))
        fixed.append(Choice(f"Clear {self.pile_words(pile)}", self.on_clear_pile, discord.ButtonStyle.danger,
                            ("clear", "pile"), disabled=not any(here.values())))
        if not units:
            self.label("Nothing at your base to deploy here", row=3)
            self.buttons(fixed, rows=(4,), key="fixed")
            return
        choices = []
        for slug in units:
            count, left = int(here.get(slug, 0)), self.left(slug)
            choices.append(Choice(
                self.name(slug) + (f" · {count} here" if count else "") + f" · {left} left",
                self.deploy_one(pile, slug),
                discord.ButtonStyle.primary if count else discord.ButtonStyle.secondary,
                ("unit", slug), disabled=left <= 0,
            ))
        self.buttons(choices, rows=(3, 4), key="units", fixed=fixed)

    def pile_words(self, pile: str) -> str:
        """A pile in a sentence: "attack A", "defense 2", "base defense"."""
        if pile == "base":
            return "base defense"
        if pile.startswith("d:"):
            return f"defense {self.spot_label(pile)}"
        return f"attack {pile}"

    def territory_menu(self, pile: str, row: int) -> None:
        """A pile's territory: for an attack, every target whose card is
        in no other spot, those with a path now first; for a defense,
        the held territories joined to the base whose card is free."""
        current = self.pile_area(pile)
        if pile.startswith("d:"):
            offered = [
                discord.SelectOption(label=_label(self.area_name(area)), value=area, default=area == current)
                for area in self.territories_to_defend(pile)
            ]
            placeholder = f"Defense {self.spot_label(pile)}'s territory"
        else:
            targets = [one for one in self.options.targets if self.options.cards.get(one.area, pile) == pile]
            targets.sort(key=lambda one: not one.path)
            offered = []
            for one in targets[:MENU_OPTIONS]:
                held = "" if one.area.endswith("_base") else (
                    "neutral" if one.held_by is None else one.held_by.title()
                )
                offered.append(discord.SelectOption(
                    label=_label(self.area_name(one.area) + (f" — {held}" if held else "")),
                    description=None if one.path else "No current path",
                    value=one.area, default=one.area == current,
                ))
            placeholder = f"Attack {pile}'s target"
        if not offered:
            self.label("No territory to choose", row=row)
            return
        select = discord.ui.Select(placeholder=placeholder, options=offered, row=row)

        async def chosen(interaction: discord.Interaction) -> None:
            await self.on_territory(interaction, pile, select.values[0])

        select.callback = chosen
        self.add_item(select)

    def pile_picker(self, pile: str):
        async def pressed(interaction) -> None:
            await self.answer(interaction, None, replace(self.state, pile=pile, choosing=False))
        return pressed

    async def on_choose_territory(self, interaction) -> None:
        await self.answer(interaction, None, replace(self.state, choosing=True))

    async def on_territory(self, interaction, pile: str, area: str) -> None:
        """A pile's territory chosen: saved where the pile has units -- an
        attack's target changed, a defense moved -- or held by the panel
        until a unit goes in."""
        state = replace(self.state, choosing=False)
        if not self.pile_units(pile):
            await self.answer(interaction, None, replace(state, targets=_with(state.targets, pile, area)))
            return
        plan = copy.deepcopy(self.plan)
        if pile.startswith("d:"):
            plan["defense"][area] = plan["defense"].pop(pile[2:], {})
            state = replace(state, pile=f"d:{area}")
        else:
            plan["attacks"][pile]["target"] = area
        await self.answer(interaction, self.save(plan), state)

    def deploy_one(self, pile: str, unit: str):
        """One more of `unit` in the pile shown, saved (the author,
        2026-12-22: "when you press a worker button, it adds 1 worker to
        the space currently deployed"); a pile with no territory yet asks
        for one first. **Clear** is how a count goes back down."""
        async def pressed(interaction) -> None:
            plan = copy.deepcopy(self.plan)
            area = self.pile_area(pile)
            state = replace(self.state, unit=unit)
            if area is None:
                await self.answer(interaction, None, replace(state, choosing=True))
                return
            if pile == "base" or pile.startswith("d:"):
                units = plan["defense"].setdefault(area, {})
                units[unit] = int(units.get(unit, 0)) + 1
                if pile == NEW_DEFENSE:
                    state = replace(state, pile=f"d:{area}", targets=_with(state.targets, pile, None))
            else:
                attack = plan["attacks"].get(pile) or {"target": area, "units": {}}
                attack["units"][unit] = int(attack["units"].get(unit, 0)) + 1
                plan["attacks"][pile] = attack
            await self.answer(interaction, self.save(plan), state)
        return pressed

    async def on_clear_pile(self, interaction) -> None:
        """**Clear** the pile shown: its units back to the base, its
        territory kept on the panel so the next unit goes to the same
        place."""
        pile = self.state.pile
        plan = copy.deepcopy(self.plan)
        area = self.pile_area(pile)
        state = self.state
        if pile == "base":
            plan["defense"].pop(base_of(self.seat), None)
        elif pile.startswith("d:"):
            plan["defense"].pop(area, None)
            state = replace(state, pile=NEW_DEFENSE, targets=_with(state.targets, NEW_DEFENSE, area))
        else:
            plan["attacks"].pop(pile, None)
            state = replace(state, targets=_with(state.targets, pile, area))
        await self.answer(interaction, self.save(plan), state)

    # -- ③ Techs, the advanced game's cards ------------------------------

    def techs(self) -> dict:
        techs = copy.deepcopy(dict(self.plan.get("techs") or {}))
        techs.setdefault("attach", {})
        techs.setdefault("build", [])
        techs.setdefault("discard", [])
        return techs

    def held(self, kind: str) -> list:
        """The cards of a kind in the hand whose effect is built -- what
        may be put into play (TNP 8)."""
        return [one for one in self.options.hand_cards if one.kind == kind and one.built]

    def cards_into_play(self) -> None:
        """A button each building tech on each facility it may go on, one
        a facility -- "Lasers on the Factory" (TNP 8.3); a button each
        tech facility in the hand to build, at its cost; and a button each
        tech facility in play to discard to make room (TNP 8.4). Each
        toggles."""
        techs = self.techs()
        attach = techs["attach"]
        facilities = list(self.options.attach_to) + [one for one in attach if one not in self.options.attach_to]
        attaching = [
            Choice(
                ("✓ " if attach.get(facility) == one.card else "")
                + f"{self.name(one.card)} on the {self.name(facility)}",
                self.attach_toggle(one.card, facility),
                discord.ButtonStyle.success if attach.get(facility) == one.card else discord.ButtonStyle.secondary,
                ("attach", one.card, facility),
            )
            for one in self.held("building_tech") for facility in facilities
        ]
        building = list(techs["build"])
        to_build = [
            Choice(
                ("✓ " if building.count(one.card) > index else "")
                + f"{self.name(one.card)} · {self.cog.cost_words(one.materials, 0)}",
                self.build_toggle(one.card, index),
                discord.ButtonStyle.success if building.count(one.card) > index else discord.ButtonStyle.secondary,
                ("tech", one.card, index),
            )
            for one in self.held("tech_facility") for index in range(one.count)
        ]
        discarding = list(techs["discard"])
        to_discard = [
            Choice(
                ("✓ " if self.options.tech[:index].count(card) < discarding.count(card) else "")
                + f"Discard {self.name(card)}",
                self.discard_toggle(card, index),
                discord.ButtonStyle.danger if self.options.tech[:index].count(card) < discarding.count(card)
                else discord.ButtonStyle.secondary,
                ("discard", card, index),
            )
            for index, card in enumerate(self.options.tech)
        ]
        if not (attaching or to_build or to_discard):
            self.label("No building tech or tech facility to put into play", row=1)
            return
        if attaching:
            self.buttons(attaching, rows=(1, 2), key="attach")
        if to_build:
            self.buttons(to_build, rows=(3,), key="tech")
        if to_discard:
            self.buttons(to_discard, rows=(4,), key="discard")

    def with_techs(self, techs: dict) -> dict:
        plan = copy.deepcopy(self.plan)
        plan["techs"] = techs
        return plan

    def attach_toggle(self, card: str, facility: str):
        async def pressed(interaction) -> None:
            techs = self.techs()
            if techs["attach"].get(facility) == card:
                techs["attach"].pop(facility)
            else:
                techs["attach"][facility] = card
            await self.answer(interaction, self.save(self.with_techs(techs)))
        return pressed

    def build_toggle(self, card: str, index: int):
        async def pressed(interaction) -> None:
            techs = self.techs()
            if techs["build"].count(card) > index:
                techs["build"].remove(card)
            else:
                techs["build"].append(card)
            await self.answer(interaction, self.save(self.with_techs(techs)))
        return pressed

    def discard_toggle(self, card: str, index: int):
        async def pressed(interaction) -> None:
            techs = self.techs()
            if self.options.tech[:index].count(card) < techs["discard"].count(card):
                techs["discard"].remove(card)
            else:
                techs["discard"].append(card)
            await self.answer(interaction, self.save(self.with_techs(techs)))
        return pressed

    # -- The step, Clear and Lock in ---------------------------------------

    def save(self, plan: dict) -> Action:
        return Action(PromptKind.PLAN, "save", {"plan": plan}, seat=self.seat)

    def stepper(self, step: str):
        async def pressed(interaction) -> None:
            await self.answer(interaction, None, replace(self.state, step=step, unit=None, choosing=False))
        return pressed

    async def on_clear(self, interaction) -> None:
        plan = copy.deepcopy(self.plan)
        state = self.state
        if state.step == DEPLOYMENT:
            plan["attacks"], plan["defense"] = {}, {}
            state = replace(state, targets=(), pile=None, choosing=False)
        elif state.step == TECHS:
            plan.pop("techs", None)
        else:
            plan["build"], plan["structures"] = {}, []
        await self.answer(interaction, self.save(plan), state)

    async def on_lock(self, interaction) -> None:
        """**Lock in plan** -- but where a step is empty, the warning
        first (the author, 2026-11-06)."""
        if empty_steps(self.plan):
            await self.answer(interaction, None, replace(self.state, confirm=True))
            return
        await self.answer(interaction, Action(PromptKind.PLAN, "lock", seat=self.seat))

    async def on_lock_anyway(self, interaction) -> None:
        await self.answer(interaction, Action(PromptKind.PLAN, "lock", seat=self.seat),
                          replace(self.state, confirm=False))

    async def on_back(self, interaction) -> None:
        empty = empty_steps(self.plan)
        await self.answer(interaction, None, replace(
            self.state, confirm=False, step=empty[0] if empty else self.state.step,
        ))


# -- Production and Trade -------------------------------------------------------------


class TradePanelView(PanelView):
    """The trade (TNP 5.9): a token kind, then how many of it for
    materials and how many for gold; **Clear trade** and **Lock in**.
    Each change saves the whole trade."""

    def __init__(self, *args) -> None:
        super().__init__(*args)
        if getattr(self.options, "advanced", False):
            # The card is the mineral (TNP 8.1): a trade names cards.
            counts = {one.card: one.count for one in self.options.cards}
            labels = {one.card: f"{self.name(one.card)} · {one.count}" for one in self.options.cards}
        else:
            counts = {kind: count for kind, count in self.options.tokens.items() if count}
            labels = {kind: self.cog.token_words(kind, count) for kind, count in counts.items()}
        held = [kind for kind, count in counts.items() if count]
        trade = copy.deepcopy(dict(self.options.trade or {}))
        trade.setdefault("materials", {})
        trade.setdefault("gold", {})
        self.trade = trade
        kind = self.state.kind if self.state.kind in held else (held[0] if held else None)
        self.state = replace(self.state, kind=kind)
        self.buttons([
            Choice(labels[one], self.kind_picker(one),
                   discord.ButtonStyle.primary if one == kind else discord.ButtonStyle.secondary,
                   ("kind", one))
            for one in held
        ], rows=(0,), key="kind")
        if kind is not None:
            most = int(counts[kind])
            for row, into, other in ((1, "materials", "gold"), (2, "gold", "materials")):
                current = int(trade[into].get(kind, 0))
                room = most - int(trade[other].get(kind, 0))
                self.counter_row(f"For {into}: {current}", current, room, self.counter(into), row=row,
                                 choice=(into,))
        self.button("Clear trade", discord.ButtonStyle.danger, self.on_clear, row=3, choice=("clear",))
        self.button("Lock in", discord.ButtonStyle.success, self.on_lock, row=3, choice=("lock",))

    def kind_picker(self, kind: str):
        async def pressed(interaction) -> None:
            await self.answer(interaction, None, replace(self.state, kind=kind))
        return pressed

    def counter(self, into: str):
        async def apply(interaction, value: int) -> None:
            trade = copy.deepcopy(self.trade)
            trade[into][self.state.kind] = value
            await self.answer(interaction, Action(PromptKind.TRADE, "save", {"trade": trade}, seat=self.seat))
        return apply

    async def on_lock(self, interaction) -> None:
        await self.answer(interaction, Action(PromptKind.TRADE, "lock", seat=self.seat))

    async def on_clear(self, interaction) -> None:
        await self.answer(interaction, Action(PromptKind.TRADE, "save", {"trade": {}}, seat=self.seat))


# -- March's questions -----------------------------------------------------------------


class ConquerPanelView(PanelView):
    """Which ground unit is revealed to take a neutral territory (TNP 5.5):
    a button each."""

    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.buttons([
            Choice(f"Reveal a {self.name(unit)}", self.revealer(unit), discord.ButtonStyle.primary,
                   ("reveal", unit))
            for unit in self.options.units
        ], rows=(0, 1), key="reveal")

    def revealer(self, unit: str):
        async def pressed(interaction) -> None:
            await self.answer(interaction, Action(PromptKind.CONQUER, "", {"unit": unit}, seat=self.seat))
        return pressed


class HarvestPanelView(PanelView):
    """Which tokens the Workers take (TNP 5.8): a row for each kind left,
    then **Take** -- the model refuses a total that is not one a Worker."""

    def __init__(self, *args) -> None:
        super().__init__(*args)
        taken = dict(self.state.taken)
        count = int(self.options.count)
        for row, (kind, left) in enumerate(self.options.left.items()):
            current = int(taken.get(kind, 0))
            room = min(int(left), count - sum(n for one, n in taken.items() if one != kind))
            words = TOKEN_WORDS.get(kind, (kind, kind))[1]
            self.counter_row(f"{words[:1].upper()}{words[1:]}: {current}", current, max(0, room),
                             self.counter(kind), row=row, choice=(kind,))
        self.button(f"Take {count}", discord.ButtonStyle.success, self.on_take,
                    row=min(len(self.options.left), 4), choice=("take",))

    def counter(self, kind: str):
        async def apply(interaction, value: int) -> None:
            await self.answer(interaction, None, replace(self.state, taken=_with(self.state.taken, kind, value)))
        return apply

    async def on_take(self, interaction) -> None:
        await self.answer(interaction, Action(
            PromptKind.HARVEST, "", {"tokens": dict(self.state.taken)}, seat=self.seat,
        ))


# -- Tactical Command ---------------------------------------------------------------


class TacticPanelView(PanelView):
    """
    Tactical Command (TNP 6.3): a tactic card from the hand, face down,
    or none -- on the seat's own panel, since the card is secret until
    both seats have chosen. A card whose units are not in the battle is
    offered too, and said to do nothing (TNP 8.2).
    """

    def __init__(self, *args) -> None:
        super().__init__(*args)
        applies = set(self.options.applies)
        self.buttons([
            Choice("Play " + self.name(one.card) + ("" if one.card in applies else " (does nothing here)"),
                   self.player(one.card), discord.ButtonStyle.primary, ("play", one.card))
            for one in self.options.cards
        ], rows=(0, 1, 2), key="tactic")
        self.button("Play none", discord.ButtonStyle.secondary, self.on_none, row=3, choice=("none",))

    def player(self, card: str):
        async def pressed(interaction) -> None:
            await self.answer(interaction, Action(PromptKind.TACTIC, "play", {"card": card}, seat=self.seat))
        return pressed

    async def on_none(self, interaction) -> None:
        await self.answer(interaction, Action(PromptKind.TACTIC, "none", seat=self.seat))


#: The prompt kinds a seat answers on its own panel, each to its view.
#: A battle's public questions are on the battle's message (step 7).
PANELS = {
    PromptKind.PLAN: PlanPanelView,
    PromptKind.TRADE: TradePanelView,
    PromptKind.CONQUER: ConquerPanelView,
    PromptKind.HARVEST: HarvestPanelView,
    PromptKind.TACTIC: TacticPanelView,
}


def panel_view(cog, game_id: str, seat: str, prompt: Optional[PendingPrompt],
               state: PanelState) -> Optional[PanelView]:
    """**The one place a prompt kind becomes a panel**: `None` where the
    seat is asked nothing, or a battle's question, which step 7 puts on
    Discord."""
    if prompt is None or prompt.kind not in PANELS:
        return None
    return PANELS[prompt.kind](cog, game_id, seat, prompt, state)


__all__ = [
    "ConquerPanelView", "DEPLOYMENT", "HarvestPanelView", "INFRASTRUCTURE", "PANELS", "PANEL_TIMEOUT",
    "PanelState", "PanelView", "PlanPanelView", "TECHS", "TacticPanelView", "TradePanelView", "empty_steps",
    "panel_view",
]
