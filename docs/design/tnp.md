# The New Project

Design notes for fool-bot; the map is [CLAUDE.md](../../CLAUDE.md), the rules are [tnp-rules.md](../tnp-rules.md).

*The New Project* (TNP) is the author's simultaneous-turn strategy
game: two seats harvest a planet's minerals and gems, build a base,
deploy units face down into attacks and defenses, and fight battles of
up to six rounds over the territories of one map. It is being built
into fool-bot from [../tnp-bot.md](../tnp-bot.md), the worksheet whose
steps it is, starting with **Humans against Humans, both seats people,
no AI** (the author, 2026-11-04), the basic game first and the
technology cards last. This note is what those steps settled, one
section per decision as it lands.

Step 1 stood it up: the rules as one document, the data and its import,
the map's outlines traced from the map's own picture, the catalog over
them, and the `/tnp` group in fool-bot with `/tnp unit` and
`/tnp rules`. Step 2 built the battle, with no frontend, through the
model's own driver. Step 3 drew the map, the player board and the
battle by code. Step 4 built the whole basic game around the battle --
the turn, the record, the service and the games file -- and played it
to both wins through the driver alone. Step 5 put it on Discord as far
as turn 1: the lobby, the game's channel, the table and each seat's
panel, and the hub's **TNP** button. Step 6 put the turn on Discord:
each seat's controls, March posted attack spot by attack spot, the
trade, Cleanup -- everything but a battle. Step 7 put the battle on
Discord, on a message of its own, round by round. Step 8 finished a
game: the win, a concession, an abandon, the rematch, the archive, and
the golden. Step 9 built the advanced game: the three decks, the hand,
the cards put into play, Tactical Command, and every card whose text the
author's answers settle.

## A cog in fool-bot, not a bot of its own

The author decided on 2026-11-04 that TNP is a cog in fool-bot: the
`/tnp` group, loaded by `foolbot.py` beside `cogs.d12ball`, under
fool-bot's token, with no process, token, deploy script or `.env`
variable of its own. That is the other way from Codex, which the author
put in its own process on 2026-10-07 so that one game's rate-limit
buckets and crashes would not land on the other's ([codex.md](codex.md),
"Its own process, its own token"). Two things follow, and the code is
held to both.

- **Requests.** Discord's limits are per channel and per interaction,
  and each TNP game will get its own channel, so a TNP battle does not
  slow a D12 Ball game's channel. What the two share is the
  application's global limit and the gateway connection. Step 7
  measures a battle round's requests against the five-in-five channel
  bucket ([rate-limits.md](rate-limits.md)).
- **Crashes.** An exception in the TNP cog stays in it. `Tnp.cog_load`
  reads the data and, when it cannot, logs at ERROR and goes on with no
  catalog -- it never raises, because an exception out of `cog_load`
  fails `load_extension`, which fails `setup_hook`, which stops fool-bot
  starting at all, D12 Ball with it. Every command then answers that
  TNP is unavailable. `cogs.tnp` is loaded after `cogs.d12ball`, and the
  cog's `cog_app_command_error` answers and logs a command's own error.
  Step 5 adds the test that a corrupt `data/tnp_games.json` leaves
  D12 Ball loaded.

A command-tree change is a sync: the live host needs one after the
deploy that adds or changes a `/tnp` command (`FOOLBOT_COMMAND_SYNC`,
[rate-limits.md](rate-limits.md), "setup_hook's sync").

## The split from the first commit

`tnp/` is the model, held to the model's rules from its first commit:
no `discord`, no `async def`, Pillow only in `tnp/render.py`.
Step 1's modules are already words and readings over data, so the
`/tnp unit` answer is the model's (`tnp.formatting.unit_lines`) and the
cog only posts it -- including the d12 numbers, which are
`catalog.Rating`'s, not a computation in the cog. The purity ratchet
over `tnp/` started in step 2 with the first rule:
`tests/test_tnp_purity.py` holds `tnp/` (and `gamesaves/tnp/` once it
exists) to no `discord`, no `async def`, Pillow only in
`tnp/render.py`, no import of a cog, and `random` imported only by
`tnp/engine.py`, so every draw is `engine.rng`. Since step 4 it covers
`gamesaves/tnp/` too.

## The rules

[docs/tnp-rules.md](../tnp-rules.md) is the rules, playing the part
`docs/living-rules.md` plays for D12 Ball. It is the newest rulebook,
the Google Doc *Rulebook - The New Project 3* (edited 2026-10-25),
transcribed, with the glossary and the player aide's turn order folded
in, and each of the author's answers written into the section it
changes, dated in the log at its foot. Its sections are numbered by
hand -- `## 6. Battle`, `### 6.7 Damage` -- so a test cites one as
"TNP 6.7"; there is no renumbering script, because there is no printed
edition whose numbers it would have to follow. A section that moves
keeps its number unless nothing cites it yet.

What is left out, and why: the XzzzX and Space Dragons rules and their
traits (Heal, Evolve, Carry, Strength in numbers, Fire breath), which
come in with those factions; and the competitive mode, in which
Infrastructure finishes before Deployment, which the author did not
choose. The advanced game's sections are transcribed and marked *step
9's*, so the whole game is in one place.

`/tnp rules` serves a section by number or title (`tnp/rules_doc.py`),
reading the file rather than a copy. Discord renders neither a markdown
table nor a link to a neighbouring file, and keeps every line break, so
a table goes out as a code block of padded columns, a local link as its
words, and the file's hard-wrapped lines are joined back into their
paragraphs. A section too long for one message is split at a paragraph.

## The data

Four files under `tnp/data/`, read by `tnp/catalog.py` into frozen
dataclasses keyed by slug. Two are imported, two are kept by hand, and
each hand-kept number that the sheet also carries is checked against
it by `tests/test_tnp_data.py`.

| File | Where it comes from | How it changes |
| --- | --- | --- |
| `humans.json` | the unit sheet's **Humans** tab (`The New Project unit sheet v3.xlsx`, Drive) | `scripts/import_tnp_data.py`; never by hand |
| `technology.json` | the unit sheet's **Technology** tab | `scripts/import_tnp_data.py`; never by hand |
| `human_board.json` | board v4 and the Vassal module, as the worksheet records them | by hand |
| `map.json` | the worksheet's map table; each outline traced from `map3.3-1.png` | adjacency and resources by hand; outlines by `scripts/trace_tnp_map.py` |

**The importer** reads the workbook the Drive connector exports -- the
`.xlsx`, or the JSON the connector saves -- as
`scripts/import_from_workbook.py` does for D12 Ball, because a cloud
session may not reach the sheet's export URLs. It reads each tab by its
headers and refuses what it would otherwise have to guess: a rating
other than Strong, Fair, Weak or Poor (the sheet's *Can't*, *Poor* and
*X* all read as Poor, TNP 4.3), and a unit type, Building, trait icon,
tech type or deck its tables do not know. A row it cannot use and need
not refuse -- the Humans tab's total of the Count column, the three
tech rows with no Count (Positioning, Air Cover, Shields) -- is
reported and left out. Names are kept as the sheet spells them; a
spelling is the sheet's to fix, which is how "Jewler", "Heat seeking
missle" and "Surpisingly valuable side-effects" became "Jeweler", "Heat
seeking missile" and "Surprisingly valuable side-effects" on
2026-11-05, and "Convertors" and "Hasted distillations" the author's
"Converters" and "Rapid Distillation", their slugs with them.

- **A unit's traits are its icons**, the sheet's trait1 to trait3, not
  its Ability text, because the icons are what the board and the
  Vassal module show and the text is incomplete: the Tank's says
  "Tough, mechanical" and its icons add Splash. The text is kept whole
  beside them.
- **The "Gems" column is gold** (the author, 2026-11-05), and the Count
  column is the unit's supply: board v4's "max supply" matches it unit
  for unit, which the test holds.
- **The Building column names the facility and the unit upgrade**, by a
  table in the importer: "Barracks Stealth Upgrade" is the Barracks and
  its Stealth Upgrade, "Airport Upgrade" is the Airport and its Fighter
  Bomber Upgrade. That last one is why the unit upgrades have slugs of
  their own (`fighter_bomber_upgrade`): the sheet also has an
  infrastructure row named "Airport upgrade", and slugs share one
  namespace.
- **The rows with a name and no Building are the infrastructure
  upgrades**, imported with their cost and text; `human_board.json`
  holds the caps as numbers, and the test checks the cap each row's text
  names is the board's.

**The sheet's Cyborg Soldier against air.** The author chose Weak,
as the Vassal module has it (question 18), but the sheet still said Fair
when step 1 first imported it (the workbook last modified 2018-10-19).
It was corrected in the sheet, not in code: at the author's word
(2026-11-05) the one cell, and the three names above, were changed in
the `.xlsx` itself -- its XML edited in place, so nothing else in the
workbook moved -- and the import run again. The connector cannot
replace a Drive file's content, so the author uploaded the corrected
workbook by hand, as a new file beside the old one; the old one went to
the trash, and the importer's `SOURCE` and the data's `source` name the
new file's Drive id, 1NhVe5RxaHVzrfSv6GXtKk8wS1eS14JqG. Its contents are
the corrected workbook's member for member, and importing it changes no
unit or card.
`tests/test_tnp_data.py` now holds Weak (TNP 2.3).

**The player board** (`human_board.json`) holds what exists nowhere in
the sheet: each facility's cap before and after its infrastructure
upgrade, whether it starts built, its build cost and what it needs, the
units it builds and its unit upgrades, how many unit upgrades it allows
(the Barracks one, two after its upgrade -- the author, 2026-11-05), and
whether a base attack may destroy it (never the Barracks or Base
Defenses -- the author, 2026-11-05); the unit upgrades at 1 material
each; max supply; the conversion rates, normal and emergency, an
emergency mineral's gold `null` because the Vassal board offers none;
the starting pool and units; and the limits (two tech facilities, one
building tech a facility, 8 Smart Mines and Rocket Launchers deployed
together); and each Chopper Carrier's capacity by the unit carried (`transport`, TNP 7, the author, 2026-11-06), checked against the units' traits.

