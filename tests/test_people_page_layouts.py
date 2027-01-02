"""``pair_faces_with_names`` over many layouts of the People page of Photos 12.

The pages are computed, not drawn: face boxes and texts as the detector and
Vision give them. The sizes come from captures of Photos 12.0, in points. A wrong
name on a group of photos is worse than a missing one, so the first thing that
every page is checked for is that no face has a text that is not its own name.
"""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass, field

import pytest

from pyimgtag.face.ocr import OcrText, pair_faces_with_names

FOOTER = "Finding People"
_LEFT, _GAP, _MARGIN = 250, 17, 34
_TILES = (139, 170, 216, 260, 320, 360)
_WINDOWS = (760, 932, 1200, 1237, 1440, 1900)


@dataclass
class Page:
    """Tiles in rows. ``n`` named, ``u`` unnamed, ``p`` a named pet, ``m`` named, face missed."""

    tiles: str
    tile: int = 170
    window: int = 1200
    #: How far a face box is from its usual place and size, as a share of the tile.
    jitter: float = 0.0
    #: The last row is cut off below the faces: no names there, and no footer.
    cut: bool = False
    seed: int = 0
    faces: list[tuple[float, float, float, float]] = field(default_factory=list)
    texts: list[OcrText] = field(default_factory=list)
    own: dict[int, str | None] = field(default_factory=dict)

    @property
    def columns(self) -> int:
        return max((self.window - _LEFT - _MARGIN + _GAP) // (self.tile + _GAP), 1)

    def __post_init__(self) -> None:
        rng = random.Random(f"{self.tiles}{self.tile}{self.window}{self.seed}")
        rows = -(-len(self.tiles) // self.columns)
        height = self.tile * 4 / 3
        end = 353 + rows * (height + _GAP) - _GAP
        total = end + 60

        def text(words: str, x: float, middle: float, high: float) -> None:
            high *= rng.uniform(0.9, 1.4)
            width = 7.0 * len(words)
            middle += rng.uniform(-1.5, 1.5)
            box = (x / self.window, (middle - high / 2) / total)
            self.texts.append(OcrText(words, *box, width / self.window, high / total))

        for line in range(40):  # a long sidebar, beside every row
            text("Recently Deleted", 46, 68 + 32 * line, 13)
        text("People", _LEFT, 316, 18)
        for index, kind in enumerate(self.tiles):
            row, column = divmod(index, self.columns)
            left, top = _LEFT + column * (self.tile + _GAP), 353 + row * (height + _GAP)
            name = None if kind == "u" else f"Name {index}"
            hidden = self.cut and row == rows - 1
            if name and not hidden:
                text(name, left + 12, top + height - 21, 13)
            if kind in "nu":
                size = self.tile * (rng.choice((0.63, 0.7, 0.76)) if self.jitter else 0.7)
                x = left + self.tile * (0.5 + rng.uniform(-self.jitter, self.jitter))
                y = top + height * 0.53 + self.tile * rng.uniform(-self.jitter, self.jitter)
                self.own[len(self.faces)] = None if hidden else name
                box = (x - size / 2) / self.window, (y - size / 2) / total
                self.faces.append((*box, size / self.window, size / total))
        if not self.cut:
            width = 7.0 * len(FOOTER)
            middle = (_LEFT + self.window - _MARGIN) / 2
            text(FOOTER, middle - width / 2, end + 37, 13)

    def check(self) -> int:
        """Fail on a wrong name; return how many names are missing."""
        found = dict(pair_faces_with_names(self.faces, self.texts))
        wrong = {face: name for face, name in found.items() if name != self.own[face]}
        assert not wrong, (self.tiles, self.tile, self.window, self.columns, self.seed, wrong)
        return sum(1 for face, name in self.own.items() if name and face not in found)


@pytest.mark.parametrize("window", _WINDOWS)
@pytest.mark.parametrize("tile", _TILES)
def test_every_pattern_of_a_short_page(tile: int, window: int) -> None:
    for length in range(1, 6):
        for tiles in itertools.product("nupm", repeat=length):
            page = Page("".join(tiles), tile, window)
            # Pages where no found face has a name are in the last two tests.
            if "n" in tiles:
                assert page.check() == 0, page


@pytest.mark.parametrize("window", _WINDOWS)
@pytest.mark.parametrize("tile", _TILES)
@pytest.mark.parametrize("cut", [False, True], ids=["whole", "cut-off"])
def test_pages_with_several_rows(tile: int, window: int, cut: bool) -> None:
    rng = random.Random(f"{tile}{window}{cut}")
    for seed in range(60):
        size = Page("n", tile, window).columns * rng.randint(1, 4) + rng.randint(1, 5)
        weights = rng.choice([(8, 1, 1, 1), (1, 1, 1, 1), (1, 8, 1, 1)])
        tiles = "n" + "".join(rng.choices("nupm", weights, k=size))
        page = Page(tiles, tile, window, cut=cut, seed=seed)
        assert page.check() == 0, page


@pytest.mark.parametrize("tile", _TILES)
def test_uneven_face_boxes_may_cost_a_name_but_give_no_wrong_one(tile: int) -> None:
    rng = random.Random(tile)
    missing = names = 0
    for seed in range(600):
        weights = rng.choice([(8, 1, 1, 1), (1, 1, 1, 1), (1, 8, 1, 1)])
        tiles = "n" + "".join(rng.choices("nupm", weights, k=rng.randint(0, 16)))
        page = Page(tiles, tile, rng.choice(_WINDOWS), jitter=0.08, seed=seed)
        missing += page.check()
        names += sum(1 for name in page.own.values() if name)
    assert missing <= names * 0.01


@pytest.mark.parametrize("window", _WINDOWS)
@pytest.mark.parametrize("tile", _TILES)
def test_the_only_names_are_on_tiles_without_a_found_face(tile: int, window: int) -> None:
    for length in range(2, 6):
        for tiles in itertools.product("upm", repeat=length):
            if "u" in tiles and set(tiles) != {"u"}:
                Page("".join(tiles), tile, window).check()


@pytest.mark.parametrize("window", _WINDOWS)
@pytest.mark.parametrize("tile", [139, 170, 216, 260])
def test_a_page_without_any_name(tile: int, window: int) -> None:
    for length in range(1, 16):
        Page("u" * length, tile, window).check()


@pytest.mark.parametrize("tile", _TILES)
def test_uneven_face_boxes_on_a_page_without_any_name(tile: int) -> None:
    # On the captures the boxes are up to 5 % of a tile off in height.
    rng = random.Random(tile)
    for seed in range(1500):
        tiles = "u" * rng.randint(1, 16)
        Page(tiles, tile, rng.choice(_WINDOWS), jitter=0.05, seed=seed).check()
