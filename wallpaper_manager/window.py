import logging
from collections.abc import Callable
from contextlib import contextmanager

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QFontMetrics, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QWidget,
    QHBoxLayout,
    QVBoxLayout,
    QGridLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QFrame,
    QLineEdit,
    QMessageBox,
    QFileDialog,
    QSizePolicy,
    QSpacerItem,
    QStyle,
    QStyleOptionButton,
)

from . import __version__, dialogs, settings
from .config import WALLPAPER_DIR
from .importer import import_files
from .database import Collection, LibraryDatabase, NotFoundError, Wallpaper
from .matugen import generate_theme
from .preview import MediaPreview, VideoInfo
from .media import (
    VIDEO_LOADING_TEXT,
    VIDEO_UNAVAILABLE_TEXT,
    VIDEO_UNSUPPORTED_TEXT,
    VideoThumbnailer,
    read_failure_marker,
)

from .wallpaper import (
    DeletionError,
    InconsistentDeletionError,
    delete_wallpaper_permanently,
    get_wallpapers,
    generate_thumbnail,
    apply_wallpaper,
    cached_thumbnail,
    can_apply,
)

logger = logging.getLogger(__name__)

FEEDBACK_DURATION_MS = 3000

# Below this width the sidebar, the gallery (one 220-px card column) and the
# preview panel no longer fit side by side:
#   window margins 2 × 12 + spacings 2 × 12 + sidebar 175 + preview 285
#   + gallery margins 2 × 8 + grid margins 2 × 2 + card 220 + scroll bar 7.
# The preview is then hidden; "Details" shows it in place of the gallery.
WIDE_LAYOUT_MIN_WIDTH = 755

# The smallest size the layout is designed for (sidebar 175 + one card
# column + margins). Hyprland can still impose less; then Qt cuts the edges.
MINIMUM_WINDOW_SIZE = (520, 300)

# The gallery's header. A narrow window also shows "Details" and "Apply"
# there, so the texts and the gaps are shorter.
ADD_TEXT = "+  Add wallpaper"
ADD_TEXT_NARROW = "+  Add"
HEADER_SPACING = 18
HEADER_SPACING_NARROW = 8

APPLY_UNAVAILABLE_TIP = (
    "This kind of wallpaper cannot be applied."
)

SOUND_TIP = (
    "Play the video's sound. The video then pauses whenever a window is "
    "active. Takes effect the next time you apply a video."
)

@contextmanager
def wait_cursor():
    """Show the busy cursor while a slow, blocking step runs."""

    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        yield
    finally:
        QApplication.restoreOverrideCursor()


def format_name(path) -> str:
    return path.suffix.upper().replace(".", "")


def type_badge_text(wallpaper: Wallpaper) -> str:
    """The card's type badge: "GIF" or "WEBP" for animations, "" for images."""

    if wallpaper.type == "video":
        return "▶ VIDEO"

    if wallpaper.type == "animated":
        return format_name(wallpaper.path)

    return ""


def format_duration(milliseconds: int) -> str:
    seconds = round(milliseconds / 1000)
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def elide(widget: QWidget, text: str, width: int) -> str:
    """Return ``text`` shortened with "…" to fit ``width`` in widget's font.

    The widget must already be in the window, so that the stylesheet font is
    the one being measured.
    """

    widget.ensurePolished()

    return QFontMetrics(widget.font()).elidedText(
        text, Qt.TextElideMode.ElideRight, max(1, width)
    )


class ElidedLabel(QLabel):
    """A QLabel that shortens its text with "…" to fit its current width.

    ``text()`` returns the full text; it is also shown as a tooltip when it
    does not fit. Without this, a long collection name would force the whole
    window to grow wider.
    """

    def __init__(self, text: str = ""):
        super().__init__()
        self.setMinimumWidth(1)
        self._full_text = ""
        self.setText(text)

    def setText(self, text: str):
        self._full_text = text
        self._refresh()

    def text(self) -> str:
        return self._full_text

    def displayed_text(self) -> str:
        return super().text()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh()

    def _refresh(self):
        shown = elide(self, self._full_text, self.width())
        super().setText(shown)
        self.setToolTip("" if shown == self._full_text else self._full_text)


class ElidedButton(QPushButton):
    """A QPushButton that shortens its text with "…" to fit.

    Re-elides whenever its size or font changes, so the measurement always
    uses the final stylesheet font and the real padding. ``text()`` returns
    the full text.
    """

    def __init__(self, text: str = ""):
        super().__init__()
        self._full_text = ""
        self.setText(text)

    def setText(self, text: str):
        self._full_text = text
        self._refresh()

    def text(self) -> str:
        return self._full_text

    def displayed_text(self) -> str:
        return super().text()

    def available_text_width(self) -> int:
        """Width of the text area, excluding stylesheet padding."""

        option = QStyleOptionButton()
        self.initStyleOption(option)

        return self.style().subElementRect(
            QStyle.SubElement.SE_PushButtonContents, option, self
        ).width()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh()

    def changeEvent(self, event):
        super().changeEvent(event)

        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._refresh()

    def _refresh(self):
        super().setText(
            elide(self, self._full_text, self.available_text_width())
        )


