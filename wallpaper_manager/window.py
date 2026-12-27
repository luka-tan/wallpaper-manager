import logging
from collections.abc import Callable
from contextlib import contextmanager

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QFontMetrics, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QWidget,
    QHBoxLayout,
    QVBoxLayout,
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
    QSlider,
    QStackedWidget,
    QStyle,
    QStyleOptionButton,
)

from . import __version__, dialogs, settings, theme
from .config import WALLPAPER_DIR
from .gallery import DEFAULT_COLUMNS, MAX_COLUMNS, MIN_COLUMNS, SIDE_MARGIN, WallpaperGrid
from .importer import import_files
from .database import Collection, LibraryDatabase, NotFoundError, Wallpaper
from .matugen import generate_theme
from .preview import MediaPreview, VideoInfo

from .wallpaper import (
    DeletionError,
    InconsistentDeletionError,
    delete_wallpaper_permanently,
    get_wallpapers,
    apply_wallpaper,
    can_apply,
    format_name,
)

logger = logging.getLogger(__name__)

FEEDBACK_DURATION_MS = 3000

# How long the arrow keys must rest before the preview follows them: it reads
# the whole file, which would make a held key lag behind.
PREVIEW_DELAY_MS = 120

# Below this width, the sidebar (175), the gallery and the preview panel (285)
# no longer fit side by side with room for a comfortable column.
# The preview is then hidden; "Details" shows it in place of the gallery.
WIDE_LAYOUT_MIN_WIDTH = 755

# The smallest size the layout is designed for (sidebar 175, a small
# gallery and margins). Hyprland can still impose less; then Qt cuts the edges.
MINIMUM_WINDOW_SIZE = (520, 300)