**The map** (`map.json`) is the worksheet's table -- seventeen areas,
their adjacency and resources, confirmed by the author on 2026-11-05 --
and each area's outline as a polygon in `map3.3-1.png`'s pixels (2339 x
1654), for step 3 to draw. The outlines are traced, not drawn:
`scripts/trace_tnp_map.py` flood-fills each area from a seed point, the
map's lines (anything darker than 200) being the walls, fills the holes
its digits and icons leave, traces the outline and simplifies it to
within 1.5 pixels. It then grows each area by 9 pixels, a little more
than the thickest line, and calls two areas adjacent where the grown
shapes overlap. On map 3.3 every shared border overlaps by more than
2,000 pixels and the two point contacts, 8 with 10 and 9 with 11, by
392 and 716; 3 and 12 not at all -- the table to the pixel. The script
writes only the outlines and refuses to write when its adjacency
differs from the table, so a change to the map is a change to the table
first. The test holds the table symmetric, its own mirror under the
half turn the author gave, at 96 tokens, and each base beside one blue
and one orange territory.

**The catalog** reads the four into `Unit`, `Facility`, `Upgrade` (an
infrastructure upgrade, a unit upgrade, or a **base upgrade** -- of the
base itself, with no `facility` -- by `kind`), `Tech` and
`Area`, with `Catalog.name` the one way from a slug back to a name;
`load` refuses a slug used twice across the tables. `Rating` is the d12
(TNP 4.1): `target` is the number to reach, `shown` the board's
spelling (3+, 6+, 12, X), and `dice` the dice a force rolls -- for Poor
one for every two units, rounded down.

## The sources, and which one wins

Where the files disagree, **the more recent design wins** (the author,
2026-11-05): board v4 over rulebook v3, and the Google Doc's 2026 edit
(the 51% win, Emergency Base Defense before Tactical Command) over
both. A sentence the 2026 edit left alone is as old as the .docx, so
the edit date alone does not make it newer: the tech facility cap is
two, as the board says, not the rulebook's three. Every 2018 file was
uploaded the same day, so where the dates cannot order them the author
was asked. [../tnp-bot.md](../tnp-bot.md) lists every source and every
disagreement settled; none is reopened in the code.

## The battle

Step 2 built the battle (TNP 6) before the turn, because it holds the
riskiest rules and stands alone. It is the model's shape copied from
Codex's: `tnp/prompts.py` (`PromptKind`, `PendingPrompt` with its
options, `Action`, `pending`), `tnp/flow/result.py`,
`tnp/flow/driver.py` (`apply`, the one door), over `gamekit`'s
`SavedField`, `jsonable`, `MOVED_ON`, `STEP_OWED` and `Resolver` as
they are. `tnp/engine.py` holds the catalog and `rng`; `tnp/battle.py`
holds the state and every reading over it; `tnp/flow/battle.py` holds
the steps that change it.

**A battle is a saved state of its own.** `BattleState`, with its
`SavedField` table, is saved whole under `MatchState.battle` -- the
match's only field until step 4 added the turn around it -- so a battle
survives a restart mid-round: `tests/test_tnp_battle.py` saves one
part-way through, loads it into a fresh engine with the same `rng`
state, and plays it to the same bytes.

**It is self-contained, by snapshot.** What a battle needs from the
rest of the game is handed to `begin_battle` as it opens and kept on
the state: each seat's path home (TNP 6.6), the defending base's built
facilities and upgrades (TNP 6.9), the defender's pool and supply room
for an emergency defense (TNP 6.2), and the outside modifiers the
advanced game's cards supply (TNP 4.2, as rows of seat, unit, target type and
value). What it decides goes back the same way: `outcome` (the winner,
how, who controls the territory, whether a base fell, the survivors
with their damage, whose survivors go home), the structures after the
base card's hit, the pool after the emergency spend and the units it
produced. Nothing changes on a map or a board mid-battle that the
battle would need to read again, so a snapshot loses nothing, and the
March (step 4) is the one place the result lands. The alternative --
the battle reading and writing seat state step 4 has not designed yet --
would fix that design here without its context.

**Each choice is a prompt kind**, whose options carry every legal
answer, and the driver refuses anything else with `RuleRefusal`
(cited, "TNP 6.5"): `CHOOSE_ROLE` (both seats attacked a neutral
territory and one has the scouting advantage), `EMERGENCY_DEFENSE`,
`REPOSITION_FLANKERS`, `PLACE_FORCE`, `DECLARE_RETREAT`, `CHOOSE_TARGET` (which rolls the dice
at once, decision 8), `REPAIR`, `SPLASH` and `DESTROY`. A question with
no choice in it is not asked: an emergency defense the defender could
not pay for, a force with no die to roll at anything (a lone Poor unit,
TNP 4.3) and a target it would roll no die at, a base card's hit with
only one thing left to destroy. Every answer is one seat's -- a battle
asks one seat at a time -- so no battle action names a seat; step 4's
simultaneous phases are the first that will.