class WallpaperCard(QFrame):
    clicked = Signal(object)  # emits the card's Wallpaper
    double_clicked = Signal(object)  # emits the card's Wallpaper
    menu_requested = Signal(object, QPoint)  # Wallpaper, global position

    def __init__(self, wallpaper: Wallpaper):
        super().__init__()

        # A snapshot of the database record. Identity is wallpaper.id, so two
        # files with the same name stay distinct.
        self.wallpaper = wallpaper

        self.setObjectName("WallpaperCard")
        self.setFixedSize(220, 165)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 9, 9, 9)
        layout.setSpacing(8)

        # Thumbnail
        self.thumbnail = QLabel()
        self.thumbnail.setFixedSize(200, 112)
        self.thumbnail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumbnail.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )

        self.load_thumbnail()

        # Favorite badge: display only, in the thumbnail's top-right corner.
        # Clicks go through to the card (approved decision P3b).
        self.favorite_badge = QLabel("★", self.thumbnail)
        self.favorite_badge.setObjectName("FavoriteBadge")
        self.favorite_badge.setFixedSize(22, 22)
        self.favorite_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.favorite_badge.move(200 - 22 - 6, 6)
        self.favorite_badge.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        self.favorite_badge.setToolTip("Favorite")
        self.favorite_badge.setVisible(wallpaper.is_favorite)

        # Type badge: top-left corner, only for animations and videos. A
        # layout sizes it, because its final size depends on the window's
        # style sheet, which only applies once the card is in the window.
        badge_text = type_badge_text(wallpaper)
        self.type_badge = QLabel(badge_text)
        self.type_badge.setObjectName("TypeBadge")
        self.type_badge.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        self.type_badge.setVisible(bool(badge_text))
        badge_layout = QHBoxLayout(self.thumbnail)
        badge_layout.setContentsMargins(6, 6, 6, 6)
        badge_layout.addWidget(
            self.type_badge,
            alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
        )

        # Wallpaper name
        self.name = QLabel(wallpaper.path.stem)
        self.name.setObjectName("CardName")
        self.name.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.name.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        self.name.setToolTip(wallpaper.filename)

        layout.addWidget(self.thumbnail)
        layout.addWidget(self.name)

    def load_thumbnail(self):
        # Set by load_thumbnail() for a video whose thumbnail must be made
        # by the window's VideoThumbnailer (asynchronously).
        self.needs_video_thumbnail = False

        if self.wallpaper.type == "video":
            self.load_video_thumbnail()
            return

        # A missing, corrupt or unreadable image must only affect its own
        # card. Pillow raises many exception types, so catch broadly here.
        try:
            thumbnail_path = generate_thumbnail(self.wallpaper.path)
        except Exception as error:
            logger.warning(
                "Could not create a thumbnail for %s: %s",
                self.wallpaper.path,
                error,
            )
            self.thumbnail.setText("Preview unavailable")
            return

        self.show_thumbnail(thumbnail_path)

    def load_video_thumbnail(self):
        """Use the cache or a recorded failure; otherwise ask for one."""

        path = self.wallpaper.path
        cached = cached_thumbnail(path)

        if cached is not None:
            self.show_thumbnail(cached)
            return

        reason = read_failure_marker(path)

        if reason is not None:
            self.show_thumbnail_message(VIDEO_UNSUPPORTED_TEXT, reason)
            return

        self.show_thumbnail_message(VIDEO_LOADING_TEXT)
        self.needs_video_thumbnail = True

    def show_thumbnail_message(self, text: str, tooltip: str = ""):
        self.thumbnail.clear()
        self.thumbnail.setText(text)
        self.thumbnail.setWordWrap(True)
        self.thumbnail.setToolTip(tooltip)

    def show_thumbnail(self, thumbnail_path):
        self.needs_video_thumbnail = False
        pixmap = QPixmap(str(thumbnail_path))

        if pixmap.isNull():
            self.show_thumbnail_message("Preview unavailable")
            return

        scaled = pixmap.scaled(
            200,
            112,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )

        x = (scaled.width() - 200) // 2
        y = (scaled.height() - 112) // 2

        cropped = scaled.copy(x, y, 200, 112)

        self.thumbnail.setToolTip("")
        self.thumbnail.setPixmap(cropped)

    def set_wallpaper(self, wallpaper: Wallpaper):
        """Replace the card's record after an edit (same ID, same file)."""

        assert wallpaper.id == self.wallpaper.id
        self.wallpaper = wallpaper
        self.favorite_badge.setVisible(wallpaper.is_favorite)

    def set_selected(self, selected: bool):
        self.setProperty("selected", selected)

        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.wallpaper)

        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        # Not passed on: Qt would handle it as one more press, and select the
        # card (reloading its preview) again.
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.wallpaper)

    def contextMenuEvent(self, event):
        self.menu_requested.emit(self.wallpaper, event.globalPos())


class PanelScrollArea(QScrollArea):
    """Vertical scrolling for a fixed-width side panel (sidebar, preview).

    When the panel is tall enough, nothing changes: no scroll bar, same
    margins. When it is too short (Hyprland can impose a window size below
    the minimum), the content scrolls instead of being squeezed until its
    widgets overlap or lose their text. The scroll bar then takes its width
    from the right margin, so the content keeps its width (the media
    preview has a fixed width and must not be clipped).
    """

    def __init__(self, content: QWidget, margins: tuple[int, int, int, int]):
        super().__init__()
        self.setObjectName("PanelScroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setObjectName("PanelViewport")

        content.setObjectName("PanelContent")
        # An explicit minimum width replaces the content's minimum size hint
        # (the full text width of its buttons), so the content always takes
        # the viewport's width and long names are elided as before, instead
        # of making the content wider than the panel.
        content.setMinimumWidth(1)
        self._margins = margins
        content.layout().setContentsMargins(*margins)
        self.setWidget(content)

        self.verticalScrollBar().rangeChanged.connect(self._update_margins)

    def _update_margins(self, minimum: int, maximum: int):
        left, top, right, bottom = self._margins

        if maximum > minimum:
            right = max(0, right - self.verticalScrollBar().sizeHint().width())

        self.widget().layout().setContentsMargins(left, top, right, bottom)


def side_panel(
    name: str, width: int, content: QWidget, margins, footer: QWidget | None = None
) -> QFrame:
    """A styled fixed-width frame whose content scrolls vertically.

    ``footer`` stays visible below the scrolling content.
    """

    frame = QFrame()
    frame.setObjectName(name)
    frame.setFixedWidth(width)

    layout = QVBoxLayout(frame)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)

    if footer is None:
        layout.addWidget(PanelScrollArea(content, margins))
        return frame

    # The footer takes over the content's bottom margin.
    left, top, right, bottom = margins
    layout.addWidget(PanelScrollArea(content, (left, top, right, 0)), 1)
    footer_layout = QVBoxLayout()
    footer_layout.setContentsMargins(left, content.layout().spacing(), right, bottom)
    footer_layout.addWidget(footer)
    layout.addLayout(footer_layout)

    return frame


