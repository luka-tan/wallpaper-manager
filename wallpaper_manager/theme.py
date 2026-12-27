"""The interface's look: colours, font, icons and style sheet.

Every colour of the interface comes from the seven roles of ``Colors``. The
default is a fixed dark theme; the rest of the app never writes a colour.
"""

import logging
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from functools import cache
from pathlib import Path
from string import Template
from typing import Self

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QFontDatabase, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QAbstractButton

logger = logging.getLogger(__name__)

FONT_DIR = Path(__file__).with_name("fonts")
ICON_DIR = Path(__file__).with_name("icons")

FONT_FILES = ("Inter-Regular.ttf", "Inter-Medium.ttf", "Inter-SemiBold.ttf")

ICON_SIZE = 16
# Transparent room on an icon's right: Qt's own gap before the text is 4 px.
ICON_GAP = 4
# Icons are drawn once per screen scale, so they stay sharp on all of them.
ICON_SCALES = (1, 1.25, 1.5, 1.75, 2, 3)

# Destructive actions keep the same colour whatever the wallpaper.
DANGER = "#ff9d94"

_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


@dataclass(frozen=True)
class Colors:
    """The colour roles, as "#rrggbb". The defaults are the fallback theme."""

    background: str = "#0f1418"
    surface: str = "#151c22"  # sidebar, panel, cards
    container: str = "#233039"  # selected entries, buttons
    accent: str = "#8cc8e8"
    on_accent: str = "#06222f"
    text: str = "#f2f3f5"
    text_secondary: str = "#a3aab2"

    @classmethod
    def from_mapping(cls, values: Mapping[str, object]) -> Self:
        """Build a theme from ``values``; the text roles are optional.

        One invalid or missing colour rejects them all: a mix of two themes
        could be unreadable. The fallback theme is then returned.
        """

        chosen = {}

        for role in fields(cls):
            value = values.get(role.name)

            if value is None and role.name.startswith("text"):
                continue
            if not isinstance(value, str) or not _HEX_COLOR.fullmatch(value):
                logger.warning("Invalid colour for %s: %r.", role.name, value)
                return cls()

            chosen[role.name] = value.lower()

        return cls(**chosen)


FALLBACK = Colors()


def mix(first: str, second: str, amount: float) -> str:
    """The colour ``amount`` (0 to 1) of the way from ``first`` to ``second``."""

    channels = (
        round(
            int(first[i : i + 2], 16) * (1 - amount) + int(second[i : i + 2], 16) * amount
        )
        for i in (1, 3, 5)
    )
    return "#" + "".join(f"{channel:02x}" for channel in channels)


def _shades(colors: Colors) -> dict[str, str]:
    """The roles, plus the shades the style sheet derives from them."""

    return {
        **asdict(colors),
        "border": colors.container,
        "border_strong": mix(colors.container, colors.text_secondary, 0.4),
        "container_hover": mix(colors.container, colors.text, 0.08),
        "card_active": mix(colors.surface, colors.container, 0.5),
        "accent_hover": mix(colors.accent, colors.text, 0.3),
        "text_disabled": mix(colors.surface, colors.text_secondary, 0.55),
        "danger": DANGER,
        "danger_container": mix(colors.surface, DANGER, 0.2),
        "danger_hover": mix(colors.surface, DANGER, 0.3),
        "danger_border": mix(colors.surface, DANGER, 0.4),
    }


def outline(colors: Colors) -> str:
    return _shades(colors)["border_strong"]


def disabled_text(colors: Colors) -> str:
    return _shades(colors)["text_disabled"]


def style_sheet(colors: Colors = FALLBACK) -> str:
    return _STYLE.substitute(_shades(colors))


@cache
def load_font() -> bool:
    """Make the bundled font available to the app (needs a QApplication).

    Without it the style sheet falls back to the system's sans-serif font.
    """

    loaded = [
        QFontDatabase.addApplicationFont(str(FONT_DIR / name)) != -1
        for name in FONT_FILES
    ]

    if not all(loaded):
        logger.warning("The Inter font could not be loaded; using the system font.")

    return all(loaded)


def icon_pixmap(
    name: str, color: str, size: int = ICON_SIZE, scale: float = 1, gap: int = 0
) -> QPixmap:
    """Draw icons/NAME.svg in one colour, ``size`` px high, for a screen scale."""

    source = (ICON_DIR / f"{name}.svg").read_text(encoding="utf-8")
    renderer = QSvgRenderer(QByteArray(source.replace("currentColor", color).encode()))

    pixmap = QPixmap(round((size + gap) * scale), round(size * scale))
    pixmap.setDevicePixelRatio(scale)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()

    return pixmap


