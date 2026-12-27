"""The large preview, over the whole window.

The frame has the proportions of the screen, and shows a wallpaper as it would
look there: images and animations fill it and are cut (Hyprpaper's "cover",
awww's "crop"), while videos are whole, with black bars (mpvpaper).

Nothing is drawn over the frame: text above a video can be wrong on Wayland.

The buttons never have the keyboard focus: every key goes to the window's
shortcuts, so Space always closes the preview, even after a click on "Apply".
"""

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from . import theme
from .database import Wallpaper
from .gallery import WallpaperGrid
from .preview import MediaPreview, VideoInfo
from .wallpaper import format_name
from .widgets import ElidedLabel

MARGIN = 24
TOP_HEIGHT = 66
# A shorter window has no strip: the frame takes its place.
STRIP_ABOVE = 420

THUMBNAIL = QSize(96, 60)
THUMBNAIL_GAP = 10
THUMBNAIL_RADIUS = 8
RING = 2


class Strip(QWidget):
    """Still thumbnails of the wallpapers around the current one."""

    chosen = Signal(object)  # Wallpaper

    def __init__(self, grid: WallpaperGrid):
        super().__init__()
        self._grid = grid
        self._items: list[Wallpaper] = []
        self._current = -1
        self.accent = theme.FALLBACK.accent
        self.empty = theme.FALLBACK.container
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        grid.loader.changed.connect(lambda _: self.update())

    def show_items(self, items: list[Wallpaper], current: int, room: int) -> None:
        """Show as many of ``items`` as fit in ``room`` pixels."""

        step = THUMBNAIL.width() + THUMBNAIL_GAP
        count = min(len(items), max(1, (room - 2 * RING + THUMBNAIL_GAP) // step))
        first = max(0, min(current - count // 2, len(items) - count))

        self._items = items[first:first + count]
        self._current = current - first
        self.setFixedSize(
            max(0, count * step - THUMBNAIL_GAP) + 2 * RING, THUMBNAIL.height() + 2 * RING
        )
        self.update()

    def items(self) -> list[Wallpaper]:
        return self._items

    def rect_of(self, position: int) -> QRect:
        left = RING + position * (THUMBNAIL.width() + THUMBNAIL_GAP)
        return QRect(left, RING, THUMBNAIL.width(), THUMBNAIL.height())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        scale = self.devicePixelRatioF()

        for position, wallpaper in enumerate(self._items):
            rect = self.rect_of(position)
            pixmap = self._grid.thumbnail(wallpaper)

            if pixmap is None:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(self.empty))
                painter.drawRoundedRect(rect, THUMBNAIL_RADIUS, THUMBNAIL_RADIUS)
            else:
                small = pixmap.scaled(
                    (THUMBNAIL.toSizeF() * scale).toSize(),
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                painter.drawPixmap(QRectF(rect), small, QRectF(small.rect()))

            if position == self._current:
                painter.setPen(QPen(QColor(self.accent), RING))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(
                    QRectF(rect).adjusted(-1, -1, 1, 1), THUMBNAIL_RADIUS, THUMBNAIL_RADIUS
                )

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return

        for position, wallpaper in enumerate(self._items):
            if self.rect_of(position).contains(event.position().toPoint()):
                self.chosen.emit(wallpaper)
                return


class Viewer(QFrame):
    close_requested = Signal()
    apply_requested = Signal()
    favorite_requested = Signal()
    wallpaper_chosen = Signal(object)  # Wallpaper, in the strip

    def __init__(self, grid: WallpaperGrid, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Viewer")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Preview")

        self._colors = theme.FALLBACK
        self._icons = theme.IconSet(self._colors)
        self._wallpaper: Wallpaper | None = None
        self._items: list[Wallpaper] = []
        self._position = -1
        self._resolution = ""
        self._favorite = False

        self.name_label = ElidedLabel()
        self.name_label.setParent(self)
        self.name_label.setObjectName("PreviewName")
        self.info_label = ElidedLabel()
        self.info_label.setParent(self)
        self.info_label.setObjectName("Subtitle")
        self.hint_label = QLabel("Esc or Space to close", self)
        self.hint_label.setObjectName("Subtitle")

        self.close_button = QPushButton(self)
        self.close_button.setObjectName("IconButton")
        self.close_button.setFixedSize(34, 34)
        self.close_button.setToolTip("Close preview")
        self.close_button.setAccessibleName("Close preview")
        self.close_button.clicked.connect(self.close_requested)

        self.preview = MediaPreview(self)
        self.preview.video_started.connect(self._on_video_started)

        self.strip = Strip(grid)
        self.strip.chosen.connect(self.wallpaper_chosen)

        self.favorite_button = QPushButton()
        self.favorite_button.setObjectName("FavoriteButton")
        self.favorite_button.setFixedSize(42, 42)
        self.favorite_button.clicked.connect(self.favorite_requested)

        self.apply_button = QPushButton()
        self.apply_button.setObjectName("ApplyButton")
        self.apply_button.setFixedWidth(132)
        self.apply_button.clicked.connect(self.apply_requested)

        for button in (self.close_button, self.favorite_button, self.apply_button):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.bar = QFrame(self)
        self.bar.setObjectName("ViewerBar")
        self._bar_layout = QHBoxLayout(self.bar)
        self._bar_layout.setSpacing(THUMBNAIL_GAP)
        self._bar_layout.addWidget(self.strip)
        self._bar_layout.addWidget(self.favorite_button)
        self._bar_layout.addWidget(self.apply_button)

    def apply_colors(self, colors: theme.Colors, icons: theme.IconSet) -> None:
        self._colors = colors
        self._icons = icons
        icons.put(self.close_button, "close", colors.text)
        self.strip.accent = colors.accent
        self.strip.empty = colors.container
        self.strip.update()
        self.set_favorite(self._favorite)

    @property
    def wallpaper(self) -> Wallpaper | None:
        return self._wallpaper

    def show_wallpaper(
        self,
        wallpaper: Wallpaper,
        items: list[Wallpaper],
        placeholder: QPixmap | None,
        load: bool = True,
    ) -> None:
        """Show one of ``items``, those of the gallery.

        Without ``load``, only its thumbnail: for keys held down.
        """

        self._wallpaper = wallpaper
        self._items = items
        self._position = next(
            (i for i, item in enumerate(items) if item.id == wallpaper.id), -1
        )
        self._resolution = ""
        self.name_label.setText(wallpaper.path.stem)
        self.set_favorite(wallpaper.is_favorite)
        self._arrange()

        path = wallpaper.path

        if not load:
            self.preview.show_placeholder(placeholder)
        elif wallpaper.type == "video":
            self.preview.show_video(path)
        else:
            show = (
                self.preview.show_gif if wallpaper.type == "animated"
                else self.preview.show_image
            )
            size = show(path, placeholder)

            if size is not None:
                self._resolution = f"{size.width()} × {size.height()}"

        self._update_info()

    def clear(self) -> None:
        """Stop any playback and release the file."""

        self._wallpaper = None
        self._items = []
        self._position = -1
        self.preview.show_message("")

    def set_favorite(self, favorite: bool) -> None:
        self._favorite = favorite
        text = "Remove from favorites (F)" if favorite else "Add to favorites (F)"
        self.favorite_button.setToolTip(text)
        self.favorite_button.setAccessibleName(text)
        self._icons.put(
            self.favorite_button,
            "star-filled" if favorite else "star",
            self._colors.accent if favorite else self._colors.text,
        )

    def screen_size(self) -> QSize:
        return self.screen().size()

    def _update_info(self) -> None:
        if self._wallpaper is None:
            return

        parts = [self._resolution, format_name(self._wallpaper.path)]

        if self._position >= 0:
            parts.append(f"{self._position + 1} of {len(self._items)}")

        self.info_label.setText(" · ".join(part for part in parts if part))

    def _on_video_started(self, path, info: VideoInfo) -> None:
        if self._wallpaper is not None and self._wallpaper.path == path:
            self._resolution = f"{info.width} × {info.height}"
            self._update_info()

    # Layout

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        width, height = self.width(), self.height()
        tall = height >= STRIP_ABOVE
        padding = 10 if tall else 0
        buttons = 42 + THUMBNAIL_GAP + self.apply_button.width()

        # A lone thumbnail, or none, would not help.
        self.strip.setVisible(tall and self._position >= 0 and len(self._items) > 1)
        self.strip.show_items(
            self._items,
            self._position,
            width - 2 * MARGIN - 2 * padding - THUMBNAIL_GAP - buttons,
        )
        self._bar_layout.setContentsMargins(padding, padding, padding, padding)
        self._bar_layout.activate()
        self.bar.resize(self.bar.sizeHint())

        right = width - MARGIN - self.close_button.width()
        self.close_button.move(right, 16)
        right -= 12

        if tall:
            self.bar.move((width - self.bar.width()) // 2, height - 16 - self.bar.height())
            bottom = self.bar.y() - 16
        else:
            right -= self.bar.width()
            self.bar.move(right, 12)
            right -= 12
            bottom = height - 16

        self.hint_label.ensurePolished()
        hint = self.hint_label.sizeHint()
        self.hint_label.setVisible(tall and width >= 600)

        if not self.hint_label.isHidden():
            right -= hint.width()
            self.hint_label.setGeometry(right, 16, hint.width(), 34)
            right -= 12

        for label, top in ((self.name_label, 13), (self.info_label, 34)):
            label.ensurePolished()
            label.setGeometry(MARGIN, top, max(0, right - MARGIN), label.sizeHint().height())

        area = QRect(MARGIN, TOP_HEIGHT, width - 2 * MARGIN, max(1, bottom - TOP_HEIGHT))
        frame = QRect(
            area.topLeft(),
            self.screen_size().scaled(area.size(), Qt.AspectRatioMode.KeepAspectRatio),
        )
        frame.moveCenter(area.center())
        self.preview.set_size(frame.size())
        self.preview.move(frame.topLeft())
