import logging
from collections.abc import Callable
from contextlib import contextmanager

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import details, dialogs, matugen, settings, sidebar, theme
from .config import WALLPAPER_DIR
from .database import Collection, LibraryDatabase, NotFoundError, Wallpaper
from .details import DetailsPanel
from .gallery import DEFAULT_COLUMNS, MAX_COLUMNS, MIN_COLUMNS, SIDE_MARGIN, WallpaperGrid
from .importer import import_files
from .matugen import generate_theme
from .sidebar import Sidebar
from .statusbar import StatusBar
from .wallpaper import (
    DeletionError,
    InconsistentDeletionError,
    apply_wallpaper,
    can_apply,
    delete_wallpaper_permanently,
    get_wallpapers,
)
from .theming import ThemeWorker
from .viewer import Viewer
from .widgets import ElidedLabel, elide, restyle

logger = logging.getLogger(__name__)

FEEDBACK_DURATION_MS = 3000

# How long the arrow keys must rest before the details follow them.
PREVIEW_DELAY_MS = 120

# Narrower than this, the details panel covers the gallery instead of taking
# room from it.
OVERLAY_BELOW = 900
# Narrower than this, the sidebar is folded behind a button.
FOLD_BELOW = 700
# A narrower gallery has the search on a second row.
COMPACT_HEADER_BELOW = 720

VIEWER_KEYS = {
    Qt.Key.Key_Left,
    Qt.Key.Key_Right,
    Qt.Key.Key_Up,
    Qt.Key.Key_Down,
    Qt.Key.Key_Home,
    Qt.Key.Key_End,
}

# Hyprland can still impose less; then Qt cuts the edges.
MINIMUM_WINDOW_SIZE = (520, 300)

APPLY_UNAVAILABLE_TIP = (
    "This kind of wallpaper cannot be applied."
)


@contextmanager
def wait_cursor():
    """Show the busy cursor while a slow, blocking step runs."""

    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        yield
    finally:
        QApplication.restoreOverrideCursor()


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


