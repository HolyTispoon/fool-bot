"""
The New Project's pictures, drawn by code (docs/tnp-bot.md, decision 6)
-- **the one TNP module that imports Pillow** (`tests/test_tnp_purity.py`):

- `render_map`: map 3.3 from `map.json`'s traced outlines, each area
  tinted by who holds it, its number, the resource tokens left, the
  Stranded tokens, the two bases, and the piles March has revealed.
- `render_board`: a seat's player board from `human_board.json` and
  `humans.json`, laid out for Discord: a bay for each of the four
  facilities, its cap, what is built and what is placed, the upgrades,
  every unit's count, cost, traits and ratings as d12 numbers, and the
  units available to deploy. The board to print is `tnpkit/boards.py`'s.
- `render_battle`: a battle (`tnp.battle.BattleState`) as its line --
  the attacker above, the defender below, each force's unit, count and
  damage, the flanking forces on the outside, the round track and, for
  a base, the base cards.

Each draws what it is handed and decides nothing: a number, a rating's
d12 value or a limit is read from the catalog or the state, never
worked out here. The map and the board are drawn from a brief
(`tnp.briefs`) already filtered for whoever sees it, so nothing hidden
can reach a picture by accident; the battle is public.

**Sizes are for Discord**, which shows a picture a third of its width
or less until it is opened: no word is drawn smaller than `SMALLEST`
pixels, and every fill is white or a colour that says something --
never an off-white (the author, 2026-11-06).

Every call returns PNG bytes. The cog calls them through
`asyncio.to_thread`, since Pillow is CPU-bound and blocks the heartbeat.
Nothing here is tested for how it looks: render it with
`scripts/render_tnp_sample.py` and look (docs/design/board-image.md,
"Look at the image").
"""

from __future__ import annotations

import io
from functools import lru_cache
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from tnp import battle as lines
from tnp.battle import BASE_LEFT, BASE_RIGHT, ROUNDS, SEATS, BattleState
from tnp.briefs import (
    DEFENSE, EMPTY, FACE_DOWN, POOL, RESOURCES, SHOWN, STRANDED, BoardBrief, DeploySpot, DeploymentBrief,
    MapBrief, Pile, SeatInfo, SpotsBrief,
)
from tnp.components import HARVEST_TO_WIN
from tnp.catalog import Area, Catalog, Rating, Unit, UnitType
from tnp.formatting import trait_text
from tnp import tokens as marks

#: D12 Ball's bundled fonts, read by absolute path and never copied
#: (CLAUDE.md, "Rendering").
FONT_DIR = Path(__file__).resolve().parent.parent / "d12ball" / "fonts"
BOLD = FONT_DIR / "RobotoSlab-Bold.ttf"
REGULAR = FONT_DIR / "RobotoSlab-Regular.ttf"

#: The smallest word any picture draws, in its own pixels.
SMALLEST = 16

# -- The palette -------------------------------------------------------------

INK = (42, 44, 48)
SOFT_INK = (69, 71, 77)
MUTED = (91, 93, 99)
WHITE = (255, 255, 255)
#: A chip's or a box's outline, on white.
RULE = (196, 199, 205)
#: A round already played, and a unit's veil.
SPENT = (214, 216, 221)
HIT = (176, 42, 30)
DAMAGE_FILL = (246, 205, 195)

#: Each seat's colour, its tint for a territory it holds, its base's
#: fill and the ink of a word in it -- the canvas's blue and green.
SEAT_COLOURS = {
    "blue": {"strong": (47, 95, 158), "held": (205, 220, 242), "base": (176, 198, 232), "ink": (31, 66, 112)},
    "green": {"strong": (47, 122, 69), "held": (202, 230, 207), "base": (168, 212, 178), "ink": (31, 90, 49)},
}

RESOURCE_COLOURS = {
    "blue_minerals": ((30, 127, 200), (21, 90, 142)),
    "orange_minerals": ((217, 122, 6), (143, 79, 0)),
    "gems": ((142, 68, 192), (95, 40, 133)),
}

MATERIAL = (154, 161, 169)
GOLD = (224, 177, 58)

#: A unit type's border and ink, as board v4 colours its cards.
TYPE_COLOURS = {
    UnitType.INFANTRY: ((47, 138, 74), (36, 107, 57)),
    UnitType.ARMORED: ((184, 64, 47), (147, 48, 31)),
    UnitType.AIR: ((47, 116, 184), (34, 89, 143)),
}
TYPE_WORDS = {UnitType.INFANTRY: "Infantry", UnitType.ARMORED: "Armored", UnitType.AIR: "Air"}
TYPE_SHORT = {UnitType.INFANTRY: "Inf", UnitType.ARMORED: "Arm", UnitType.AIR: "Air"}

#: A rating's cell: green for Strong, amber for Fair, red for Weak and
#: grey for Poor, each strong enough to read as a colour.
RATING_FILLS = {
    Rating.STRONG: (196, 228, 196),
    Rating.FAIR: (250, 225, 160),
    Rating.WEAK: (246, 200, 190),
    Rating.POOR: (212, 214, 220),
}

# -- Shapes, in a 20-unit box (the canvas's icons) ----------------------------

CRYSTAL = ((10, 1.5), (15.5, 7), (13, 18.5), (7, 18.5), (4.5, 7))
GEM = ((6.5, 1.5), (13.5, 1.5), (18.5, 6.5), (18.5, 13.5), (13.5, 18.5), (6.5, 18.5), (1.5, 13.5), (1.5, 6.5))
HEXAGON = ((10, 1.5), (17.5, 5.75), (17.5, 14.25), (10, 18.5), (2.5, 14.25), (2.5, 5.75))
#: The control token's shield, in a 24 x 28 box.
SHIELD = ((12, 1), (22.5, 4.5), (22.5, 13), (20.5, 19), (16.5, 23.5), (12, 27), (7.5, 23.5), (3.5, 19), (1.5, 13), (1.5, 4.5))


def font(size: float, bold: bool = True) -> ImageFont.FreeTypeFont:
    return _face(round(size), bold)


@lru_cache(maxsize=None)
def _face(size: int, bold: bool) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(BOLD if bold else REGULAR), size)


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _seat_word(seat: Optional[str]) -> str:
    return (seat or "").title()


def _shape(draw: ImageDraw.ImageDraw, points, at: tuple[float, float], size: float,
           fill, box: float = 20, outline=None, width: int = 0) -> None:
    x, y = at
    scale = size / box
    draw.polygon([(x + px * scale, y + py * scale) for px, py in points],
                 fill=fill, outline=outline, width=width)


def _icon(draw: ImageDraw.ImageDraw, kind: str, at: tuple[float, float], size: float) -> None:
    """A resource's or a currency's mark, its top left at `at`."""
    if kind in ("blue_minerals", "orange_minerals"):
        _shape(draw, CRYSTAL, at, size, RESOURCE_COLOURS[kind][0])
    elif kind == "gems":
        _shape(draw, GEM, at, size, RESOURCE_COLOURS[kind][0])
    elif kind == "materials":
        _shape(draw, HEXAGON, at, size, MATERIAL)
    elif kind == "gold":
        x, y = at
        draw.ellipse((x + size * 0.075, y + size * 0.075, x + size * 0.925, y + size * 0.925), fill=GOLD)


def _shield(draw: ImageDraw.ImageDraw, seat: str, at: tuple[float, float], height: float) -> None:
    colours = SEAT_COLOURS[seat]
    width = height * 24 / 28
    _shape(draw, SHIELD, at, width, colours["strong"], box=24, outline=WHITE, width=max(1, round(height / 18)))
    inner = ((12, 4.5), (12, 24), (7.4, 21.6), (5, 13), (5, 7))
    _shape(draw, inner, at, width, tuple(min(255, c + 70) for c in colours["strong"]), box=24)


def _wrap(text: str, face: ImageFont.FreeTypeFont, width: float) -> list[str]:
    words, rows, row = text.split(), [], ""
    for word in words:
        trial = f"{row} {word}".strip()
        if row and face.getlength(trial) > width:
            rows.append(row)
            row = word
        else:
            row = trial
    if row:
        rows.append(row)
    return rows or [""]


def _fit(text: str, face: ImageFont.FreeTypeFont, width: float) -> str:
    """`text`, cut with an ellipsis to fit `width`."""
    if face.getlength(text) <= width:
        return text
    while text and face.getlength(text + "…") > width:
        text = text[:-1]
    return text.rstrip() + "…"


def _pill(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, face, *, fill, ink,
          height: float, outline=None, icon: Optional[str] = None, pad: Optional[float] = None,
          border: int = 2) -> float:
    """A rounded label, its left edge at `x` and top at `y`; its width."""
    pad = height * 0.4 if pad is None else pad
    icon_size = height * 0.66 if icon else 0
    gap = height * 0.18 if icon else 0
    width = pad * 2 + icon_size + gap + face.getlength(text)
    draw.rounded_rectangle((x, y, x + width, y + height), radius=height / 2, fill=fill,
                           outline=outline, width=max(1, round(border)) if outline else 0)
    cursor = x + pad
    if icon:
        _icon(draw, icon, (cursor, y + (height - icon_size) / 2), icon_size)
        cursor += icon_size + gap
    draw.text((cursor, y + height / 2), text, font=face, fill=ink, anchor="lm")
    return width


def _pill_width(text: str, face, height: float, icon: bool = False, pad: Optional[float] = None) -> float:
    pad = height * 0.4 if pad is None else pad
    return pad * 2 + (height * 0.84 if icon else 0) + face.getlength(text)


def _chip(draw, x, y, text, face, height, *, icon=None, pad=None) -> float:
    """A plain chip: white, outlined, so nothing on a picture is an
    off-white fill."""
    return _pill(draw, x, y, text, face, fill=WHITE, ink=INK, height=height, outline=RULE,
                 icon=icon, pad=pad)


# ============================================================================
# The map
# ============================================================================

#: The map is drawn this many output pixels to one of map3.3-1.png's.
MAP_SCALE = 0.72
#: Drawn this many times larger, then reduced, so the traced outlines'
#: edges are smooth.
SUPERSAMPLE = 2
MAP_MARGIN = 40
MAP_HEADER = 116
MAP_LEGEND = 76
PILE_CARD_H = 112
PILE_PITCH = 128
PILE_HEADING = 56
#: The band of each seat's open information under the map's legend: a
#: card a seat, as tall as its rows of words need (`_seat_rows`).
SEAT_CARD_TOP = 98
SEAT_ROW = 30
SEAT_BAND_PAD = 20


@lru_cache(maxsize=1)
def _map_bounds(areas: tuple[Area, ...]) -> tuple[int, int, int, int]:
    xs = [x for area in areas for x, _ in area.outline]
    ys = [y for area in areas for _, y in area.outline]
    return min(xs), min(ys), max(xs), max(ys)


def _ordered_areas(catalog: Catalog) -> tuple[Area, ...]:
    return tuple(catalog.areas[slug] for slug in sorted(catalog.areas))


