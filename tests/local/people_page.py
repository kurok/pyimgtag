"""Draw faces and a People page for the tests of ``faces capture-names``.

The faces are drawings, so no photo of a person is needed. The face models of
the [face] extra find them and tell them apart: the three in ``PEOPLE`` are 0.61
or more apart at tile sizes from 150 to 600 pixels, and one person at two sizes
0.17 or less. They say nothing about how well photos of real people work.

The page has the layout of Photos 12 (sidebar, title, square tiles, the name over
the lower left of the picture) or the older one with the name under the tile.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

#: The font of macOS, and of the names in Photos.
FONT = "/System/Library/Fonts/SFNS.ttf"
_SIDEBAR = ("Library", "Collections", "Favorites", "Map", "People & Pets", "Recently Deleted")

PEOPLE: dict[str, dict[str, Any]] = {
    "alice": {
        "skin": (215, 170, 140),
        "hair": (20, 15, 15),
        "wide": 1.1,
        "eyes": 0.8,
        "nose": 1.4,
        "mouth": 1.0,
        "long_hair": True,
    },
    "bo": {
        "skin": (120, 80, 60),
        "hair": (60, 45, 35),
        "wide": 0.92,
        "eyes": 0.8,
        "nose": 0.7,
        "mouth": 1.0,
        "beard": True,
    },
    "stranger": {
        "skin": (215, 170, 140),
        "hair": (220, 190, 110),
        "wide": 0.92,
        "eyes": 1.25,
        "nose": 0.7,
        "mouth": 1.4,
        "beard": True,
    },
}


def draw_face(
    who: str, background: tuple[int, int, int] = (120, 140, 160), shift: int = 0
) -> Image.Image:
    """Draw one of ``PEOPLE``. Another background and shift make another photo."""
    look = PEOPLE[who]
    wide, eyes, nose, mouth = (look[name] for name in ("wide", "eyes", "nose", "mouth"))
    skin, hair = look["skin"], look["hair"]
    shade = tuple(int(part * 0.72) for part in skin)
    middle = 300 + shift
    picture = Image.new("RGB", (600, 600), background)
    draw = ImageDraw.Draw(picture)

    def oval(x: float, y: float, width: float, height: float, colour: tuple[int, ...]) -> None:
        x += middle
        draw.ellipse((x - width, y - height, x + width, y + height), fill=colour)

    if look.get("long_hair"):
        oval(0, 300, 175 * wide, 235, hair)
        draw.rectangle((middle - 175 * wide, 300, middle + 175 * wide, 560), fill=hair)
    draw.rectangle((middle - 55, 420, middle + 55, 600), fill=shade)  # neck
    oval(0, 670, 230, 130, (60, 60, 90))  # shoulders
    oval(0, 240, 150 * wide, 170, hair)
    oval(0, 300, 132 * wide, 175, skin)
    for side in (-1, 1):
        eye = side * 55 * wide
        oval(side * 135 * wide, 310, 18, 35, shade)  # ear
        oval(eye, 275, 34, 24, shade)
        oval(eye, 278, 26 * eyes, 13 * eyes, (245, 245, 245))
        oval(eye, 278, 12 * eyes, 12 * eyes, (50, 35, 25))
        oval(eye, 278, 5, 5, (0, 0, 0))
        draw.line((middle + eye - 32, 244, middle + eye + 32, 244), fill=hair, width=4)
    bridge, tip = (middle - 8, 290, middle + 8, 290), 24 * nose
    draw.polygon((*bridge, middle + tip, 352, middle - tip, 352), fill=shade)
    for side in (-12, 12):
        oval(side * nose, 354, 8, 5, (60, 30, 30))
    if look.get("beard"):
        box = (middle - 125 * wide, 260, middle + 125 * wide, 480)
        draw.pieslice(box, 20, 160, fill=hair)
    oval(0, 405, 48 * mouth, 15, (150, 60, 60))
    draw.line((middle - 48 * mouth, 405, middle + 48 * mouth, 405), fill=(80, 20, 20), width=5)
    return picture.filter(ImageFilter.GaussianBlur(4))


def draw_page(
    path: Path,
    tiles: list[tuple[str | None, str | None]],
    *,
    columns: int = 4,
    size: int = 480,
    over_picture: bool = True,
) -> Path:
    """Draw a People page with ``(person, name)`` tiles; no person gives a pet's tile."""
    gap, sidebar, top = 32, 440, 200
    row = size + gap + (0 if over_picture else 60)
    left = sidebar + gap
    rows = -(-len(tiles) // columns)
    page = Image.new("RGB", (left + columns * (size + gap), top + rows * row), "white")
    draw = ImageDraw.Draw(page)
    draw.rectangle((0, 0, sidebar, page.height), fill=(238, 238, 240))
    for index, entry in enumerate(_SIDEBAR):
        draw.text((60, 120 + index * 56), entry, (40, 40, 40), ImageFont.truetype(FONT, 26))
    draw.text((left, 70), "People & Pets", "black", ImageFont.truetype(FONT, 44))
    font = ImageFont.truetype(FONT, 30)
    for index, (who, name) in enumerate(tiles):
        x, y = left + index % columns * (size + gap), top + index // columns * row
        tile = draw_face(who) if who else Image.new("RGB", (600, 600), (110, 140, 90))
        tile = tile.resize((size, size), Image.Resampling.LANCZOS)
        if name and over_picture:  # Photos darkens the picture behind the name
            dark = Image.linear_gradient("L").resize((size, size // 3)).point(lambda v: v * 0.6)
            tile.paste((0, 0, 0), (0, size - size // 3), dark)
        page.paste(tile, (x, y))
        if name and over_picture:
            draw.text((x + 20, y + size - 50), name, "white", font)
        elif name:
            draw.text((x + size / 2, y + size + 30), name, "black", font, anchor="mm")
    page.save(path)
    return path