class WallpaperWindow(QWidget):

    def __init__(self, db: LibraryDatabase):
        super().__init__()

        self.db = db
        self.colors = theme.FALLBACK
        self.icons = theme.IconSet(self.colors)
        theme.load_font()
        self.selected_wallpaper: Wallpaper | None = None
        self.current_collection_id: int | None = None
        # The Favorites view: no collection, favorites only.
        self.favorites_only = False
        # Where "Add wallpaper" copies files (a parameter for the tests).
        self.library_dir = WALLPAPER_DIR
        # Runs while the arrow keys move the selection (PREVIEW_DELAY_MS).
        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.setInterval(PREVIEW_DELAY_MS)
        self.preview_timer.timeout.connect(self.preview_browsed_wallpaper)

        # Runs just after a click opened the details panel (see eventFilter()).
        self.double_click_timer = QTimer(self)
        self.double_click_timer.setSingleShot(True)
        self.double_click_timer.timeout.connect(self.watch_mouse)

        # While running, the bar under the gallery shows a message.
        self.feedback_timer = QTimer(self)
        self.feedback_timer.setSingleShot(True)
        self.feedback_timer.timeout.connect(lambda: self.status_bar.set_message(""))

        self.setWindowTitle("Wallpaper Manager")
        self.resize(1280, 720)
        self.setMinimumSize(*MINIMUM_WINDOW_SIZE)

        # The details panel opens with a click and stays open until closed; the
        # arrow keys only change what it shows.
        self.panel_open = False
        # The large preview covers the window.
        self.viewing = False
        # Folded sidebar: shown over the gallery on demand.
        self.sidebar_open = False

        self.theming = ThemeWorker(lambda path: generate_theme(path), self)
        self.theming.theme_ready.connect(self.on_theme_ready)
        self.theming.theme_failed.connect(self.on_theme_failed)
        self.theming.palette_ready.connect(self.on_palette_ready)

        self.build_ui()
        self.refresh_collections()
        self.load_wallpapers()
        self.update_applied()
        self.restore_colors()
        self.update_layout()
        self.focus_gallery()  # the arrow keys work at once

    # --------------------------------------------------
    # UI
    # --------------------------------------------------

    def build_ui(self):
        # Placed by update_layout(): the panels can lie over the gallery.
        self.gallery = self.build_gallery()
        self.gallery.setParent(self)

        self.sidebar = Sidebar(self)
        self.sidebar.library_requested.connect(lambda: self.select_collection(None))
        self.sidebar.favorites_requested.connect(self.select_favorites)
        self.sidebar.collection_requested.connect(self.select_collection)
        self.sidebar.collection_menu_requested.connect(self.show_collection_menu)
        self.sidebar.new_collection_requested.connect(self.create_new_collection)

        self.details = DetailsPanel(self)
        self.details.close_requested.connect(self.close_panel)
        self.details.favorite_requested.connect(self.toggle_selected_favorite)
        self.details.apply_requested.connect(self.apply_selected)
        self.details.collections_requested.connect(self.edit_selected_collections)
        self.details.preview_requested.connect(self.open_viewer)
        self.details.preview.failed.connect(self.on_preview_failed)
        # Remembered between launches
        self.details.sound_check.setChecked(settings.get_bool(settings.VIDEO_SOUND))
        self.details.sound_check.toggled.connect(self.on_sound_toggled)

        self.viewer = Viewer(self.grid, self)
        self.viewer.close_requested.connect(self.close_viewer)
        self.viewer.apply_requested.connect(self.apply_selected)
        self.viewer.favorite_requested.connect(self.toggle_selected_favorite)
        self.viewer.wallpaper_chosen.connect(self.follow_selection)
        self.viewer.preview.failed.connect(self.on_preview_failed)

        self.apply_colors(self.colors)

    def apply_colors(self, colors: theme.Colors):
        """Show the interface in these colours (at any time)."""

        self.colors = colors
        self.icons = theme.IconSet(colors)
        self.setStyleSheet(theme.style_sheet(colors))

        self.icons.put(self.add_button, "plus", colors.text)
        self.icons.put(self.menu_button, "menu", colors.text)
        self.icons.put(self.collection_button, "more", colors.text)
        self.sidebar.apply_colors(colors, self.icons)
        self.details.apply_colors(colors, self.icons)
        self.viewer.apply_colors(colors, self.icons)
        self.grid.set_colors(colors)

    # --------------------------------------------------
    # Colours: Matugen's for the applied wallpaper
    # --------------------------------------------------

    def restore_colors(self):
        """Open with the theme of the wallpaper applied last."""

        applied = settings.last_wallpaper()

        if applied is None or not matugen.matugen_installed():
            return

        path = applied[0]
        saved = settings.theme_colors(path)

        if saved is not None:
            self.apply_colors(theme.Colors.from_mapping(saved))
        elif path.is_file():  # applied by an older version
            self.theming.read(path)

    def on_theme_ready(self, path, palette: dict[str, str] | None):
        colors = theme.Colors.from_mapping(palette) if palette else theme.FALLBACK

        try:
            settings.remember_theme(path, palette or {})
        except OSError as error:
            logger.warning("Could not save the theme's colours: %s", error)

        if colors != self.colors:
            self.apply_colors(colors)

    def on_theme_failed(self, path, message: str):
        self.on_theme_ready(path, None)
        QMessageBox.warning(
            self,
            "Theme error",
            f"Wallpaper applied, but theme generation failed:\n\n{message}",
        )

    def on_palette_ready(self, path, palette: dict[str, str] | None):
        shown = self.details.wallpaper

        if shown is not None and shown.path == path:
            self.show_palette(palette)

    def show_palette(self, palette: dict[str, str] | None):
        self.details.set_palette(
            theme.Colors.from_mapping(palette) if palette else None, visible=bool(palette)
        )

    def request_palette(self, wallpaper: Wallpaper):
        """Show the wallpaper's own colours, as soon as they are known."""

        if not matugen.matugen_installed():
            self.details.set_palette(None, visible=False)
            return

        palette = self.theming.palette(wallpaper.path)

        if palette:
            self.show_palette(palette)
        else:
            self.details.set_palette(None)  # keeps its place

    # --------------------------------------------------
    # Views and collections
    # --------------------------------------------------

    def refresh_collections(self):
        self.sidebar.set_collections(self.db.list_collections())
        self.update_sidebar()
        self.update_counts()

    def update_sidebar(self):
        """Highlight the view being shown."""

        self.sidebar.set_active(self.current_collection_id, self.favorites_only)

    def update_counts(self):
        """Count the wallpapers of each view."""

        library = get_wallpapers(self.db)
        self.sidebar.set_counts(
            len(library),
            sum(wallpaper.is_favorite for wallpaper in library),
            self.db.collection_counts(),
        )

    def update_applied(self):
        """Name the wallpaper applied last."""

        applied = settings.last_wallpaper()
        self.sidebar.set_applied(
            None if applied is None else applied[0].stem, themed=matugen.matugen_installed()
        )

    def select_view(self, collection_id: int | None, favorites_only: bool):
        """Switch the gallery to a library, favorites or collection view."""

        self.current_collection_id = collection_id
        self.favorites_only = favorites_only
        self.sidebar_open = False
        self.clear_selection()
        self.update_sidebar()

        self.search_input.clear()
        self.load_wallpapers()
        self.grid.scrollToTop()
        self.focus_gallery()  # to browse the new view at once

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
        self.update_collections()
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
            self.update_sidebar()
            self.reload_gallery()

        self.update_collections()
        self.show_feedback(f"Deleted collection “{collection.name}”")

    def handle_missing_collection(self):
        """Recover when a collection was deleted behind the window's back."""

        dialogs.show_warning(
            self,
            "Collection error",
            "This collection no longer exists.",
        )
        self.refresh_collections()

        if self.current_collection_id not in self.sidebar.collection_buttons:
            self.current_collection_id = None
            self.update_sidebar()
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
            and self.current_collection_id not in self.sidebar.collection_buttons
        ):
            self.current_collection_id = None
            self.update_sidebar()

        self.reload_gallery()
        self.update_collections()

    # --------------------------------------------------
    # Gallery
    # --------------------------------------------------

    def build_gallery(self):
        container = QWidget()

        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Only when the sidebar is folded
        self.menu_button = self.icon_button("Show the sidebar")
        self.menu_button.clicked.connect(self.toggle_sidebar)

        self.page_title = ElidedLabel("Wallpapers")
        self.page_title.setObjectName("PageTitle")
        self.count_label = ElidedLabel()
        self.count_label.setObjectName("Subtitle")

        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(self.page_title)
        titles.addWidget(self.count_label)

        # Only in a collection's view
        self.collection_button = self.icon_button("Rename or delete this collection")
        self.collection_button.clicked.connect(self.show_current_collection_menu)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search")
        self.search_input.setAccessibleName("Search wallpapers")
        self.search_input.textChanged.connect(self.filter_wallpapers)

        self.columns_slider = QSlider(Qt.Orientation.Horizontal)
        self.columns_slider.setFixedWidth(90)
        self.columns_slider.setRange(MIN_COLUMNS, MAX_COLUMNS)
        self.columns_slider.setPageStep(1)
        self.columns_slider.setToolTip("Number of columns")
        self.columns_slider.setAccessibleName("Number of columns")

        self.add_button = QPushButton("Add")
        self.add_button.setObjectName("AddButton")
        self.add_button.setToolTip(
            "Copy images, animations (GIF, WebP) or videos into the library"
        )
        self.add_button.clicked.connect(self.add_wallpapers)

        # While a wallpaper is selected and the details panel, which has its
        # own button, is closed
        self.quick_apply_button = QPushButton("Apply")
        self.quick_apply_button.setObjectName("QuickApplyButton")
        self.quick_apply_button.setVisible(False)
        self.quick_apply_button.clicked.connect(self.apply_selected)

        self.search_row = QHBoxLayout()
        self.search_row.setSpacing(12)
        self.search_row.addWidget(self.search_input, 1)
        self.search_row.addWidget(self.columns_slider)

        self.title_row = QHBoxLayout()
        self.title_row.setSpacing(12)
        self.title_row.addWidget(self.menu_button)
        self.title_row.addLayout(titles, 1)
        self.title_row.addWidget(self.collection_button)
        self.title_row.addWidget(self.quick_apply_button)
        self.title_row.addWidget(self.add_button)

        self.header = QVBoxLayout()
        self.header.setContentsMargins(SIDE_MARGIN, 18, SIDE_MARGIN, 9)
        self.header.setSpacing(12)
        self.header.addLayout(self.title_row)
        self.compact_header: bool | None = None  # see update_header_layout()
        layout.addLayout(self.header)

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

        self.status_bar = StatusBar()
        layout.addWidget(self.status_bar)

        return container

    def icon_button(self, name: str) -> QPushButton:
        button = QPushButton()
        button.setObjectName("IconButton")
        button.setFixedSize(34, 34)
        button.setToolTip(name)
        button.setAccessibleName(name)
        button.setVisible(False)
        return button

    def show_current_collection_menu(self):
        if self.current_collection_id is not None:
            self.show_collection_menu(
                self.current_collection_id,
                self.collection_button.mapToGlobal(
                    QPoint(0, self.collection_button.height() + 4)
                ),
            )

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
            text = "Select a wallpaper and press F to add it here."
        else:
            title = "No wallpapers yet"
            text = "Add images, GIFs or videos to start your library."

        self.empty_title.setText(title)
        self.empty_text.setText(text)
        self.empty_text.setVisible(bool(text))

        browsing = self.focusWidget() in (self.grid, self)
        self.gallery_pages.setCurrentIndex(0 if self.grid.shown_count else 1)

        if browsing:
            self.focus_gallery()

    def focus_gallery(self):
        """Leave the other widgets, so that the shortcuts work."""

        # An empty grid is hidden, and cannot have the focus: update_empty_state()
        # gives it back.
        (self.grid if self.grid.shown_count else self).setFocus()

    def on_columns_changed(self, columns: int):
        self.grid.set_columns(columns)

        try:
            settings.set_value(settings.GALLERY_COLUMNS, columns)
        except OSError as error:
            logger.warning("Could not save the number of columns: %s", error)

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
        self.update_counts()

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
        QApplication.instance().removeEventFilter(self)
        self.details.preview.shutdown()
        self.viewer.preview.shutdown()
        self.grid.stop()
        self.theming.stop()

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
            self.clear_selection()
        else:
            # Same wallpaper: the preview is still correct.
            self.details.set_favorite(self.selected_wallpaper.is_favorite)

    def remove_card(self, wallpaper_id: int):
        """Take one wallpaper out of the gallery.

        Clears the preview only if that wallpaper was selected.
        """

        self.grid.remove_wallpaper(wallpaper_id)

        if (
            self.selected_wallpaper is not None
            and self.selected_wallpaper.id == wallpaper_id
        ):
            self.clear_selection()

        self.update_empty_state()
        self.update_header()
        self.update_counts()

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
        self.collection_button.setVisible(self.current_collection_id is not None)

        self.count_label.setText(f"{plural(self.grid.count, 'wallpaper')} {scope}")

    def show_feedback(self, message: str):
        """Show a short message under the gallery for a few seconds."""

        self.status_bar.set_message(message)
        self.feedback_timer.start(FEEDBACK_DURATION_MS)

    # --------------------------------------------------
    # Layout
    # --------------------------------------------------

    def resizeEvent(self, event):
        super().resizeEvent(event)

        if hasattr(self, "viewer"):  # the UI is built
            self.update_layout()

    def update_layout(self):
        """Place the panels: beside the gallery, or over it when it is narrow.

        Hiding the details pauses a GIF or video (MediaPreview.hideEvent).
        """

        width, height = self.width(), self.height()
        overlay = width < OVERLAY_BELOW
        folded = width < FOLD_BELOW

        if not folded:
            self.sidebar_open = False

        # Never both over the gallery: there is no room.
        panel = (
            self.panel_open
            and self.selected_wallpaper is not None
            and not self.sidebar_open
            and not self.viewing
        )

        left = 0 if folded else sidebar.WIDTH
        right = 0 if overlay or not panel else details.WIDTH

        self.gallery.setGeometry(left, 0, width - left - right, height)
        self.sidebar.setGeometry(0, 0, sidebar.WIDTH, height)
        self.details.setGeometry(
            max(0, width - details.WIDTH), 0, min(width, details.WIDTH), height
        )
        restyle(self.sidebar, "overlay", folded)
        restyle(self.details, "overlay", overlay)

        self.viewer.setGeometry(0, 0, width, height)
        self.gallery.setVisible(not self.viewing)

        self.status_bar.set_panel(panel, details.WIDTH if panel and overlay else 0)

        # Qt would give the focus of a hidden panel to any widget, such as the
        # search, where the shortcuts would be typed.
        focused = self.focusWidget()
        hidden = [
            side
            for side, shown in (
                (self.details, panel),
                (self.sidebar, (not folded or self.sidebar_open) and not self.viewing),
                (self.viewer, self.viewing),
            )
            if not shown
        ]
        if focused is not None and any(
            side is focused or side.isAncestorOf(focused) for side in hidden
        ):
            self.focus_gallery()

        self.details.setVisible(self.details not in hidden)
        self.sidebar.setVisible(self.sidebar not in hidden)
        self.sidebar.raise_()
        self.viewer.setVisible(self.viewing)
        self.viewer.raise_()
        self.menu_button.setVisible(folded)
        self.quick_apply_button.setVisible(
            self.selected_wallpaper is not None and not panel
        )
        self.update_header_layout(self.gallery.width() < COMPACT_HEADER_BELOW)
        self.watch_mouse()

    def update_header_layout(self, compact: bool):
        if compact == self.compact_header:
            return

        self.compact_header = compact
        self.header.removeItem(self.search_row)
        self.title_row.removeItem(self.search_row)

        if compact:
            self.search_input.setMinimumWidth(0)
            self.search_input.setMaximumWidth(16777215)  # Qt's "no limit"
            self.header.addLayout(self.search_row)
        else:
            self.search_input.setFixedWidth(220)
            before = self.title_row.indexOf(self.quick_apply_button)
            self.title_row.insertLayout(before, self.search_row)

    def close_panel(self):
        """Close the details; the wallpaper stays selected."""

        self.panel_open = False
        self.details.clear()
        self.update_layout()
        self.grid.show_selected()
        self.focus_gallery()

    def open_viewer(self):
        """Show the selected wallpaper as large as the window allows."""

        if self.viewing or not self.settle_selection():
            return

        self.details.clear()  # never two videos at once
        self.sidebar_open = False
        self.viewing = True
        self.update_layout()
        self.viewer.setFocus()
        self.follow_selection(self.selected_wallpaper)

    def close_viewer(self):
        """Back to the gallery, on the wallpaper seen last."""

        self.settle_selection()  # an arrow key may just have been pressed
        self.viewing = False
        self.viewer.clear()
        self.update_layout()

        if self.selected_wallpaper is not None:
            self.follow_selection(self.selected_wallpaper)

        self.grid.show_selected()
        self.focus_gallery()

    def browse_viewer(self, key: int, held: bool):
        """Go to another wallpaper of the gallery with the arrow keys."""

        items = self.grid.shown_wallpapers()
        current = self.grid.selected_wallpaper()
        position = next(
            (i for i, item in enumerate(items) if item.id == current.id), -1
        ) if current is not None else -1
        target = {
            Qt.Key.Key_Left: max(0, position - 1),
            Qt.Key.Key_Up: max(0, position - 1),
            Qt.Key.Key_Home: 0,
            Qt.Key.Key_End: len(items) - 1,
        }.get(key, min(len(items) - 1, position + 1))

        if not items or target == position:
            return

        if held:
            # Only thumbnails, until the key is released or rests.
            self.grid.select(items[target].id)
            self.viewer.show_wallpaper(
                items[target], items, self.grid.thumbnail(items[target]), load=False
            )
            self.preview_timer.start()
        else:
            self.follow_selection(items[target])

    def toggle_sidebar(self):
        self.sidebar_open = not self.sidebar_open
        self.update_layout()

    def fold_sidebar(self):
        if self.sidebar_open:
            self.toggle_sidebar()

    def keyPressEvent(self, event):
        """The shortcuts: the keys that the focused widget did not use.

        A text field uses all of them but Esc, and a focused button uses Space.
        """

        modifiers = event.modifiers() & ~(
            Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.KeypadModifier
        )

        if event.key() == Qt.Key.Key_Escape:
            self.go_back()
        elif self.viewing and event.key() in VIEWER_KEYS and not modifiers:
            self.browse_viewer(event.key(), event.isAutoRepeat())
        elif event.text() == "/" and not self.viewing:  # whatever the keyboard's layout
            self.start_search()
        elif (
            modifiers
            or event.isAutoRepeat()
            or not (self.viewing or self.grid.hasFocus())
        ):
            super().keyPressEvent(event)
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.settle_selection():
                self.apply_selected()
        elif event.key() == Qt.Key.Key_F:
            if self.settle_selection():
                self.toggle_selected_favorite()
        elif event.key() == Qt.Key.Key_Space:
            if self.viewing:
                self.close_viewer()
            else:
                self.open_viewer()
        else:
            super().keyPressEvent(event)

    def settle_selection(self) -> bool:
        """Get ready to act on the selection; whether there is one in sight."""

        if self.preview_timer.isActive():  # the arrow keys just moved it
            self.preview_browsed_wallpaper()

        return self.selected_wallpaper is not None and (
            self.details.isVisible()
            or self.viewing
            or self.grid.selectionModel().hasSelection()
        )

    def start_search(self):
        self.fold_sidebar()
        self.search_input.setFocus()
        self.search_input.selectAll()

    def go_back(self):
        """Esc: leave or close one thing."""

        if self.search_input.hasFocus():
            self.focus_gallery()  # leaves the search without closing anything
        elif self.viewing:
            self.close_viewer()
        elif self.sidebar_open:
            self.fold_sidebar()
        elif self.panel_open:
            self.close_panel()

    # --------------------------------------------------
    # Search
    # --------------------------------------------------

    def filter_wallpapers(self, text: str):
        self.grid.set_query(text)
        self.update_empty_state()

    # --------------------------------------------------
    # Selection
    # --------------------------------------------------

    def clear_selection(self):
        """Select nothing: the details panel closes, it has nothing to show."""

        self.selected_wallpaper = None
        self.panel_open = False
        self.viewing = False
        self.viewer.clear()
        self.preview_timer.stop()
        self.grid.select(None)
        self.details.clear()
        self.update_apply_buttons()
        self.update_layout()

    def update_apply_buttons(self, applied: bool = False):
        """Update the details' Apply button and the header's."""

        wallpaper = self.selected_wallpaper
        applicable = wallpaper is not None and can_apply(wallpaper)
        tip = "" if wallpaper is None or applicable else APPLY_UNAVAILABLE_TIP

        self.details.apply_button.setText("Applied!" if applied else "Apply wallpaper")
        # "Done!" is as wide as "Apply": the header does not move.
        self.quick_apply_button.setText("Done!" if applied else "Apply")

        self.viewer.apply_button.setText("Applied!" if applied else "Apply · Enter")

        for button in (
            self.details.apply_button,
            self.quick_apply_button,
            self.viewer.apply_button,
        ):
            button.setEnabled(applicable)
            button.setToolTip(tip)

    def update_collections(self):
        """Show which collections the selected wallpaper belongs to."""

        if self.selected_wallpaper is not None:
            self.details.set_collections([
                collection.name
                for collection in self.db.get_wallpaper_collections(
                    self.selected_wallpaper.id
                )
            ])

    def edit_selected_collections(self):
        if self.selected_wallpaper is not None:
            self.edit_wallpaper_collections(self.selected_wallpaper)

    def preview_browsed_wallpaper(self):
        """The arrow keys stopped on a wallpaper."""

        wallpaper = self.grid.selected_wallpaper()

        if wallpaper is not None:
            self.follow_selection(wallpaper)

    def select_wallpaper(self, wallpaper: Wallpaper):
        """A click: select the wallpaper and open its details."""

        was_open = self.panel_open
        self.panel_open = True
        self.follow_selection(wallpaper)

        if not was_open:
            self.grid.show_selected()  # the images have moved
            self.double_click_timer.start(QApplication.doubleClickInterval())
            self.watch_mouse()

    def watch_mouse(self):
        """Only filter the application's events while it is useful."""

        if self.sidebar_open or self.double_click_timer.isActive():
            QApplication.instance().installEventFilter(self)
        else:
            QApplication.instance().removeEventFilter(self)

    def eventFilter(self, watched, event):
        """Two things that no single widget can see.

        A click anywhere outside the open sidebar folds it (and still does
        what it does).

        A double-click whose first click opened the details: the images have
        moved, and the pointer may now be over another one or over a button of
        the panel. It still belongs to the wallpaper that was clicked.
        """

        if (
            event.type() == QEvent.Type.MouseButtonDblClick
            and event.button() == Qt.MouseButton.LeftButton
            and self.double_click_timer.isActive()
        ):
            self.double_click_timer.stop()
            self.watch_mouse()
            self.apply_selected()
            return True

        if (
            event.type() == QEvent.Type.MouseButtonPress
            and self.sidebar_open
            and isinstance(watched, QWidget)
            and watched.window() is self
            # Not "watched": what the sidebar's labels ignore reaches the window.
            and not self.sidebar.rect().contains(
                self.sidebar.mapFromGlobal(event.globalPosition().toPoint())
            )
        ):
            self.fold_sidebar()

        return False

    def follow_selection(self, wallpaper: Wallpaper):
        """Select a wallpaper; an open details panel shows it."""

        self.preview_timer.stop()
        self.grid.select(wallpaper.id)

        # The file may have been removed since the gallery was loaded.
        try:
            file_size = wallpaper.path.stat().st_size
        except OSError:
            self.clear_selection()
            self.show_feedback(f"File not found: {wallpaper.filename}")
            return

        self.selected_wallpaper = wallpaper
        self.update_apply_buttons()
        self.update_layout()

        if self.viewing:
            self.viewer.show_wallpaper(
                wallpaper, self.grid.shown_wallpapers(), self.grid.thumbnail(wallpaper)
            )
        elif self.panel_open:
            self.details.show_wallpaper(
                wallpaper, file_size, self.grid.loader.peek(wallpaper)
            )
            self.request_palette(wallpaper)
            self.update_collections()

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
        sound = self.selected_wallpaper.type == "video" and self.details.sound_check.isChecked()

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

        self.update_applied()

        self.update_apply_buttons(applied=True)
        self.show_feedback(f"Applied “{path.stem}”")
        self.theming.generate(path)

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
        # Right-clicking selects the wallpaper the menu acts on; it does not
        # open the details.
        self.follow_selection(wallpaper)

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
            self.details.set_favorite(updated.is_favorite)
            self.viewer.set_favorite(updated.is_favorite)

        self.update_counts()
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
        self.follow_selection(wallpaper)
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

        self.update_counts()
        self.update_collections()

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
        if self.details.preview.current_path == wallpaper.path:
            self.clear_selection()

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