def _area_mask(outline: tuple[tuple[int, int], ...], quarter: int):
    """The filled outline at 1/`quarter` of map3.3-1.png's size, with a
    pixel's margin all round; and its left and top in map pixels."""
    xs = [x for x, _ in outline]
    ys = [y for _, y in outline]
    left, top = min(xs), min(ys)
    width = (max(xs) - left) // quarter + 3
    height = (max(ys) - top) // quarter + 3
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).polygon(
        [((x - left) / quarter + 1, (y - top) / quarter + 1) for x, y in outline], fill=255,
    )
    return np.array(mask) > 0, left, top


@lru_cache(maxsize=None)
def _anchor(outline: tuple[tuple[int, int], ...]) -> tuple[float, float]:
    """
    Where an area's number goes, in map3.3-1.png's pixels: the middle
    of the widest part of the area, found by eroding its filled shape a
    pixel at a time (at a quarter of the size) and taking the centre of
    what survives longest -- the "pole of inaccessibility", so a number
    sits clear of every border whatever the outline's shape.
    """
    quarter = 4
    alive, left, top = _area_mask(outline, quarter)
    depth = np.zeros(alive.shape, dtype=np.int32)
    while alive.any():
        depth += alive
        shrunk = np.zeros_like(alive)
        shrunk[1:-1, 1:-1] = (
            alive[1:-1, 1:-1] & alive[:-2, 1:-1] & alive[2:, 1:-1] & alive[1:-1, :-2] & alive[1:-1, 2:]
        )
        alive = shrunk
    deepest = depth.max()
    rows, cols = np.nonzero(depth >= max(1, deepest - 1))
    middle_row, middle_col = rows.mean(), cols.mean()
    nearest = int(np.argmin((rows - middle_row) ** 2 + (cols - middle_col) ** 2))
    return (
        left + (cols[nearest] - 1) * quarter,
        top + (rows[nearest] - 1) * quarter,
    )


#: How far, in output pixels, an area's marks keep from its border.
MARK_CLEARANCE = 8


