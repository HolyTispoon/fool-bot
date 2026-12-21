#!/usr/bin/env python3
"""
Draw TNP's resource emoji into tnp/images/emoji/.

    python3 scripts/render_tnp_emoji.py --out /tmp/tnp-emoji
    python3 scripts/render_tnp_emoji.py --out tnp/images/emoji

`tnp_material` and `tnp_gold`: the board's own marks (`tnp/render.py`),
128 px on a transparent ground, which `cogs/tnp_helpers.py`'s
`TnpTokens` writes a pool with. **Uploading is a manual step**:
fool-bot's application, the "Emojis" tab in the Developer Portal, the
name the file's. Until then a plain character stands in for each.
`tnp.png`, the hub's, is not this script's.
"""

import argparse
import sys
from pathlib import Path

from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from tnp.render import _icon  # noqa: E402

SIZE, SUPERSAMPLE = 128, 4


def mark(kind: str) -> Image.Image:
    """The board's mark, cropped to itself and centred, a margin round it."""
    large = SIZE * SUPERSAMPLE
    drawn = Image.new("RGBA", (large, large), (0, 0, 0, 0))
    _icon(ImageDraw.Draw(drawn), kind, (0, 0), large)
    drawn = drawn.crop(drawn.getbbox())
    room = SIZE - 12
    scale = room / max(drawn.size)
    drawn = drawn.resize((round(drawn.width * scale), round(drawn.height * scale)), Image.LANCZOS)
    image = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    image.paste(drawn, ((SIZE - drawn.width) // 2, (SIZE - drawn.height) // 2))
    return image


def main() -> None:
    parser = argparse.ArgumentParser(description="Draw TNP's resource emoji.")
    parser.add_argument("--out", type=Path, required=True, help="the folder to write the PNGs into")
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    for name, kind in (("tnp_material", "materials"), ("tnp_gold", "gold")):
        mark(kind).save(out / f"{name}.png")
        print(out / f"{name}.png")


if __name__ == "__main__":
    main()
