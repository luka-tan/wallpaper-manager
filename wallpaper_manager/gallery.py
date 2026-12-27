"""The gallery: a grid of thumbnails that stays fast with any library size.

One view paints the visible cells; no widget is created per wallpaper.
Signals are only emitted for what the user does, never for calls to the
methods below.
"""

from collections.abc import Iterable
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QItemSelectionModel,
    QModelIndex,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListView,
    QStyle,
    QStyledItemDelegate,
    QWidget,
)

from . import theme
from .database import Wallpaper
from .thumbnails import ThumbnailLoader
from .wallpaper import type_badge_text

MIN_COLUMNS = 2
MAX_COLUMNS = 5
DEFAULT_COLUMNS = 3
# On a narrow window there are fewer columns than asked for.
MIN_IMAGE_WIDTH = 120

SIDE_MARGIN = 24
BOTTOM_MARGIN = 16
COLUMN_GAP = 14
ROW_GAP = 18
NAME_GAP = 7
RADIUS = 10

RING_WIDTH = 2
RING_GAP = 2  # between the image and the selection ring

NAME_SIZE = 12
STAR_SIZE = 12
BADGE_SIZE = 11
BADGE_MARGIN = 8
BADGE_OPACITY = 210

SCROLL_STEP = 40  # a wheel notch is three steps

WALLPAPER_ROLE = Qt.ItemDataRole.UserRole


class WallpaperModel(QAbstractListModel):
    def __init__(self, loader: ThumbnailLoader, parent=None):
        super().__init__(parent)
        self._loader = loader
        self._shown: list[Wallpaper] = []
        self._rows: dict[Path, int] = {}

    def show(self, wallpapers: list[Wallpaper]) -> None:
        self.beginResetModel()
        self._shown = wallpapers
        self._rows = {item.path: row for row, item in enumerate(wallpapers)}
        self.endResetModel()

    def replace(self, wallpaper: Wallpaper) -> None:
        index = self.index_of(wallpaper.id)

        if index.isValid():
            self._shown[index.row()] = wallpaper
            self.dataChanged.emit(index, index)

    def index_of(self, wallpaper_id: int | None) -> QModelIndex:
        for row, wallpaper in enumerate(self._shown):
            if wallpaper.id == wallpaper_id:
                return self.index(row)

        return QModelIndex()

    def index_of_path(self, path: Path) -> QModelIndex:
        row = self._rows.get(path)
        return QModelIndex() if row is None else self.index(row)

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._shown)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None

        wallpaper = self._shown[index.row()]

        if role == WALLPAPER_ROLE:
            return wallpaper
        if role == Qt.ItemDataRole.DisplayRole:
            return wallpaper.path.stem
        if role == Qt.ItemDataRole.ToolTipRole:
            failure = self._loader.failure(wallpaper)
            return wallpaper.filename if failure is None else failure.detail
        if role == Qt.ItemDataRole.AccessibleTextRole:
            details = [wallpaper.path.stem, type_badge_text(wallpaper)]
            if wallpaper.is_favorite:
                details.append("Favorite")
            return ", ".join(filter(None, details))

        return None


def pixel_font(base: QFont, size: int, weight=QFont.Weight.Normal) -> QFont:
    font = QFont(base)
    font.setPixelSize(size)
    font.setWeight(weight)
    return font