@lru_cache(maxsize=None)
def _fit_centre(outline: tuple[tuple[int, int], ...], box_w: int, box_h: int) -> Optional[tuple[float, float]]:
    """
    The centre, in map pixels, of a `box_w` x `box_h` box that lies
    wholly inside the area, nearest its widest part (`_anchor`): the
    anchor itself where the box fits there. `None` where it fits
    nowhere.
    """
    quarter = 4
    inside, left, top = _area_mask(outline, quarter)
    bw, bh = -(-box_w // quarter), -(-box_h // quarter)
    rows, cols = inside.shape
    if bw > cols or bh > rows:
        return None
    # A summed-area table: a box fits where every pixel under it is in.
    table = np.zeros((rows + 1, cols + 1), dtype=np.int64)
    table[1:, 1:] = inside.cumsum(0).cumsum(1)
    under = table[bh:, bw:] - table[:-bh, bw:] - table[bh:, :-bw] + table[:-bh, :-bw]
    fits = np.argwhere(under == bw * bh)
    if not len(fits):
        return None
    ax, ay = _anchor(outline)
    target_col, target_row = (ax - left) / quarter + 1 - bw / 2, (ay - top) / quarter + 1 - bh / 2
    best = fits[np.argmin((fits[:, 0] - target_row) ** 2 + (fits[:, 1] - target_col) ** 2)]
    return (
        left + (best[1] + bw / 2 - 1) * quarter,
        top + (best[0] + bh / 2 - 1) * quarter,
    )


def _pile_words(catalog: Catalog, pile: Pile) -> str:
    where = catalog.areas[pile.area]
    place = f"Territory {where.number}" if where.number is not None else where.name
    if pile.spot == DEFENSE:
        return f"{_seat_word(pile.seat)} defends {place}"
    return f"{_seat_word(pile.seat)} attack {pile.spot} on {place}"


def _units_words(catalog: Catalog, units) -> str:
    return " · ".join(f"{count} {catalog.name(slug)}" for slug, count in units.items() if count) or "nobody"


def render_map(catalog: Catalog, brief: MapBrief) -> bytes:
    """The map as `brief` has it, as PNG bytes."""
    s = SUPERSAMPLE
    areas = _ordered_areas(catalog)
    left, top, right, bottom = _map_bounds(areas)
    frame = 6
    map_w = round((right - left + 2 * frame) * MAP_SCALE)
    map_h = round((bottom - top + 2 * frame) * MAP_SCALE)
    width = map_w + 2 * MAP_MARGIN

    card_gap = 16
    card_w = (map_w - 2 * card_gap) / 3
    pile_rows = -(-len(brief.revealed) // 3)
    piles_h = (PILE_HEADING + pile_rows * PILE_PITCH) if brief.revealed else 0
    seat_w = (map_w - card_gap) / 2
    seat_card_h = max((_seat_card_height(catalog, info, seat_w) for info in brief.seats), default=0)
    seats_h = (PILE_HEADING + seat_card_h + SEAT_BAND_PAD) if brief.seats else 0
    height = MAP_HEADER + map_h + MAP_LEGEND + seats_h + piles_h + MAP_MARGIN

    image = Image.new("RGB", (width * s, height * s), WHITE)
    draw = ImageDraw.Draw(image)

    # The heading.
    draw.text((MAP_MARGIN * s, 34 * s), "THE NEW PROJECT", font=font(20 * s), fill=MUTED, anchor="ls")
    draw.text((MAP_MARGIN * s, 92 * s), "Map 3.3", font=font(54 * s), fill=INK, anchor="ls")
    if brief.caption:
        draw.text(((width - MAP_MARGIN) * s, 92 * s), brief.caption, font=font(30 * s, bold=False),
                  fill=SOFT_INK, anchor="rs")

    ox, oy = MAP_MARGIN, MAP_HEADER

    def at(point) -> tuple[float, float]:
        x, y = point
        return ((ox + (x - left + frame) * MAP_SCALE) * s, (oy + (y - top + frame) * MAP_SCALE) * s)

    # The map: the dark ground shows between the traced outlines as the
    # map's own lines, thick and thin as map 3.3 draws them.
    draw.rounded_rectangle((ox * s, oy * s, (ox + map_w) * s, (oy + map_h) * s), radius=8 * s, fill=INK)
    for area in areas:
        if area.is_base:
            fill = SEAT_COLOURS[area.seat]["base"]
        elif area.slug in brief.controllers:
            fill = SEAT_COLOURS[brief.controllers[area.slug]]["held"]
        else:
            fill = WHITE
        draw.polygon([at(point) for point in area.outline], fill=fill)

    for area in areas:
        _draw_area_marks(draw, catalog, brief, area, at, s)

    # The legend.
    y = (oy + map_h + 24) * s
    x = ox * s
    face = font(26 * s, bold=False)
    icon = 40 * s
    entries = [
        ("blue_minerals", "Blue minerals"), ("orange_minerals", "Orange minerals"), ("gems", "Gems"),
    ]
    for kind, words in entries:
        _icon(draw, kind, (x, y), icon)
        x += icon + 8 * s
        draw.text((x, y + icon / 2), words, font=face, fill=SOFT_INK, anchor="lm")
        x += face.getlength(words) + 32 * s
    for seat in SEATS:
        colours = SEAT_COLOURS[seat]
        draw.rounded_rectangle((x, y, x + 46 * s, y + icon), radius=5 * s, fill=colours["held"],
                               outline=colours["strong"], width=2 * s)
        x += 56 * s
        words = f"Held by {_seat_word(seat)}"
        draw.text((x, y + icon / 2), words, font=face, fill=SOFT_INK, anchor="lm")
        x += face.getlength(words) + 32 * s

    # Each seat's open information.
    if brief.seats:
        y0 = oy + map_h + MAP_LEGEND
        draw.text((ox * s, (y0 + 34) * s), "In the open", font=font(32 * s), fill=INK, anchor="ls")
        for index, info in enumerate(brief.seats):
            _seat_card(draw, catalog, info, ox + index * (seat_w + card_gap), y0 + PILE_HEADING, seat_w,
                       seat_card_h, s)

    # The piles March has revealed.
    if brief.revealed:
        y0 = oy + map_h + MAP_LEGEND + seats_h
        title_face, unit_face = font(28 * s), font(24 * s, bold=False)
        draw.text((ox * s, (y0 + 34) * s), "Revealed in March", font=font(32 * s), fill=INK, anchor="ls")
        for index, pile in enumerate(brief.revealed):
            row, col = divmod(index, 3)
            cx = ox + col * (card_w + card_gap)
            cy = y0 + PILE_HEADING + row * PILE_PITCH
            colours = SEAT_COLOURS[pile.seat]
            draw.rounded_rectangle((cx * s, cy * s, (cx + card_w) * s, (cy + PILE_CARD_H) * s), radius=10 * s,
                                   fill=WHITE, outline=colours["strong"], width=3 * s)
            _spot_badge(draw, pile, ((cx + 14) * s, (cy + 12) * s), 42 * s)
            draw.text(((cx + 66) * s, (cy + 33) * s),
                      _fit(_pile_words(catalog, pile), title_face, (card_w - 80) * s),
                      font=title_face, fill=colours["ink"], anchor="lm")
            rows = _wrap(_units_words(catalog, pile.units), unit_face, (card_w - 28) * s)[:2]
            for line_no, words in enumerate(rows):
                draw.text(((cx + 14) * s, (cy + 74 + line_no * 28) * s), words, font=unit_face,
                          fill=SOFT_INK, anchor="lm")

    return _png(image.resize((width, height), Image.LANCZOS))


def _seat_rows(catalog: Catalog, info: SeatInfo, width: float, s: float = 1) -> list[str]:
    """A seat card's lines under its pool: what it has built, then the
    units March has shown of it this turn, each wrapped to the card."""
    face = font(22 * s, bold=False)
    order = {slug: index for index, slug in enumerate([*catalog.facilities, *catalog.upgrades])}
    built = sorted(info.built, key=lambda slug: order.get(slug, len(order)))
    rows: list[str] = []
    if built:
        rows += _wrap("Built: " + " · ".join(catalog.name(slug) for slug in built), face, (width - 36) * s)
    if info.shown:
        rows += _wrap(f"Shown this turn: {_units_words(catalog, info.shown)}", face, (width - 36) * s)
    return rows


def _seat_card_height(catalog: Catalog, info: SeatInfo, width: float) -> float:
    return SEAT_CARD_TOP + SEAT_ROW * len(_seat_rows(catalog, info, width)) + 14


def _seat_card(draw: ImageDraw.ImageDraw, catalog: Catalog, info: SeatInfo, x: float, y: float,
               width: float, height: float, s: float) -> None:
    """One seat's open information, in its colour: the tokens it has
    harvested of the 49 that win; its pool as the board draws it, a mark
    and a number a kind; what it has built; and the units March has shown
    of it this turn."""
    colours = SEAT_COLOURS[info.seat]
    draw.rounded_rectangle((x * s, y * s, (x + width) * s, (y + height) * s), radius=10 * s,
                           fill=WHITE, outline=colours["strong"], width=3 * s)
    _shield(draw, info.seat, ((x + 16) * s, (y + 14) * s), 34 * s)
    draw.text(((x + 56) * s, (y + 31) * s), _seat_word(info.seat), font=font(30 * s), fill=colours["ink"],
              anchor="lm")
    label, value = font(22 * s, bold=False), font(26 * s)
    draw.text(((x + width - 18) * s, (y + 31) * s), f"Harvested {info.harvested} of {HARVEST_TO_WIN}",
              font=value, fill=colours["ink"], anchor="rm")
    # The pool.
    px, row_y, icon = x + 18, y + 66, 30
    for key in POOL:
        if key not in info.pool:
            continue
        _icon(draw, key, (px * s, (row_y - icon / 2) * s), icon * s)
        px += icon + 6
        # Materials and gold are not in the map's legend: named.
        number = str(int(info.pool[key])) + {"materials": " materials", "gold": " gold"}.get(key, "")
        draw.text((px * s, row_y * s), number, font=value, fill=INK, anchor="lm")
        px += value.getlength(number) / s + 22
    for line_no, text in enumerate(_seat_rows(catalog, info, width, s)):
        draw.text(((x + 18) * s, (y + SEAT_CARD_TOP + SEAT_ROW / 2 + line_no * SEAT_ROW) * s), text,
                  font=label, fill=SOFT_INK, anchor="lm")


def _spot_badge(draw: ImageDraw.ImageDraw, pile: Pile, at: tuple[float, float], size: float) -> None:
    """A pile's mark, a disc in its seat's colour: its spot's letter, or
    a white shield for a defense spot -- a disc, so it never reads as
    the bare shield that is a control token."""
    x, y = at
    colours = SEAT_COLOURS[pile.seat]
    draw.ellipse((x, y, x + size, y + size), fill=colours["strong"], outline=WHITE, width=max(1, round(size / 14)))
    if pile.spot == DEFENSE:
        glyph = size * 0.56
        _shape(draw, SHIELD, (x + (size - glyph * 24 / 28) / 2, y + (size - glyph) / 2 + size * 0.02),
               glyph * 24 / 28, WHITE, box=24)
        return
    draw.text((x + size / 2, y + size / 2), pile.spot, font=font(round(size * 0.6)), fill=WHITE, anchor="mm")


def _area_rows(draw, brief: MapBrief, area: Area, s: float) -> list[tuple[float, float, object]]:
    """An area's marks, each `(width, height, painter)` in drawn pixels:
    its number and control token (or a base's shield), the tokens left,
    the Stranded tokens and the revealed piles. A painter draws its mark
    with its top left where it is told; nothing is drawn until it is
    called."""
    rows: list[tuple[float, float, object]] = []

    if area.is_base:
        colours = SEAT_COLOURS[area.seat]
        face = font(26 * s)
        shield_h = 60 * s
        label_w = max(face.getlength(area.seat.upper()), face.getlength("BASE"))

        def base_mark(x, y, area=area, colours=colours, face=face):
            middle = x + label_w / 2
            _shield(draw, area.seat, (middle - shield_h * 12 / 28, y), shield_h)
            draw.text((middle, y + shield_h + 22 * s), area.seat.upper(), font=face, fill=colours["ink"], anchor="mm")
            draw.text((middle, y + shield_h + 52 * s), "BASE", font=face, fill=colours["ink"], anchor="mm")

        rows.append((label_w, shield_h + 68 * s, base_mark))
    else:
        number = str(area.number)
        face = font((100 if area.number == 1 else 74) * s)
        number_w = face.getlength(number)
        held = brief.controllers.get(area.slug)
        shield_h = 48 * s
        width = number_w + ((shield_h * 24 / 28 + 10 * s) if held else 0)

        def number_mark(x, y, number=number, face=face, held=held, number_w=number_w):
            cursor = x
            if held:
                _shield(draw, held, (cursor, y + (face.size - shield_h) / 2 + 4 * s), shield_h)
                cursor += shield_h * 24 / 28 + 10 * s
            draw.text((cursor + number_w / 2, y + face.size / 2 + 2 * s), number, font=face, fill=INK, anchor="mm")

        rows.append((width, face.size + 4 * s, number_mark))

    left = brief.resources.get(area.slug, {})
    tokens = [(kind, int(left.get(kind, 0))) for kind in RESOURCES if int(left.get(kind, 0)) > 0]
    if tokens:
        # One token a row: two side by side would not fit territories 4
        # and 5 at this size (the author, 2026-11-06: too small at 46
        # pixels, too big at 66).
        pill_h, pill_face = 56 * s, font(35 * s)
        for kind, count in tokens:
            pill_w = _pill_width(str(count), pill_face, pill_h, icon=True)

            def token_mark(x, y, kind=kind, count=count):
                fill, ink = RESOURCE_COLOURS[kind]
                _pill(draw, x, y, str(count), pill_face, fill=WHITE, ink=ink, height=pill_h,
                      outline=fill, icon=kind, border=4 * s)

            rows.append((pill_w, pill_h, token_mark))

    for seat in brief.stranded.get(area.slug, ()):
        pill_h, pill_face = 44 * s, font(25 * s)
        words = "Stranded"  # in its seat's colour, which says whose
        pill_w = _pill_width(words, pill_face, pill_h)

        def stranded_mark(x, y, seat=seat, words=words, pill_h=pill_h, pill_face=pill_face):
            _pill(draw, x, y, words, pill_face, fill=SEAT_COLOURS[seat]["strong"], ink=WHITE, height=pill_h,
                  outline=WHITE, border=2 * s)

        rows.append((pill_w, pill_h, stranded_mark))

    piles = [pile for pile in brief.revealed if pile.area == area.slug]
    if piles:
        size, gap = 46 * s, 8 * s

        def pile_mark(x, y, piles=piles):
            for pile in piles:
                _spot_badge(draw, pile, (x, y), size)
                x += size + gap

        rows.append((len(piles) * (size + gap) - gap, size, pile_mark))

    return rows


#: The ways an area's marks are laid out, in the order tried: a stack,
#: one mark under the other; the number over the rest side by side; and
#: a line, all side by side -- for a sliver such as territory 12, where
#: a stack crosses the border.
STACK, UNDER, LINE = "stack", "under", "line"
LAYOUTS = (STACK, UNDER, LINE)


def _layout_rows(rows, layout: str) -> list[list]:
    """The marks as lines of marks, each line drawn side by side and the
    lines one under the other."""
    if layout == STACK:
        return [[row] for row in rows]
    if layout == UNDER and len(rows) > 1:
        return [[rows[0]], list(rows[1:])]
    return [list(rows)]


def _layout_size(rows, layout: str, s: float) -> tuple[float, float]:
    gap = 10 * s
    lines_ = _layout_rows(rows, layout)
    widths = [sum(w for w, _, _ in line) + 2 * gap * (len(line) - 1) for line in lines_]
    heights = [max(h for _, h, _ in line) for line in lines_]
    return max(widths), sum(heights) + gap * (len(lines_) - 1)


#: The sizes an area's marks are tried at, largest first, until they
#: fit: territory 12, a sliver, takes its number and tokens at 80% and
#: every mark at once at 65%. The smallest keeps every word on the map
#: at `SMALLEST` or above (the Stranded token's 25 pixels at 65%).
MARK_SCALES = (1.0, 0.9, 0.8, 0.7, 0.65)


def _placement(draw, brief: MapBrief, area: Area, s: int):
    """How an area's marks are drawn: the rows at the largest of
    `MARK_SCALES` for which a layout's box, with `MARK_CLEARANCE` all
    round, fits wholly inside the area -- in `LAYOUTS`' order -- with
    the layout and its centre in map pixels, nearest the area's widest
    part. Where nothing fits, the full-size stack and `None`: the marks
    then cross the border, which `crossing_areas` reports."""
    to_map = 1 / (MAP_SCALE * s)
    for scale in MARK_SCALES:
        size = s * scale
        rows = _area_rows(draw, brief, area, size)
        for layout in LAYOUTS:
            width, height = _layout_size(rows, layout, size)
            centre = _fit_centre(
                area.outline, round((width + 2 * MARK_CLEARANCE * s) * to_map),
                round((height + 2 * MARK_CLEARANCE * s) * to_map),
            )
            if centre is not None:
                return rows, size, layout, centre
    return _area_rows(draw, brief, area, s), s, STACK, None


def crossing_areas(catalog: Catalog, brief: MapBrief) -> list[str]:
    """The areas whose marks would cross their border, as `render_map`
    would draw `brief`: none, for any position the tests stage."""
    return [
        area.slug for area in _ordered_areas(catalog)
        if _placement(None, brief, area, SUPERSAMPLE)[3] is None
    ]


def _draw_area_marks(draw, catalog: Catalog, brief: MapBrief, area: Area, at, s: int) -> None:
    """An area's marks, stacked on its widest part -- moved, where the
    stack would cross the area's border there, to the nearest place it
    fits whole, laid out another way, or made smaller (`_placement`)."""
    rows, size, layout, centre = _placement(draw, brief, area, s)
    cx, cy = at(centre if centre is not None else _anchor(area.outline))
    width, height = _layout_size(rows, layout, size)
    gap = 10 * size
    y = cy - height / 2
    for line in _layout_rows(rows, layout):
        line_w = sum(w for w, _, _ in line) + 2 * gap * (len(line) - 1)
        line_h = max(h for _, h, _ in line)
        x = cx - line_w / 2
        for row_w, row_h, painter in line:
            painter(x, y + (line_h - row_h) / 2)
            x += row_w + 2 * gap
        y += line_h + gap


# ============================================================================
# An attack: the map around its territory, and the piles it revealed
# ============================================================================

#: The most an attack's picture may bring the map nearer than the whole
#: map's, and the side of the square its map is drawn in, in pixels.
ATTACK_ZOOM = 2.5
ATTACK_MAP_SIDE = 900
#: The map shown round the territory, in map pixels, and the least a
#: side of the picture's map may be.
ATTACK_MARGIN = 60
ATTACK_MIN_SIDE = 480
ATTACK_PAD = 32
ATTACK_GAP = 28
UNIT_TILE_W = 236
UNIT_TILE_H = 150
UNIT_TILE_GAP = 16
#: The piles' column, right of the map: two tiles a row, large enough
#: to read where Discord shows the picture small.
TILES_PER_ROW = 2
PILES_W = TILES_PER_ROW * UNIT_TILE_W + (TILES_PER_ROW - 1) * UNIT_TILE_GAP
#: The ring round the territory attacked: a red no token, seat or unit
#: type is drawn in (the author, 2026-11-06: not gold).
RING = (214, 38, 64)


def _widen(low: float, high: float, wanted: float, floor: float, ceiling: float) -> tuple[float, float]:
    """`low`..`high` grown to `wanted` about its middle, kept inside
    `floor`..`ceiling` by sliding, and cut to them where it cannot fit."""
    grow = max(0.0, wanted - (high - low)) / 2
    low, high = low - grow, high + grow
    if low < floor:
        high, low = high + (floor - low), floor
    if high > ceiling:
        low, high = low - (high - ceiling), ceiling
    return max(low, floor), min(high, ceiling)


def _attack_window(areas: tuple[Area, ...], area: Area) -> tuple[float, float, float, float]:
    """
    The part of the map an attack's picture shows, in map pixels: the
    territory whole with a margin round it -- the edges of the areas
    beside it -- square, at least `ATTACK_MIN_SIDE` a side, slid to stay
    inside the map.
    """
    xs = [x for x, _ in area.outline]
    ys = [y for _, y in area.outline]
    side = max(ATTACK_MIN_SIDE, max(xs) - min(xs) + 2 * ATTACK_MARGIN, max(ys) - min(ys) + 2 * ATTACK_MARGIN)
    floor_x, floor_y, ceiling_x, ceiling_y = _map_bounds(areas)
    left, right = _widen(min(xs), max(xs), side, floor_x, ceiling_x)
    top, bottom = _widen(min(ys), max(ys), side, floor_y, ceiling_y)
    return left, top, right, bottom


def render_attack(catalog: Catalog, brief: MapBrief, area: str, spot: str) -> bytes:
    """
    One attack as March resolves it, as PNG bytes: "Attack A ·
    Territory 14" over the map close round the territory attacked --
    the territory ringed in red, the edges of its neighbours in view,
    every mark the whole map draws, nearer -- on the left, and on its
    right the piles March has revealed there, each as its units' tiles
    in its seat's colour. `brief` is the whole map's
    (`tnp.briefs.map_brief`), so nothing hidden can reach the picture.
    """
    areas = _ordered_areas(catalog)
    target = catalog.areas[area]
    left, top, right, bottom = _attack_window(areas, target)
    zoom = min(ATTACK_ZOOM, ATTACK_MAP_SIDE / (max(right - left, bottom - top) * MAP_SCALE))
    s = SUPERSAMPLE * zoom
    crop_w = round((right - left) * MAP_SCALE * zoom)
    crop_h = round((bottom - top) * MAP_SCALE * zoom)

    big = Image.new("RGB", (crop_w * SUPERSAMPLE, crop_h * SUPERSAMPLE), INK)
    draw = ImageDraw.Draw(big)

    def at(point) -> tuple[float, float]:
        x, y = point
        return ((x - left) * MAP_SCALE * s, (y - top) * MAP_SCALE * s)

    for one in areas:
        if one.is_base:
            fill = SEAT_COLOURS[one.seat]["base"]
        elif one.slug in brief.controllers:
            fill = SEAT_COLOURS[brief.controllers[one.slug]]["held"]
        else:
            fill = WHITE
        draw.polygon([at(point) for point in one.outline], fill=fill)
    draw.polygon([at(point) for point in target.outline], outline=RING, width=round(5 * s))
    for one in areas:
        # A neighbour's marks only where they stand inside the picture:
        # half a token at the edge says nothing.
        rows, size, layout, centre = _placement(None, brief, one, s)
        cx, cy = centre if centre is not None else _anchor(one.outline)
        w, h = (extent / (MAP_SCALE * s) for extent in _layout_size(rows, layout, size))
        if one is target or (left <= cx - w / 2 and cx + w / 2 <= right and top <= cy - h / 2 and cy + h / 2 <= bottom):
            _draw_area_marks(draw, catalog, brief, one, at, s)
    crop = big.resize((crop_w, crop_h), Image.LANCZOS)

    piles = [pile for pile in brief.revealed if pile.area == area]
    pile_heights = [
        64 + -(-len([1 for count in pile.units.values() if count]) // TILES_PER_ROW)
        * (UNIT_TILE_H + UNIT_TILE_GAP) + 20
        for pile in piles
    ]
    header = 84
    width = ATTACK_PAD + crop_w + ((ATTACK_GAP + PILES_W) if piles else 0) + ATTACK_PAD
    height = header + max(crop_h, sum(pile_heights)) + ATTACK_PAD

    image = Image.new("RGB", (width, height), WHITE)
    paint = ImageDraw.Draw(image)
    title = f"Attack {spot} · {_area_words(catalog, area)}"
    paint.text((ATTACK_PAD, 58), title, font=font(40), fill=INK, anchor="ls")
    image.paste(crop, (ATTACK_PAD, header))
    paint.rounded_rectangle((ATTACK_PAD, header, ATTACK_PAD + crop_w, header + crop_h), radius=8,
                            outline=INK, width=3)

    x0 = ATTACK_PAD + crop_w + ATTACK_GAP
    y = header
    name_face, count_face, unit_face = font(30), font(68), font(30, bold=False)
    for pile, pile_h in zip(piles, pile_heights):
        colours = SEAT_COLOURS[pile.seat]
        _spot_badge(paint, pile, (x0, y), 46)
        paint.text((x0 + 58, y + 23), _fit(_pile_words(catalog, pile), name_face, PILES_W - 58),
                   font=name_face, fill=colours["ink"], anchor="lm")
        tiles = [(slug, count) for slug, count in pile.units.items() if count]
        for index, (slug, count) in enumerate(tiles):
            row, col = divmod(index, TILES_PER_ROW)
            tx = x0 + col * (UNIT_TILE_W + UNIT_TILE_GAP)
            ty = y + 64 + row * (UNIT_TILE_H + UNIT_TILE_GAP)
            border, ink = TYPE_COLOURS[catalog.units[slug].type]
            paint.rounded_rectangle((tx, ty, tx + UNIT_TILE_W, ty + UNIT_TILE_H), radius=10,
                                    fill=WHITE, outline=colours["strong"], width=3)
            paint.rounded_rectangle((tx + 3, ty + 3, tx + 19, ty + UNIT_TILE_H - 3), radius=6, fill=border)
            paint.text((tx + 36, ty + 56), str(count), font=count_face, fill=INK, anchor="lm")
            paint.text((tx + 36, ty + 118), _fit(catalog.name(slug), unit_face, UNIT_TILE_W - 48),
                       font=unit_face, fill=ink, anchor="lm")
        y += pile_h

    return _png(image)


# ============================================================================
# The deployment boards
# ============================================================================

#: The deployment boards are drawn as the player board is, at twice the
#: size they were laid out at (the author's draft A of 2026-12-22, on the
#: design canvas): the attack spots in a row over the defense spots and
#: the base's, every word at least `BOARD_SMALL`, so the picture reads
#: where Discord shows it small. The long guide is the print-and-play
#: board's, not this one's.
#: The player board's width, padding and gap (`BOARD_WIDTH`, below).
DEPLOY_WIDTH = 2200
DEPLOY_PAD = 40
DEPLOY_GAP = 28
#: A spot's card: its inside padding, its badge, a row of its words, a
#: chip's height, a unit's square and the space between two units.
SPOT_PAD = 28
SPOT_BADGE = 88
SPOT_LINE = 76
SPOT_CHIP = 72
SPOT_SQUARE = 88
SPOT_UNIT_GAP = 20
#: The shortest card a row holds, so an empty spot is still a place.
SPOT_MIN_H = 300
#: A stranded territory's chip, the Under construction chip's amber.
STRANDED_FILL = (247, 220, 142)
NO_PATH_FILL = (251, 227, 230)
#: Attack spot C, before the seat's base has the upgrade that opens it
#: (TNP 2.5): drawn locked, so the row always has its three.
LOCKED_C = "Needs Command and Control CPU"


def _spot_name(spot: DeploySpot) -> str:
    if spot.spot == "base":
        # "Base defense" does not fit a quarter of the row at this size;
        # the shield beside it says whose.
        return "Base"
    if spot.spot.isdigit():
        return f"Defense {spot.spot}"
    return f"Attack {spot.spot}"


def _spot_chips(spot: DeploySpot, seat: str, own: bool) -> list[tuple[str, tuple, tuple, Optional[tuple]]]:
    """The chips under a spot's territory: who holds an attack's target,
    a stranded territory, and on a seat's own board an attack with no
    path now -- each its words, fill, ink and outline."""
    chips = []
    if spot.state == STRANDED:
        chips.append(("Stranded", STRANDED_FILL, INK, None))
    elif not spot.spot.isdigit() and spot.spot != "base" and spot.area is not None \
            and not spot.area.endswith("_base"):
        if spot.held_by is None:
            chips.append(("Neutral", WHITE, SOFT_INK, RULE))
        else:
            colours = SEAT_COLOURS[spot.held_by]
            chips.append((_seat_word(spot.held_by), colours["held"], colours["ink"], colours["strong"]))
    if own and spot.path is False:
        chips.append(("No path now", NO_PATH_FILL, RING, RING))
    return chips


def _spot_view(catalog: Catalog, spot: DeploySpot, own: bool) -> tuple[str, Optional[str], bool]:
    """What a spot's card shows: its look -- "empty", "locked", "hidden"
    (a face-down pile on the public boards, its seat's colour) or
    "open" -- its territory's line or the words in an empty one, and
    whether its units are drawn."""
    if spot.state == "locked":
        return "locked", LOCKED_C, False
    if spot.state == EMPTY:
        return "empty", "Empty", False
    hidden = spot.state in (FACE_DOWN, STRANDED) and not own
    if spot.area is None or spot.spot == "base":
        return ("hidden" if hidden else "open"), ("Face down" if hidden else None), not hidden
    words = _area_words(catalog, spot.area)
    if not spot.spot.isdigit():
        words = f"→ {words}"
    return ("hidden" if hidden else "open"), words, not hidden


def _units_of(spot: DeploySpot) -> list[tuple[str, int]]:
    return [(slug, int(count)) for slug, count in spot.units.items() if count]


def _spot_height(catalog: Catalog, seat: str, spot: DeploySpot, width: float, own: bool) -> float:
    look, line, units = _spot_view(catalog, spot, own)
    height = SPOT_PAD + SPOT_BADGE
    if line:
        height += 12 + len(_wrap(line, _line_face(look), width - 2 * SPOT_PAD)) * _line_height(look)
    if _spot_chips(spot, seat, own) and look != "locked" and look != "empty":
        height += 12 + SPOT_CHIP
    if units and _units_of(spot):
        height += 28 + len(_units_of(spot)) * (SPOT_SQUARE + SPOT_UNIT_GAP)
    return height + SPOT_PAD


def _line_face(look: str):
    return font(60) if look == "open" else font(BOARD_SMALL, bold=False)


def _line_height(look: str) -> float:
    return SPOT_LINE if look == "open" else 58


def _badge(draw, seat: str, spot: DeploySpot, at: tuple[float, float], *, muted: bool, on_seat: bool) -> None:
    """A spot's mark, as the map marks a pile: its letter or number in a
    circle of its seat's colour, the base's the seat's shield; dashed
    and grey for an empty spot, white on a face-down one."""
    x, y = at
    box = (x, y, x + SPOT_BADGE, y + SPOT_BADGE)
    colours = SEAT_COLOURS[seat]
    if spot.spot == "base":
        if muted:
            _shape(draw, SHIELD, (x + 6, y), SPOT_BADGE * 24 / 28, WHITE, box=24, outline=MUTED, width=5)
        else:
            _shield(draw, seat, (x + 6, y), SPOT_BADGE)
        return
    if muted:
        _dashed_circle(draw, box, MUTED, 5)
        ink = MUTED
    else:
        draw.ellipse(box, fill=WHITE if on_seat else colours["strong"])
        ink = colours["strong"] if on_seat else WHITE
    draw.text((x + SPOT_BADGE / 2, y + SPOT_BADGE / 2), spot.spot, font=font(50), fill=ink, anchor="mm")


def _dashed_circle(draw, box, colour, width: int, dashes: int = 16) -> None:
    step = 360 / dashes
    for index in range(dashes):
        draw.arc(box, index * step, index * step + step / 2, fill=colour, width=width)


def _spot_chip(draw, x: float, y: float, words: str, fill, ink, outline) -> float:
    face = font(BOARD_SMALL)
    width = face.getlength(words) + 56
    draw.rounded_rectangle((x, y, x + width, y + SPOT_CHIP), radius=SPOT_CHIP / 2, fill=fill,
                           outline=outline, width=4 if outline else 0)
    draw.text((x + 28, y + SPOT_CHIP / 2), words, font=face, fill=ink, anchor="lm")
    return x + width


def _unit_line(draw, catalog: Catalog, slug: str, count: int, x: float, middle: float, *,
               dashed: bool = False, size: float = SPOT_SQUARE) -> float:
    """A number of a unit: a square of its type's colour with the count,
    outlined and dashed where it is not deployable yet, and its name;
    the x after it."""
    colour = TYPE_COLOURS[catalog.units[slug].type][0]
    box = (x, middle - size / 2, x + size, middle + size / 2)
    if dashed:
        _dashed_box(draw, box, colour, dash=12, width=6)
        draw.text((x + size / 2, middle), str(count), font=font(54), fill=colour, anchor="mm")
    else:
        draw.rounded_rectangle(box, radius=16, fill=colour)
        draw.text((x + size / 2, middle), str(count), font=font(54), fill=WHITE, anchor="mm")
    face = font(52, bold=False)
    draw.text((x + size + 20, middle), catalog.name(slug), font=face, fill=INK, anchor="lm")
    return x + size + 20 + face.getlength(catalog.name(slug))


def _spot_card(draw, catalog: Catalog, seat: str, spot: DeploySpot, box, *, own: bool, picked: bool) -> None:
    """One spot: its badge and name, its territory and chips, then a line
    a unit. A face-down pile on the public boards is its seat's colour,
    with nothing of what is in it."""
    left, top, right, bottom = box
    colours = SEAT_COLOURS[seat]
    look, line, units = _spot_view(catalog, spot, own)
    muted = look in ("empty", "locked")
    if muted:
        _dashed_box(draw, box, MUTED, dash=14, width=6)
    elif look == "hidden":
        draw.rounded_rectangle(box, radius=24, fill=colours["strong"])
    else:
        draw.rounded_rectangle(box, radius=24, fill=WHITE, outline=INK, width=8)
    if picked:
        draw.rounded_rectangle((left - 16, top - 16, right + 16, bottom + 16), radius=36, outline=RING, width=10)
    width = right - left - 2 * SPOT_PAD
    x, y = left + SPOT_PAD, top + SPOT_PAD
    _badge(draw, seat, spot, (x, y), muted=muted, on_seat=look == "hidden")
    name_ink = MUTED if muted else (WHITE if look == "hidden" else colours["ink"])
    name_x = x + SPOT_BADGE + 24
    draw.text((name_x, y + SPOT_BADGE / 2), _fit(_spot_name(spot), font(60), right - SPOT_PAD - name_x),
              font=font(60), fill=name_ink, anchor="lm")
    y += SPOT_BADGE
    if line:
        face = _line_face(look)
        ink = WHITE if look == "hidden" else (INK if look == "open" else SOFT_INK)
        y += 12
        for row in _wrap(line, face, width):
            draw.text((x, y + _line_height(look) / 2), row, font=face, fill=ink, anchor="lm")
            y += _line_height(look)
    chips = _spot_chips(spot, seat, own) if not muted else []
    if chips:
        y += 12
        cx = x
        for words, fill, ink, outline in chips:
            cx = _spot_chip(draw, cx, y, words, fill, ink, outline) + 16
        y += SPOT_CHIP
    shown = _units_of(spot) if units else []
    if shown:
        y += 12
        draw.line((x, y, right - SPOT_PAD, y), fill=RULE, width=4)
        y += 16
        for slug, count in shown:
            _unit_line(draw, catalog, slug, count, x, y + SPOT_SQUARE / 2)
            y += SPOT_SQUARE + SPOT_UNIT_GAP


def _spot_rows(spots: Sequence[DeploySpot]) -> tuple[tuple[DeploySpot, ...], tuple[DeploySpot, ...]]:
    """The attack spots, C locked where the seat lacks it, over the
    defense spots and the base's."""
    attacks = [spot for spot in spots if not spot.spot.isdigit() and spot.spot != "base"]
    if attacks and "C" not in [spot.spot for spot in attacks]:
        attacks.append(DeploySpot("C", state="locked"))
    return tuple(attacks), tuple(spot for spot in spots if spot.spot.isdigit() or spot.spot == "base")


def _draw_spot_rows(draw, catalog: Catalog, seat: str, spots: Sequence[DeploySpot], top: float, *,
                    own: bool, picked: Optional[str] = None, dry: bool = False) -> float:
    """A seat's two rows of spots, each card as tall as its row's
    tallest; the y under them."""
    y = top
    for row in _spot_rows(spots):
        count = len(row)
        col = (DEPLOY_WIDTH - 2 * DEPLOY_PAD - (count - 1) * DEPLOY_GAP) / count
        height = max([SPOT_MIN_H] + [_spot_height(catalog, seat, spot, col, own) for spot in row])
        if not dry:
            for index, spot in enumerate(row):
                left = DEPLOY_PAD + index * (col + DEPLOY_GAP)
                _spot_card(draw, catalog, seat, spot, (left, y, left + col, y + height), own=own,
                           picked=picked is not None and picked == spot.spot)
        y += height + DEPLOY_GAP
    return y - DEPLOY_GAP


def _deploy_header(draw, seat: Optional[str], words: str, caption: str, top: float, height: float = 152) -> float:
    """The board's bar: a seat's colour and shield, or ink for both
    seats' boards; the y under it."""
    fill = SEAT_COLOURS[seat]["strong"] if seat else INK
    draw.rounded_rectangle((DEPLOY_PAD, top, DEPLOY_WIDTH - DEPLOY_PAD, top + height), radius=24, fill=fill)
    middle = top + height / 2
    x = DEPLOY_PAD + 36
    if seat:
        _shield(draw, seat, (x, middle - 47), 94)
        x += 80 + 28
    draw.text((x, middle), words, font=font(80), fill=WHITE, anchor="lm")
    if caption:
        draw.text((DEPLOY_WIDTH - DEPLOY_PAD - 36, middle), caption, font=font(52), fill=(230, 236, 242),
                  anchor="rm")
    return top + height + DEPLOY_GAP


def _deploy_footer(draw, catalog: Catalog, brief: DeploymentBrief, top: float, dry: bool = False) -> float:
    """What is still at the base, ready to deploy, and what is queued,
    deployable next turn, its squares dashed as the player board counts
    what is in production; the y under it."""
    if not dry:
        draw.line((DEPLOY_PAD, top, DEPLOY_WIDTH - DEPLOY_PAD, top), fill=INK, width=6)
    y, row = top + 28, 96
    entries: list = [("head", "At base", font(60), INK)]
    if brief.at_base:
        entries += [("unit", slug, count, False) for slug, count in brief.at_base.items()]
    else:
        entries.append(("words", "nothing left to deploy", font(52, bold=False), SOFT_INK))
    if brief.queued:
        entries.append(("rule",))
        entries.append(("head", "Next turn", font(52), SOFT_INK))
        entries += [("unit", slug, count, True) for slug, count in brief.queued.items() if count]
    x, middle = DEPLOY_PAD, y + row / 2
    face = font(52, bold=False)
    for entry in entries:
        if entry[0] == "unit":
            width = SPOT_SQUARE + 20 + face.getlength(catalog.name(entry[1]))
        elif entry[0] == "rule":
            width = 4
        else:
            width = entry[2].getlength(entry[1])
        if x > DEPLOY_PAD and x + width > DEPLOY_WIDTH - DEPLOY_PAD:
            x, middle = DEPLOY_PAD, middle + row
        if not dry:
            if entry[0] == "unit":
                _unit_line(draw, catalog, entry[1], entry[2], x, middle, dashed=entry[3])
            elif entry[0] == "rule":
                draw.line((x, middle - 44, x, middle + 44), fill=RULE, width=4)
            else:
                draw.text((x, middle), entry[1], font=entry[2], fill=entry[3], anchor="lm")
        x += width + 44
    return middle + row / 2


def render_deployment(catalog: Catalog, brief: DeploymentBrief) -> bytes:
    """
    **A seat's attack board** as PNG bytes -- that seat's alone (TNP 5.3):
    its attack spots with their targets, C locked until the seat's base
    opens it, over defense spots 1 to 3 and the base's, each with the
    units the plan puts in it; the spot the panel is changing ringed; and
    under them the units still at the base and what is queued,
    deployable next turn.
    """
    spots = (*brief.attacks, *brief.defenses, brief.base)
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    rows_top = DEPLOY_PAD + 152 + DEPLOY_GAP
    rows_bottom = _draw_spot_rows(probe, catalog, brief.seat, spots, rows_top, own=True, dry=True)
    height = _deploy_footer(probe, catalog, brief, rows_bottom + DEPLOY_GAP, dry=True) + DEPLOY_PAD
    image = Image.new("RGB", (DEPLOY_WIDTH, round(height)), WHITE)
    draw = ImageDraw.Draw(image)
    _deploy_header(draw, brief.seat, f"{_seat_word(brief.seat)} deployment", brief.caption, DEPLOY_PAD)
    _draw_spot_rows(draw, catalog, brief.seat, spots, rows_top, own=True, picked=brief.picked)
    _deploy_footer(draw, catalog, brief, rows_bottom + DEPLOY_GAP)
    return _png(image)


def render_spots(catalog: Catalog, brief: SpotsBrief) -> bytes:
    """
    **Both seats' deployment boards** as everybody sees them in March
    (TNP 5.4), as PNG bytes, each in its seat's own board's layout: a
    face-down pile its seat's colour, with nothing of what is in it or
    where it is going; a pile March has shown, with its territory and its
    units; an empty spot dashed.
    """
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))

    def lay(draw, dry: bool) -> float:
        y = DEPLOY_PAD
        if not dry:
            _deploy_header(draw, None, "Deployment boards", brief.caption, y)
        y += 152 + DEPLOY_GAP
        for seat, spots in brief.seats:
            colours = SEAT_COLOURS[seat]
            if not dry:
                _shield(draw, seat, (DEPLOY_PAD, y + 4), 72)
                draw.text((DEPLOY_PAD + 80, y + 40), _seat_word(seat), font=font(64), fill=colours["ink"],
                          anchor="lm")
            y = _draw_spot_rows(draw, catalog, seat, spots, y + 96, own=False, dry=dry) + 2 * DEPLOY_GAP
        return y - 2 * DEPLOY_GAP + DEPLOY_PAD

    height = lay(probe, dry=True)
    image = Image.new("RGB", (DEPLOY_WIDTH, round(height)), WHITE)
    lay(ImageDraw.Draw(image), dry=False)
    return _png(image)


# ============================================================================
# The player board
# ============================================================================

#: The board is drawn at twice the size it was laid out at, so it stays
#: sharp opened; Discord shows it at about a quarter before that.
BOARD_WIDTH = 2200
BOARD_PAD = 40
BOARD_GAP = 28
BOARD_HEADER = 152
#: The smallest word on the board, in its own pixels.
BOARD_SMALL = 44
#: A mark's own label -- "vs." over the ratings, "prod" by the cap.
BOARD_LABEL = 34
#: A structure bought this turn, finished at Production and Trade
#: (TNP 5.2; the word the author's, 2026-12-21).
UNDER_CONSTRUCTION = "Under construction"
#: The bays as two rows of two, each facility in the same place all game.
BOARD_BAYS = (("barracks", "factory"), ("base_defenses", "airport"))

BAY_PAD = 26
BAY_HEAD = 112
BAY_ROW = 92
#: A line of a unit's traits, under its name.
BAY_LINE = 50
#: A line that holds an upgrade's chip, or a facility's under its name.
BAY_CHIP = 64
#: A rating's cell and the space between two.
BAY_CELL, BAY_CELL_GAP = 94, 6
#: The square with a number of a unit: in production, or available.
BAY_COUNT = 68


def render_board(catalog: Catalog, brief: BoardBrief) -> bytes:
    """
    A seat's player board as `brief` has it, as PNG bytes: four bays, one
    a facility, each always in the same place; the base upgrades; and the
    units available to deploy, counted. Laid out for Discord, wider than
    it is tall -- the print-and-play kit's board is `tnpkit/boards.py`'s.
    """
    canvas_h = 6000
    image = Image.new("RGB", (BOARD_WIDTH, canvas_h), WHITE)
    draw = ImageDraw.Draw(image)

    y = _board_header(draw, brief)
    bay_w = (BOARD_WIDTH - 2 * BOARD_PAD - BOARD_GAP) / 2
    for row in BOARD_BAYS:
        # Every bay is measured by drawing it, then framed as tall as
        # the taller of its row.
        bottom = max(
            _bay(draw, catalog, brief, slug, BOARD_PAD + index * (bay_w + BOARD_GAP), y, bay_w)
            for index, slug in enumerate(row)
        )
        for index, slug in enumerate(row):
            x = BOARD_PAD + index * (bay_w + BOARD_GAP)
            box = (x, y, x + bay_w, bottom)
            if slug in brief.built:
                draw.rounded_rectangle(box, radius=24, outline=INK, width=4)
            else:
                _dashed_box(draw, box, MUTED, dash=14, width=4)
        y = bottom + BOARD_GAP
    y = _base_upgrades(draw, catalog, brief, y)
    y = _available_strip(draw, catalog, brief, y)
    return _png(image.crop((0, 0, BOARD_WIDTH, round(y + BOARD_PAD))))


def _board_header(draw, brief: BoardBrief) -> float:
    """The seat, the turn and the available resource pool, open
    information (TNP 2.2); the y under it."""
    top, bottom = BOARD_PAD, BOARD_PAD + BOARD_HEADER
    middle = (top + bottom) / 2
    draw.rounded_rectangle((BOARD_PAD, top, BOARD_WIDTH - BOARD_PAD, bottom), radius=24,
                           fill=SEAT_COLOURS[brief.seat]["strong"])
    title, face, height = font(68), font(56), 96
    words = f"{_seat_word(brief.seat)} base"
    draw.text((BOARD_PAD + 36, middle), words, font=title, fill=WHITE, anchor="lm")
    if brief.caption:
        draw.text((BOARD_PAD + 36 + title.getlength(words + " "), middle), f"· {brief.caption}",
                  font=font(68, bold=False), fill=WHITE, anchor="lm")
    amounts = [(key, str(int(brief.pool[key]))) for key in POOL if key in brief.pool]
    widths = [_pill_width(words, face, height, icon=True) for _, words in amounts]
    x = BOARD_WIDTH - BOARD_PAD - 36 - sum(widths) - 16 * (len(widths) - 1)
    for (key, words), width in zip(amounts, widths):
        _pill(draw, x, middle - height / 2, words, face, fill=WHITE, ink=INK, height=height, icon=key)
        x += width + 16
    return bottom + BOARD_GAP


def _cap(catalog: Catalog, brief: BoardBrief, slug: str) -> int:
    facility = catalog.facilities[slug]
    if facility.infrastructure_upgrade in brief.built:
        return facility.upgraded_production_cap
    return facility.production_cap


def _bay(draw, catalog: Catalog, brief: BoardBrief, slug: str, x: float, top: float, width: float) -> float:
    """One facility's bay without its frame; the y under it."""
    facility = catalog.facilities[slug]
    left, right = x + BAY_PAD, x + width - BAY_PAD
    built = slug in brief.built
    y = top + 16
    # The heading's line sits low, under the ratings' "vs.".
    middle = y + BAY_HEAD - 44
    title = font(56)
    draw.text((left, middle), facility.name, font=title, fill=INK, anchor="lm")
    small = font(BOARD_SMALL, bold=False)
    if built:
        # The production cap as boxes, filled as units are placed.
        placed = sum(int(brief.queued_units.get(unit, 0)) for unit in facility.units)
        pip, cursor = 20, left + title.getlength(facility.name) + 20
        label = font(BOARD_LABEL, bold=False)
        draw.text((cursor, middle), "prod", font=label, fill=SOFT_INK, anchor="lm")
        cursor += label.getlength("prod") + 10
        for index in range(_cap(catalog, brief, slug)):
            draw.rounded_rectangle((cursor, middle - pip / 2, cursor + pip, middle + pip / 2), radius=5,
                                   fill=INK if index < placed else WHITE, outline=INK, width=4)
            cursor += pip + 6
    draw.text((_cell_left(right, 1) + BAY_CELL / 2, middle - 48), "vs.", font=font(BOARD_LABEL, bold=False),
              fill=SOFT_INK, anchor="mm")
    for index, kind in enumerate(UnitType):
        draw.text((_cell_left(right, index) + BAY_CELL / 2, middle), TYPE_SHORT[kind], font=small,
                  fill=SOFT_INK, anchor="mm")
    y += BAY_HEAD
    if not built:
        placed, cost, words = slug in brief.queued, facility.build_cost, "Build"
        if placed:
            words, cost = UNDER_CONSTRUCTION, None
        elif facility.requires and facility.requires not in brief.built:
            words = f"Requires {catalog.name(facility.requires)}"
        # Beside the name where it fits before the ratings, else under it.
        chip = _chip_width(words, cost)
        chip_x = left + title.getlength(facility.name) + 24
        if chip_x + chip + 20 > _cell_left(right, 0):
            chip_x, middle, y = left, y + BAY_CHIP / 2, y + BAY_CHIP + 12
        _state_chip(draw, words, chip_x + chip, middle, cost=cost, placed=placed)

    # A trait every unit here has is said once.
    shared = [trait for trait in catalog.units[facility.units[0]].traits
              if trait != "scouting" and all(trait in catalog.units[unit].traits for unit in facility.units)]
    if shared:
        draw.text((left, y + BAY_LINE / 2 - 8), "Every unit: " + ", ".join(trait_text(one, 0) for one in shared),
                  font=small, fill=SOFT_INK, anchor="lm")
        y += BAY_LINE

    for one in facility.units:
        unit = catalog.units[one]
        waits = built and unit.upgrade is not None and unit.upgrade not in brief.built
        y = _unit_row(draw, catalog, brief, unit, built and not waits, waits, shared, left, y, right)

    upgrade = facility.infrastructure_upgrade
    if built and upgrade not in brief.built:
        middle = y + BAY_ROW / 2
        words = f"Raise prod cap to {facility.upgraded_production_cap}"
        if facility.unit_upgrades_allowed_upgraded > facility.unit_upgrades_allowed:
            words += ", second upgrade"
        # The chip is wider under construction, and the words then wrap.
        chip = _upgrade_chip_width(catalog, brief, upgrade, "Build")
        lines = _wrap(words, small, right - left - chip - 16)
        for index, line in enumerate(lines):
            draw.text((left, middle + BAY_LINE * index), line, font=small, fill=MUTED, anchor="lm")
        _upgrade_chip(draw, catalog, brief, upgrade, right, middle)
        y += BAY_ROW + BAY_LINE * (len(lines) - 1)
    return y + 16


def _cell_left(right: float, index: int) -> float:
    """The left edge of the `index`th of a row's three rating cells."""
    return right - (3 - index) * BAY_CELL - (2 - index) * BAY_CELL_GAP


def _unit_row(draw, catalog: Catalog, brief: BoardBrief, unit: Unit, ready: bool, waits: bool,
              shared: Sequence[str], left: float, y: float, right: float) -> float:
    """
    A unit's row: how many are in production this turn, its name over its
    own traits, its cost and its three ratings (TNP 4.1); the y under it.
    **Every unit has all of it, whether or not the seat can build it**
    (the author, 2026-12-21): one it cannot is named in grey, its
    square dashed. One that
    `waits` on its upgrade alone has the upgrade's chip under its traits.
    """
    small = font(BOARD_SMALL, bold=False)
    name_x, cells = left + BAY_COUNT + 16, _cell_left(right, 0)
    # Wrapped between traits, never inside one ("Splash damage").
    traits = [trait_text(trait, unit.scouting) for trait in unit.traits if trait not in shared]
    lines: list[str] = []
    for index, words in enumerate(traits):
        words += "," if index < len(traits) - 1 else ""
        if lines and small.getlength(f"{lines[-1]} {words}") <= cells - 10 - name_x:
            lines[-1] += f" {words}"
        else:
            lines.append(words)
    height = BAY_ROW + BAY_LINE * len(lines) - (12 if lines else 0)
    middle = y + BAY_ROW / 2
    face = font(BOARD_SMALL)
    _production_square(draw, unit, int(brief.queued_units.get(unit.slug, 0)), left, middle, ready)
    draw.text((name_x, middle), unit.name, font=face, fill=INK if ready else MUTED, anchor="lm")
    _cost_run(draw, unit.cost, cells - 16, middle)
    for index, words in enumerate(lines):
        draw.text((name_x, y + BAY_ROW - 12 + BAY_LINE * (index + 0.5) - 6), words, font=small, fill=SOFT_INK,
                  anchor="lm")
    if waits:
        width = _upgrade_chip_width(catalog, brief, unit.upgrade, "Upgrade")
        height += BAY_CHIP + 8
        _upgrade_chip(draw, catalog, brief, unit.upgrade, name_x + width, y + height - BAY_CHIP / 2 - 6, "Upgrade",
                      height=BAY_CHIP - 4)
    # The cells as tall as a name and one line of traits, whatever wraps.
    cell_h = (BAY_ROW + BAY_LINE - 12 if lines else BAY_ROW) - 12
    for index, kind in enumerate(UnitType):
        rating = unit.rating(kind)
        cell_x = _cell_left(right, index)
        draw.rounded_rectangle((cell_x, y + 6, cell_x + BAY_CELL, y + 6 + cell_h), radius=10,
                               fill=RATING_FILLS[rating])
        draw.text((cell_x + BAY_CELL / 2, y + 6 + cell_h / 2), rating.shown, font=font(52), fill=INK, anchor="mm")
    return y + height


def _production_square(draw, unit: Unit, count: int, left: float, middle: float, ready: bool) -> None:
    """The units of a kind placed this turn, not finished until Production
    and Trade (TNP 5.2): "+2" in an outlined square, empty for none --
    never the filled square, which counts the units available. Its line
    is full where the seat can build the unit now, else dashed."""
    colour, ink = TYPE_COLOURS[unit.type]
    box = (left, middle - BAY_COUNT / 2, left + BAY_COUNT, middle + BAY_COUNT / 2)
    if ready:
        draw.rounded_rectangle(box, radius=12, outline=colour, width=5)
    else:
        _dashed_box(draw, box, colour, width=5)
    if count:
        draw.text((left + BAY_COUNT / 2, middle), f"+{count}", font=font(BOARD_SMALL), fill=ink, anchor="mm")


def _count_square(draw, unit: Unit, count: int, left: float, middle: float) -> None:
    """A number of a unit, on its type's colour."""
    box = (left, middle - BAY_COUNT / 2, left + BAY_COUNT, middle + BAY_COUNT / 2)
    draw.rounded_rectangle(box, radius=12, fill=TYPE_COLOURS[unit.type][0])
    draw.text((left + BAY_COUNT / 2, middle), str(count), font=font(48), fill=WHITE, anchor="mm")


def _cost_run(draw, cost, right: float, middle: float) -> float:
    """A cost's marks and numbers, their right edge at `right`: materials,
    then gold, each where it asks any; the left edge."""
    face, icon = font(BOARD_SMALL), 38
    for kind, amount in (("gold", cost.gold), ("materials", cost.materials)):
        if not amount:
            continue
        right -= face.getlength(str(amount))
        draw.text((right, middle), str(amount), font=face, fill=INK, anchor="lm")
        right -= icon + 6
        _icon(draw, kind, (right, middle - icon / 2), icon)
        right -= 16
    return right + 16


def _cost_width(cost) -> float:
    face = font(BOARD_SMALL)
    parts = [face.getlength(str(amount)) + 44 for amount in (cost.materials, cost.gold) if amount]
    return sum(parts) + 16 * (len(parts) - 1)


def _chip_width(words: str, cost=None) -> float:
    return 48 + font(BOARD_SMALL, bold=False).getlength(words) + (18 + _cost_width(cost) if cost else 0)


def _state_chip(draw, words: str, right: float, middle: float, *, cost=None, placed: bool = False,
                height: float = 76) -> None:
    """What may be built, its right edge at `right`: amber once placed
    this turn, else outlined with its cost."""
    face, pad, width = font(BOARD_SMALL, bold=False), 24, _chip_width(words, cost)
    fill = RATING_FILLS[Rating.FAIR] if placed else WHITE
    draw.rounded_rectangle((right - width, middle - height / 2, right, middle + height / 2), radius=height / 2,
                           fill=fill, outline=None if placed else RULE, width=0 if placed else 4)
    draw.text((right - width + pad, middle), words, font=face, fill=INK, anchor="lm")
    if cost:
        _cost_run(draw, cost, right - pad, middle)


def _upgrade_chip_width(catalog: Catalog, brief: BoardBrief, slug: str, words: str) -> float:
    if slug in brief.queued:
        return _chip_width(UNDER_CONSTRUCTION)
    return _chip_width(words, catalog.upgrades[slug].cost)


def _upgrade_chip(draw, catalog: Catalog, brief: BoardBrief, slug: str, right: float, middle: float,
                  words: str = "Build", height: float = 76) -> None:
    if slug in brief.queued:
        _state_chip(draw, UNDER_CONSTRUCTION, right, middle, placed=True, height=height)
    else:
        _state_chip(draw, words, right, middle, cost=catalog.upgrades[slug].cost, height=height)


def _base_upgrades(draw, catalog: Catalog, brief: BoardBrief, y: float) -> float:
    """The upgrades of the base itself, of no facility -- the Command and
    Control CPU, which opens attack spot C (TNP 2.4, 2.5) -- **each one
    pill**, its name, what it does and its cost, or that it is under
    construction or built, together (the author, 2026-12-21); the y under them."""
    name_face, face, pad, gap, height = font(BOARD_SMALL), font(BOARD_SMALL, bold=False), 30, 24, 84
    for slug, upgrade in catalog.upgrades.items():
        if upgrade.kind != "base":
            continue
        does = "opens attack spot C"
        state = "Built" if slug in brief.built else UNDER_CONSTRUCTION if slug in brief.queued else None
        fill = {"Built": RATING_FILLS[Rating.STRONG], UNDER_CONSTRUCTION: RATING_FILLS[Rating.FAIR]}.get(state, WHITE)
        end_w = name_face.getlength(state) if state else _cost_width(upgrade.cost)
        name_w = name_face.getlength(upgrade.name)
        width = 2 * pad + name_w + 14 + face.getlength(does) + gap + end_w
        draw.rounded_rectangle((BOARD_PAD, y, BOARD_PAD + width, y + height), radius=height / 2, fill=fill,
                               outline=None if state else RULE, width=0 if state else 4)
        middle, right = y + height / 2, BOARD_PAD + width - pad
        draw.text((BOARD_PAD + pad, middle), upgrade.name, font=name_face, fill=INK, anchor="lm")
        draw.text((BOARD_PAD + pad + name_w + 14, middle), does, font=face, fill=INK, anchor="lm")
        if state:
            draw.text((right, middle), state, font=name_face, fill=INK, anchor="rm")
        else:
            _cost_run(draw, upgrade.cost, right, middle)
        y += height + BOARD_GAP
    return y


def _available_strip(draw, catalog: Catalog, brief: BoardBrief, y: float) -> float:
    """The seat's **available** units (TNP 2.3) -- at its base, ready to
    deploy -- how many of each and of how many it has; the y under it."""
    draw.line((BOARD_PAD, y, BOARD_WIDTH - BOARD_PAD, y), fill=INK, width=4)
    y += 14
    total, have = sum(brief.available.values()), sum(brief.have.values())
    title = font(56)
    draw.text((BOARD_PAD, y + 40), "Available units", font=title, fill=INK, anchor="lm")
    counted = f"all {have}" if total == have else f"{total} of the {have} you have"
    draw.text((BOARD_PAD + title.getlength("Available units") + 26, y + 40), counted,
              font=font(BOARD_SMALL, bold=False), fill=SOFT_INK, anchor="lm")
    y += 84
    face, x = font(BOARD_SMALL, bold=False), BOARD_PAD
    drawn = False
    for slug, unit in catalog.units.items():
        count = int(brief.available.get(slug, 0))
        if not count:
            continue
        width = BAY_COUNT + 16 + face.getlength(unit.name)
        if drawn and x + width > BOARD_WIDTH - BOARD_PAD:
            x, y = BOARD_PAD, y + 84
        _count_square(draw, unit, count, x, y + 38)
        draw.text((x + BAY_COUNT + 16, y + 38), unit.name, font=face, fill=INK, anchor="lm")
        x += width + 44
        drawn = True
    return y + 76 if drawn else y


def _dashed_box(draw, box, colour, dash: int = 8, width: int = 2) -> None:
    left, top, right, bottom = box
    for start in range(int(left), int(right), dash * 2):
        end = min(start + dash, right)
        draw.line((start, top, end, top), fill=colour, width=width)
        draw.line((start, bottom, end, bottom), fill=colour, width=width)
    for start in range(int(top), int(bottom), dash * 2):
        end = min(start + dash, bottom)
        draw.line((left, start, left, end), fill=colour, width=width)
        draw.line((right, start, right, end), fill=colour, width=width)


# ============================================================================
# The battle
# ============================================================================

BATTLE_WIDTH = 1720
BATTLE_PAD = 40
TILE_H = 150
TILE_GAP = 14
BASE_CARD_W = 190
#: The rows' names, left of the line.
LABEL_W = 150
TRAY_H = 60
FOOTER_LINE = 40


def _area_words(catalog: Catalog, slug: str) -> str:
    area = catalog.areas[slug]
    return f"Territory {area.number}" if area.number is not None else area.name


def render_battle(catalog: Catalog, battle: BattleState) -> bytes:
    """A battle as it stands, as PNG bytes: the attacker above the middle
    line and the defender below it (the author, 2026-11-06), each seat's
    flanking forces on the outside of its front row."""
    base = catalog.areas[battle.territory].is_base
    bottom_seat = battle.defender or SEATS[1]
    top_seat = battle.attacker or lines.other(bottom_seat)

    rows_y = {}
    y = BATTLE_PAD + 160
    rows_y["top_tray"] = y
    y += TRAY_H + 12
    rows_y["top_flank"] = y
    y += TILE_H + 12
    rows_y["top_front"] = y
    y += TILE_H + 6
    rows_y["middle"] = y
    y += 36
    rows_y["bottom_front"] = y
    y += TILE_H + 12
    rows_y["bottom_flank"] = y
    y += TILE_H + 12
    rows_y["bottom_tray"] = y
    y += TRAY_H + 20
    footer_y = y
    footer_rows = _battle_footer_rows(catalog, battle)
    height = footer_y + FOOTER_LINE * len(footer_rows) + BATTLE_PAD

    image = Image.new("RGB", (BATTLE_WIDTH, height), WHITE)
    draw = ImageDraw.Draw(image)
    _battle_header(draw, catalog, battle)

    # The line's field.
    field_left = BATTLE_PAD + LABEL_W + (BASE_CARD_W + 20 if base else 0)
    field_right = BATTLE_WIDTH - BATTLE_PAD - 12 - (BASE_CARD_W + 20 if base else 0)
    draw.rounded_rectangle((BATTLE_PAD, rows_y["top_flank"] - 10, BATTLE_WIDTH - BATTLE_PAD,
                            rows_y["bottom_flank"] + TILE_H + 10), radius=14, fill=WHITE, outline=RULE, width=2)
    middle = rows_y["middle"] + 15
    draw.line((BATTLE_PAD + 12, middle, BATTLE_WIDTH - BATTLE_PAD - 12, middle), fill=RULE, width=3)

    # Each row named at its left: whose it is, and which.
    for seat, front_row, flank_row in (
        (top_seat, "top_front", "top_flank"), (bottom_seat, "bottom_front", "bottom_flank"),
    ):
        ink = SEAT_COLOURS[seat]["ink"]
        role = "attacks" if seat == battle.attacker else "defends" if seat == battle.defender else ""
        for row, words in ((front_row, "in front"), (flank_row, "flanking")):
            middle_y = rows_y[row] + TILE_H / 2
            draw.text((BATTLE_PAD + 16, middle_y - 24), seat.title(), font=font(24), fill=ink, anchor="lm")
            draw.text((BATTLE_PAD + 16, middle_y + 6), words, font=font(18, bold=False), fill=SOFT_INK, anchor="lm")
            if role and row == front_row:
                draw.text((BATTLE_PAD + 16, middle_y + 32), role, font=font(18, bold=False), fill=SOFT_INK,
                          anchor="lm")

    count = max(1, len(battle.line))
    column_w = min(280, (field_right - field_left - TILE_GAP * (count - 1)) / count)
    span = column_w * count + TILE_GAP * (count - 1)
    start = field_left + (field_right - field_left - span) / 2
    for index, column in enumerate(battle.line):
        cx = start + index * (column_w + TILE_GAP)
        number = str(index + 1)
        number_face = font(20)
        number_w = number_face.getlength(number) + 20
        draw.rectangle((cx + column_w / 2 - number_w / 2, middle - 14, cx + column_w / 2 + number_w / 2, middle + 14),
                       fill=WHITE)
        draw.text((cx + column_w / 2, middle), number, font=number_face, fill=MUTED, anchor="mm")
        for seat, front_row, flank_row in (
            (top_seat, "top_front", "top_flank"), (bottom_seat, "bottom_front", "bottom_flank"),
        ):
            ident = column.front.get(seat)
            if ident is not None:
                _force_tile(draw, catalog, battle, ident, (cx, rows_y[front_row], column_w, TILE_H))
            flankers = column.flankers(seat)
            if flankers:
                share = (column_w - 8 * (len(flankers) - 1)) / len(flankers)
                for number_in, flanker in enumerate(flankers):
                    _force_tile(draw, catalog, battle, flanker,
                                (cx + number_in * (share + 8), rows_y[flank_row], share, TILE_H), flanking=True)
    if not battle.line:
        draw.text(((field_left + field_right) / 2, middle - 50), "The line is not placed yet",
                  font=font(26, bold=False), fill=MUTED, anchor="mm")

    if base:
        defender_row = "bottom_front" if bottom_seat == battle.defender else "top_front"
        ends = ((BASE_LEFT, BATTLE_PAD + LABEL_W),
                (BASE_RIGHT, BATTLE_WIDTH - BATTLE_PAD - 12 - BASE_CARD_W))
        for target, left in ends:
            _base_card(draw, battle, target, (left, rows_y[defender_row], BASE_CARD_W, TILE_H))

    # The forces not in the line.
    tray_face, pill_face = font(22), font(20)
    for seat, row in ((top_seat, "top_tray"), (bottom_seat, "bottom_tray")):
        waiting = list(lines.unplaced(battle, seat))
        colours = SEAT_COLOURS[seat]
        x = BATTLE_PAD
        label = f"{_seat_word(seat)}, not placed:" if waiting else f"{_seat_word(seat)}: every force placed"
        draw.text((x, rows_y[row] + TRAY_H / 2), label, font=tray_face, fill=colours["ink"], anchor="lm")
        x += tray_face.getlength(label) + 14
        for found in waiting:
            words = f"{found.count} {catalog.name(found.unit)}"
            if found.damaged:
                words += f" ({found.damaged} damaged)"
            x += _pill(draw, x, rows_y[row] + 10, words, pill_face, fill=colours["held"], ink=colours["ink"],
                       height=40, outline=colours["strong"]) + 10

    for index, (words, ink) in enumerate(footer_rows):
        draw.text((BATTLE_PAD, footer_y + FOOTER_LINE * index + 16), words,
                  font=font(24, bold=index == 0 and ink == HIT), fill=ink, anchor="lm")
    return _png(image)


def _battle_header(draw, catalog: Catalog, battle: BattleState) -> None:
    draw.text((BATTLE_PAD, BATTLE_PAD + 18), "THE NEW PROJECT · BATTLE", font=font(20), fill=MUTED, anchor="ls")
    draw.text((BATTLE_PAD, BATTLE_PAD + 78), f"The battle for {_area_words(catalog, battle.territory)}",
              font=font(52), fill=INK, anchor="ls")

    # The round track (TNP 6.4): six rounds, this one filled.
    size, gap = 54, 12
    right = BATTLE_WIDTH - BATTLE_PAD
    left = right - ROUNDS * size - (ROUNDS - 1) * gap
    draw.text((left, BATTLE_PAD + 18), "ROUND", font=font(18), fill=MUTED, anchor="ls")
    for number in range(1, ROUNDS + 1):
        x = left + (number - 1) * (size + gap)
        box = (x, BATTLE_PAD + 30, x + size, BATTLE_PAD + 30 + size)
        if number == battle.round and battle.outcome is None:
            draw.ellipse(box, fill=INK)
            ink = WHITE
        elif number < battle.round or (battle.outcome is not None and number <= battle.round):
            draw.ellipse(box, fill=SPENT)
            ink = SOFT_INK
        else:
            draw.ellipse(box, fill=WHITE, outline=RULE, width=3)
            ink = SOFT_INK
        draw.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), str(number), font=font(24), fill=ink, anchor="mm")

    # Who attacks, who defends, the advantage and the group rolling.
    y = BATTLE_PAD + 126
    x = BATTLE_PAD
    face = font(24)
    parts = []
    if battle.attacker:
        parts.append((f"{_seat_word(battle.attacker)} attacks", SEAT_COLOURS[battle.attacker]))
    if battle.defender:
        parts.append((f"{_seat_word(battle.defender)} defends", SEAT_COLOURS[battle.defender]))
    for words, colours in parts:
        draw.ellipse((x, y - 10, x + 20, y + 10), fill=colours["strong"])
        x += 30
        draw.text((x, y), words, font=face, fill=colours["ink"], anchor="lm")
        x += face.getlength(words) + 32
    extras = []
    if battle.advantage:
        extras.append(f"Scouting advantage: {_seat_word(battle.advantage['seat'])} by {battle.advantage['by']}")
    if battle.group is not None and battle.phase in (lines.DAMAGE, lines.LOSSES):
        extras.append(f"Initiative {battle.group} rolling")
    if extras:
        draw.text((x, y), " · ".join(extras), font=font(24, bold=False), fill=SOFT_INK, anchor="lm")


