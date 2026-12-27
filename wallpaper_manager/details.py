"""The details panel: preview, metadata and actions of one wallpaper.

Everything but the actions scrolls when the window is too short, so "Apply"
always stays in view.
"""

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .database import Wallpaper
from .preview import MediaPreview, VideoInfo
from .wallpaper import format_name
from .widgets import ClickableLabel, ElidedLabel, PanelScrollArea

WIDTH = 320
MARGIN = 20
GAP = 16

UNKNOWN = "—"

SOUND_TIP = (
    "Play the video's sound. The video then pauses whenever a window is "
    "active. Takes effect the next time you apply a video."
)


def format_duration(milliseconds: int) -> str:
    seconds = round(milliseconds / 1000)
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


class Swatches(QWidget):
    """The five main colours the interface would take from a wallpaper."""

    HEIGHT = 28
    GAP = 6

    def __init__(self):
        super().__init__()
        self.setFixedHeight(self.HEIGHT)
        self.setToolTip("The theme's colors if you apply this wallpaper")
        self.colors: theme.Colors | None = None  # None: not known yet
        self.empty = theme.FALLBACK

    def shades(self) -> list[str]:
        if self.colors is None:
            return [self.empty.container] * 5

        colors = self.colors
        return [
            colors.accent, colors.text, colors.container, colors.surface,
            colors.background,
        ]

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(theme.outline(self.empty)), 1))
        shades = self.shades()
        step = (self.width() + self.GAP) / len(shades)

        for position, shade in enumerate(shades):
            painter.setBrush(QColor(shade))
            painter.drawRoundedRect(
                QRectF(position * step + 0.5, 0.5, step - self.GAP - 1, self.HEIGHT - 1),
                7,
                7,
            )


