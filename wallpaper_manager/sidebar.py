"""The sidebar: library views, collections and the applied wallpaper.

It only shows what the window gives it, and reports what the user asks for.
"""

from collections.abc import Iterable

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

from . import __version__, theme
from .database import Collection
from .widgets import ElidedButton, ElidedLabel, PanelScrollArea, restyle

WIDTH = 232


def navigation_button(text: str) -> ElidedButton:
    button = ElidedButton(text)
    button.setObjectName("NavigationButton")
    return button


class Sidebar(QFrame):
    library_requested = Signal()
    favorites_requested = Signal()
    collection_requested = Signal(int)
    collection_menu_requested = Signal(int, QPoint)  # ID, global position
    new_collection_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Sidebar")

        self._colors = theme.FALLBACK
        self._icons = theme.IconSet(self._colors)
        self._active: QPushButton | None = None
        self.collection_buttons: dict[int, ElidedButton] = {}

        title = QLabel("Wallpapers")
        title.setObjectName("AppTitle")
        title.setToolTip(f"Wallpaper Manager {__version__}")
        title.setContentsMargins(10, 0, 0, 0)

        self.all_button = navigation_button("All wallpapers")
        self.all_button.clicked.connect(self.library_requested)
        self.favorites_button = navigation_button("Favorites")
        self.favorites_button.clicked.connect(self.favorites_requested)

        collections_label = QLabel("Collections")
        collections_label.setObjectName("SectionLabel")
        collections_label.setContentsMargins(10, 0, 0, 0)

        self._collections = QVBoxLayout()
        self._collections.setSpacing(2)

        self.new_collection_button = QPushButton("New collection")
        self.new_collection_button.setObjectName("NavigationButton")
        self.new_collection_button.clicked.connect(self.new_collection_requested)

        # Which wallpaper the desktop's colours come from
        self.applied_title = QLabel()
        self.applied_title.setObjectName("Subtitle")
        self.applied_title.setContentsMargins(10, 0, 0, 0)
        self.applied_name = ElidedLabel()
        self.applied_name.setObjectName("ThemeSource")
        self.applied_name.setContentsMargins(10, 0, 0, 0)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSpacing(2)
        layout.addWidget(title)
        layout.addSpacing(16)
        layout.addWidget(self.all_button)
        layout.addWidget(self.favorites_button)
        layout.addSpacing(18)
        layout.addWidget(collections_label)
        layout.addSpacing(4)
        layout.addLayout(self._collections)
        layout.addWidget(self.new_collection_button)
        layout.addStretch()
        layout.addSpacing(12)
        layout.addWidget(self.applied_title)
        layout.addWidget(self.applied_name)

        frame = QVBoxLayout(self)
        frame.setContentsMargins(0, 0, 0, 0)
        frame.addWidget(PanelScrollArea(content, (12, 22, 12, 16)))

        self.set_applied(None)

    def apply_colors(self, colors: theme.Colors, icons: theme.IconSet) -> None:
        self._colors = colors
        self._icons = icons
        icons.put(self.new_collection_button, "plus", colors.text)

        for button in self._navigation():
            button.note_color = QColor(colors.text_secondary)

        self._update_icons()

    def set_collections(self, collections: Iterable[Collection]) -> None:
        """List these collections; none is active until set_active()."""

        while (item := self._collections.takeAt(0)) is not None:
            item.widget().hide()
            item.widget().deleteLater()

        self.collection_buttons.clear()

        for collection in collections:
            button = navigation_button(collection.name)
            button.setToolTip(collection.name)
            button.note_color = QColor(self._colors.text_secondary)
            button.clicked.connect(
                lambda checked=False, id_=collection.id:
                    self.collection_requested.emit(id_)
            )
            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            button.customContextMenuRequested.connect(
                lambda position, source=button, id_=collection.id:
                    self.collection_menu_requested.emit(
                        id_, source.mapToGlobal(position)
                    )
            )
            self._collections.addWidget(button)
            self.collection_buttons[collection.id] = button

        self._update_icons()

    def set_counts(self, library: int, favorites: int, collections: dict[int, int]) -> None:
        self.all_button.set_note(str(library))
        self.favorites_button.set_note(str(favorites))

        for id_, button in self.collection_buttons.items():
            button.set_note(str(collections.get(id_, 0)))

    def set_active(self, collection_id: int | None, favorites_only: bool) -> None:
        """Highlight the entry of the view being shown."""

        if collection_id is not None:
            self._active = self.collection_buttons.get(collection_id)
        else:
            self._active = self.favorites_button if favorites_only else self.all_button

        for button in self._navigation():
            restyle(button, "active", button is self._active)

        self._update_icons()

    def set_applied(self, name: str | None, themed: bool = True) -> None:
        """Name the applied wallpaper; ``themed``: Matugen follows it."""

        self.applied_title.setText("Theme from" if themed else "Current wallpaper")
        self.applied_name.setText(name or "")
        self.applied_title.setVisible(name is not None)
        self.applied_name.setVisible(name is not None)

    def _navigation(self) -> list[ElidedButton]:
        return [
            self.all_button, self.favorites_button, *self.collection_buttons.values()
        ]

    def _update_icons(self) -> None:
        names = {self.all_button: "grid", self.favorites_button: "star"}

        for button in self._navigation():
            active = button is self._active
            self._icons.put(
                button,
                names.get(button, "folder"),
                self._colors.accent if active else self._colors.text,
            )