def _force_tile(draw, catalog: Catalog, battle: BattleState, ident: str,
                box: tuple[float, float, float, float], flanking: bool = False) -> None:
    """A force: its unit, its count, its damage, and this group's hits
    on it."""
    x, y, width, height = box
    found = battle.force(ident)
    unit = catalog.units[found.unit]
    colours = SEAT_COLOURS[found.seat]
    type_colour, type_ink = TYPE_COLOURS[unit.type]
    draw.rounded_rectangle((x, y, x + width, y + height), radius=10, fill=colours["held"],
                           outline=colours["strong"], width=3)
    draw.rounded_rectangle((x + 3, y + 3, x + 13, y + height - 3), radius=4, fill=type_colour)
    count_face = font(48)
    count = str(found.count)
    count_w = count_face.getlength(count)
    draw.text((x + width - 14, y + 34), count, font=count_face, fill=INK, anchor="rm")
    name_face = font(23)
    draw.text((x + 24, y + 24), _fit(unit.name, name_face, width - count_w - 46), font=name_face, fill=INK,
              anchor="lm")
    words = f"{TYPE_WORDS[unit.type]} · init {unit.initiative}"
    draw.text((x + 24, y + 54), _fit(words, font(18), width - count_w - 46), font=font(18), fill=type_ink,
              anchor="lm")

    chips = []
    if found.damaged:
        chips.append((f"{found.damaged} damaged", DAMAGE_FILL, HIT))
    hits = battle.hits.get(ident, 0)
    if hits:
        chips.append((f"{hits} hit{'s' if hits != 1 else ''}", HIT, WHITE))
    removed = battle.removals.get(ident, 0)
    if removed:
        chips.append((f"{removed} removed", HIT, WHITE))
    leaving = battle.leaving.get(ident, 0)
    if leaving:
        chips.append((f"{leaving} retreating", SPENT, INK))
    if ident in battle.rolled:
        chips.append(("rolled", SPENT, INK))
    if found.count == 0:
        chips = [("destroyed", INK, WHITE)]
    cursor, row_y = x + 24, y + 80
    face, chip_h = font(18), 30
    for words, fill, ink in chips:
        chip_w = _pill_width(words, face, chip_h, pad=10)
        if cursor > x + 24 and cursor + chip_w > x + width - 8:
            cursor = x + 24
            row_y += chip_h + 6
        if row_y + chip_h > y + height - 4:
            break
        _pill(draw, cursor, row_y, words, face, fill=fill, ink=ink, height=chip_h, pad=10)
        cursor += chip_w + 6