class WallpaperDelegate(QStyledItemDelegate):
    """Paints one cell: image, type badge, name, favorite star, ring."""

    def __init__(self, loader: ThumbnailLoader, parent=None):
        super().__init__(parent)
        self._loader = loader
        self._stars: dict[float, QPixmap] = {}  # by screen scale
        self.colors = theme.FALLBACK
        self.cell = QSize(1, 1)

    def set_colors(self, colors: theme.Colors) -> None:
        self.colors = colors
        self._stars.clear()

    def sizeHint(self, option, index) -> QSize:
        return self.cell

    @staticmethod
    def image_rect(cell: QRect) -> QRect:
        width = cell.width() - COLUMN_GAP
        return QRect(
            cell.x() + COLUMN_GAP // 2,
            cell.y() + ROW_GAP // 2,
            width,
            image_height(width),
        )

    def paint(self, painter: QPainter, option, index) -> None:
        wallpaper: Wallpaper = index.data(WALLPAPER_ROLE)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        image = self.image_rect(option.rect)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        self._paint_image(painter, option, image, wallpaper)
        self._paint_badge(painter, option, image, type_badge_text(wallpaper))

        if selected:
            self._paint_ring(painter, image)

        self._paint_name(painter, option, image, wallpaper, selected or hovered)
        painter.restore()

    def _pixels(self, scale: float) -> QSize:
        rect = self.image_rect(QRect(QPoint(0, 0), self.cell))
        return QSize(round(rect.width() * scale), round(rect.height() * scale))

    def thumbnail(self, wallpaper: Wallpaper, scale: float) -> QPixmap | None:
        return self._loader.get(wallpaper, self._pixels(scale), RADIUS * scale)

    def _paint_image(self, painter, option, rect: QRect, wallpaper) -> None:
        scale = painter.device().devicePixelRatioF()
        size = self._pixels(scale)
        pixmap = self.thumbnail(wallpaper, scale)

        if pixmap is not None:
            # Only stretched for a moment, while the right size is loading.
            painter.setRenderHint(
                QPainter.RenderHint.SmoothPixmapTransform, pixmap.size() != size
            )
            painter.drawPixmap(QRectF(rect), pixmap, QRectF(pixmap.rect()))
            return

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.colors.surface))
        painter.drawRoundedRect(rect, RADIUS, RADIUS)
        failure = self._loader.failure(wallpaper)

        if failure is not None:
            painter.setPen(QColor(self.colors.text_secondary))
            painter.setFont(pixel_font(option.font, NAME_SIZE))
            painter.drawText(
                rect.adjusted(8, 8, -8, -8),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                failure.text,
            )

    def _paint_badge(self, painter, option, image: QRect, text: str) -> None:
        if not text:
            return

        font = pixel_font(option.font, BADGE_SIZE, QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        badge = QRect(
            image.x() + BADGE_MARGIN,
            image.y() + BADGE_MARGIN,
            metrics.horizontalAdvance(text) + 12,
            metrics.height() + 4,
        )
        background = QColor(self.colors.background)
        background.setAlpha(BADGE_OPACITY)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(background)
        painter.drawRoundedRect(badge, 6, 6)
        painter.setPen(QColor(self.colors.text))
        painter.setFont(font)
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_ring(self, painter, image: QRect) -> None:
        # The pen is centred on the outline.
        distance = RING_GAP + RING_WIDTH / 2
        outline = QRectF(image).adjusted(-distance, -distance, distance, distance)

        painter.setPen(QPen(QColor(self.colors.accent), RING_WIDTH))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(outline, RADIUS + distance, RADIUS + distance)

    def _paint_name(self, painter, option, image, wallpaper, bright: bool) -> None:
        font = pixel_font(option.font, NAME_SIZE)
        metrics = QFontMetrics(font)
        line = QRect(
            image.x(), image.bottom() + 1 + NAME_GAP, image.width(), metrics.height()
        )

        if wallpaper.is_favorite:
            painter.drawPixmap(
                line.right() + 1 - STAR_SIZE,
                line.y() + (line.height() - STAR_SIZE) // 2,
                self._star(painter.device().devicePixelRatioF()),
            )
            line.setWidth(max(0, line.width() - STAR_SIZE - 6))

        painter.setPen(
            QColor(self.colors.text if bright else self.colors.text_secondary)
        )
        painter.setFont(font)
        painter.drawText(
            line,
            Qt.AlignmentFlag.AlignLeft
            | Qt.AlignmentFlag.AlignVCenter
            | Qt.TextFlag.TextSingleLine,
            metrics.elidedText(
                wallpaper.path.stem, Qt.TextElideMode.ElideRight, line.width()
            ),
        )

    def _star(self, scale: float) -> QPixmap:
        if scale not in self._stars:
            self._stars[scale] = theme.icon_pixmap(
                "star-filled", self.colors.accent, STAR_SIZE, scale
            )

        return self._stars[scale]


def image_height(width: int) -> int:
    return round(width * 10 / 16)


NAVIGATION_KEYS = {
    Qt.Key.Key_Left,
    Qt.Key.Key_Right,
    Qt.Key.Key_Up,
    Qt.Key.Key_Down,
    Qt.Key.Key_Home,
    Qt.Key.Key_End,
    Qt.Key.Key_PageUp,
    Qt.Key.Key_PageDown,
}


class WallpaperGrid(QListView):
    selection_changed = Signal(object)  # Wallpaper (with the keyboard)
    wallpaper_clicked = Signal(object)  # Wallpaper (left button)
    wallpaper_double_clicked = Signal(object)  # Wallpaper (left button)
    menu_requested = Signal(object, QPoint)  # Wallpaper, global position

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Gallery")
        self.setAccessibleName("Wallpapers")

        self.loader = ThumbnailLoader(self)
        self._model = WallpaperModel(self.loader, self)
        self._delegate = WallpaperDelegate(self.loader, self)
        self._wallpapers: list[Wallpaper] = []
        self._query = ""
        self._columns = DEFAULT_COLUMNS
        self._selected_id: int | None = None
        self._updating = False

        self.setModel(self._model)
        self.setItemDelegate(self._delegate)

        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setUniformItemSizes(True)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(SCROLL_STEP)
        self.setMouseTracking(True)
        self.setViewportMargins(
            SIDE_MARGIN - COLUMN_GAP // 2, 0, 0, BOTTOM_MARGIN - ROW_GAP // 2
        )

        self.loader.changed.connect(self._on_thumbnail_changed)
        self.selectionModel().selectionChanged.connect(self._on_selection_changed)

    # Content

    def set_wallpapers(self, wallpapers: Iterable[Wallpaper]) -> None:
        """Show these wallpapers, keeping search, selection and scrolling."""

        self._wallpapers = list(wallpapers)
        self.loader.refresh()
        self._show_matches()

    def set_query(self, text: str) -> None:
        """Only show the wallpapers whose file name contains ``text``."""

        self._query = text.lower().strip()
        self._show_matches()

    def update_wallpaper(self, wallpaper: Wallpaper) -> None:
        """Show a wallpaper's new record (same ID, same file)."""

        self._wallpapers = [
            wallpaper if item.id == wallpaper.id else item for item in self._wallpapers
        ]
        self._model.replace(wallpaper)

    def remove_wallpaper(self, wallpaper_id: int) -> None:
        self._wallpapers = [
            item for item in self._wallpapers if item.id != wallpaper_id
        ]

        if self._selected_id == wallpaper_id:
            self._selected_id = None

        self._show_matches()

    @property
    def count(self) -> int:
        """How many wallpapers there are, hidden by the search or not."""

        return len(self._wallpapers)

    @property
    def shown_count(self) -> int:
        return self._model.rowCount()

    def shown_wallpapers(self) -> list[Wallpaper]:
        return [
            self._model.index(row).data(WALLPAPER_ROLE)
            for row in range(self.shown_count)
        ]

    def check_files(self) -> None:
        """Update the thumbnails of the files changed since they were made."""

        if self.loader.forget_changed():
            self.viewport().update()

    def show_failure(self, path: Path, detail: str) -> None:
        """Say that a video cannot be shown, unless it has a thumbnail."""

        self.loader.set_failure(path, detail)

    def _show_matches(self) -> None:
        position = self.verticalScrollBar().value()
        self._model.show(
            [item for item in self._wallpapers if self._query in item.filename.lower()]
        )
        self._restore_selection()
        self.doItemsLayout()  # now, so that the scroll range is known
        self.verticalScrollBar().setValue(position)

    def thumbnail(self, wallpaper: Wallpaper) -> QPixmap | None:
        """What the gallery shows for this wallpaper, loaded if needed."""

        return self._delegate.thumbnail(wallpaper, self.devicePixelRatioF())

    # Selection

    def selected_wallpaper(self) -> Wallpaper | None:
        """The selected wallpaper, even if the search hides it."""

        return next(
            (item for item in self._wallpapers if item.id == self._selected_id), None
        )

    def select(self, wallpaper_id: int | None) -> None:
        self._selected_id = wallpaper_id
        self._restore_selection()

    def show_selected(self) -> None:
        """Scroll as little as possible to see the selected wallpaper."""

        index = self._model.index_of(self._selected_id)

        if index.isValid():
            self.scrollTo(index)

    def _restore_selection(self) -> None:
        index = self._model.index_of(self._selected_id)
        self._updating = True

        try:
            if index.isValid():
                self.selectionModel().setCurrentIndex(
                    index, QItemSelectionModel.SelectionFlag.ClearAndSelect
                )
            else:
                self.selectionModel().clear()
        finally:
            self._updating = False

    def _on_selection_changed(self) -> None:
        if self._updating:
            return

        for index in self.selectionModel().selectedIndexes():
            wallpaper = index.data(WALLPAPER_ROLE)
            self._selected_id = wallpaper.id
            self.selection_changed.emit(wallpaper)

    def selectionCommand(self, index, event=None):
        # A click between two images, or with Ctrl, deselects nothing.
        if index.isValid():
            return QItemSelectionModel.SelectionFlag.ClearAndSelect

        return QItemSelectionModel.SelectionFlag.NoUpdate

    # Appearance

    def set_colors(self, colors: theme.Colors) -> None:
        self._delegate.set_colors(colors)
        self.viewport().update()

    @property
    def columns(self) -> int:
        """The number of columns asked for (see also visible_columns)."""

        return self._columns

    def set_columns(self, columns: int) -> None:
        self._columns = max(MIN_COLUMNS, min(MAX_COLUMNS, columns))
        self._update_cells()

    @property
    def visible_columns(self) -> int:
        cell = MIN_IMAGE_WIDTH + COLUMN_GAP
        return max(1, min(self._columns, self._available_width() // cell))

    def _available_width(self) -> int:
        """The width for cells: the same with and without a scroll bar, so
        that showing the bar never changes the layout."""

        margin = SIDE_MARGIN - COLUMN_GAP // 2
        bar = self.style().pixelMetric(
            QStyle.PixelMetric.PM_ScrollBarExtent, None, self.verticalScrollBar()
        )
        # The right margin holds the scroll bar. Qt starts a new row as soon as
        # the cells reach the room it keeps for the bar, hence the last pixel.
        return self.width() - margin - max(margin, bar + 1)

    def _update_cells(self) -> None:
        width = max(COLUMN_GAP + 1, self._available_width() // self.visible_columns)
        name_height = QFontMetrics(pixel_font(self.font(), NAME_SIZE)).height()
        height = ROW_GAP + image_height(width - COLUMN_GAP) + NAME_GAP + name_height
        cell = QSize(width, height)

        if cell == self._delegate.cell:
            return

        # Stay on the same wallpapers when the cells change size.
        top = self.indexAt(QPoint(COLUMN_GAP, ROW_GAP))
        self._delegate.cell = cell
        self.setGridSize(cell)
        self.doItemsLayout()

        if top.isValid() and self.verticalScrollBar().value() > 0:
            self.scrollTo(top, QAbstractItemView.ScrollHint.PositionAtTop)

    def _on_thumbnail_changed(self, path: Path) -> None:
        index = self._model.index_of_path(path)

        if index.isValid():
            self.viewport().update(self.visualRect(index))

    # Events

    def changeEvent(self, event) -> None:
        super().changeEvent(event)

        # The style sheet sets the font, and so the height of the names.
        if event.type() == QEvent.Type.FontChange and hasattr(self, "_updating"):
            self._update_cells()

    def resizeEvent(self, event) -> None:
        self._update_cells()
        super().resizeEvent(event)

    def _wallpaper_at(self, position: QPoint) -> Wallpaper | None:
        return self.indexAt(position).data(WALLPAPER_ROLE)

    def mousePressEvent(self, event) -> None:
        # The right button opens a menu without changing the selection.
        if event.button() != Qt.MouseButton.LeftButton:
            return

        self._updating = True  # reported below, as a click

        try:
            super().mousePressEvent(event)
        finally:
            self._updating = False

        wallpaper = self._wallpaper_at(event.position().toPoint())

        if wallpaper is not None:
            self._selected_id = wallpaper.id
            self.wallpaper_clicked.emit(wallpaper)

    def mouseMoveEvent(self, event) -> None:
        # Moving with the button down would select every image on the way.
        if event.buttons() == Qt.MouseButton.NoButton:
            super().mouseMoveEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        # Not passed on: Qt would handle it as one more click.
        wallpaper = self._wallpaper_at(event.position().toPoint())

        if event.button() == Qt.MouseButton.LeftButton and wallpaper is not None:
            self.wallpaper_double_clicked.emit(wallpaper)

    def contextMenuEvent(self, event) -> None:
        wallpaper = self._wallpaper_at(event.pos())

        if wallpaper is not None:
            self.menu_requested.emit(wallpaper, event.globalPos())

    def keyPressEvent(self, event) -> None:
        # The others are the window's shortcuts: typing a letter does not
        # jump to a name, and Space does not change the selection.
        if event.key() in NAVIGATION_KEYS:
            super().keyPressEvent(event)
        else:
            event.ignore()

    def stop(self) -> None:
        """Call before the application ends."""

        self.loader.stop()
