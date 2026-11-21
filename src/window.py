import logging
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QWidget,
    QHBoxLayout,
    QVBoxLayout,
    QGridLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QFrame,
    QLineEdit,
    QMessageBox,
    QFileDialog,
    QInputDialog,
)

from .database import LibraryDatabase
from .matugen import generate_theme

from .wallpaper import (
    get_wallpapers,
    generate_thumbnail,
    apply_wallpaper,
)

logger = logging.getLogger(__name__)


class WallpaperCard(QFrame):
    clicked = Signal(Path)

    def __init__(self, wallpaper: Path):
        super().__init__()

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

        # Wallpaper name
        self.name = QLabel(wallpaper.stem)
        self.name.setObjectName("CardName")
        self.name.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.name.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        self.name.setToolTip(wallpaper.name)

        layout.addWidget(self.thumbnail)
        layout.addWidget(self.name)

    def load_thumbnail(self):
        # A missing, corrupt or unreadable image must only affect its own
        # card. Pillow raises many exception types, so catch broadly here.
        try:
            thumbnail_path = generate_thumbnail(self.wallpaper)
        except Exception as error:
            logger.warning(
                "Could not create a thumbnail for %s: %s",
                self.wallpaper,
                error,
            )
            self.thumbnail.setText("Preview unavailable")
            return

        pixmap = QPixmap(str(thumbnail_path))

        if pixmap.isNull():
            self.thumbnail.setText("Preview unavailable")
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

        self.thumbnail.setPixmap(cropped)

    def set_selected(self, selected: bool):
        self.setProperty("selected", selected)

        self.style().unpolish(self)
        self.style().polish(self)
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.wallpaper)

        super().mousePressEvent(event)