def _base_card(draw, battle: BattleState, target: str, box) -> None:
    """A base card at an end of the line (TNP 6.9): attacked as
    armored, and this group's hits on it."""
    x, y, width, height = box
    colours = SEAT_COLOURS[battle.defender] if battle.defender else {"strong": INK, "base": SPENT, "ink": INK}
    draw.rounded_rectangle((x, y, x + width, y + height), radius=10, fill=colours["base"],
                           outline=colours["strong"], width=3)
    if battle.defender:
        _shield(draw, battle.defender, (x + 14, y + 14), 42)
    draw.text((x + 60, y + 28), "Base card", font=font(22), fill=colours["ink"], anchor="lm")
    draw.text((x + 60, y + 54), "left end" if target == BASE_LEFT else "right end", font=font(18, bold=False),
              fill=colours["ink"], anchor="lm")
    draw.text((x + 14, y + 88), "Armored", font=font(18), fill=TYPE_COLOURS[UnitType.ARMORED][1], anchor="lm")
    hits = battle.hits.get(target, 0)
    if hits:
        _pill(draw, x + 14, y + 106, f"{hits} hit{'s' if hits != 1 else ''}", font(18), fill=HIT, ink=WHITE,
              height=30, pad=10)


def _battle_footer_rows(catalog: Catalog, battle: BattleState) -> list[tuple[str, tuple]]:
    """The lines under the line: how it ended, the base's structures,
    what the base card destroyed and the units gone home."""
    rows: list[tuple[str, tuple]] = []
    if battle.outcome is not None:
        outcome = battle.outcome
        if outcome.get("winner") is None:
            rows.append(("Both sides destroyed: nobody wins the battle.", HIT))
        elif outcome.get("base_fallen"):
            rows.append((f"{_seat_word(outcome['winner'])} wins, and the base falls.", HIT))
        else:
            rows.append((f"{_seat_word(outcome['winner'])} wins the battle.", HIT))
    if battle.structures is not None:
        names = [catalog.name(slug) for key in ("facilities", "upgrades") for slug in battle.structures.get(key, [])]
        rows.append(("The base: " + (", ".join(names) or "nothing left"), INK))
    if battle.destroyed:
        rows.append((f"Destroyed by the base card: {catalog.name(battle.destroyed)}", HIT))
    for seat, units in battle.withdrawn.items():
        words = _units_words(catalog, {unit: row.get("count", 0) for unit, row in units.items()})
        rows.append((f"{_seat_word(seat)} retreated home: {words}", SEAT_COLOURS[seat]["ink"]))
    return rows


__all__ = ["crossing_areas", "render_battle", "render_board", "render_map"]