# The gallery's header. A narrow window also shows "Details" and "Apply"
# there, so the texts and the gaps are shorter.
ADD_TEXT = "Add wallpaper"
ADD_TEXT_NARROW = "Add"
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

        width = self.style().subElementRect(
            QStyle.SubElement.SE_PushButtonContents, option, self
        ).width()

        if not self.icon().isNull():
            width -= self.iconSize().width() + 4  # Qt's gap before the text

        return width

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
        self.colors = theme.FALLBACK
        self.icons: dict[tuple[str, str], QIcon] = {}
        theme.load_font()
        self.selected_wallpaper: Wallpaper | None = None
        self.current_collection_id: int | None = None
        # The Favorites view: no collection, favorites only.
        self.favorites_only = False
        self.collection_buttons: dict[int, QPushButton] = {}
        # Where "Add wallpaper" copies files (a parameter for the tests).
        self.library_dir = WALLPAPER_DIR
        # Runs while the arrow keys move the selection (PREVIEW_DELAY_MS).
        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.setInterval(PREVIEW_DELAY_MS)
        self.preview_timer.timeout.connect(self.preview_browsed_wallpaper)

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

        self.apply_colors(self.colors)

    def apply_colors(self, colors: theme.Colors):
        """Show the interface in these colours (at any time)."""

        self.colors = colors
        self.icons.clear()
        self.setStyleSheet(theme.style_sheet(colors))

        self.set_button_icon(self.add_button, "plus", colors.accent)
        self.set_button_icon(self.new_collection_button, "plus", colors.text)
        self.set_button_icon(self.back_button, "arrow-left", colors.text)
        self.update_active_buttons()
        self.update_favorite_button()

        self.grid.set_colors(colors)

    def set_button_icon(self, button: QPushButton, name: str, color: str):
        # Drawing an icon takes milliseconds, and the sidebar asks for all of
        # its icons again at each navigation.
        if (name, color) not in self.icons:
            self.icons[name, color] = theme.button_icon(
                name, color, theme.disabled_text(self.colors)
            )

        button.setIconSize(QSize(theme.ICON_SIZE + theme.ICON_GAP, theme.ICON_SIZE))
        button.setIcon(self.icons[name, color])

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

        self.all_button = QPushButton("All wallpapers")
        self.all_button.setObjectName("NavigationButton")
        self.all_button.clicked.connect(
            lambda: self.select_collection(None)
        )

        self.favorites_button = QPushButton("Favorites")
        self.favorites_button.setObjectName("NavigationButton")
        self.favorites_button.clicked.connect(self.select_favorites)

        collections_label = QLabel("COLLECTIONS")
        collections_label.setObjectName("SectionLabel")

        self.collection_layout = QVBoxLayout()
        self.collection_layout.setSpacing(4)

        self.new_collection_button = QPushButton("New collection")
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
            button = ElidedButton(collection.name)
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
            (self.all_button, "grid", in_library and not self.favorites_only),
            (self.favorites_button, "star", in_library and self.favorites_only),
            *(
                (button, "folder", collection_id == self.current_collection_id)
                for collection_id, button in self.collection_buttons.items()
            ),
        ]

        for button, icon, active in states:
            self.set_button_icon(
                button, icon, self.colors.accent if active else self.colors.text
            )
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
        self.grid.scrollToTop()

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
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(10)

        # Lined up with the grid's images; the grid itself is as wide as the
        # container, with its scroll bar in the margin.
        top = QVBoxLayout()
        top.setContentsMargins(SIDE_MARGIN, 0, SIDE_MARGIN, 0)
        top.setSpacing(18)
        layout.addLayout(top)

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
        top.addLayout(header)

        # Search and thumbnail size
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search wallpapers...")
        self.search_input.textChanged.connect(self.filter_wallpapers)

        self.columns_slider = QSlider(Qt.Orientation.Horizontal)
        self.columns_slider.setFixedWidth(90)
        self.columns_slider.setRange(MIN_COLUMNS, MAX_COLUMNS)
        self.columns_slider.setPageStep(1)
        self.columns_slider.setToolTip("Number of columns")
        self.columns_slider.setAccessibleName("Number of columns")

        search_row = QHBoxLayout()
        search_row.setSpacing(12)
        search_row.addWidget(self.search_input, 1)
        search_row.addWidget(self.columns_slider)
        top.addLayout(search_row)

        # The grid, or a message when it would be empty
        self.grid = WallpaperGrid()
        self.grid.wallpaper_clicked.connect(self.select_wallpaper)
        self.grid.wallpaper_double_clicked.connect(self.apply_from_card)
        self.grid.selection_changed.connect(lambda _: self.preview_timer.start())
        self.grid.menu_requested.connect(self.show_card_menu)

        columns = settings.get_int(
            settings.GALLERY_COLUMNS, DEFAULT_COLUMNS, MIN_COLUMNS, MAX_COLUMNS
        )
        self.grid.set_columns(columns)
        self.columns_slider.setValue(columns)
        self.columns_slider.valueChanged.connect(self.on_columns_changed)

        self.gallery_pages = QStackedWidget()
        self.gallery_pages.addWidget(self.grid)
        self.gallery_pages.addWidget(self.build_empty_page())
        layout.addWidget(self.gallery_pages, 1)

        return container

    def build_empty_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(SIDE_MARGIN, 0, SIDE_MARGIN, 0)
        layout.setSpacing(6)

        self.empty_title = QLabel()
        self.empty_title.setObjectName("EmptyTitle")
        self.empty_text = QLabel()
        self.empty_text.setObjectName("Subtitle")

        layout.addStretch()
        for label in (self.empty_title, self.empty_text):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setWordWrap(True)
            layout.addWidget(label)
        layout.addStretch()

        return page

    def update_empty_state(self):
        """Explain an empty gallery instead of showing a blank area."""

        if self.grid.count:
            title, text = "No wallpaper matches this search.", ""
        elif self.current_collection_id is not None:
            title = "This collection is empty"
            text = (
                "Add files here, or right-click a wallpaper in the library "
                "and choose “Add to collection”."
            )
        elif self.favorites_only:
            title = "No favorites yet"
            text = "Right-click a wallpaper and choose “Add to favorites”."
        else:
            title = "No wallpapers yet"
            text = "Add images, GIFs or videos to start your library."

        self.empty_title.setText(title)
        self.empty_text.setText(text)
        self.empty_text.setVisible(bool(text))
        self.gallery_pages.setCurrentIndex(0 if self.grid.shown_count else 1)

    def on_columns_changed(self, columns: int):
        self.grid.set_columns(columns)

        try:
            settings.set_value(settings.GALLERY_COLUMNS, columns)
        except OSError as error:
            logger.warning("Could not save the number of columns: %s", error)

    # --------------------------------------------------
    # Preview
    # --------------------------------------------------

    def build_preview(self):
        content = QWidget()

        layout = QVBoxLayout(content)
        layout.setSpacing(12)

        # Only while the preview replaces the gallery (narrow window).
        self.back_button = QPushButton("Back to gallery")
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

        self.favorite_button = QPushButton("Add to favorites")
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
        """Show the current view's wallpapers.

        The grid keeps the search, the selection and the scroll position.
        Prefer reload_gallery() after edits: it also updates the preview.
        """

        self.grid.set_wallpapers(
            get_wallpapers(self.db, self.current_collection_id, self.favorites_only)
        )
        self.update_empty_state()
        self.update_header()

    def changeEvent(self, event):
        super().changeEvent(event)

        # Back from another application, which may have edited the files.
        if (
            event.type() == QEvent.Type.ActivationChange
            and self.isActiveWindow()
            and hasattr(self, "grid")  # the UI is built
        ):
            self.grid.check_files()

    def closeEvent(self, event):
        self.preview_timer.stop()
        self.preview.stop()
        self.grid.stop()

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
        """Show the current view again after an edit.

        Keeps the search text, the scroll position and the selected wallpaper
        (by database ID, if it is still in the view).
        """

        self.load_wallpapers()
        self.selected_wallpaper = self.grid.selected_wallpaper()

        if self.selected_wallpaper is None:
            self.clear_preview()
        else:
            # Same wallpaper: the preview is still correct.
            self.update_favorite_button()

    def remove_card(self, wallpaper_id: int):
        """Take one wallpaper out of the gallery.

        Clears the preview only if that wallpaper was selected.
        """

        self.grid.remove_wallpaper(wallpaper_id)

        if (
            self.selected_wallpaper is not None
            and self.selected_wallpaper.id == wallpaper_id
        ):
            self.clear_preview()

        self.update_empty_state()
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
                f"{plural(self.grid.count, 'wallpaper')} {scope}"
            )

    def show_feedback(self, message: str):
        """Show a short message in place of the count for a few seconds."""

        self.count_label.setText(message)
        self.feedback_timer.start(FEEDBACK_DURATION_MS)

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

    # --------------------------------------------------
    # Search
    # --------------------------------------------------

    def filter_wallpapers(self, text: str):
        self.grid.set_query(text)
        self.update_empty_state()

    # --------------------------------------------------
    # Selection
    # --------------------------------------------------

    def clear_preview(self):
        self.selected_wallpaper = None
        self.preview_timer.stop()
        self.grid.select(None)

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
            "Favorite" if favorite else "Add to favorites"
        )
        self.favorite_button.setToolTip(
            "Remove from favorites" if favorite else ""
        )
        self.set_button_icon(
            self.favorite_button,
            "star-filled" if favorite else "star",
            self.colors.accent if favorite else self.colors.text,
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

    def preview_browsed_wallpaper(self):
        """The arrow keys stopped on a wallpaper."""

        wallpaper = self.grid.selected_wallpaper()

        if wallpaper is not None:
            self.select_wallpaper(wallpaper)

    def select_wallpaper(self, wallpaper: Wallpaper):
        self.preview_timer.stop()
        self.grid.select(wallpaper.id)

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

        # Keep the gallery consistent with the preview.
        self.grid.show_failure(path, message)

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
            self.grid.update_wallpaper(updated)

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