class WallpaperWindow(QWidget):

    def __init__(self, db: LibraryDatabase):
        super().__init__()

        self.db = db
        self.selected_wallpaper = None
        self.cards = []
        self.current_collection_id = None
        self.collection_buttons = []

        self.setWindowTitle("Wallpaper Manager")
        self.resize(1150, 720)
        self.setMinimumSize(850, 550)

        self.build_ui()
        self.load_wallpapers()

    # --------------------------------------------------
    # UI
    # --------------------------------------------------

    def build_ui(self):
        main_layout = QHBoxLayout(self)
        main_layout.setContentsMargins(12, 12, 12, 12)
        main_layout.setSpacing(12)

        sidebar = self.build_sidebar()
        gallery = self.build_gallery()
        preview = self.build_preview()

        main_layout.addWidget(sidebar)
        main_layout.addWidget(gallery, 1)
        main_layout.addWidget(preview)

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

            QPushButton#ApplyButton {
                background-color: #80d4dc;
                color: #111719;
                border: none;
                border-radius: 9px;
                padding: 12px;
                font-weight: bold;
            }

            QPushButton#ApplyButton:hover {
                background-color: #a1e5eb;
            }

            QPushButton#ApplyButton:disabled {
                background-color: #354346;
                color: #899393;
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
        """)

    # --------------------------------------------------
    # Sidebar
    # --------------------------------------------------

    def build_sidebar(self):
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(175)

        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(15, 20, 15, 15)
        layout.setSpacing(10)

        title = QLabel("WALLPAPER\nMANAGER")
        title.setObjectName("AppTitle")

        library_label = QLabel("LIBRARY")
        library_label.setObjectName("SectionLabel")

        self.all_button = QPushButton("◉   All wallpapers")
        self.all_button.setObjectName("NavigationButton")
        self.all_button.clicked.connect(
            lambda: self.select_collection(None)
        )

        collections_label = QLabel("COLLECTIONS")
        collections_label.setObjectName("SectionLabel")

        self.collection_layout = QVBoxLayout()
        self.collection_layout.setSpacing(4)

        self.new_collection_button = QPushButton("+   New collection")
        self.new_collection_button.setObjectName("NavigationButton")
        self.new_collection_button.clicked.connect(
            self.create_new_collection
        )

        version = QLabel("Personal project\nLinux desktop")
        version.setObjectName("Subtitle")

        layout.addWidget(title)
        layout.addSpacing(25)
        layout.addWidget(library_label)
        layout.addWidget(self.all_button)
        layout.addSpacing(15)
        layout.addWidget(collections_label)
        layout.addLayout(self.collection_layout)
        layout.addWidget(self.new_collection_button)
        layout.addStretch()
        layout.addWidget(version)

        self.refresh_collections()

        return sidebar

    def refresh_collections(self):
        while self.collection_layout.count():
            item = self.collection_layout.takeAt(0)

            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        self.collection_buttons.clear()

        for collection in self.db.list_collections():
            button = QPushButton(f"◈   {collection.name}")
            button.setObjectName("NavigationButton")

            button.clicked.connect(
                lambda checked=False, collection_id=collection.id:
                    self.select_collection(collection_id)
            )

            self.collection_layout.addWidget(button)
            self.collection_buttons.append(button)
    def select_collection(self, collection_id: int | None):
        self.current_collection_id = collection_id
        self.selected_wallpaper = None

        self.preview_image.clear()
        self.preview_image.setText("Select a wallpaper")
        self.preview_name.setText("No selection")
        self.resolution_label.setText("Resolution —")
        self.format_label.setText("Format —")
        self.size_label.setText("File size —")
        self.apply_button.setEnabled(False)

        self.search_input.clear()
        self.load_wallpapers()

    def create_new_collection(self):
        name, accepted = QInputDialog.getText(
            self,
            "New collection",
            "Collection name:"
        )

        if not accepted:
            return

        try:
            collection = self.db.create_collection(name)
        except Exception as error:
            QMessageBox.warning(
                self,
                "Collection error",
                str(error)
            )
            return

        self.refresh_collections()
        self.select_collection(collection.id)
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

        title = QLabel("Wallpapers")
        title.setObjectName("PageTitle")

        self.count_label = QLabel("Your collection")
        self.count_label.setObjectName("Subtitle")

        title_container.addWidget(title)
        title_container.addWidget(self.count_label)

        header.addLayout(title_container)
        header.addStretch()

        layout.addLayout(header)

        # Search
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search wallpapers...")
        self.search_input.textChanged.connect(self.filter_wallpapers)

        layout.addWidget(self.search_input)

        # Scroll area
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)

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
        preview = QFrame()
        preview.setObjectName("Preview")
        preview.setFixedWidth(285)

        layout = QVBoxLayout(preview)
        layout.setContentsMargins(15, 20, 15, 15)
        layout.setSpacing(12)

        title = QLabel("PREVIEW")
        title.setObjectName("SectionLabel")

        self.preview_image = QLabel("Select a wallpaper")
        self.preview_image.setObjectName("PreviewImage")
        self.preview_image.setFixedSize(253, 170)
        self.preview_image.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.preview_name = QLabel("No selection")
        self.preview_name.setObjectName("PreviewName")
        self.preview_name.setWordWrap(True)

        self.resolution_label = QLabel("Resolution —")
        self.format_label = QLabel("Format —")
        self.size_label = QLabel("File size —")

        for label in (
            self.resolution_label,
            self.format_label,
            self.size_label,
        ):
            label.setObjectName("Metadata")

        self.apply_button = QPushButton("Apply wallpaper")
        self.apply_button.setObjectName("ApplyButton")
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self.apply_selected)

        layout.addWidget(title)
        layout.addWidget(self.preview_image)
        layout.addWidget(self.preview_name)
        layout.addSpacing(5)
        layout.addWidget(self.resolution_label)
        layout.addWidget(self.format_label)
        layout.addWidget(self.size_label)

        layout.addStretch()
        layout.addWidget(self.apply_button)

        return preview

    # --------------------------------------------------
    # Wallpaper loading
    # --------------------------------------------------

    def load_wallpapers(self):
        wallpapers = get_wallpapers(self.db, self.current_collection_id)

        # Dispose of the previous cards. deleteLater() lets Qt destroy each
        # widget safely once control returns to the event loop.
        for card in self.cards:
            self.grid.removeWidget(card)
            card.hide()
            card.deleteLater()

        self.cards.clear()

        for wallpaper in wallpapers:
            card = WallpaperCard(wallpaper.path)
            card.setProperty("matches_search", True)
            card.clicked.connect(self.select_wallpaper)

            self.cards.append(card)

        self.count_label.setText(
            f"{len(wallpapers)} wallpapers in your collection"
        )

        self.update_grid()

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

        # Calculate number of columns
        available_width = self.scroll_area.viewport().width()
        columns = max(1, (available_width + 14) // 234)

        for index, card in enumerate(visible_cards):
            row = index // columns
            column = index % columns

            self.grid.addWidget(card, row, column)
            card.show()

    # --------------------------------------------------
    # Resize
    # --------------------------------------------------

    def resizeEvent(self, event):
        super().resizeEvent(event)

        if hasattr(self, "scroll_area"):
            self.update_grid()

    # --------------------------------------------------
    # Search
    # --------------------------------------------------

    def filter_wallpapers(self, text):
        query = text.lower().strip()

        for card in self.cards:
            matches = query in card.wallpaper.name.lower()

            card.setProperty("matches_search", matches)

        self.update_grid()

    # --------------------------------------------------
    # Selection
    # --------------------------------------------------

    def select_wallpaper(self, wallpaper: Path):
        for card in self.cards:
            card.set_selected(card.wallpaper == wallpaper)

        # The file may have been removed since the gallery was loaded.
        try:
            size_mb = wallpaper.stat().st_size / (1024 * 1024)
        except OSError:
            self.selected_wallpaper = None
            self.preview_image.clear()
            self.preview_image.setText("File not found")
            self.preview_name.setText(wallpaper.name)
            self.resolution_label.setText("Resolution —")
            self.format_label.setText("Format —")
            self.size_label.setText("File size —")
            self.apply_button.setEnabled(False)
            return

        self.selected_wallpaper = wallpaper

        image = QPixmap(str(wallpaper))

        if not image.isNull():
            scaled = image.scaled(
                253,
                170,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )

            self.preview_image.setPixmap(scaled)

            self.resolution_label.setText(
                f"Resolution  {image.width()} × {image.height()}"
            )
        else:
            self.preview_image.clear()
            self.preview_image.setText("Preview unavailable")
            self.resolution_label.setText("Resolution —")

        self.preview_name.setText(wallpaper.name)

        self.format_label.setText(
            f"Format  {wallpaper.suffix.upper().replace('.', '')}"
        )

        self.size_label.setText(
            f"File size  {size_mb:.2f} MB"
        )

        self.apply_button.setEnabled(True)
        self.apply_button.setText("Apply wallpaper")

    # --------------------------------------------------
    # Apply
    # --------------------------------------------------

    def apply_selected(self):
        if self.selected_wallpaper is None:
            return

        try:
            apply_wallpaper(self.selected_wallpaper)
        except Exception as error:
            QMessageBox.critical(
            self,
            "Wallpaper error",
            str(error),
        )
            return

        try:
            generate_theme(self.selected_wallpaper)
        except Exception as error:
            QMessageBox.warning(
            self,
            "Theme error",
            f"Wallpaper applied, but theme generation failed:\n\n{error}",
        )
            return

        self.apply_button.setText("Applied!")