**The three joints are owed steps**: `BEGIN_ROUND` (the scouting
advantage, the unengaged forces lifted out, who places first),
`CLOSE_GROUP` (Repair asked, then the group's losses together) and
`END_ROUND` (TNP 6.10). They are where a frontend may want to redraw:
step 7 edits the battle message round by round, and names
`END_ROUND` as its batching boundary.

**The line** is a list of columns, each with at most one force a seat
in front and at most one flanking behind each front force (TNP 6.5,
the author, 2026-11-06). A force is `"<seat>:<unit>"`, since a seat's
units of one kind are one force; the base cards are the targets
`base_left` and `base_right`, standing just beyond the line's two
ends, so every force's position modifier against one is the columns
from its own to there -- at least −1, since no force can engage one
(TNP 6.9). A flanking force "is in the same column as the force it stands
behind", so adjacency is by column alone: two forces of one seat are
adjacent in the same column or neighbouring ones (TNP 6.5, 6.8).
Repair takes a Worker from a force adjacent to the hit one; Splash an
infantry unit from a force adjacent to the one hit, of the hit force's
seat, once a roll, a damaged unit first. **Every force takes −1 a
column** to whatever it attacks, a force or a base card
(`position_modifier`, the author, 2026-11-06: "any force can attack
forces in other columns with −1 penalty per column"), **and a flanker
adds +1** (`flank_modifier`): +1 at the opposing force in its own
column, none one column away, −1 two away, the same against a base card
-- one rule with a bonus on top, rather than a flanker's table of its
own.

**Placing is by turns** (TNP 6.5, the author, 2026-11-06). The
advantage's opening placements are a run (`run_left`); then a seat's
turn engages every unengaged enemy force it can, places one new force
for the other seat to engage, and ends -- `answer_place` passes the
turn on a new column while the other seat still has forces to place.
Once the other seat is all placed and engaged, the seat places the rest
of its own one after another, flanking where a force has no flanker
yet, or as new columns. `slots` is the one reading of where; the turn
is the placement's consequence, so it lives with the answer and leaves
`slots` as it was. At a round's start every unengaged force in front
is lifted to be placed again, and a flanking force behind it goes with
it; a flanker behind an engaged pair stays where it stands unless its
seat repositions it -- `REPOSITION_FLANKERS`, asked of the attacker and
then the defender, only where one has a flanker, before the placing
begins, because a flanker that is moved is placed with the others under
the same turns. Keeping is the default answer, since it is what most
players want (the author, 2026-11-06).

**A retreat with no path home is partial** (TNP 6.6, 7, the author,
2026-11-06). The air units go, and the Chopper Carriers take what the
action's `carried` names, up to `human_board.json`'s `transport`
capacity, one kind a carrier; the ground units left behind stay and
fight, and the battle goes on. The retreating units are `leaving`: they
roll no dice (`firing`), may be hit, and leave at `END_ROUND` into
`withdrawn`, which the outcome carries. Only a retreat that takes every
unit ends the battle as a defeat. A force a carry splits stays one
force, and its hits come off the units staying first: the retreating
units are hit only once every unit they were leaving behind is
destroyed (the author, 2026-11-06), so `_withdraw` takes home what is
left of the carried count. Its damaged units count among those
staying -- the one reading here that is the code's, not the author's.

**The losses come off at the group's end** (TNP 6.7): a roll adds to
the target's hits; Splash and Repair's Workers are units removed
outright; at `CLOSE_GROUP` each hit Mechanical force with Workers
beside it is asked first, then each force takes its hits one at a time
-- a damaged Tough unit removed before an undamaged one is damaged --
and then its removals. Repair is asked there, not as the hit lands,
because that is when the unit would come off.

**What the author settled on PR #708** (2026-11-06), all in
docs/tnp-rules.md and its log: flankers kept where they stand or repositioned each round; an
undefended base is offered its emergency defense before it falls; both
sides destroyed together is nobody's battle, the territory as it was;
the retreat and the placing turns above; one flanker a force, in its
force's column, +1 on top of the −1 a column; a split force's hits on those
staying first; Splash once a roll, from the side hit, a damaged unit
first.

## The turn

Step 4 built the turn (TNP 5) around step 2's battle, in the same
shapes. `tnp/components.py` holds the match: the turn and the phase,
each area (`AreaState`: its controller, its tokens left, its Stranded
tokens), each seat (`SeatState`: its faction, what is built, its pool,
its units at the base, what its Infrastructure queued, the tokens it
has harvested, and its plan), the defense spots by area and seat
(`Pile`, units with their damage), the attack piles March has not
reached, the attack being resolved, what March has revealed, and the
winner -- each class with its own `SavedField` table, held to its
fields by `tests/test_tnp_turn.py`. `tnp/turn.py` holds the readings --
what a seat's held territories join to its base, whether a pile
reaches, what a seat owns and may build, and the checks on a plan and
a trade -- and `tnp/flow/turn.py` the steps. `tnp/game.py` gained the
record, `TnpGame`; `gamesaves/tnp/` the service and `data/tnp_games.json`.

**A simultaneous phase.** Infrastructure and Deployment, and Production
and Trade's trade, ask both seats at once (decision 7): `PLAN` and
`TRADE` are prompt kinds asked of each seat that has not locked in, and
in the trade only of a seat with a mineral or a gem, since a question
with no choice is not asked. `tnp.prompts.pending_all` is the one
reading -- every prompt open, or the step the bot owes -- and `pending`
the one thing where there is one, raising `SeveralAsked` where both
seats are asked, as Codex's two-headed dragon does
([codex.md](codex.md), "Multiplayer"). An answer to a simultaneous kind
names its seat (`Action.seat`); `driver.answer` finds that seat's
prompt and refuses an action without one. Once both have locked in the
phase is the bot's to move on: `REVEAL` and `SETTLE_TRADES` are owed
steps.

**Where a locked plan is kept: on the match.** A seat's answer is its
whole plan -- a dict of what to build, which facilities and upgrades,
each attack spot's target and units, each defense's units
(`tnp/turn.py`'s docstring has the shape) -- or its whole trade, and it
lives on `SeatState.plan` with `locked`, saved with the match. `save`
keeps it, checked as it is saved so a locked plan is always one the
rules allow; `lock` locks in the plan given or the one saved; and a
locked seat is asked nothing more. So a restart mid-phase reads both
plans back -- `GameService.resume` puts the unlocked seat's prompt up
with its saved plan in its options -- which is Codex's standing tech
choice held on the match ([codex.md](codex.md)) and is why there is no
undo yet: a plan can be changed until it is locked (decision 10). A
whole plan rather than a click at a time because the model then checks
one thing, not a history of edits; step 6's panel sends the whole plan
again with every change (below, "The turn on Discord").

**Hidden until revealed.** A plan prompt's options carry the seat's
plan and its units, so it is its asked seat's alone, and
`GameResult.to_dict` writes no prompt. What is said in public is said
by the steps, and they say only what the rules reveal: a save says
nothing; a lock-in that the seat has locked in; the reveal nothing of
either seat's Infrastructure; production what each seat produced and
what it paid (the author, 2026-12-13: "the summary should say what
players produced not just how much they spent", and March before it --
the reveal's "spends" read as production before March). The payment
still comes off the pool at the reveal, since an emergency base defense
in March spends from what is left (TNP 6.2), and `SeatState.paid`
carries the sum to Production to be said there; a trade in full, its tokens and its gains being the pool's. March
reveals as it resolves: a battle reveals every unit in it (TNP 6.1), a
neutral conquest the one ground unit revealed to take the territory
(TNP 5.5), and a harvest the Workers that did it. The rest of a pile
that took a neutral territory stays face down in its spot.
`MatchState.revealed` is the public record of what March showed, which
`tnp.briefs.map_brief` builds the map from -- **one entry a pile** (a
seat's units from one spot at one area), a pile shown twice, as a
conquest's unit and then its harvesting Workers, keeping the most of
each unit ever shown rather than the two showings added (PR #712: the
map had drawn "1 Worker" and "3 Worker" as two piles); `board_brief` is the
seat's own. `tests/test_tnp_driver_full_game.py` holds that the plan
phase and its reveal name no unit.

**March, attack by attack.** `MARCH` is an owed step that resolves one
attack -- A for both seats, then B, within a spot in ascending
territory number, a base after every territory -- so step 6 can post
each as its own lines. A pile that no longer reaches its target as its
attack resolves (no path of held territories, and ground units its
Chopper Carriers cannot carry, TNP 5.3, 7) sends its ground units back
to its base unrevealed, and its air units, where it has any, attack
alone -- they must (the author, 2026-11-06). Otherwise: two seats at one area, or a held territory, or
the other seat's units already standing there, or a base, is a battle
through `begin_battle`, with each seat's attacking pile and its units
in the area's defense spot as its forces and the base's structures,
pool and supply room handed in; a neutral territory nobody contests is
always taken by revealing a ground unit -- `CONQUER` asks which only
where the pile has more than one kind -- and a territory the seat holds
is harvested. **A harvest from a territory of two kinds is the seat's
choice** (the author, 2026-11-06): `HARVEST` asks it, with the attack
still resolving, only where the Workers take less than all that is
left; otherwise the tokens are taken at once. `SETTLE_BATTLE` is the owed step that puts a battle's
`outcome` on the map: survivors, control, the Stranded tokens, the
emergency spend and the base card's destruction, the harvest, and a
fallen base's win. Battles are fought through the battle's own prompts
in the middle of the phase, so a battle in March is one seat's question
at a time.

**The Stranded tokens** (TNP 5.7) are placed where a change of control
cuts a held territory off from its seat's base with its units in it --
comparing what each seat's held territories joined before and after --
and lifted only once the territory is joined to the base again: taking
a territory beside it lifts the token where that makes the path, and
not otherwise (the author, 2026-11-06, reading TNP 5.7's "takes a
territory adjacent" as needing a path). A seat that loses a territory
loses its token there. Cleanup leaves stranded piles where they are,
their units, not being at the base, cannot be deployed, and nobody
deploys into a cut-off territory: defenders go only where the base
joins (TNP 2.5, the author, 2026-11-06).

**The winning checks.** A fallen base wins at once, in
`SETTLE_BATTLE`; 49 tokens harvested is counted at Cleanup (TNP 1.3,
5.10), after the trade. The service finishes the record in the same
save as the match that has a winner.

**What the author settled on PR #710** (2026-11-06), all in
docs/tnp-rules.md and its log: a neutral territory reached with a
ground unit is always taken, and the rest of the pile stays face down;
the seat chooses the kind its Workers harvest; a pile with no path
sends its ground units home and its air units on; air units and a
carried stack attack a base with no path; units queued at a facility
destroyed that turn are lost with their cost; **a damage token lasts
the battle alone**, so `settle_battle` puts the survivors in the spot
with none (`Pile.damaged` stays in the save format, written empty);
a base resolves last in its spot; defenders go only where the base
joins; both seats at a held territory fight with the holder's pile
beside its defenders; the Stranded token as above; and an air-only
pile at an uncontested neutral territory waits in its spot.

**The whole game through the driver.** `tests/tnp_games.py` plays a
game with simple strategies that read each prompt's options as a view
would; `tests/test_tnp_driver_full_game.py` plays Blue against Green to
a fallen base and to 51%, every position round-tripped through its save
before the next question, and checks in a fresh interpreter that no
`discord` and no `cogs` was imported.

## The pictures

Step 3 drew the map, a seat's player board and the battle by code
(decision 6), in `tnp/render.py`, the one TNP module that imports
Pillow. `scripts/render_tnp_sample.py --out <dir>` renders the opening
map, a mid-game map in March, both seats' opening boards, a mid-game
board and two battles in round 3 -- one for a territory, one for a
base -- fought through `driver.apply` with a seeded `engine.rng`.
`tests/test_tnp_render.py` checks each is a PNG of its layout's size and
nothing more: a picture is checked by looking at it
([board-image.md](board-image.md), "Look at the image").

**A brief, filtered before it is drawn.** The map and the board are
drawn from `tnp/briefs.py`'s `MapBrief` and `BoardBrief`, plain
dataclasses with no Pillow in them, so the model can build one and the
purity ratchet still holds. A brief is already what its viewer may see:
`MapBrief` carries who holds each territory, the tokens left, the
Stranded tokens and the piles March has revealed -- there is no field a
deployment could be put in before its reveal (TNP 5.3, question 12) --
and `BoardBrief` is one seat's own board, queue included, which the
frontend shows to that seat alone (TNP 5.2). The renderer decides
nothing about who sees what, so a picture cannot leak by a branch
someone forgot. The battle needs no brief: `BattleState` is public and
already one picture's worth. Step 3 built the opening briefs
(`opening_map`, `opening_board`, from TNP 3); step 4 added the readings
that build a brief from a match (`map_brief`, `board_brief`), after the
mid-game samples were staged by hand.

**The map** is `map.json`'s traced outlines filled over a dark ground,
so the gaps between them are map 3.3's own lines, thick and thin where
the original has them, rather than a stroke of one width drawn over
every border. It is drawn at twice its size and reduced, for smooth
edges. Each area's marks -- its number, a held territory's control
shield, the tokens left (a resource with none left is not drawn), a
Stranded token per seat, the revealed piles' discs -- are stacked on its
widest part, found by eroding the filled outline until the last pixels
standing (the pole of inaccessibility), so a number sits clear of its
borders whatever shape a later map gives it, and no position is kept by
hand. **The marks never cross the area's border** (the author,
2026-11-06): `_placement` measures the box the marks fill, with 8
pixels' clearance, against the filled outline, and moves them to the
nearest place it fits whole; where no place does, it tries the number
over the rest side by side, then everything in one line, then each of
those smaller, down to 65% (`MARK_SCALES`), which still keeps every
word at 16 pixels or more. Only territory 12, a sliver, ever needs it:
80% for its number and token, 65% with every mark at once.
`crossing_areas` is the same measure as a reading, and
`tests/test_tnp_render.py` holds it empty for the opening map and for
every mark on every territory at once. The Stranded token reads
"Stranded" in its seat's colour, which says whose -- a seat's name in
it made it the widest mark. A territory is tinted by who holds it, a base in its seat's
stronger tint with its shield. A revealed pile is a disc on the map --
its spot's letter, or a white shield for a defense spot, a disc so it
never reads as a control token -- and a card under the map with its
units, in the order March revealed them.

**The Command and Control CPU is a base upgrade** (the author,
2026-11-06), moved off the Technology tab onto the Humans tab's upgrade
rows: 1 material and 2 gold, of no facility, so the importer knows it
by name (`BASE_UPGRADES`) as it knows the four infrastructure upgrades.
It is placed in Infrastructure like any upgrade and needs no facility
built (`turn.structures_open`); once finished, `turn.attack_spots` gives
its seat A, B and C -- the one reading, per seat, the plan check and the
panel's options both ask. A base card's hits may destroy it like any
upgrade (TNP 6.9, the author, 2026-11-06), and since it is no
facility's it never holds a facility standing (`battle.destroyable`).

**The board is laid out for Discord** (`render_board`; the author,
2026-12-21, choosing "B, four bays" of four drafts on a canvas, and the labels from the
author's comments there). Board
v4's arrangement -- four columns, a card a unit, a footer of tables --
stays the print-and-play board, which is `tnpkit/boards.py`'s own
drawing; on Discord its words were too small and most of it was the
same every turn. So:

- **Four bays, two by two**, Barracks and Factory over Base Defenses and
  Airport, each facility in the same place all game, a solid border once
  built and a dashed one until then. A bay not built says what it costs,
  or which facility it requires first.
- **The production cap is boxes** beside the facility's name, after a
  small "prod", filled as units are placed on it.
- **A unit is a row**: how many are in production this turn, "+2" in a
  square outlined in its type's colour (infantry green, armored red, air
  blue) and empty for none, its name, its cost, and its
  three ratings as `Rating.shown` -- 3+, 6+, 12, X -- coloured by rating
  under one heading a bay, "vs." over Inf, Arm and Air. **Every unit
  shows all of it, whether or not its seat can build it** (the author,
  2026-12-21), since what an upgrade or a facility would open is what
  the plan weighs: one it cannot is named in grey, its square dashed where
  a unit it can build has a full line, and one waiting on its
  upgrade alone carries the upgrade's chip under its traits.
- **Its traits are the line under its name** (the author, 2026-12-21),
  in the rules' own names, wrapped between traits and never inside one.
  A trait every unit of a facility has is said once under the heading --
  "Every unit: Base Defense".
- **The Command and Control CPU is one pill** -- its name, what it does
  and its cost, or Under construction, or Built (the author, 2026-12-21: a cost at
  the board's far edge did not read as its own).
- **The available units are counted at the foot** (the author,
  2026-12-21): `SeatState.available`, the units at the base ready to
  deploy (TNP 2.3), in filled squares, and beside the heading how many
  the seat has wherever they are (`turn.owned`, less what is placed this
  turn). The bays counted those too until the author (2026-12-21) found
  the same number twice: a bay counts only what is in production, in an
  outlined square because it is not finished.
- **A structure bought this turn is "Under construction"** until
  Production and Trade finishes it (TNP 5.2; the author, 2026-12-21, in
  place of "Placed"), in amber.
- **Left out**, because it never changes and is said where it is
  needed: initiative and the full unit text (`/tnp unit`), the d12's
  numbers, the advanced game's limits, supply left (the panel refuses
  past it), and the conversion rates, which the trade panel words.

**The battle** is the line as columns: the attacker's row above the
middle line and the defender's below (the author, 2026-11-06), each
seat's flanking forces on the outside of its front row, the rows named
at the left. A force tile
is its unit, its count, its type's stripe, and chips for its damage
tokens, this group's hits and removals not yet taken off (TNP 6.7), the
units retreating and whether it has rolled. A base battle has its two
base cards at the line's two ends in the defender's row, attacked as
armored, with the base's structures and what the base card destroyed
under the field. The round track, the scouting advantage and the group
rolling are in the heading, and the forces not yet placed in a tray at
each seat's edge.

**Sized for Discord, and white** (the author, 2026-11-06, on the first
renders: "a lot of the writing is too small", and an off-white is made
white). Discord shows a picture at a third of its width or less until
it is opened, so no word is drawn smaller than `render.SMALLEST`
(16 pixels) on a picture 1,600 to 1,700 wide -- on the board, 2,200
wide, none smaller than `BOARD_SMALL`, 44 -- and the map's marks --
its numbers, tokens, Stranded tokens and pile discs -- are larger
still: a resource token is a 56-pixel pill, one a row, since two side by
side do not fit territories 4 and 5 at that size (the author,
2026-11-06: too small at 46 pixels, too big at 66, where it crossed
the territory lines). Every fill is white or a colour that means something: a chip is
white with an outline, a rating's cell green, amber, red or grey, a
held territory its seat's tint. No beige or cream is left.

**No unit art** (the author, 2026-11-06, answering decision 6's open
offer): the board and the battle name a unit and colour it by its type,
and the Drive's unit pictures are not imported.

**Fonts** are D12 Ball's Roboto Slab, read by absolute path from
`d12ball/fonts/` and never copied.
The print-and-play kit draws the table's pieces with the same
primitives, in `tnpkit/` ([tnp-print-kit.md](tnp-print-kit.md)). The pictures name a seat "Blue" or
"Green" and no player: a mention cannot be drawn, and the message the
picture rides on names the players.

## The lobby, the channel and the table

Step 5 of the worksheet. **`/tnp create_game` and the hub's TNP button
are one method**, `Tnp.open_lobby` (`cogs/tnp/lobby.py`): a channel
`tnp-<n>` under **TNP Games** (else a thread, below), the lobby posted in it, and the person
who asked already sat as Blue. The number is the guild's next
(`GameService.next_game_number`). The category is TNP's own, apart from
D12 Ball's PBD categories -- whose names `/debug`'s reset and the pin
rollover match -- and from the Codex bot's.

- **A channel, else a thread** (the author, 2026-11-06, answering PR #711's question:
  "should fall back on a thread"). `open_game_place` tries a channel of
  its own first; where the bot may not make one (no Manage Channels), a
  public thread named `tnp-<n>` in the channel the lobby was asked for
  in -- the hub's channel, for the hub's button -- with a week's
  auto-archive, the longest. The record says which, `TnpGame.venue`
  ("channel" or "thread"; "channel" in a save from before it). A thread
  is renamed at Start as a channel is, and **any click or `/tnp`
  command on an open game in an archived thread first takes it out of
  the archive** (`wake_thread`, from `SafeView.interaction_check` and
  the cog's own) -- one request, only while archived -- since a message
  in an archived thread cannot be edited. Codex's third place, the
  channel the command was typed in, is not offered. A place whose lobby
  cannot be posted is deleted and the next tried; where neither can be
  made, `GameService.discard_game` forgets the lobby and the asker is
  told what each needs.
- **The channel is open to the whole server** (and a thread is public),
  from the lobby to the end, as Codex's is: anyone may read it, talk in it and take the free
  seat. D12 Ball hides a started game from `@everyone`; TNP need not,
  since nothing hidden is ever in the channel (below).
- **The lobby** (`cogs/tnp_views/lobby.py`, `LobbyView`, persistent) is
  **Join as Blue**, **Join as Green**, **Leave**, **Start** and **Test
  game**, and under them **Join as Humans**, **Join as XzzzX** and **Join
  as Space Dragons** -- the first takes the first free seat, the other two
  greyed out until those factions' rules come in, so the lobby shows the
  game has three (`components.FACTIONS`, `PLAYABLE_FACTIONS`; the
  author, 2026-11-06). A seated person who presses the other seat's
  **Join as**, while it is free, moves to it rather than being refused:
  the lobby is where seats are chosen, and leaving and joining again
  is two clicks for one choice (the author, 2026-12-11). A seat already
  taken is refused, never swapped between two people. The lobby says who sits where and nothing about
  what to press. Every move
  is a service method over the record's own rule (`TnpGame.take_seat`,
  `leave`, `start`, each refusing with `RuleRefusal`), and a seat taken
  or given up edits the lobby through the click's own response, which
  spends nothing from the channel's bucket. Start is either seated
  player's or a game helper's, with no confirmation, as in D12 Ball's
  and Codex's lobbies. A **test game** (`/tnp create_game
  test_game:True`, or the lobby's **Test game** button, a seated
  player's or a helper's) lets one person sit in both seats, the
  record's rule since step 4; turned off with one person in both, they
  keep Blue and Green opens (`TnpGame.set_test_game`). **Basic game** and
  **Advanced game** are on the lobby, the one chosen in green, a seated
  player's or a helper's to change; the advanced game was greyed out
  until step 9 built its technology cards (below, "The advanced game").
- **Start** deals the opening position through `GameService.start` (one
  save), renames the channel `tnp-<n>-<blue>-vs-<green>` (each player's
  name slugged, capped at 100 characters), closes the lobby through the
  click's own response -- its buttons gone -- and posts **the table**
  under it. Three requests on the channel's bucket: the lobby's send
  when it opened, the rename, the table's send
  (`tests/test_tnp_cog_lobby.py` counts them).
- **The table** is the game's one public message: the map
  (`map_brief`, public by construction, captioned "Turn 1 · Infrastructure
  and Deployment"), and the model's lines (`tnp.formatting.table_lines`):
  the turn and the phase, and in a phase both seats answer at once,
  each seat "is planning", "has locked in", or, in the trade, "has
  nothing to trade". Who is asked is read off `pending_prompts`, the one
  reading, and nothing of a plan is read at all. **My board** and
  **Units seen** (`TableView`, persistent; below, "In the open") are its
  buttons, and the map carries each seat's open information. Since step 6 it is
  edited through `BoardRefresher`'s gate (below, "The turn on Discord").
- **The seat tokens are rendered at the door** (`cogs/tnp_helpers.py`,
  `TnpTokens`): `{seat:blue}` is "**Blue** (Alice)", the seat and its
  player's name -- never a mention, so the table pings nobody and an
  edit cannot either. A unit, a facility, an upgrade and an area are
  `tnp.tokens.plain`'s words.
- **The startup sweep** (`CoreMixin.restore_saved_views`, run by
  `cog_load`) re-arms each open lobby's `LobbyView` and each playing
  game's `TableView` by message id. A game whose match no longer loads is
  logged with its traceback and skipped, the others re-armed; a playing
  game with no table message is logged at ERROR, since somebody has to
  run **`/tnp resume`**, which runs any step the bot owes
  (`GameService.resume`) and posts a fresh table. `load_games` already
  skips a game it cannot read, and a games file that is not JSON leaves
  TNP with no games and **D12 Ball loaded and answering**
  (`tests/test_tnp_isolation.py`, decision 2). A click on any TNP view
  while the data has not loaded is told TNP is unavailable
  (`SafeView.interaction_check`).

**The hub's TNP button** is in [hub-and-lobby.md](hub-and-lobby.md): it
finds this cog by name and calls `open_lobby`, so it opens a lobby where
Codex's button can only name a command.

### In the open, units seen, and `/tnp show_game`

The author, 2026-12-18: the board "should show all the public
information about the units each player has", read as **what is public
now, with no rule changed**, and "a button to show all units seen so
far".

- **In the open** is a band on the table's map under its legend, a
  card a seat (`MapBrief.seats`, `SeatInfo`, built by `seat_infos`): its
  pool -- open information before Infrastructure (TNP 2.2), and every
  spend and trade after it is narrated; in the advanced game materials
  and gold alone, since the minerals are the hand's cards (TNP 8.1) --
  the tokens it has harvested of the 49 that win (TNP 1.3), **what it
  has built** -- its finished facilities and upgrades, open information
  since the author's answer on PR #745 (2026-12-18, TNP 2.4) -- and the
  units March has shown of it this turn (`tnp.turn.shown_this_turn`).
  Nothing of a plan, a queue, a tech facility (TNP 8.4) or the units at
  the base: those stay behind the screen (TNP 1.2, 5.3). The built list
  is the seat's `built` as it stands, so a facility Infrastructure
  placed shows only once Production and Trade has finished it, and a
  card is as tall as its wrapped rows need. `render_attack` draws the
  same brief and ignores the band.
- **Units seen** (`TableView`, anyone's, answered privately) is the
  game's record of what it has shown of each seat, unit by unit: the
  most of that unit March showed in one turn, that turn, and how many
  battles have killed (`MatchState.seen`, read by `tnp.turn.units_seen`
  with this turn's March folded in). A record of what was shown, never
  a reckoning of what a seat holds now: a player draws that conclusion.
  "The most in one turn" rather than every showing added, because the
  counters are interchangeable and the same units are shown turn after
  turn; within one March, at each area the most of a unit any pile
  there showed counts once, since an attack's survivors stay in its
  defense spot and a later battle there shows them again. Losses come
  from the battle itself (`BattleState.lost`, `outcome["lost"]`, as the
  losses come off), not from the revealed piles, so an emergency base
  defense's dead count too. The record starts with this change: a game
  already being played has seen nothing before it.
- **`/tnp show_game`**, in the game's channel, anyone's: the map, the
  table's lines and the table's two buttons, posted for everybody by
  default (the author, 2026-12-18) and ephemeral with `public` off.
  The interaction's own response, so it spends nothing from the
  channel's bucket. **A public one becomes the table** (the author,
  2026-12-21: "every time that the bot posts the map, this latest
  message should be the 'table'"); an ephemeral one, which the channel
  cannot edit, is a look at that moment.

## Hidden information on Discord

A seat's queue and deployment are its own until the phase reveals them
(TNP 5.2, 5.3). On Discord that is Codex's shape ([codex.md](codex.md),
"Hidden information on Discord"): **the public message says nothing
hidden, and what is hidden is ephemeral, to its seat's player alone.**

- **My board** answers the clicker privately, deferred first (a board
  drawn and uploaded can outlast Discord's three seconds), with **one
  ephemeral message a seat they hold** -- both, in a test game, where
  nothing is hidden from one person playing both. Each is the seat's
  player board (`render_board` over `board_brief`, captioned "Turn 1":
  the phase's name collided with the pool in the board's header), and
  the panel's words: whose board, the pool, the prompt's ask and what
  its options offer -- the units to build with their cost and the most
  of each, the facilities and upgrades, the units at the base, the
  attack spots and the territories a ground unit has a path to now. All
  of it is read off `PendingPrompt.options`; the cog computes none of
  it. A watcher is told the boards are the players'. Step 6 put the
  controls on the panel (below).
- **A board is public at one moment, Production** (TNP 5.9; the author,
  2026-12-21: "at that point the information is public. The screens go
  down again for" the next round). `production_boards` is the one
  reading of it: both seats' briefs while the match is in Trade and no
  trade is saved, `()` at any other time, so no other post can carry
  one. In the advanced game its pool is materials and gold, since the
  minerals are the hand's cards (TNP 8.1), and the board draws no tech.
- **Where it was checked**: the table's text is `table_lines`, which
  reads `locked` and the asked seats and no plan
  (`test_nothing_of_a_plan_reaches_the_channel` saves a plan and reads
  the table); the map is `map_brief`, which holds no pile March has not
  revealed; the boards are sent with `ephemeral=True` and drawn for the
  asked seat alone (`test_my_board_answers_each_player_alone_with_their_own_board`);
  and the log lines `cogs/tnp*` writes name a game and nothing of a
  seat's -- `SafeView.on_error` logs the view's class and the item's
  kind, never the item, whose label will name a seat's units. A
  refusal is shown to the clicker alone and never logged.


## The turn on Discord

Step 6 of the worksheet: two people play a turn from Infrastructure and
Deployment to Cleanup on Discord. Everything but a battle, which step 7
put on a message of its own (below, "Battles on Discord").

**A panel a seat, its controls from its prompt's options.** **My board**
answers with the seat's picture and its panel, ephemeral, and the panel's
controls are `cogs/tnp_views/panel.py`'s, one view a turn prompt kind
(`panel_view`, the one mapping). **They are buttons** (the author,
2026-11-06, replacing step 6's menus), but for the one list too long for
a row of five: an attack's target, or a defense spot's territory, a menu
that puts the territories a ground unit has a path to now first and
marks the rest "No current path". **A unit to build is one button, each
press one more** (the author, 2026-12-18: "the 'worker' button should
just add workers and there should be a clear plan button to reset"):
it reads the count planned, greys at the most its supply and facility
allow, the model refuses what the pool or the cap cannot take, and
**Clear Infrastructure** is the reset -- the −1/+1 row under a picked
unit cost a click to pick and a click to count, for the one direction
that is nearly always wanted. **A unit to deploy is the same** (the
author, 2026-12-22: "when you press a worker button, it adds 1 worker
to the space currently deployed"): a button a unit at the base, reading
how many are in the spot shown and how many are left, greyed when none
is left, and **Clear** beside them empties that one spot -- its units
back to the base, its territory kept on the panel -- where **Clear
Deployment** on the top row empties every spot. A row too long for five
buttons pages with a **▶**, the spot's **Change territory…** and
**Clear** on every page.

**The plan is two steps, each with its own picture** (the author,
2026-11-06: "a clear separation between infrastructure and
deployment"). **① Infrastructure** shows the seat's player board: a
button a unit its board builds now and its count, a button a facility or
upgrade to place, green once placed and pressed again to take back.
**② Deployment** shows **the seat's attack board** (`render_deployment`
over `deployment_brief`, that seat's alone): attack spots A and B with
their targets, defense spots 1 to 3 -- the territories defended, in
number order -- the base's, the units in each, what is still at the base
and what is queued; the pile being changed ringed. A button a pile, its
territory from the menu, a button a unit at the base with how many are
left, its count. The two steps save into one plan, so **Clear** empties
the step shown and **Lock in plan** locks the whole -- and where a step
is empty asks once more, naming what is empty, with **Back to** that step
and **Lock in anyway** (the author, 2026-11-06). A step counts as done
when it holds something, not when it was opened, so a seat that means to
build nothing pays one more click. **While a plan is asked, the
panel's words are its heading and pool alone** -- "**Turn 1**:
Infrastructure and Deployment -- your board, **Blue**." and the pool --
with the seat by its colour and no player's name, since the reader is
that player (the author, 2026-12-12): the picture shows the plan and the
buttons what may be built, placed and deployed, so the plan, the offer
and the step's hints written out again were a wall of text over them.
**The attack board is drawn for Discord, as the player board is**
(the author, 2026-12-22, draft A of three on the design canvas: "the
previous version with the longer text should be the print and play
version", and the bot's remade "to make it easier to see in discord"):
2200 wide, the player board's width, with its seat-coloured bar and
every word at least `BOARD_SMALL`; the attack spots in a row --
spot C drawn locked, "Needs Command and Control CPU", until the base
has it -- over defense spots 1 to 3 and the base's; each spot a card
with its badge as the map marks a pile (the base's the seat's shield),
its territory large, a chip for who holds an attack's target, a
stranded territory and an attack with no path now, and a line a unit
counted in a square of its type's colour; under them what is at the
base, and what is queued in dashed squares, as the player board counts
what is in production. **The guide is no longer drawn**: Discord shows
the picture at about a quarter, where the long text could not be read,
and the print-and-play deployment board (`tnpkit/boards.py`) carries
its own. **Deployment help**, a button on the Deployment step's first row,
sends it to the clicker alone and leaves the panel as it is (the
author, 2026-12-22): `tnp.formatting.deployment_guide` off the plan's
options -- its spots, defense spots, stranded territories and base-only
units -- in the author's own words, edited on the design canvas the
same day, citations kept, and `deployment_help` its message.
`DeploymentBrief.guide` still carries it for a picture that wants it. The advanced game's hand is still said
(`cards_lines`), no picture showing it. A trade's words are `tnp.formatting`'s `trade_lines`, off
its options: the saved trade and what it gains (`TradeOptions.gains`).
`PlanOptions.cost` stays on the options, which no Discord word reads
now. **Once a seat has locked in, its
panel still says what it chose** -- "You have locked in your production
and deployment choices. The game awaits the other player." and the
plan in words, from the saved plan with no prompt asked
(`plan_summary_lines`, `Tnp.locked_plan_lines`) -- under **both its
boards, its player board and its attack board** as the plan left them,
until the reveal (`Tnp.panel_files`; the author, 2026-12-22): the panel
is ephemeral, so the deployment it shows is the seat's own eyes alone,
and two pictures on one message is the one place the cramped grid is
taken, since the panel has no second message to put one on -- and **what a
facility is producing is on its units' own rows**: "+2" in the unit's
square (`render._production_square`, off `BoardBrief.queued_units`), and
"Under construction" where an upgrade is placed. Stacks of the units'
counters at the head of the bay (the author, 2026-11-26) said it until
the squares did, and were taken off as the same number twice (the
author, 2026-12-21). **Three defense spots and one card a
territory** (TNP 2.5, the author, 2026-11-06) are the model's:
`check_plan` refuses a fourth territory defended and a territory in two
spots, and `PlanOptions.cards` says where each territory's card is, so
the menus offer only the territories whose card is free. As PR #717's
print kit has it (the author, 2026-11-06), the deck also holds **a card
for the other seat's base**, so two attack spots never go at it, and
**a territory where the seat's stranded units stand keeps one of the
three spots** (`turn.stranded_areas`, `PlanOptions.stranded`): the
units are in its defense spot and cannot leave, so the spot is taken
whatever the plan says, and the panel offers one defense spot fewer.

The trade is a button a token kind and a row for each of materials and
gold; March's conquest a button a ground unit to reveal; the harvest a
row a kind and **Take**.

- **Every change is a save through the service.** A menu choice sends
  the whole plan again (`PLAN`, `save`), which the model checks as it
  saves (`check_plan`). So the draft is never the panel's: it is on the
  match from the first click, a refusal -- six units from a Barracks of
  four -- is shown at the panel's head with its section and the plan
  stays as it was saved, and **a restart keeps both plans**: **My
  board** opens a fresh panel over the plan saved on the match.
  `tests/test_tnp_cog_turn.py` restarts the cog between two plans and
  locks both in. What the panel holds itself is only what is not yet an
  answer (`PanelState`): which part is being changed, the unit a count
  is for, an attack's target before any unit is in it -- the model drops
  an attack with no units, so a target alone would be lost -- and a
  harvest's counts before **Take**.
- **A click redraws the panel in place, through the click's own
  response**, which spends nothing from the channel's bucket. **A
  plan's every change goes on its picture**: the picture is drawn again,
  deferred and edited through the click's webhook, wherever what it is
  drawn from moved -- the turn, the phase, the step, the plan saved or
  the pile being changed (`panel_picture_key`, kept as
  `PanelState.drawn`); a click that changes none of these, a unit picked,
  edits the words alone. The player board's pool is the pool less what
  the plan's Infrastructure costs, so it goes down as the plan grows,
  and the panel's words say the same, always as "Current pool" and in
  materials and gold alone, the two a plan spends (the author,
  2026-12-21: never "Pool after your plan"), both
  read off `tnp.turn.pool_after_plan`, the one reading, at the seat's
  discounted unit costs as `reveal` pays them. Nothing is paid before
  both seats lock in (TNP 5.2); a panel with no plan, or after March
  begins, says the pool as it stands. Under it is what the seat is
  producing, briefly -- "Currently producing: 2 Workers, Factory
  Upgrade" -- off `tnp.turn.in_production`, the reading the board's
  squares share, and no line where nothing is placed. **The amounts are
  emoji**, `{material:3}` and `{gold:0}` drawn by `TnpTokens` as
  `tnp_material` and `tnp_gold`: the board's own marks, drawn by
  `scripts/render_tnp_emoji.py` into `tnp/images/emoji/` and uploaded by
  hand to fool-bot's application; until then a nut and bolt and a coin
  stand in. A panel answers clicks for an hour (`PANEL_TIMEOUT`,
  Codex's), and is not persistent: after that, or a restart, **My
  board** opens a fresh one over what is saved. Nothing is lost by it.
- **Only the seat's player may click it** -- both seats', in a test game.
  A helper may not: the panel is a seat's hidden plan.

**The table is edited through the write gate** (`BoardRefresher`,
[rate-limits.md](rate-limits.md)), shared with D12 Ball and Codex: the
table message, `TableView`, and `table_lines` as the text beside the
map. A lock-in that leaves the other seat still answering edits the
table's text alone -- who has locked in, nothing of either plan -- and
posts nothing, the table saying it; the map, unchanged, is not
uploaded. No full-image link (`links` off): the map opens by a click on
it, and a link is a second request after every upload. The table's
first post is handed to the gate (`posted`), so the gate's first edit
skips what is already up.

**March, an attack a message.** The second lock-in runs the whole
turn the bot owes -- the reveal, every attack, Production, and where no
seat has a token to trade, the trades and Cleanup -- in one call, so
the service has to say where one attack spot ends and the next begins
and what the map looked like there; by the end of the call Cleanup has
taken the revealed piles off it.

- **`StepResult.part`** is the model's report of where: a March
  attack's spot, "A" or "B", on the lines that attack said, and on a
  conquest's or a harvest's answer -- and **`StepResult.area`** the
  territory or base the attack resolved at. They say where one thing
  ends and what it was about, never how lines are put together.
- **The cog's batching stops the run after each March attack**
  (`Batching.stop_after`, `cogs/tnp/core.py`'s `STOPS`), and the service
  closes a group at each stop with its part, its area and **the frontend's
  picture of the position there** (`Batching.picture`: the cog hands
  back the map's brief, public by construction), then runs on. An
  answer whose lines name a part is a group of its own, never the
  lead-in to the next part's.
- **The cog posts one message an attack** (`plan_posts`): the groups
  of one part and one area together, with **that attack's picture
  alone** (`tnp.render.render_attack`, below), **one picture a
  message** (the author, 2026-12-18: "discord doesn't do a good job of
  displaying images. so each march resolution should be posted
  separately with its own image" -- several files on one message are
  shown as a cramped grid). Until then a spot was one message carrying
  every attack's picture and both deployment boards; the price of the
  change is a send an attack and one a spot rather than one a spot,
  which the channel's bucket absorbs as a few seconds' wait on a busy
  March, never a failure. Then one message for the rest -- March's end, Production,
  the trades, Cleanup. **Where that message opens the next turn it
  carries the map** (the author, 2026-12-18: "post a map after trading
  and production and before the next round's infrastructure") **and is
  the table from then on** (`open_table`; the author, 2026-12-21): the
  lines that ended the last turn, the table's words, who is asked, the
  map and the table's buttons, in the one send. `adopt_table` moves
  `table_message_id` to it and drops the old table's pending write, so
  each turn's table stays in the channel as that turn left it, less
  whatever the gate had not yet written; its buttons still answer. The
  lines are kept on the record (`TnpGame.table_post`), because an edit
  replaces the whole text and the trades would go with it; the ask is
  shown only while that turn's plans are being made.
  The reveal's lines lead into the first spot's. A message ends on what
  is asked now: a seat's March question with its ask, or both seats'
  plans or trades, and "Open **My board** to take your turn", with
  **My board** under that message itself (`MyBoardView`; the author,
  2026-12-21) rather than a link to the table. The button is the
  table's by its custom id and opens the seat's panel as it is when
  pressed, so an older message's never goes stale; the startup sweep
  arms it by custom id alone, for every message that carries it.
  **Whoever is asked is pinged there** (the author, 2026-11-06, on
  PR #712): their mention on that last message, each person once, with
  `allowed_mentions` naming them alone; nothing else TNP posts pings
  anyone, the table and the seat tokens included. A battle's question
  is answered on the battle's own message, and the ping goes there
  (below, "Battles on Discord").
- **An attack is pictured on its spot's message, not on the table.**
  The worksheet asked for the table's map redrawn once a slot through
  the gate; but the gate coalesces writes inside its window and a
  trailing write draws the position as it is when it runs, so the
  per-spot maps of one call would never be on the table -- and by then
  Cleanup has cleared what March revealed. On its own message each
  attack's picture stays in the channel's history, uploaded with the
  send the lines cost anyway (a message carries up to ten files); the
  table goes to the position at the end of the call, through the gate,
  once.
- **An attack's picture is the map around its territory, with the
  piles revealed there as their units** (the author, 2026-11-06, on
  PR #712: "show the piles of units", "only part of the map, the
  target territory with a bit of its surrounding"). `render_attack`
  draws the whole map's brief -- so it holds nothing the map does not
  -- over a square around the territory: the territory whole, ringed in
  red, a colour no token, seat or unit type is drawn in (the author,
  2026-11-06: "a color other than gold"), with 60 map pixels round it
  -- the edges of its neighbours -- at least 480 a side, slid to stay
  inside the map, and drawn on a side of 900 pixels, at most two and a
  half times as near as the whole map ("zoom in more on the
  territory"). A neighbour's marks are drawn only where they fit inside
  the window whole: half a token at the edge says nothing. The map is
  on the left ("move it to the left") and the piles in a column on its
  right: each pile revealed at that area -- an attack's, or in a battle
  the defense's too -- is its seat's name and spot and a tile a unit,
  two a row, large enough to read where Discord shows the picture
  small: the count, the name, the unit type's stripe. `scripts/render_tnp_sample.py`
  draws two (`attack-A-2.png`, one pile; `attack-B-9.png`, a defense
  and an attack).
- **Both deployment boards go on a message of their own after each
  spot's attacks** ("Both deployment boards in attack A."; the author,
  2026-11-06: "a public view of the board during the march phase to see
  how many piles are there"): `render_spots` over `spots_brief`, kept
  where the run stopped (`Picture.spots`) as the spot left it. Where
  March stops on a question inside a spot, the question and its ping
  stay on the attack's message, and the boards follow it unpinging. Each seat's spots in its
  own attack board's two rows and cards (draft A, 2026-12-22), under a
  bar of ink: a pile face down in its seat's colour, with nothing of what is
  in it or where its card sends it; a pile March has shown, with its
  territory and what was revealed; an empty spot dashed. An attack
  spot's pile that resolved unrevealed has left its spot -- home, or
  into the territory's defense spot, where it shows as a face-down pile
  (TNP 5.3, 5.5) -- which is where the physical pile would be. A
  stranded territory's spot (`STRANDED`) is in its seat's colour with
  the territory named, as its Stranded token on the map already says,
  and nothing of the units. The
  public boards are drawn in March alone; before it nothing of a
  deployment is public, not even which spots are filled.
- **Both seats' player boards go up after Production**, a message each
  ("Blue's base after Production."; the author, 2026-12-21), one
  picture a message like March's. The run stops at `PRODUCE` (`STOPS`)
  and the briefs are kept there (`Picture.boards`), because where no
  seat has a token to trade the same call goes on through Cleanup into
  the next turn. They follow the message with March's end and
  Production, which keeps the ask and its ping, and come before the
  post that opens the next turn. **Available units** there are the ones
  at the base (TNP 2.3): units still in a spot come home at Cleanup, and
  the heading counts them ("9 of the 13 you have"). The bays' squares are
  empty, since the queues are finished.
- **A battle met in March** posts its opening lines on its spot's
  message, and the battle its own message after it (below).

**The requests a whole turn spends** from the channel's bucket,
measured by `test_a_whole_turn_from_infrastructure_to_cleanup` over
`tests/codex_cog_fakes.py`'s channel, from the first plan click to turn
2, for a turn with two neutral conquests -- one asking which unit is
revealed -- a harvest each and both seats trading: **fifteen**, eleven
sends and four table edits. Blue's lock-in: one edit (the text). Green's:
the reveal and area 14's attack, with its picture, a send, the
deployment boards a send, and the table, an edit. Blue's conquest: area
14's rest, area 15's and area 13's, each a send with its picture, the
deployment boards after A and after B a send each, March's end and
Production a send, each seat's board a send, and the table an edit. Blue's
trade: one edit. Green's: the trades, Cleanup and turn 2 a send, which is
the new table. Every plan click, every panel and every **My board**
is an interaction's own route and spends none of it. With the gate's
real six-second window, edits inside one window collapse into one
trailing write, so the count is at most this.

**Hidden information, where it was checked.** The panels are ephemeral
and their words are the seat's own options; the table's text is
`table_lines`, read before and after each lock-in; what is posted is the
model's narration, which says only what the rules reveal (above, "The
turn"); and the attacks' pictures are drawn from `map_brief`.
`test_a_whole_turn_from_infrastructure_to_cleanup` holds that no unit
and no target of either plan is in anything the channel was sent or
edited to before the reveal, and `test_a_lone_lock_in_edits_the_table_and_posts_nothing`
that a lock-in says only that. The cog's log lines name a game and
nothing of a seat's; a refusal is shown to the clicker alone.


## Battles on Discord

Step 7 of the worksheet: two people fight a battle round by round on
Discord, and March goes on from where it stopped once it is over.

**A battle has its own message** (`cogs/tnp/battles.py`): the battle's
picture (`render_battle`, step 3's), its heading -- where, which round
of the six, who attacks whom (`tnp.formatting.battle_heading`) -- what
its round has said so far, and the question it is asking, with the
controls under it. It is posted after the attack spot's message that
opened the battle, and pings whoever is asked.

- **The question is public; the controls are the asked seat's.** A
  battle reveals every unit in it (TNP 6.1), so nothing on the message
  is hidden, and a step-6 panel's ephemeral answer would have had the
  two players opening **My board** for every placing turn and every
  initiative group. Only the asked seat's player may click -- both
  seats', in a test game -- and anyone else is told whose question it
  is, privately. A seat's panel asked a battle's question points at the
  battle message.
- **One view a battle prompt kind** (`cogs/tnp_views/battle.py`,
  `battle_view` the one mapping), each built from the prompt's options
  and nothing else: **Attack**/**Defend** for the scouting advantage's
  side; the emergency defense's unit counts and, as a second part since
  the menus outnumber a message's rows, its trades; the flankers to
  reposition, or **Keep them where they stand**; the force to place and
  then where -- each slot in the model's words (`slot_text`): engage a
  force, a new column at a gap, flank behind one's own; **Fight on** or
  **Retreat**, with how many of each unit the Chopper Carriers carry
  where there is no path home; the force to roll and then its target;
  the Workers given to repair; the force to splash; what a base card's
  hits destroy.
- **Choosing a target rolls in the same click** (decision 8), and the
  target menu says what a roll will need before it is made: each
  target's dice and what a die must show, its description the rating
  against the target's type and every modifier by its reason
  (`target_text`, `target_reason`).
- **Every roll is shown whole.** A roll's line is the model's: the dice,
  and in brackets the rating against the target's type with its number,
  each modifier by its reason -- "−1, a column across", "+1 flanking",
  "+2 from the cards" -- and what each die needed: "Blue's 3 Mercenary
  fire at Green's 2 Mercenary: rolled 7, 2, 11 (Fair against infantry,
  6+; −1, a column across: each die hits on 7+) — 2 hits." The parts are
  one reading, `tnp.battle.modifier_parts`, which `modifier` adds up, so
  the number rolled at and the reasons given cannot disagree; what a die
  must show is `tnp.battle.needs` -- the rating's number less the
  modifier, never below 2 (a 1 misses) nor above 12 (a 12 hits). `Roll`
  and `TargetOption` carry the rating, the parts and that number.
- **A round with nothing to place asks nothing.** From round 2 an
  engaged pair stays where it stands (TNP 6.5), so where every force is
  engaged the round opens on its retreats; that was the model's already
  (`_settle`), and `test_a_battle_round_by_round_and_the_requests_each_spends`
  holds it on Discord.

**A click redraws the battle message through the click's own
response, never the channel.** The worksheet asked for the message
edited round by round through the gate. But every change to a battle is
an answer to a click on that very message, and an edit through the
click's own interaction -- deferred, then `edit_original_response`, the
webhook route -- spends nothing from the channel's bucket
([rate-limits.md](rate-limits.md)). So the message is redrawn after
every click, the picture uploaded again only where the battle moved,
and the gate is not needed for it: the channel route is taken only for
a battle a `/tnp resume` moves on, which is rare. A choice that is not
yet an answer -- the force a slot menu is for, a carried count -- is a
redraw through `response.edit_message`, the same free route.

**A round's record is posted once, as it ends.** The run stops at
`END_ROUND` (`STOPS`), and the cog keeps the battle as the round left it
-- a copy, its round track put back on the round that ended, since
`end_round` has already moved it up -- beside the map (`Picture`). The
record is the round's heading, every line the round said, every roll
whole, and that picture: one send, the round's one request on the
channel's bucket. The battle's outcome on the map (`SETTLE_BATTLE`, its
own group, `OWN_MESSAGE`) joins its last round's record rather than
leading into the next attack's, and the battle message is then redrawn
as the battle ended, its controls gone. Then March goes on as step 6
posts it. A round's record pings whoever the next round asks first, on
the battle message's link.

**Whoever a question passes to is pinged, every time** (the author,
2026-11-06, on PR #713: "ping each time"). Inside a round the asked
seat changes as the placing turns and the initiative groups go back and
forth; an edit cannot ping, so a click that hands the question to the
other player sends one short message -- their mention, the ask, the
battle message's link -- pinging them alone (`ping_the_asked`). Not
where a post of the same click already pings them (a round's record, a
new battle), and never in a test game, where one person holds both
seats (`handed_over` compares people, not seats). It costs a request a
hand-over, made by a person's click, so never more than one at a time.

**A question with one answer is answered for its seat, and reported**
(the author, 2026-11-06, on PR #713). A placing with one force left and
one place for it, and a target where the seat has one force to roll and
it one target, are made by the model as the battle settles
(`tnp.flow.battle._only_answer`, from `_settle`), the line saying so:
"Green's 2 Mercenary take their place in the line, the only place they
could go."; "Blue's 3 Mercenary, the only force to roll, at its only
target, fire at ...". A question with a "no" in it -- a retreat, a
repair, a splash, keeping the flankers -- always has a choice, and is
asked. It is the engine's setting, `answers_the_only_choice`, on by
default; step 2's battle tests, which walk each placing and roll by
hand with their scripted dice, turn it off (`tests/tnp_battles.stage`),
and `OnlyChoiceTests` turns it on.

**What the round has said so far is the record's**
(`TnpGame.battle_post`: the battle message's id, which battle -- the
turn, the attack spot and the area, `battle_key` -- and the round's
lines, tokens unrendered). Each click's result carries its own lines
only, and the message shows the whole round, so they are kept; on the
record, as the table's message id is, so a restart loses none of it.
`None` between battles.

**Persistent, and right after a restart.** Every control's `custom_id`
is fixed by the game and the control (`tnp:battle:<game>:<part>`), and
the startup sweep re-arms the battle message's view by its id
(`restore_battle_view`), built from the question as it stands. Every
menu's value is a whole answer -- a force and its slot, a force and its
target, a count and whose -- so a menu on a message drawn before the
restart answers what it shows. A button that would send what the view
held (a retreat's carried counts, a repair's Workers, an emergency
defense) shows the question afresh instead, once, saying so
(`restored`). **`/tnp resume`** posts the battle again on a fresh
message, with the round's lines, before the fresh table.

**The table is left alone while only the battle moves**: its map
cannot change until the battle's outcome is put on it, so a click inside
a battle refreshes nothing; the outcome, March's next attack and
Production do, through the gate, as in step 6.

**The requests a battle spends** from the channel's bucket, measured by
`test_a_battle_round_by_round_and_the_requests_each_spends` over
`tests/codex_cog_fakes.py`'s channel, for a six-round battle of three
Mercenaries against two that nobody hits: **one a round** -- the
round's record -- for rounds 1 to 5, since every placing and roll there
has one answer and only Blue is asked, and **three** for round 6, whose
end is also the battle's: its record with the outcome, March's end and
Production as one send, and the table's edit. Opening the battle costs
the spot's message and the battle message, two sends, beside the
lock-in's table edit. With two kinds of unit a side
(`test_a_question_passed_to_the_other_player_pings_them`) the question
changes hands three or four times a round, and each hand-over is a
ping: four or five requests a round, one or two a click and never more
than three, each after somebody's click. Every click on the battle
message is itself the interaction's own route. A round's record
longer than a message is split, a send a part, which a round of many
forces can reach; it is still one round's few, against the five-in-five
window, made minutes apart.

**Hidden information.** The battle message and the records say what the
battle has revealed and nothing else: the heading, the battle's own
lines and its picture, all from `BattleState`, which is public (TNP 6.1).
Nothing of either seat's plan beyond the battle's own units is read.


## The end of a game

Step 8 of the worksheet, Codex's shape ([codex.md](codex.md), "The end
of a game"): a game is won, ends, offers a rematch and is archived.

- **A game is won one of three ways**: a fallen base (TNP 1.3, in
  `settle_battle`), 51% of the planet's tokens harvested (counted at
  Cleanup), or a concession -- `tnp.flow.turn.concede`, the other seat
  winning, `MatchState.won_by` `"concession"` beside `"base"` and
  `"harvest"`. A concession is a door of the service's own
  (`GameService.concede`), not a prompt kind: it answers no question and
  is open to either seat at any moment. It drops a battle being fought
  or an attack being resolved where it stands -- the game is over, so
  nothing of it is put on the map -- and is refused once the game is
  over. No new `MatchState` field: who conceded is the loser, and
  `won_by` says how.
- **The win is announced once**, in the lines that won it ("Blue wins
  the game: Green base has fallen.", "Blue concedes. Green wins the
  game."), posted as any turn's lines are. **The table becomes the final
  message**: the final map, the model's line saying who won and how
  (`table_lines`, `WON_HOW`: "Blue has won: the other seat's base has
  fallen."), and **Rematch** in place of **My board** (`Tnp.table_view`,
  the gate's `keep_view` too). That edit is made outside the gate
  (`stand_table`), once the gate's pending write is dropped
  (`BoardRefresher.forget`): the gate's text-only edit keeps whatever
  view it finds, and a trailing write would put **My board** back. A
  battle being fought when the game ends -- a concession mid-battle --
  has its message closed, its controls taken off. The record follows
  the match in the same save, as since step 4.
- **The channel is moved to TNP Archive** (`archive_channel`), its name
  and permissions left as they are; a game's thread is archived
  instead. The move is the channel's own route, not the messages' edit
  bucket, so a concession's end spends two from the bucket -- the line
  and the table's edit (`test_a_concession_ends_the_game_with_rematch_on_the_table`).
- **`/tnp concede`** is the clicker's own seat, behind a second click:
  it answers privately with **Concede as Blue** (and **as Green**, in a
  test game) and **Cancel** (`ConcedeConfirmView`). Nobody concedes for
  anybody else, a helper included. A command only: no Concede button sits
  beside the controls, where a slip could press it.
- **`/tnp abandon`** is either player's own game, or any game for a
  helper (Manage Channels); a watcher is refused privately. The game, or
  the lobby open in the channel, ends with no winner
  (`GameService.abandon`): the table stands without its button (the
  lobby without its own), a battle's message without its controls, one
  public line says who abandoned it, and the channel is archived. An
  abandoned game offers no rematch. No second click: a command typed in
  the game's channel, as Codex's.
- **Rematch** is either player's or a helper's, as the lobby's **Start**:
  `GameService.rematch` over `TnpGame.rematch` -- a new lobby with the
  same seats (the one person of a test game), in the same place, the
  basic game, started from its lobby's **Start** as any game is. The
  finished record remembers it (`rematch_game_id`; the lobby its
  `rematch_of`), so a second press finds the lobby rather than opening
  another. **Rematch** comes off the table in the click's own response,
  the channel moves back under TNP Games (a thread out of the archive
  first, since a message in an archived thread cannot be edited), and
  the lobby is posted there. Refused for a game that is not finished.
- **The startup sweep** re-arms **Rematch** on a finished game's table
  until a rematch is opened from it; an abandoned game's messages stand
  as they are.

### The golden

`tests/test_tnp_golden.py` is TNP's safety net, Codex's
`test_codex_golden.py` copied: **a seeded whole basic game through
TNP's `GameService`** -- `create_game`, the two seats, `start`,
`apply_action` for every answer and `resume` for every step the bot
owes, with the default `Batching()` -- every `GameResult` written down
(its groups with their steps and parts, what was carried, the questions
open and their asks) and the final save beside it, in
`tests/golden/tnp_service_transcript.txt` and
`tnp_service_final_match.json`, byte for byte.

- **The game is `test_tnp_driver_full_game`'s base game**: its seed
  (`SEED = 20261106`), Blue's Raider against Green's Turtle
  (`tests/tnp_games.py`, which reads the prompts' options and nothing
  else). On it Blue's Mercenaries take Green's base on turn 6, 29
  answers in.
- **It pins the model's voice with its tokens intact**, before any
  frontend draws one: a faithful change to rendering leaves it alone, a
  change to the model's wording or to what the game does re-records it
  -- `FOOLBOT_UPDATE_GOLDEN=1` -- and the pull request that re-records
  it says so and shows the diff.
- **Nothing hidden is written into it**: no prompt's options (a plan
  prompt carries its seat's saved plan), and the test's own action lines
  leave out a plan's and a trade's contents (`test_no_plan_or_trade_is_written`).
- What it does not cover: a concession, an abandon or a rematch
  (`tests/test_tnp_cog_ending.py`), a win at 51% (the full-game test's
  harvest game), and anything the cog renders.



## The advanced game

Step 9 of the worksheet (TNP 8): the technology cards, chosen in the
lobby. The basic game is unchanged by it, byte for byte: the golden's
transcript did not move, and its final save gained only the new fields,
empty (`hand`, `tech`, `attached`, `queued_techs` on a seat; `decks`,
`discards` on the match), re-recorded with `FOOLBOT_UPDATE_GOLDEN=1`.

**The cards are data, and what they do is a table** (`tnp/effects.py`,
Codex's `codex/effects.py` copied): `EFFECTS`, one `Effect` a card --
which units, a modifier and against what, initiative, traits gained,
units a hit kills, cloaking, scouting, rerolls, salvage, an attack spot,
trade rates, the harvest, discounts, production gold, carrier capacity
-- and `UNIMPLEMENTED`, the cards whose text leaves a question the
author has not answered, each with its question. **A card in
`UNIMPLEMENTED` is still the mineral it is**: drawn, held and traded
(TNP 8.1), never put into play, the refusal saying why (`check_plan`,
`tactic_cards`). `tests/test_tnp_effects.py` holds the two tables to
the catalog exactly, every modifier to the d12 column of the rules'
table 8.5 read from the rules file itself, and a test to every card in
`EFFECTS` (`CARD_TESTS`).

**The decks, the hand and the card as the mineral.** `opening` shuffles
each deck from `engine.rng` -- each card as many times as its count --
and `TnpGame.start` hands it the engine's rng. The decks hold 36, 44
and 22 cards against the map's 40, 40 and 16 tokens: the blue minerals'
deck lost the Command and Control CPU's five when it became a base
upgrade. **A deck that runs out has its discard pile shuffled back in**
from `engine.rng` (`draw`), a code reading asked in the PR; with
nothing to shuffle back, the token goes into the pool instead. A harvest
takes the tokens off the map -- they count toward the 51% as ever --
and draws a card for each into the hand (`SeatState.hand`, by slug), the
lines saying the kind and never the card. **A trade names cards** in
the advanced game (`normal_trade(advanced=True)`), each at its deck's
rate, and traded cards go to their deck's discard pile; the emergency
defense's trade does the same with the defender's hand snapshot on the
battle (`emergency["hand"]`, `["spent"]`, written back by
`settle_battle`).

**Cards into play are a plan's part** (`"techs"`: `attach`, `build`,
`discard`), checked with the rest of the plan and finished at
Production with everything placed in Infrastructure (TNP 5.2): they
leave the hand at the reveal, paid for with the rest (a tech facility's
printed materials), sit in `queued_techs`, and go into play at
`produce` (`_techs_into_play`). A building tech goes on a production
facility finished in an earlier turn with none attached; a tech
facility within two in play, counting those the plan discards. **A
building tech's "attached units" are every unit its facility builds** --
the Human units of a kind are identical tokens, so nothing could tell
which tank a facility made; a code reading, asked in the PR. **On
Discord they are the plan panel's third step, ③ Techs**, shown in the
advanced game alone, over the player board: a button for each building
tech on each facility it may go on, each tech facility in the hand, and
each one in play to discard. Each button toggles, as a facility does in
Infrastructure. Lock in never warns that this step is empty: most turns
put no card into play.

**A battle is handed the cards' effects as it opens**, as step 2
designed it: `battle_effects` turns both seats' cards in play into the
modifier rows (`BattleState.modifiers`, each naming its card) and the
`BattleState.effects` record, a new saved field the battle's readings
consult -- `initiative`, `has_trait`, `hit_kills`, `cloaked`, the
scouting totals, `capacity` for the carriers, `rerolls_left`. A roll's
reasons name each card ("+3 Grenades") as a part `"outside:<card>"`.
Jet Engines' Mechanical is added before Radars reads which units are
Mechanical, so a jeep with both is both.

**Tactical Command is both seats at once, in secret** (TNP 6.3): a new
phase, `TACTICS`, after the emergency defense and before round 1, only
where a seat holds a tactic card it may play; `TACTIC` joins
`SIMULTANEOUS`, so a battle can now ask both seats at once, and
`tnp.flow.battle._waiting` reads `pending_all` as the turn's does. A
choice says only that the seat has chosen; the second reveals both,
each card leaving its hand for the discard pile, and adds its effect --
or says it does nothing where its units are not in the battle on its
side (TNP 8.2). **On Discord the choice is on the seat's own panel**,
not the public battle message: the battle message says who is choosing
and carries **My tactic card**, which opens the clicker's panel
(`TacticalCommandView`, `TacticPanelView`), so nothing of a card is in
the channel until both have chosen
(`test_tactical_command_is_chosen_in_secret_and_revealed_together`).
A panel's answer edits the battle message through the channel, one
request a choice.

**Rerolls are a question owed after a roll** (`REROLL`, Ammo Depos):
where a roll missed and its seat has rerolls left, its hits wait while
the seat rolls some of the missed dice again or keeps the roll; then
they land (`_land`: the target's hits, Splash, the base card). Asked on
the battle message, as a public roll is.

**The base card destroys a tech** (TNP 6.9): a tech facility, or a
building tech named `"<card>:<facility>"` -- `{thing:lasers:factory}`,
"Lasers on the Factory" -- and a facility only once nothing is attached
to it, as an upgrade goes before its facility; a code reading, asked.

**Salvage** counts every Mechanical unit destroyed in the battle,
whoever's -- the cards say "a mechanical unit" -- each card to its most
a battle or a round, and the materials reach the pool in
`settle_battle`, after a base's emergency pool is written back
(`outcome["gains"]`).

**`/tnp card`** answers a card in words (`tnp.formatting.card_lines`):
its kind, deck and count, a tech facility's cost, its text, its d12
value where it changes a roll, and the question where it waits on one.