class DetailsPanel(QFrame):
    close_requested = Signal()
    favorite_requested = Signal()
    apply_requested = Signal()
    collections_requested = Signal()
    preview_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Details")

        self._colors = theme.FALLBACK
        self._icons = theme.IconSet(self._colors)
        self._wallpaper: Wallpaper | None = None
        self._favorite = False

        self.name_label = ElidedLabel()
        self.name_label.setObjectName("PreviewName")

        self.close_button = QPushButton()
        self.close_button.setObjectName("IconButton")
        self.close_button.setStyleSheet("border-radius: 14px;")
        self.close_button.setFixedSize(28, 28)
        self.close_button.setToolTip("Close panel (Esc)")
        self.close_button.setAccessibleName("Close panel")
        self.close_button.clicked.connect(self.close_requested)

        title = QHBoxLayout()
        title.setSpacing(12)
        title.addWidget(self.name_label, 1)
        title.addWidget(self.close_button)

        # Still image, animation (GIF, animated WebP) or video (see preview.py)
        self.preview = MediaPreview()
        self.preview.video_started.connect(self._on_video_started)
        self.preview.clicked.connect(self.preview_requested)
        self.preview.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview.setToolTip("Larger preview (Space)")

        self.palette_label = QLabel("Matugen palette")
        self.palette_label.setObjectName("SectionLabel")
        self.swatches = Swatches()
        palette = QVBoxLayout()
        palette.setSpacing(8)
        palette.addWidget(self.palette_label)
        palette.addWidget(self.swatches)

        self.resolution_label = QLabel()
        self.format_label = QLabel()
        self.size_label = QLabel()
        self.duration_label = QLabel()
        self.codec_label = QLabel()
        self.collections_label = ClickableLabel()
        self.collections_label.setToolTip("Choose this wallpaper's collections")
        self.collections_label.clicked.connect(self.collections_requested)

        metadata = QGridLayout()
        metadata.setHorizontalSpacing(9)
        metadata.setVerticalSpacing(9)
        metadata.setColumnMinimumWidth(0, 87)
        metadata.setColumnStretch(1, 1)
        self._video_rows = []

        for row, (text, label) in enumerate((
            ("Resolution", self.resolution_label),
            ("Format", self.format_label),
            ("Size", self.size_label),
            ("Duration", self.duration_label),
            ("Codec", self.codec_label),
            ("Collections", self.collections_label),
        )):
            name = QLabel(text)
            name.setObjectName("MetadataName")
            label.setObjectName("Metadata")
            metadata.addWidget(name, row, 0, Qt.AlignmentFlag.AlignTop)
            metadata.addWidget(label, row, 1)

            if label in (self.duration_label, self.codec_label):
                self._video_rows += [name, label]

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setSpacing(GAP)
        layout.addLayout(title)
        layout.addWidget(self.preview)
        layout.addLayout(palette)
        layout.addLayout(metadata)
        layout.addStretch()

        # Always in view
        self.sound_check = QCheckBox("Sound")
        self.sound_check.setObjectName("SoundCheck")
        self.sound_check.setToolTip(SOUND_TIP)

        self.favorite_button = QPushButton()
        self.favorite_button.setObjectName("FavoriteButton")
        self.favorite_button.setFixedSize(42, 42)
        self.favorite_button.clicked.connect(self.favorite_requested)

        self.apply_button = QPushButton("Apply wallpaper")
        self.apply_button.setObjectName("ApplyButton")
        self.apply_button.clicked.connect(self.apply_requested)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addWidget(self.favorite_button)
        actions.addWidget(self.apply_button, 1)

        footer = QVBoxLayout()
        footer.setContentsMargins(MARGIN, 12, MARGIN, MARGIN)
        footer.setSpacing(12)
        footer.addWidget(self.sound_check)
        footer.addLayout(actions)

        frame = QVBoxLayout(self)
        frame.setContentsMargins(0, 0, 0, 0)
        frame.setSpacing(0)
        frame.addWidget(PanelScrollArea(content, (MARGIN, MARGIN, MARGIN, 0)), 1)
        frame.addLayout(footer)

    def apply_colors(self, colors: theme.Colors, icons: theme.IconSet) -> None:
        self._colors = colors
        self._icons = icons
        icons.put(self.close_button, "close", colors.text)
        self.swatches.empty = colors
        self.swatches.update()
        self.set_favorite(self._favorite)

    @property
    def wallpaper(self) -> Wallpaper | None:
        return self._wallpaper

    def show_wallpaper(
        self, wallpaper: Wallpaper, file_size: int, placeholder: QPixmap | None
    ) -> None:
        """Show a wallpaper; ``placeholder`` until its image has been read."""

        self._wallpaper = wallpaper
        path = wallpaper.path
        is_video = wallpaper.type == "video"

        # The details of a video arrive with its first frame.
        for label in (self.duration_label, self.codec_label):
            label.setText(UNKNOWN)

        if is_video:
            size = None
            self.resolution_label.setText(UNKNOWN)
            self.preview.show_video(path)
        else:
            show = (
                self.preview.show_gif if wallpaper.type == "animated"
                else self.preview.show_image
            )
            size = show(path, placeholder)
            self.resolution_label.setText(
                UNKNOWN if size is None else f"{size.width()} × {size.height()}"
            )

        self.name_label.setText(wallpaper.filename)
        self.format_label.setText(format_name(path))
        self.size_label.setText(f"{file_size / (1024 * 1024):.2f} MB")
        self.set_favorite(wallpaper.is_favorite)
        self.sound_check.setVisible(is_video)

        for widget in self._video_rows:
            widget.setVisible(is_video)

    def clear(self) -> None:
        """Stop any playback and release the file."""

        self._wallpaper = None
        self.preview.show_message("")

    def set_palette(self, colors: theme.Colors | None, visible: bool = True) -> None:
        """Show these colours, or empty places while they are not known."""

        self.swatches.colors = colors
        self.swatches.update()
        self.swatches.setVisible(visible)
        self.palette_label.setVisible(visible)

    def set_collections(self, names: list[str]) -> None:
        self.collections_label.setText(", ".join(names) or "None")

    def set_favorite(self, favorite: bool) -> None:
        self._favorite = favorite
        text = "Remove from favorites" if favorite else "Add to favorites"
        self.favorite_button.setToolTip(text)
        self.favorite_button.setAccessibleName(text)
        self._icons.put(
            self.favorite_button,
            "star-filled" if favorite else "star",
            self._colors.accent if favorite else self._colors.text,
        )

    def _on_video_started(self, path, info: VideoInfo) -> None:
        if self._wallpaper is None or self._wallpaper.path != path:
            return  # a newer selection already replaced it

        self.resolution_label.setText(f"{info.width} × {info.height}")
        self.codec_label.setText(info.codec or UNKNOWN)

        if info.duration_ms > 0:
            self.duration_label.setText(format_duration(info.duration_ms))