def button_icon(
    name: str, color: str, disabled: str | None = None, gap: int = ICON_GAP
) -> QIcon:
    """An icon for the left of a button's text (see ``ICON_GAP``)."""

    icon = QIcon()

    for mode, shade in (
        (QIcon.Mode.Normal, color),
        (QIcon.Mode.Disabled, disabled or color),
    ):
        for scale in ICON_SCALES:
            icon.addPixmap(icon_pixmap(name, shade, scale=scale, gap=gap), mode)

    return icon


class IconSet:
    """The icons of buttons in one theme.

    Drawing an icon takes milliseconds, and the sidebar asks for all of its
    icons again at each navigation: each one is only drawn once.
    """

    def __init__(self, colors: Colors):
        self._disabled = disabled_text(colors)
        self._icons: dict[tuple[str, str, int], QIcon] = {}

    def put(self, button: QAbstractButton, name: str, color: str) -> None:
        gap = ICON_GAP if button.text() else 0
        key = (name, color, gap)

        if key not in self._icons:
            self._icons[key] = button_icon(name, color, self._disabled, gap)

        button.setIconSize(QSize(ICON_SIZE + gap, ICON_SIZE))
        button.setIcon(self._icons[key])


_STYLE = Template("""\
QWidget {
    background-color: $background;
    color: $text;
    font-family: "Inter", sans-serif;
    font-size: 13px;
}

QFrame#Viewer {
    background-color: $background;
    border: none;
}

QFrame#ViewerBar {
    background-color: $surface;
    border: none;
    border-radius: 18px;
}

QFrame#Sidebar,
QFrame#Details {
    background-color: $surface;
    border: none;
}

/* Over the gallery, in a small window. */
QFrame#Sidebar[overlay="true"] {
    border-right: 1px solid $border_strong;
}

QFrame#Details[overlay="true"] {
    border-left: 1px solid $border_strong;
}

/* Panels are lighter than the window: what lies on
   them must not paint the QWidget background above. (Not every
   QLabel: tooltips and loading thumbnails need their own.) */
QLabel#AppTitle,
QLabel#SectionLabel,
QLabel#Subtitle,
QLabel#StatusMessage,
QLabel#PreviewName,
QLabel#ThemeSource,
QLabel#MetadataName,
QLabel#Metadata,
QCheckBox#SoundCheck,
QStackedWidget {
    background-color: transparent;
}

QLabel#AppTitle {
    font-size: 15px;
    font-weight: 600;
}

QLabel#ThemeSource {
    font-size: 12px;
    font-weight: 500;
    color: $accent;
}

QLabel#SectionLabel {
    color: $text_secondary;
    font-size: 11px;
    font-weight: 600;
}

QPushButton#NavigationButton {
    background: transparent;
    color: $text;
    text-align: left;
    padding: 0 10px;
    min-height: 34px;
    max-height: 34px;
    border: none;
    border-radius: 8px;
}

QPushButton#NavigationButton:hover {
    background-color: $container;
    color: $text;
}

QPushButton#NavigationButton[active="true"] {
    background-color: $container;
    color: $accent;
}

QLabel#PageTitle {
    font-size: 20px;
    font-weight: 600;
    color: $text;
}

QLabel#Subtitle {
    color: $text_secondary;
    font-size: 12px;
}

QFrame#StatusBar {
    border: none;
    border-top: 1px solid $border;
}

QLabel#StatusMessage {
    font-size: 12px;
    color: $accent;
}

QLabel#EmptyTitle {
    font-size: 15px;
    font-weight: 600;
}

QSlider::groove:horizontal {
    height: 4px;
    border-radius: 2px;
    background: $container;
}

QSlider::sub-page:horizontal {
    border-radius: 2px;
    background: $accent;
}

QSlider::handle:horizontal {
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
    background: $accent;
}

QSlider::handle:horizontal:hover,
QSlider::handle:horizontal:focus {
    background: $accent_hover;
}

QLineEdit {
    background-color: $surface;
    border: 1px solid $surface;
    border-radius: 8px;
    padding: 0 12px;
    min-height: 32px;
    max-height: 32px;
    color: $text;
    selection-background-color: $accent;
    selection-color: $on_accent;
}

QLineEdit:focus {
    border: 1px solid $accent;
}

/* The header's and the panel's plain buttons. */
QPushButton#AddButton,
QPushButton#IconButton,
QPushButton#FavoriteButton {
    background-color: $container;
    color: $text;
    border: none;
    border-radius: 8px;
    font-weight: 500;
}

QPushButton#AddButton {
    padding: 0 14px;
    min-height: 34px;
    max-height: 34px;
}

QPushButton#FavoriteButton {
    border-radius: 10px;
}

QPushButton#AddButton:hover,
QPushButton#IconButton:hover,
QPushButton#FavoriteButton:hover {
    background-color: $container_hover;
}

/* Which button the keyboard acts on. */
QPushButton#NavigationButton:focus,
QPushButton#AddButton:focus,
QPushButton#IconButton:focus,
QPushButton#FavoriteButton:focus,
QLabel#Metadata:focus {
    border: 1px solid $accent;
}

QPushButton#ApplyButton:focus,
QPushButton#QuickApplyButton:focus {
    border: 2px solid $text;
}

QLabel#PreviewImage {
    background-color: $background;
    border-radius: 10px;
}

QLabel#PreviewName {
    font-size: 15px;
    font-weight: 600;
    color: $text;
}

QLabel#MetadataName {
    color: $text_secondary;
    font-size: 12px;
}

QLabel#Metadata {
    font-size: 12px;
}

QPushButton#ApplyButton,
QPushButton#QuickApplyButton {
    background-color: $accent;
    color: $on_accent;
    border: none;
    border-radius: 10px;
    min-height: 42px;
    max-height: 42px;
    font-weight: 600;
}

QPushButton#QuickApplyButton {
    border-radius: 8px;
    padding: 0 14px;
    min-height: 34px;
    max-height: 34px;
}

QPushButton#ApplyButton:hover,
QPushButton#QuickApplyButton:hover {
    background-color: $accent_hover;
}

QPushButton#ApplyButton:disabled,
QPushButton#QuickApplyButton:disabled {
    background-color: $container;
    color: $text_disabled;
}

QCheckBox#SoundCheck {
    color: $text;
    spacing: 8px;
}

QCheckBox#SoundCheck:hover {
    color: $text;
}

QCheckBox#SoundCheck::indicator {
    width: 14px;
    height: 14px;
    border: 1px solid $text_disabled;
    border-radius: 4px;
    background-color: $surface;
}

QCheckBox#SoundCheck::indicator:checked {
    border-color: $accent;
    background-color: $accent;
}

QMenu {
    background-color: $surface;
    border: 1px solid $border;
    padding: 6px;
}

QMenu::item {
    background: transparent;
    color: $text;
    padding: 7px 18px;
    border-radius: 6px;
}

QMenu::item:selected {
    background-color: $container;
    color: $text;
}

QMenu::item:disabled {
    color: $text_disabled;
}

QMenu::separator {
    height: 1px;
    background: $border;
    margin: 5px 8px;
}

QDialog QPushButton {
    background-color: $container;
    color: $text;
    border: 1px solid $border;
    border-radius: 8px;
    padding: 8px 16px;
    min-width: 70px;
}

QDialog QPushButton:hover {
    background-color: $container_hover;
    border: 1px solid $border_strong;
}

QDialog QPushButton:default {
    border: 1px solid $accent;
}

QListWidget#CollectionPicker {
    background-color: $background;
    border: 1px solid $border;
    border-radius: 8px;
    padding: 4px;
}

QListWidget#CollectionPicker {
    outline: 0;
}

QListWidget#CollectionPicker::item {
    padding: 6px;
    border-radius: 6px;
    background: transparent;
}

QListWidget#CollectionPicker::indicator {
    width: 14px;
    height: 14px;
    border: 1px solid $border_strong;
    border-radius: 4px;
    background-color: $surface;
}

QListWidget#CollectionPicker::indicator:checked {
    border: 1px solid $accent;
    background-color: $accent;
}

QListWidget#CollectionPicker::item:hover {
    background-color: $card_active;
}

QListWidget#CollectionPicker::item:selected {
    background-color: $container;
    color: $text;
}

QPushButton#DangerButton {
    background-color: $danger_container;
    color: $danger;
    border: 1px solid $danger_border;
}

QPushButton#DangerButton:hover {
    background-color: $danger_hover;
    border: 1px solid $danger_border;
}

QListView#Gallery {
    background: $background;
    border: none;
    outline: 0;
}

QScrollArea {
    border: none;
    background: transparent;
}

QScrollBar:vertical {
    background: transparent;
    width: 7px;
    margin: 2px;
}

QScrollBar::handle:vertical {
    background: $border_strong;
    border-radius: 3px;
    min-height: 30px;
}

QScrollBar::handle:vertical:hover {
    background: $text_secondary;
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {
    height: 0px;
}

/* The gallery never scrolls horizontally; any other horizontal
   scroll bar matches the vertical ones. */
QScrollBar:horizontal {
    background: transparent;
    height: 7px;
    margin: 2px;
}

QScrollBar::handle:horizontal {
    background: $border_strong;
    border-radius: 3px;
    min-width: 30px;
}

QScrollBar::handle:horizontal:hover {
    background: $text_secondary;
}

QScrollBar::add-line:horizontal,
QScrollBar::sub-line:horizontal {
    width: 0px;
}

/* Side panels scroll vertically when the window is too short;
   their frame keeps its background. */
QScrollArea#PanelScroll,
QWidget#PanelViewport,
QWidget#PanelContent,
QScrollArea#PanelScroll QWidget#qt_scrollarea_vcontainer {
    background: transparent;
    border: none;
}
""")
