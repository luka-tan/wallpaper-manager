"""The interface's colours, font, icons and style sheet (wallpaper_manager/theme.py)."""

import re
from pathlib import Path

import pytest
from PySide6.QtGui import QColor, QFont, QFontInfo

from wallpaper_manager import theme
from wallpaper_manager.theme import FALLBACK, Colors
from wallpaper_manager.window import WallpaperWindow

PACKAGE = Path(theme.__file__).parent

WARM = {
    "background": "#14140E",
    "surface": "#1c1c14",
    "container": "#2f2f20",
    "accent": "#d9c878",
    "on_accent": "#2a2305",
}


def luminance(color: str) -> float:
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    red, green, blue = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first: str, second: str) -> float:
    light, dark = sorted((luminance(first), luminance(second)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


@pytest.fixture
def window(qapp, db):
    window = WallpaperWindow(db)
    yield window
    window.close()
    window.deleteLater()


# Colours


def test_fallback_colours_are_the_validated_ones() -> None:
    assert FALLBACK == Colors(
        background="#0f1418",
        surface="#151c22",
        container="#233039",
        accent="#8cc8e8",
        on_accent="#06222f",
        text="#f2f3f5",
        text_secondary="#a3aab2",
    )


def test_fallback_colours_are_readable() -> None:
    for back in (FALLBACK.background, FALLBACK.surface, FALLBACK.container):
        assert contrast(FALLBACK.text, back) >= 7
        assert contrast(FALLBACK.text_secondary, back) >= 4.5
    assert contrast(FALLBACK.on_accent, FALLBACK.accent) >= 7


def test_colours_from_a_mapping_keep_the_text_colours() -> None:
    colors = Colors.from_mapping(WARM)

    assert colors.background == "#14140e" and colors.accent == "#d9c878"
    assert colors.text == FALLBACK.text


@pytest.mark.parametrize("bad", [None, "", "red", "#12345", "#12345g", "#1234567", 5, "#123456; }"])
def test_one_invalid_colour_gives_the_whole_fallback(bad) -> None:
    assert Colors.from_mapping({**WARM, "accent": bad}) == FALLBACK


def test_missing_colour_gives_the_fallback() -> None:
    assert Colors.from_mapping({}) == FALLBACK


def test_mix() -> None:
    assert theme.mix("#000000", "#ffffff", 0) == "#000000"
    assert theme.mix("#000000", "#ffffff", 1) == "#ffffff"
    assert theme.mix("#000000", "#ff8000", 0.5) == "#804000"


def test_no_colour_is_written_outside_the_theme() -> None:
    pattern = re.compile(r"#[0-9a-fA-F]{6}\b|rgba?\(")

    for path in PACKAGE.glob("*.py"):
        if path.name != "theme.py":
            assert not pattern.search(path.read_text(encoding="utf-8")), path.name


def test_style_sheet_is_complete_and_uses_the_given_colours() -> None:
    style = theme.style_sheet(Colors.from_mapping(WARM))

    assert "$" not in style
    assert WARM["accent"] in style
    assert FALLBACK.accent not in style and FALLBACK.surface not in style


# Font


def test_inter_is_bundled_with_its_licence_and_used(window) -> None:
    assert theme.load_font()
    assert "SIL Open Font License" in (theme.FONT_DIR / "LICENSE-Inter.txt").read_text()

    window.details.apply_button.ensurePolished()
    assert QFontInfo(window.details.apply_button.font()).family() == "Inter"

    for weight in (QFont.Weight.Normal, QFont.Weight.Medium, QFont.Weight.DemiBold):
        info = QFontInfo(QFont("Inter", 13, weight))
        assert (info.family(), info.weight()) == ("Inter", weight)


def test_missing_font_is_not_an_error(qapp, monkeypatch, tmp_path, caplog) -> None:
    monkeypatch.setattr(theme, "FONT_DIR", tmp_path)

    assert theme.load_font.__wrapped__() is False
    assert "system font" in caplog.text


# Icons


@pytest.mark.parametrize("path", sorted(theme.ICON_DIR.glob("*.svg")), ids=lambda p: p.stem)
def test_icons_are_drawn_in_the_given_colour(qapp, path: Path) -> None:
    image = theme.icon_pixmap(path.stem, "#ff0000", 16, 2).toImage()
    drawn = [
        image.pixelColor(x, y)
        for x in range(image.width())
        for y in range(image.height())
        if image.pixelColor(x, y).alpha() == 255
    ]

    assert (image.width(), image.height()) == (32, 32)
    assert drawn and all(color == QColor("#ff0000") for color in drawn)


def test_every_icon_used_exists() -> None:
    names = {path.stem for path in theme.ICON_DIR.glob("*.svg")}
    assert {"grid", "star", "star-filled", "folder", "plus", "close", "menu", "more"} <= names


def test_no_unicode_symbol_is_used_as_an_icon() -> None:
    for path in PACKAGE.glob("*.py"):
        found = set("★☆◉◈▶✓●■◆") & set(path.read_text(encoding="utf-8"))
        assert not found, (path.name, found)


# Window


def test_window_changes_colours_while_open(window) -> None:
    window.resize(1150, 720)
    window.show()
    before = window.sidebar.all_button.icon().pixmap(20, 16).toImage()

    window.apply_colors(Colors.from_mapping(WARM))
    picture = window.grab().toImage()

    assert picture.pixelColor(5, 5).name() == "#1c1c14"  # the sidebar
    assert window.sidebar.all_button.icon().pixmap(20, 16).toImage() != before


def test_navigation_does_not_draw_the_icons_again(window, monkeypatch) -> None:
    window.sidebar.favorites_button.click()
    window.sidebar.all_button.click()
    drawn = []
    monkeypatch.setattr(theme, "button_icon", lambda *args: drawn.append(args))

    window.sidebar.favorites_button.click()
    window.sidebar.all_button.click()

    assert drawn == []
