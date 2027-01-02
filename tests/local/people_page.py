"""Draw faces and a People page for the tests of ``faces capture-names``.

The faces are drawings, so no photo of a person is needed. The face models of
the [face] extra find them and tell them apart: the three in ``PEOPLE`` are 0.61
or more apart at tile sizes from 150 to 600 pixels, and one person at two sizes
0.17 or less. They say nothing about how well photos of real people work.

The page copies a real one of Photos 12.0 at twice the size, as on a Retina
display: sidebar, *Groups*, upright tiles with the name over the lower left of the
picture, and "Finding People" below the last row. The other layout has square
tiles with the name under them.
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
    columns: int = 5,
    width: int = 320,
    over_picture: bool = True,
    room: int | None = None,
) -> Path:
    """Draw a People page with ``(person, name)`` tiles; no person gives a pet's tile.

    *room* is the width of the page beside the sidebar, in place of that of the
    columns; "Finding People" is in the middle of it. The face detector misses a
    drawn face at some widths. At 320 it finds all three.
    """
    gap, sidebar, top = 34, 432, 700
    left = sidebar + 68
    height = width * 4 // 3 if over_picture else width
    row = height + (gap if over_picture else 2 * gap + 20)
    bottom = top - (-len(tiles) // columns) * row
    right = left + (columns * (width + gap) if room is None else room)
    page = Image.new("RGB", (right, bottom + 140), "white")
    draw = ImageDraw.Draw(page)
    draw.rectangle((0, 0, sidebar, page.height), fill=(238, 238, 240))
    for index, entry in enumerate(_SIDEBAR):
        draw.text((90, 120 + index * 64), entry, (40, 40, 40), ImageFont.truetype(FONT, 26))
    title, font = ImageFont.truetype(FONT, 36), ImageFont.truetype(FONT, 26)
    draw.text((left, 140), "Groups", "black", title)
    draw.text((left + 40, 410), "No Groups Available", (120, 120, 120), font)
    draw.text((left, 610), "People", "black", title)
    for index, (who, name) in enumerate(tiles):
        x, y = left + index % columns * (width + gap), top + index // columns * row
        tile = Image.new("RGB", (width, height), (110, 140, 90))
        if who:
            crop = (110, 70, 490, 577) if over_picture else (110, 130, 490, 510)
            size = (width, height)
            tile = draw_face(who).crop(crop).resize(size, Image.Resampling.LANCZOS)
        if over_picture:  # Photos darkens the lower part of the picture
            shade = Image.linear_gradient("L").resize((width, height // 2))
            tile.paste((0, 0, 0), (0, height - height // 2), shade.point(lambda v: v * 0.5))
        page.paste(tile, (x, y))
        if name and over_picture:
            draw.text((x + 24, y + height - 42), name, "white", font, anchor="lm")
        elif name:
            draw.text((x + width / 2, y + height + 34), name, "black", font, anchor="mm")
    middle = (left + page.width) / 2
    draw.text((middle, bottom + 74), "Finding People", (120, 120, 120), font, anchor="mm")
    page.save(path)
    return path