class WallpaperWindow(QWidget):

    def __init__(self, db: LibraryDatabase):
        super().__init__()

        self.db = db
        self.selected_wallpaper: Wallpaper | None = None
        self.cards: list[WallpaperCard] = []
        self.current_collection_id: int | None = None
        # The Favorites view: no collection, favorites only.
        self.favorites_only = False
        self.collection_buttons: dict[int, QPushButton] = {}
        # Where "Add wallpaper" copies files (a parameter for the tests).
        self.library_dir = WALLPAPER_DIR
        # Created on first use, so a library without videos never loads
        # the multimedia backend.
        self.video_thumbnailer: VideoThumbnailer | None = None

        # While running, the count label shows a temporary feedback message;
        # on timeout the normal count is restored.
        self.feedback_timer = QTimer(self)
        self.feedback_timer.setSingleShot(True)
        self.feedback_timer.timeout.connect(self.update_header)

        self.setWindowTitle("Wallpaper Manager")
        self.resize(1150, 720)
        self.setMinimumSize(*MINIMUM_WINDOW_SIZE)

        # Narrow window (below WIDE_LAYOUT_MIN_WIDTH): the preview is hidden,
        # and "Details" shows it in place of the gallery.
        self.narrow_layout = False
        self.showing_details = False

        self.build_ui()
        self.load_wallpapers()
        self.update_layout_mode()

    # --------------------------------------------------
    # UI
    # --------------------------------------------------

    def build_ui(self):
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(12, 12, 12, 12)
        main_layout.setSpacing(12)

        sidebar = self.build_sidebar()
        self.gallery = self.build_gallery()
        preview = self.build_preview()

        main_layout.addWidget(sidebar)
        main_layout.addWidget(self.gallery, 1)
        main_layout.addWidget(preview)

        # Takes the gallery's room while "Details" hides it, so the panels
        # stay on the left; zero-sized (and so without spacing) otherwise.
        self.details_filler = QSpacerItem(
            0, 0, QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum
        )
        main_layout.addItem(self.details_filler)

        self.setStyleSheet("""
            QWidget {
                background-color: #111719;
                color: #e0e6e6;
                font-family: "JetBrainsMono Nerd Font Mono";
                font-size: 12px;
            }

            QFrame#Sidebar,
            QFrame#Preview {
                background-color: #192224;
                border: 1px solid #293638;
                border-radius: 14px;
            }

            /* Panels and cards are lighter than the window: what lies on
               them must not paint the QWidget background above. (Not every
               QLabel: tooltips and loading thumbnails need their own.) */
            QLabel#AppTitle,
            QLabel#SectionLabel,
            QLabel#Subtitle,
            QLabel#CardName,
            QLabel#PreviewName,
            QLabel#Metadata,
            QCheckBox#SoundCheck,
            QStackedWidget {
                background-color: transparent;
            }

            QLabel#AppTitle {
                font-size: 17px;
                font-weight: bold;
                color: #80d4dc;
            }

            QLabel#SectionLabel {
                color: #829394;
                font-size: 10px;
                font-weight: bold;
            }

            QPushButton#NavigationButton {
                background: transparent;
                color: #b6c4c4;
                text-align: left;
                padding: 10px;
                border: none;
                border-radius: 8px;
            }

            QPushButton#NavigationButton:hover {
                background-color: #263436;
                color: #e0e6e6;
            }

            QPushButton#NavigationButton[active="true"] {
                background-color: #263436;
                color: #80d4dc;
            }

            QLabel#PageTitle {
                font-size: 23px;
                font-weight: bold;
                color: #e0e6e6;
            }

            QLabel#Subtitle {
                color: #829394;
                font-size: 11px;
            }

            QLineEdit {
                background-color: #192224;
                border: 1px solid #293638;
                border-radius: 9px;
                padding: 10px 13px;
                color: #e0e6e6;
                selection-background-color: #80d4dc;
            }

            QLineEdit:focus {
                border: 1px solid #80d4dc;
            }

            QFrame#WallpaperCard {
                background-color: #192224;
                border: 1px solid #293638;
                border-radius: 11px;
            }

            QFrame#WallpaperCard:hover {
                background-color: #202d2f;
                border: 1px solid #668f93;
            }

            QFrame#WallpaperCard[selected="true"] {
                background-color: #202d2f;
                border: 2px solid #80d4dc;
            }

            QLabel#FavoriteBadge {
                background-color: rgba(17, 23, 25, 210);
                color: #80d4dc;
                border-radius: 11px;
                font-size: 13px;
            }

            QLabel#TypeBadge {
                background-color: rgba(17, 23, 25, 210);
                color: #e0e6e6;
                border-radius: 6px;
                padding: 2px 6px;
                font-size: 10px;
                font-weight: bold;
            }

            QPushButton#AddButton {
                background-color: transparent;
                color: #80d4dc;
                border: 1px solid #293638;
                border-radius: 9px;
                padding: 9px 14px;
            }

            QPushButton#AddButton:hover {
                border: 1px solid #80d4dc;
                color: #e0e6e6;
            }

            QPushButton#FavoriteButton {
                background-color: transparent;
                color: #b6c4c4;
                border: 1px solid #293638;
                border-radius: 9px;
                padding: 10px;
            }

            QPushButton#FavoriteButton:hover {
                border: 1px solid #668f93;
                color: #e0e6e6;
            }

            QPushButton#FavoriteButton[favorite="true"] {
                color: #80d4dc;
                border: 1px solid #80d4dc;
            }

            QPushButton#FavoriteButton:disabled {
                color: #5c6b6c;
                border: 1px solid #222d2f;
            }

            QLabel#CardName {
                color: #c4d0d0;
                font-size: 11px;
            }

            QLabel#PreviewImage {
                background-color: #111719;
                border: 1px solid #293638;
                border-radius: 10px;
            }

            QLabel#PreviewName {
                font-size: 15px;
                font-weight: bold;
                color: #e0e6e6;
            }

            QLabel#Metadata {
                color: #829394;
                font-size: 11px;
            }

            QPushButton#ApplyButton,
            QPushButton#QuickApplyButton {
                background-color: #80d4dc;
                color: #111719;
                border: none;
                border-radius: 9px;
                padding: 12px;
                font-weight: bold;
            }

            /* As tall as the other header buttons (9px + their border). */
            QPushButton#QuickApplyButton {
                padding: 10px 14px;
            }

            QPushButton#ApplyButton:hover,
            QPushButton#QuickApplyButton:hover {
                background-color: #a1e5eb;
            }

            QPushButton#ApplyButton:disabled,
            QPushButton#QuickApplyButton:disabled {
                background-color: #354346;
                color: #899393;
            }

            QCheckBox#SoundCheck {
                color: #b6c4c4;
                spacing: 8px;
            }

            QCheckBox#SoundCheck:hover {
                color: #e0e6e6;
            }

            QCheckBox#SoundCheck::indicator {
                width: 14px;
                height: 14px;
                border: 1px solid #5c6b6c;
                border-radius: 4px;
                background-color: #192224;
            }

            QCheckBox#SoundCheck::indicator:checked {
                border-color: #80d4dc;
                background-color: #80d4dc;
            }

            QMenu {
                background-color: #192224;
                border: 1px solid #293638;
                padding: 6px;
            }

            QMenu::item {
                background: transparent;
                color: #c4d0d0;
                padding: 7px 18px;
                border-radius: 6px;
            }

            QMenu::item:selected {
                background-color: #263436;
                color: #e0e6e6;
            }

            QMenu::item:disabled {
                color: #5c6b6c;
            }

            QMenu::separator {
                height: 1px;
                background: #293638;
                margin: 5px 8px;
            }

            QDialog QPushButton {
                background-color: #263436;
                color: #e0e6e6;
                border: 1px solid #293638;
                border-radius: 8px;
                padding: 8px 16px;
                min-width: 70px;
            }

            QDialog QPushButton:hover {
                background-color: #2f4144;
                border: 1px solid #668f93;
            }

            QDialog QPushButton:default {
                border: 1px solid #80d4dc;
            }

            QListWidget#CollectionPicker {
                background-color: #111719;
                border: 1px solid #293638;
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
                border: 1px solid #668f93;
                border-radius: 4px;
                background-color: #192224;
            }

            QListWidget#CollectionPicker::indicator:checked {
                border: 1px solid #80d4dc;
                background-color: #80d4dc;
            }

            QListWidget#CollectionPicker::item:hover {
                background-color: #202d2f;
            }

            QListWidget#CollectionPicker::item:selected {
                background-color: #263436;
                color: #e0e6e6;
            }

            QPushButton#DangerButton {
                background-color: #4a2a2c;
                color: #f2b8b5;
                border: 1px solid #6b3a3d;
            }

            QPushButton#DangerButton:hover {
                background-color: #5c3134;
                border: 1px solid #a65a5e;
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
                background: #405456;
                border-radius: 3px;
                min-height: 30px;
            }

            QScrollBar::handle:vertical:hover {
                background: #668f93;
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
                background: #405456;
                border-radius: 3px;
                min-width: 30px;
            }

            QScrollBar::handle:horizontal:hover {
                background: #668f93;
            }

            QScrollBar::add-line:horizontal,
            QScrollBar::sub-line:horizontal {
                width: 0px;
            }

            /* Side panels scroll vertically when the window is too short;
               their frame keeps its background and border. */
            QScrollArea#PanelScroll,
            QWidget#PanelViewport,
            QWidget#PanelContent,
            QScrollArea#PanelScroll QWidget#qt_scrollarea_vcontainer {
                background: transparent;
                border: none;
            }
        """)

    # --------------------------------------------------
    # Sidebar
    # --------------------------------------------------

    def build_sidebar(self):
        content = QWidget()

        layout = QVBoxLayout(content)
        layout.setSpacing(10)

        title = QLabel("WALLPAPER\nMANAGER")
        title.setObjectName("AppTitle")

        library_label = QLabel("LIBRARY")
        library_label.setObjectName("SectionLabel")

        self.all_button = QPushButton("◉  All wallpapers")
        self.all_button.setObjectName("NavigationButton")
        self.all_button.clicked.connect(
            lambda: self.select_collection(None)
        )

        self.favorites_button = QPushButton("★  Favorites")
        self.favorites_button.setObjectName("NavigationButton")
        self.favorites_button.clicked.connect(self.select_favorites)

        collections_label = QLabel("COLLECTIONS")
        collections_label.setObjectName("SectionLabel")

        self.collection_layout = QVBoxLayout()
        self.collection_layout.setSpacing(4)

        self.new_collection_button = QPushButton("+  New collection")
        self.new_collection_button.setObjectName("NavigationButton")
        self.new_collection_button.clicked.connect(
            self.create_new_collection
        )

        version = QLabel(f"Version {__version__}")
        version.setObjectName("Subtitle")

        layout.addWidget(title)
        layout.addSpacing(25)
        layout.addWidget(library_label)
        layout.addWidget(self.all_button)
        layout.addWidget(self.favorites_button)
        layout.addSpacing(15)
        layout.addWidget(collections_label)
        layout.addLayout(self.collection_layout)
        layout.addWidget(self.new_collection_button)
        layout.addStretch()
        layout.addWidget(version)

        self.refresh_collections()

        self.sidebar = side_panel("Sidebar", 175, content, (15, 20, 15, 15))
        return self.sidebar

    def refresh_collections(self):
        while self.collection_layout.count():
            item = self.collection_layout.takeAt(0)

            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        self.collection_buttons.clear()

        for collection in self.db.list_collections():
            button = ElidedButton(f"◈  {collection.name}")
            button.setObjectName("NavigationButton")
            button.setToolTip(collection.name)
            self.collection_layout.addWidget(button)

            button.clicked.connect(
                lambda checked=False, collection_id=collection.id:
                    self.select_collection(collection_id)
            )

            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            button.customContextMenuRequested.connect(
                lambda position, source=button, collection_id=collection.id:
                    self.show_collection_menu(
                        collection_id, source.mapToGlobal(position)
                    )
            )

            self.collection_buttons[collection.id] = button

        self.update_active_buttons()

    def update_active_buttons(self):
        """Highlight the sidebar entry of the view being shown."""

        in_library = self.current_collection_id is None
        states = [
            (self.all_button, in_library and not self.favorites_only),
            (self.favorites_button, in_library and self.favorites_only),
            *(
                (button, collection_id == self.current_collection_id)
                for collection_id, button in self.collection_buttons.items()
            ),
        ]

        for button, active in states:
            button.setProperty("active", active)
            button.style().unpolish(button)
            button.style().polish(button)

    def select_view(self, collection_id: int | None, favorites_only: bool):
        """Switch the gallery to a library, favorites or collection view."""

        self.current_collection_id = collection_id
        self.favorites_only = favorites_only
        self.clear_preview()
        self.update_active_buttons()

        self.search_input.clear()
        self.load_wallpapers()

    def select_collection(self, collection_id: int | None):
        self.select_view(collection_id, favorites_only=False)

    def select_favorites(self):
        self.select_view(None, favorites_only=True)

    def build_collection_menu(self, collection_id: int) -> QMenu:
        """Build the right-click menu of a sidebar collection."""

        menu = QMenu(self)

        rename_action = menu.addAction("Rename…")
        rename_action.triggered.connect(
            lambda: self.rename_collection(collection_id)
        )

        delete_action = menu.addAction("Delete collection…")
        delete_action.triggered.connect(
            lambda: self.delete_collection(collection_id)
        )

        return menu

    def show_collection_menu(self, collection_id: int, position: QPoint):
        menu = self.build_collection_menu(collection_id)
        menu.exec(position)
        menu.deleteLater()

    def prompt_collection_name(
        self,
        title: str,
        save: Callable[[str], Collection],
        initial: str = "",
    ) -> Collection | None:
        """Ask for a name until ``save(name)`` succeeds or the user cancels.

        Invalid or duplicate names show a warning, then the prompt reopens
        with the rejected text so the user can correct it.
        """

        text = initial

        while True:
            name = dialogs.ask_collection_name(self, title, text)

            if name is None:
                return None

            try:
                return save(name)
            except ValueError as error:  # includes CollectionExistsError
                dialogs.show_warning(self, "Collection error", str(error))
                text = name

    def create_new_collection(self):
        collection = self.prompt_collection_name(
            "New collection",
            self.db.create_collection,
        )

        if collection is None:
            return

        self.refresh_collections()
        self.select_collection(collection.id)
        self.show_feedback(f"Created collection “{collection.name}”")

    def rename_collection(self, collection_id: int):
        collection = self.db.get_collection(collection_id)

        if collection is None:
            self.handle_missing_collection()
            return

        try:
            renamed = self.prompt_collection_name(
                "Rename collection",
                lambda name: self.db.rename_collection(collection_id, name),
                initial=collection.name,
            )
        except NotFoundError:
            self.handle_missing_collection()
            return

        if renamed is None:
            return

        self.refresh_collections()
        self.update_header()
        self.update_preview_collections()
        self.show_feedback(f"Renamed to “{renamed.name}”")

    def delete_collection(self, collection_id: int):
        """Delete a collection after confirmation. Wallpapers are kept."""

        collection = self.db.get_collection(collection_id)

        if collection is None:
            self.handle_missing_collection()
            return

        member_count = self.db.collection_counts().get(collection_id, 0)

        if not dialogs.confirm_delete_collection(
            self, collection.name, member_count
        ):
            return

        self.db.delete_collection(collection_id)
        self.refresh_collections()

        if self.current_collection_id == collection_id:
            # Show the same wallpapers in "All wallpapers", keeping the
            # search text and the selection.
            self.current_collection_id = None
            self.update_active_buttons()
            self.reload_gallery()

        self.update_preview_collections()
        self.show_feedback(f"Deleted collection “{collection.name}”")

    def handle_missing_collection(self):
        """Recover when a collection was deleted behind the window's back."""

        dialogs.show_warning(
            self,
            "Collection error",
            "This collection no longer exists.",
        )
        self.refresh_collections()

        if self.current_collection_id not in self.collection_buttons:
            self.current_collection_id = None
            self.update_active_buttons()
            self.reload_gallery()

    def handle_stale_data(self):
        """Recover when a wallpaper or collection changed behind our back."""

        dialogs.show_warning(
            self,
            "Library changed",
            "This wallpaper or collection no longer exists. "
            "The view has been refreshed.",
        )
        self.refresh_collections()

        if (
            self.current_collection_id is not None
            and self.current_collection_id not in self.collection_buttons
        ):
            self.current_collection_id = None
            self.update_active_buttons()

        self.reload_gallery()
        self.update_preview_collections()

    # --------------------------------------------------
    # Gallery
    # --------------------------------------------------

    def build_gallery(self):
        container = QWidget()

        layout = QVBoxLayout(container)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(18)

        header = QHBoxLayout()

        title_container = QVBoxLayout()
        title_container.setSpacing(4)

        self.page_title = ElidedLabel("Wallpapers")
        self.page_title.setObjectName("PageTitle")

        self.count_label = ElidedLabel("Your collection")
        self.count_label.setObjectName("Subtitle")

        title_container.addWidget(self.page_title)
        title_container.addWidget(self.count_label)

        header.addLayout(title_container, 1)

        self.add_button = QPushButton(ADD_TEXT)
        self.add_button.setObjectName("AddButton")
        self.add_button.setToolTip(
            "Copy images, animations (GIF, WebP) or videos into the library"
        )
        self.add_button.clicked.connect(self.add_wallpapers)
        header.addWidget(self.add_button, 0, Qt.AlignmentFlag.AlignVCenter)

        # Only in a narrow window, where the preview panel is hidden.
        self.details_button = QPushButton("Details")
        self.details_button.setObjectName("AddButton")
        self.details_button.setToolTip("Show the selected wallpaper's preview")
        self.details_button.setEnabled(False)
        self.details_button.setVisible(False)
        self.details_button.clicked.connect(self.show_details)
        header.addWidget(self.details_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.quick_apply_button = QPushButton("Apply")
        self.quick_apply_button.setObjectName("QuickApplyButton")
        self.quick_apply_button.setEnabled(False)
        self.quick_apply_button.setVisible(False)
        self.quick_apply_button.clicked.connect(self.apply_selected)
        header.addWidget(self.quick_apply_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.header = header
        layout.addLayout(header)

        # Search
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search wallpapers...")
        self.search_input.textChanged.connect(self.filter_wallpapers)

        layout.addWidget(self.search_input)

        # Scroll area
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        # The grid always fits the width (update_grid() picks the number of
        # columns), so only vertical scrolling is needed.
        self.scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        # Columns follow the viewport's own size: when the window's
        # resizeEvent runs, the viewport has not been resized yet, and a
        # vertical scroll bar appearing also narrows it.
        self.grid_columns = 0
        self.scroll_area.viewport().installEventFilter(self)

        self.grid_widget = QWidget()

        self.grid = QGridLayout(self.grid_widget)
        self.grid.setContentsMargins(2, 2, 2, 2)
        self.grid.setHorizontalSpacing(14)
        self.grid.setVerticalSpacing(14)
        self.grid.setAlignment(
            Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft
        )

        self.scroll_area.setWidget(self.grid_widget)

        layout.addWidget(self.scroll_area, 1)

        return container

    # --------------------------------------------------
    # Preview
    # --------------------------------------------------

    def build_preview(self):
        content = QWidget()

        layout = QVBoxLayout(content)
        layout.setSpacing(12)

        # Only while the preview replaces the gallery (narrow window).
        self.back_button = QPushButton("←  Back to gallery")
        self.back_button.setObjectName("NavigationButton")
        self.back_button.setVisible(False)
        self.back_button.clicked.connect(self.show_gallery)

        title = QLabel("PREVIEW")
        title.setObjectName("SectionLabel")

        # Still image, animation (GIF, animated WebP) or video (see preview.py).
        self.preview = MediaPreview()
        self.preview.video_started.connect(self.on_preview_video_started)
        self.preview.failed.connect(self.on_preview_failed)
        # The label used for still images and messages.
        self.preview_image = self.preview.image_label

        self.preview_name = QLabel("No selection")
        self.preview_name.setObjectName("PreviewName")
        self.preview_name.setWordWrap(True)

        self.resolution_label = QLabel("Resolution —")
        self.format_label = QLabel("Format —")
        self.size_label = QLabel("File size —")
        self.collections_label = QLabel("Collections —")
        self.collections_label.setWordWrap(True)

        for label in (
            self.resolution_label,
            self.format_label,
            self.size_label,
            self.collections_label,
        ):
            label.setObjectName("Metadata")

        self.favorite_button = QPushButton("☆  Add to favorites")
        self.favorite_button.setObjectName("FavoriteButton")
        self.favorite_button.setEnabled(False)
        self.favorite_button.clicked.connect(self.toggle_selected_favorite)

        # Only shown for videos; remembered between launches.
        self.sound_check = QCheckBox("Sound")
        self.sound_check.setObjectName("SoundCheck")
        self.sound_check.setToolTip(SOUND_TIP)
        self.sound_check.setChecked(settings.get_bool(settings.VIDEO_SOUND))
        self.sound_check.setVisible(False)
        self.sound_check.toggled.connect(self.on_sound_toggled)

        self.apply_button = QPushButton("Apply wallpaper")
        self.apply_button.setObjectName("ApplyButton")
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self.apply_selected)

        layout.addWidget(self.back_button)
        layout.addWidget(title)
        layout.addWidget(self.preview)
        layout.addWidget(self.preview_name)
        layout.addSpacing(5)
        layout.addWidget(self.resolution_label)
        layout.addWidget(self.format_label)
        layout.addWidget(self.size_label)
        layout.addWidget(self.collections_label)

        layout.addStretch()
        layout.addWidget(self.favorite_button)
        layout.addWidget(self.sound_check)

        # The Apply button stays in view when the panel is too short.
        self.preview_panel = side_panel(
            "Preview", 285, content, (15, 20, 15, 15), footer=self.apply_button
        )
        return self.preview_panel

    # --------------------------------------------------
    # Wallpaper loading
    # --------------------------------------------------

    def load_wallpapers(self):
        """Rebuild every card for the current view.

        The search filter is re-applied to the new cards. Prefer
        reload_gallery() after edits: it also keeps selection and scrolling.
        """

        wallpapers = get_wallpapers(
            self.db, self.current_collection_id, self.favorites_only
        )

        # Dispose of the previous cards. deleteLater() lets Qt destroy each
        # widget safely once control returns to the event loop.
        for card in self.cards:
            self.grid.removeWidget(card)
            card.hide()
            card.deleteLater()

        self.cards.clear()

        # Thumbnails queued for the previous view are no longer needed.
        if self.video_thumbnailer is not None:
            self.video_thumbnailer.clear_pending()

        for wallpaper in wallpapers:
            card = WallpaperCard(wallpaper)
            card.clicked.connect(self.select_wallpaper)
            card.double_clicked.connect(self.apply_from_card)
            card.menu_requested.connect(self.show_card_menu)

            self.cards.append(card)

            if card.needs_video_thumbnail:
                self.request_video_thumbnail(wallpaper.path)

        self.apply_search_filter(self.search_input.text())
        self.update_header()
        self.update_grid()

    # --------------------------------------------------
    # Video thumbnails
    # --------------------------------------------------

    def request_video_thumbnail(self, path):
        if self.video_thumbnailer is None:
            self.video_thumbnailer = VideoThumbnailer(self)
            self.video_thumbnailer.ready.connect(self.on_video_thumbnail_ready)
            self.video_thumbnailer.failed.connect(self.on_video_thumbnail_failed)

        self.video_thumbnailer.request(path)

    def on_video_thumbnail_ready(self, video, thumbnail):
        for card in self.cards:
            if card.wallpaper.path == video:
                card.show_thumbnail(thumbnail)

    def on_video_thumbnail_failed(self, video, message: str, definitive: bool):
        text = VIDEO_UNSUPPORTED_TEXT if definitive else VIDEO_UNAVAILABLE_TEXT

        for card in self.cards:
            if card.wallpaper.path == video:
                card.needs_video_thumbnail = False
                card.show_thumbnail_message(text, message)

    def closeEvent(self, event):
        self.preview.stop()

        if self.video_thumbnailer is not None:
            self.video_thumbnailer.cancel()

        super().closeEvent(event)

    # --------------------------------------------------
    # Adding wallpapers
    # --------------------------------------------------

    def add_wallpapers(self):
        """Ask for files and copy them into the library (see importer.py).

        From a collection view, the new wallpapers join that collection.
        Nothing is applied.
        """

        files = dialogs.choose_wallpaper_files(self)

        if not files:
            return  # cancelled

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            report = import_files(
                self.db, files, self.current_collection_id, self.library_dir
            )
        except NotFoundError:
            report = None
        finally:
            QApplication.restoreOverrideCursor()

        if report is None:
            self.handle_missing_collection()
            return

        if report.added:
            self.reload_gallery()  # keeps search, selection and scrolling

        count = len(report.added)
        message = f"Added {plural(count, 'wallpaper')}" if count else "Nothing added"
        if count and self.favorites_only:
            message += " (see All wallpapers)"
        self.show_feedback(message)

        if report.has_problems:
            dialogs.show_import_report(self, report)

    def reload_gallery(self):
        """Rebuild the current view after an edit.

        Keeps the search text, the selected wallpaper (by database ID, if it
        is still in the view) and the scroll position. The scroll position
        survives because the cards are rebuilt synchronously, before Qt
        recalculates the scroll range (covered by a GUI test).
        """

        selected_id = (
            None if self.selected_wallpaper is None
            else self.selected_wallpaper.id
        )

        self.load_wallpapers()

        selected_card = next(
            (card for card in self.cards if card.wallpaper.id == selected_id),
            None,
        )

        if selected_card is None:
            self.clear_preview()
        else:
            # Same wallpaper: the preview is still correct, only the new
            # card needs its highlight.
            self.selected_wallpaper = selected_card.wallpaper
            selected_card.set_selected(True)
            self.update_favorite_button()

    def remove_card(self, wallpaper_id: int):
        """Take one card out of the gallery without rebuilding the others.

        Keeps the search filter and the scroll position; clears the preview
        only if that card was selected.
        """

        card = next(
            (card for card in self.cards if card.wallpaper.id == wallpaper_id),
            None,
        )

        if card is None:
            return

        self.cards.remove(card)
        self.grid.removeWidget(card)
        card.hide()
        card.deleteLater()

        if (
            self.selected_wallpaper is not None
            and self.selected_wallpaper.id == wallpaper_id
        ):
            self.clear_preview()

        self.update_grid()
        self.update_header()

    def update_header(self):
        """Show the current view's title and wallpaper count."""

        if self.current_collection_id is None and self.favorites_only:
            title = "Favorites"
            scope = "in your favorites"
        elif self.current_collection_id is None:
            title = "Wallpapers"
            scope = "in your library"
        else:
            collection = self.db.get_collection(self.current_collection_id)
            title = "Wallpapers" if collection is None else collection.name
            scope = "in this collection"

        self.page_title.setText(title)

        # A temporary feedback message takes precedence until it expires.
        if not self.feedback_timer.isActive():
            self.count_label.setText(
                f"{plural(len(self.cards), 'wallpaper')} {scope}"
            )

    def show_feedback(self, message: str):
        """Show a short message in place of the count for a few seconds."""

        self.count_label.setText(message)
        self.feedback_timer.start(FEEDBACK_DURATION_MS)

    def update_grid(self):
        # Remove existing cards from the grid
        while self.grid.count():
            item = self.grid.takeAt(0)

            if item is None:
                break

            widget = item.widget()

            if widget is not None:
                widget.hide()

        # Keep only cards matching the search
        visible_cards = [
            card for card in self.cards
            if card.property("matches_search") is not False
        ]

        columns = self.columns_for_viewport()
        self.grid_columns = columns

        for index, card in enumerate(visible_cards):
            row = index // columns
            column = index % columns

            self.grid.addWidget(card, row, column)
            card.show()

    def columns_for_viewport(self) -> int:
        """How many 220-px cards (14-px spacing) fit in the grid's viewport."""

        return max(1, (self.scroll_area.viewport().width() + 14) // 234)

    # --------------------------------------------------
    # Resize
    # --------------------------------------------------

    def resizeEvent(self, event):
        super().resizeEvent(event)

        if hasattr(self, "preview_panel"):  # the UI is built
            self.update_layout_mode()

    def update_layout_mode(self):
        """Show the panels that fit the window's width.

        Wide: sidebar, gallery and preview side by side (unchanged layout).
        Narrow: sidebar and gallery, with "Details" and "Apply" buttons; or, after
        "Details", sidebar and preview, with a "Back to gallery" button.
        Hiding the preview pauses a GIF or video (MediaPreview.hideEvent);
        showing it again resumes playback.
        """

        self.narrow_layout = self.width() < WIDE_LAYOUT_MIN_WIDTH

        if not self.narrow_layout:
            self.showing_details = False

        details = self.narrow_layout and self.showing_details

        self.details_filler.changeSize(
            0,
            0,
            QSizePolicy.Policy.Expanding if details else QSizePolicy.Policy.Fixed,
            QSizePolicy.Policy.Minimum,
        )
        self.layout().invalidate()

        self.gallery.setVisible(not details)
        self.preview_panel.setVisible(not self.narrow_layout or details)
        self.details_button.setVisible(self.narrow_layout and not details)
        self.quick_apply_button.setVisible(self.narrow_layout and not details)
        self.add_button.setText(ADD_TEXT_NARROW if self.narrow_layout else ADD_TEXT)
        self.header.setSpacing(
            HEADER_SPACING_NARROW if self.narrow_layout else HEADER_SPACING
        )
        self.back_button.setVisible(details)

    def show_details(self):
        """Narrow window: show the preview in place of the gallery."""

        if self.selected_wallpaper is None:
            return

        self.showing_details = True
        self.update_layout_mode()

    def show_gallery(self):
        """Narrow window: back from the preview to the gallery."""

        self.showing_details = False
        self.update_layout_mode()

    def eventFilter(self, watched, event):
        if (
            event.type() == QEvent.Type.Resize
            and watched is self.scroll_area.viewport()
            and self.columns_for_viewport() != self.grid_columns
        ):
            self.update_grid()

        return super().eventFilter(watched, event)

    # --------------------------------------------------
    # Search
    # --------------------------------------------------

    def filter_wallpapers(self, text):
        self.apply_search_filter(text)
        self.update_grid()

    def apply_search_filter(self, text: str):
        query = text.lower().strip()

        for card in self.cards:
            matches = query in card.wallpaper.filename.lower()

            card.setProperty("matches_search", matches)

    # --------------------------------------------------
    # Selection
    # --------------------------------------------------

    def clear_preview(self):
        self.selected_wallpaper = None

        for card in self.cards:
            card.set_selected(False)

        self.preview.show_message("Select a wallpaper")  # stops any playback
        self.preview_name.setText("No selection")
        self.resolution_label.setText("Resolution —")
        self.format_label.setText("Format —")
        self.size_label.setText("File size —")
        self.collections_label.setText("Collections —")
        self.update_apply_buttons()
        self.sound_check.setVisible(False)
        self.update_favorite_button()
        self.details_button.setEnabled(False)

        # Nothing is selected any more: the preview has nothing to show.
        if self.showing_details:
            self.show_gallery()

    def update_apply_buttons(self, applied: bool = False):
        """Update the preview's Apply button and the narrow header's."""

        wallpaper = self.selected_wallpaper
        applicable = wallpaper is not None and can_apply(wallpaper)
        tip = "" if wallpaper is None or applicable else APPLY_UNAVAILABLE_TIP

        self.apply_button.setText("Applied!" if applied else "Apply wallpaper")
        # "Done!" is as wide as "Apply": the header does not move.
        self.quick_apply_button.setText("Done!" if applied else "Apply")

        for button in (self.apply_button, self.quick_apply_button):
            button.setEnabled(applicable)
            button.setToolTip(tip)

    def update_favorite_button(self):
        """Reflect the selected wallpaper's favorite state in the preview."""

        wallpaper = self.selected_wallpaper
        favorite = wallpaper is not None and wallpaper.is_favorite

        self.favorite_button.setEnabled(wallpaper is not None)
        self.favorite_button.setText(
            "★  Favorite" if favorite else "☆  Add to favorites"
        )
        self.favorite_button.setToolTip(
            "Remove from favorites" if favorite else ""
        )
        self.favorite_button.setProperty("favorite", favorite)
        self.favorite_button.style().unpolish(self.favorite_button)
        self.favorite_button.style().polish(self.favorite_button)

    def update_preview_collections(self):
        """Show which collections the selected wallpaper belongs to."""

        if self.selected_wallpaper is None:
            self.collections_label.setText("Collections —")
            return

        names = [
            collection.name
            for collection in self.db.get_wallpaper_collections(
                self.selected_wallpaper.id
            )
        ]
        self.collections_label.setText(
            f"Collections  {', '.join(names) if names else '—'}"
        )

    def select_wallpaper(self, wallpaper: Wallpaper):
        for card in self.cards:
            card.set_selected(card.wallpaper.id == wallpaper.id)

        path = wallpaper.path

        # The file may have been removed since the gallery was loaded.
        try:
            size_mb = path.stat().st_size / (1024 * 1024)
        except OSError:
            self.clear_preview()
            self.preview.show_message("File not found")
            self.preview_name.setText(wallpaper.filename)
            return

        self.selected_wallpaper = wallpaper

        # Videos never go through QPixmap; their size arrives with the
        # first frame (on_preview_video_started).
        if wallpaper.type == "video":
            self.preview.show_video(path)
            size = None
        elif wallpaper.type == "animated":
            size = self.preview.show_gif(path)
        else:
            size = self.preview.show_image(path)

        self.resolution_label.setText(
            "Resolution —" if size is None
            else f"Resolution  {size.width()} × {size.height()}"
        )

        self.preview_name.setText(wallpaper.filename)

        self.format_label.setText(f"Format  {format_name(path)}")

        self.size_label.setText(
            f"File size  {size_mb:.2f} MB"
        )

        self.update_preview_collections()
        self.update_favorite_button()
        self.details_button.setEnabled(True)

        self.update_apply_buttons()
        self.sound_check.setVisible(wallpaper.type == "video")

    def is_selected_path(self, path) -> bool:
        return (
            self.selected_wallpaper is not None
            and self.selected_wallpaper.path == path
        )

    def on_preview_video_started(self, path, info: VideoInfo):
        if not self.is_selected_path(path):
            return  # a newer selection already replaced it

        self.resolution_label.setText(f"Resolution  {info.width} × {info.height}")
        details = [format_name(path)]
        if info.codec:
            details.append(info.codec)
        if info.duration_ms > 0:
            details.append(format_duration(info.duration_ms))
        self.format_label.setText(f"Format  {' · '.join(details)}")

    def on_preview_failed(self, path, message: str, definitive: bool):
        if not definitive:
            return

        # Keep the card consistent with the preview (unless it already has
        # a real thumbnail).
        for card in self.cards:
            if card.wallpaper.path == path and card.thumbnail.pixmap().isNull():
                card.needs_video_thumbnail = False
                card.show_thumbnail_message(VIDEO_UNSUPPORTED_TEXT, message)

    # --------------------------------------------------
    # Apply
    # --------------------------------------------------

    def apply_selected(self):
        if self.selected_wallpaper is None:
            return

        # The button and menu entry are disabled for what cannot be applied;
        # this is a second guard.
        if not can_apply(self.selected_wallpaper):
            return

        path = self.selected_wallpaper.path
        # Only a video has sound.
        sound = self.selected_wallpaper.type == "video" and self.sound_check.isChecked()

        try:
            # awww and mpvpaper may take a few seconds.
            with wait_cursor():
                apply_wallpaper(path, sound=sound)
        except Exception as error:
            QMessageBox.critical(
            self,
            "Wallpaper error",
            str(error),
        )
            return

        # Restored at login by "--restore", even if the theme fails below.
        try:
            settings.remember_wallpaper(path, sound)
        except OSError as error:
            logger.warning("Could not save the applied wallpaper: %s", error)

        try:
            with wait_cursor():
                generate_theme(path)
        except Exception as error:
            QMessageBox.warning(
            self,
            "Theme error",
            f"Wallpaper applied, but theme generation failed:\n\n{error}",
        )
            return

        self.update_apply_buttons(applied=True)

    def on_sound_toggled(self, checked: bool):
        # The running video keeps its mode until the next Apply.
        self.update_apply_buttons()

        try:
            settings.set_value(settings.VIDEO_SOUND, checked)
        except OSError as error:
            logger.warning("Could not save the sound setting: %s", error)

    # --------------------------------------------------
    # Wallpaper menu
    # --------------------------------------------------

    def show_card_menu(self, wallpaper: Wallpaper, position: QPoint):
        # Right-clicking selects the card, so the preview shows what the
        # menu acts on.
        self.select_wallpaper(wallpaper)

        menu = self.build_card_menu(wallpaper)
        menu.exec(position)
        menu.deleteLater()

    def build_card_menu(self, wallpaper: Wallpaper) -> QMenu:
        """Build the right-click menu of a wallpaper card."""

        menu = QMenu(self)
        collections = self.db.list_collections()
        member_ids = {
            c.id for c in self.db.get_wallpaper_collections(wallpaper.id)
        }

        def label(name: str) -> str:
            return elide(menu, name, 300)

        apply_action = menu.addAction("Apply wallpaper")
        apply_action.triggered.connect(lambda: self.apply_from_menu(wallpaper))

        if not can_apply(wallpaper):
            apply_action.setEnabled(False)
            apply_action.setToolTip(APPLY_UNAVAILABLE_TIP)
            menu.setToolTipsVisible(True)

        # Read the current state: the card's snapshot may predate a change.
        current = self.db.get_wallpaper(wallpaper.id)
        is_favorite = current is not None and current.is_favorite
        menu.addAction(
            "Remove from favorites" if is_favorite else "Add to favorites"
        ).triggered.connect(
            lambda: self.set_wallpaper_favorite(wallpaper, not is_favorite)
        )
        menu.addSeparator()

        add_menu = menu.addMenu("Add to collection")
        candidates = [c for c in collections if c.id not in member_ids]

        for collection in candidates:
            add_menu.addAction(label(collection.name)).triggered.connect(
                lambda checked=False, collection_id=collection.id:
                    self.add_wallpaper_to_collection(wallpaper, collection_id)
            )

        if candidates:
            add_menu.addSeparator()

        add_menu.addAction("New collection…").triggered.connect(
            lambda: self.add_wallpaper_to_new_collection(wallpaper)
        )

        menu.addAction("Collections…").triggered.connect(
            lambda: self.edit_wallpaper_collections(wallpaper)
        )

        current = (
            None if self.current_collection_id is None
            else self.db.get_collection(self.current_collection_id)
        )

        # Moving and removing only make sense inside a collection view.
        if current is not None:
            move_menu = menu.addMenu("Move to")
            targets = [c for c in collections if c.id != current.id]

            for collection in targets:
                move_menu.addAction(label(collection.name)).triggered.connect(
                    lambda checked=False, collection_id=collection.id:
                        self.move_wallpaper(wallpaper, collection_id)
                )

            move_menu.setEnabled(bool(targets))

            menu.addAction(f"Remove from “{label(current.name)}”").triggered.connect(
                lambda: self.remove_wallpaper_from_current_collection(wallpaper)
            )

        menu.addSeparator()
        menu.addAction("Delete from library…").triggered.connect(
            lambda: self.delete_wallpaper_from_library(wallpaper)
        )

        return menu

    def toggle_selected_favorite(self):
        if self.selected_wallpaper is not None:
            self.set_wallpaper_favorite(
                self.selected_wallpaper,
                not self.selected_wallpaper.is_favorite,
            )

    def set_wallpaper_favorite(self, wallpaper: Wallpaper, favorite: bool):
        """Mark or unmark a favorite and update only what it affects."""

        try:
            updated = self.db.set_favorite(wallpaper.id, favorite)
        except NotFoundError:
            self.handle_stale_data()
            return

        if self.favorites_only and not favorite:
            # Leaving the Favorites view: remove just this card.
            self.remove_card(updated.id)
        else:
            card = next(
                (c for c in self.cards if c.wallpaper.id == updated.id), None
            )
            if card is not None:
                card.set_wallpaper(updated)

        if (
            self.selected_wallpaper is not None
            and self.selected_wallpaper.id == updated.id
        ):
            self.selected_wallpaper = updated
            self.update_favorite_button()

        self.show_feedback(
            "Added to favorites" if favorite else "Removed from favorites"
        )

    def apply_from_card(self, wallpaper: Wallpaper):
        """Double-click: the first click has already selected the card."""

        if (
            self.selected_wallpaper is not None
            and self.selected_wallpaper.id == wallpaper.id
        ):
            self.apply_selected()

    def apply_from_menu(self, wallpaper: Wallpaper):
        self.select_wallpaper(wallpaper)
        self.apply_selected()

    def after_membership_change(self, wallpaper: Wallpaper):
        """Update the view after a wallpaper's collections changed."""

        member_ids = {
            c.id for c in self.db.get_wallpaper_collections(wallpaper.id)
        }

        # In a collection view, a card that left the collection disappears.
        if (
            self.current_collection_id is not None
            and self.current_collection_id not in member_ids
        ):
            self.remove_card(wallpaper.id)

        self.update_preview_collections()

    def add_wallpaper_to_collection(self, wallpaper: Wallpaper, collection_id: int):
        try:
            self.db.add_to_collection(wallpaper.id, collection_id)
        except NotFoundError:
            self.handle_stale_data()
            return

        collection = self.db.get_collection(collection_id)
        self.after_membership_change(wallpaper)
        self.show_feedback(f"Added to “{collection.name}”")

    def add_wallpaper_to_new_collection(self, wallpaper: Wallpaper):
        def create_and_add(name: str) -> Collection:
            # One transaction: never a new collection without the wallpaper.
            with self.db.transaction():
                collection = self.db.create_collection(name)
                self.db.add_to_collection(wallpaper.id, collection.id)
            return collection

        try:
            collection = self.prompt_collection_name(
                "New collection", create_and_add
            )
        except NotFoundError:
            self.handle_stale_data()
            return

        if collection is None:
            return

        self.refresh_collections()
        self.after_membership_change(wallpaper)
        self.show_feedback(f"Added to new collection “{collection.name}”")

    def edit_wallpaper_collections(self, wallpaper: Wallpaper):
        current_ids = {
            c.id for c in self.db.get_wallpaper_collections(wallpaper.id)
        }
        chosen = dialogs.choose_collections(
            self,
            wallpaper.filename,
            self.db.list_collections(),
            current_ids,
        )

        if chosen is None:
            return

        try:
            added, removed = self.db.set_wallpaper_collections(
                wallpaper.id, chosen
            )
        except NotFoundError:
            self.handle_stale_data()
            return

        if not added and not removed:
            return

        self.after_membership_change(wallpaper)
        self.show_feedback(
            f"Collections updated: {len(added)} added, {len(removed)} removed"
        )

    def remove_wallpaper_from_current_collection(self, wallpaper: Wallpaper):
        """Remove the membership only; the file and other memberships stay."""

        collection_id = self.current_collection_id
        collection = (
            None if collection_id is None
            else self.db.get_collection(collection_id)
        )

        if collection is None or not self.db.remove_from_collection(
            wallpaper.id, collection_id
        ):
            self.handle_stale_data()
            return

        self.remove_card(wallpaper.id)
        self.show_feedback(f"Removed from “{collection.name}”")

    def move_wallpaper(self, wallpaper: Wallpaper, target_id: int):
        """Move from the viewed collection to ``target_id``."""

        try:
            self.db.move_to_collection(
                wallpaper.id, self.current_collection_id, target_id
            )
        except (NotFoundError, ValueError):
            self.handle_stale_data()
            return

        target = self.db.get_collection(target_id)
        self.after_membership_change(wallpaper)
        self.show_feedback(f"Moved to “{target.name}”")

    def delete_wallpaper_from_library(self, wallpaper: Wallpaper):
        """Remove from the library and move the file to the Trash."""

        if self.db.get_wallpaper(wallpaper.id) is None:
            self.handle_stale_data()
            return

        collection_count = len(self.db.get_wallpaper_collections(wallpaper.id))

        if not dialogs.confirm_delete_wallpaper(
            self, wallpaper.filename, collection_count
        ):
            return

        # Release the file before moving it to the Trash.
        if self.preview.current_path == wallpaper.path:
            self.clear_preview()

        try:
            delete_wallpaper_permanently(self.db, wallpaper.id)
        except NotFoundError:
            self.handle_stale_data()
            return
        except InconsistentDeletionError as error:
            dialogs.show_error(self, "Deletion problem", str(error))
            self.reload_gallery()  # the record remains, its file is missing
            return
        except DeletionError as error:
            dialogs.show_error(self, "Could not delete", str(error))
            return

        self.remove_card(wallpaper.id)
        self.show_feedback(f"Moved “{wallpaper.filename}” to the Trash")