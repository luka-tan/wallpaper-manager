"""The gallery's thumbnails: made and loaded in the background.

``ThumbnailLoader.get()`` never waits: it returns what is in memory and, if
something better is needed, loads it and emits ``changed``. Only wallpapers
that are asked for (the visible ones) are ever loaded.

On disk, a thumbnail is a JPEG of at most GALLERY_THUMBNAIL_SIZE pixels, cut to
the gallery's 16:10 shape. It carries the modification time of its wallpaper,
so any replaced file gets a new one. In memory, it is kept at the size it is
displayed at, corners included, so painting it is a plain copy.
"""

import logging
import os
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QObject, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QImage, QPainter, QPixmap

from .config import GALLERY_THUMBNAIL_SIZE
from .database import Wallpaper
from .media import (
    VIDEO_UNAVAILABLE_TEXT,
    VIDEO_UNSUPPORTED_TEXT,
    VideoThumbnailer,
    read_failure_marker,
    write_jpeg,
)
from .wallpaper import gallery_thumbnail_path_for

logger = logging.getLogger(__name__)

GALLERY_SIZE = QSize(*GALLERY_THUMBNAIL_SIZE)

WORKERS = max(1, min(4, (os.cpu_count() or 2) - 1))
MEMORY_LIMIT = 128 * 1024 * 1024
# More than a screenful. Older requests are for cells scrolled out of view;
# they are asked for again if they come back.
MAX_PENDING = 100


# --------------------------------------------------
# On disk
# --------------------------------------------------


def crop_box(width: int, height: int, shape: QSize = GALLERY_SIZE) -> QRect:
    """The largest centred area with the proportions of ``shape``."""

    across, down = shape.toTuple()
    crop_width = max(1, min(width, round(height * across / down)))
    crop_height = max(1, min(height, round(width * down / across)))

    return QRect(
        (width - crop_width) // 2,
        (height - crop_height) // 2,
        crop_width,
        crop_height,
    )


def read_picture(path: Path, size: QSize) -> Image.Image:
    """An image, or an animation's first frame, cut and shrunk to ``size``.

    A smaller image is only cut. For worker threads: Pillow lets the interface
    run while it decodes.
    """

    with Image.open(path) as image:
        # Lets the JPEG decoder skip detail that would be thrown away.
        image.draft("RGB", size.toTuple())
        box = crop_box(*image.size, size)
        return image.convert("RGB").resize(
            size.boundedTo(box.size()).toTuple(),
            Image.Resampling.LANCZOS,
            box=(box.x(), box.y(), box.x() + box.width(), box.y() + box.height()),
            reducing_gap=2,
        )


def to_qimage(picture: Image.Image) -> QImage:
    """Copy an RGB Pillow image."""

    width, height = picture.size
    data = picture.tobytes()
    return QImage(data, width, height, width * 3, QImage.Format.Format_RGB888).copy()


def cached_gallery_thumbnail(path: Path) -> Path | None:
    thumbnail = gallery_thumbnail_path_for(path)

    try:
        if thumbnail.stat().st_mtime_ns == path.stat().st_mtime_ns:
            return thumbnail
    except OSError:
        pass

    return None


def make_image_thumbnail(path: Path) -> Path:
    """Make the thumbnail of an image, or of an animation's first frame."""

    thumbnail = gallery_thumbnail_path_for(path)
    thumbnail.parent.mkdir(parents=True, exist_ok=True)
    # Read before the image: if the file changes meanwhile, the thumbnail is
    # out of date and will be made again.
    mtime = path.stat().st_mtime_ns

    picture = read_picture(path, GALLERY_SIZE)

    # Several threads and app instances can work on the same wallpaper.
    temporary = thumbnail.with_suffix(f".{os.getpid()}-{threading.get_ident()}.tmp")

    try:
        picture.save(temporary, "JPEG", quality=85)
        os.utime(temporary, ns=(mtime, mtime))
        os.replace(temporary, thumbnail)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise

    return thumbnail


def save_video_thumbnail(image: QImage, video: Path) -> Path:
    """Cache a video frame (see VideoThumbnailer)."""

    thumbnail = gallery_thumbnail_path_for(video)
    mtime = video.stat().st_mtime_ns
    box = crop_box(image.width(), image.height())
    write_jpeg(
        image.copy(box).scaled(
            GALLERY_SIZE.boundedTo(box.size()),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ),
        thumbnail,
    )
    os.utime(thumbnail, ns=(mtime, mtime))
    return thumbnail


def rounded_picture(source: QImage, size: QSize, radius: float) -> QImage:
    """``source`` filling ``size`` (in pixels), with rounded corners."""

    scaled = source.scaled(
        size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    left = (scaled.width() - size.width()) // 2
    top = (scaled.height() - size.height()) // 2

    picture = QImage(size, QImage.Format.Format_ARGB32_Premultiplied)
    picture.fill(Qt.GlobalColor.transparent)

    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QBrush(scaled.copy(left, top, size.width(), size.height())))
    painter.drawRoundedRect(QRectF(picture.rect()), radius, radius)
    painter.end()

    return picture


# --------------------------------------------------
# In memory
# --------------------------------------------------


@dataclass(frozen=True, slots=True)
class Failure:
    text: str  # short, shown in the cell
    detail: str


@dataclass(frozen=True, slots=True)
class _Request:
    path: Path
    is_video: bool
    size: QSize
    radius: float


@dataclass(frozen=True, slots=True)
class _Loaded:
    path: Path
    size: QSize
    mtime_ns: int = 0
    picture: QImage | None = None  # None without failure: a video to decode
    failure: Failure | None = None


@dataclass(frozen=True, slots=True)
class _Entry:
    pixmap: QPixmap
    mtime_ns: int

    @property
    def bytes(self) -> int:
        return self.pixmap.width() * self.pixmap.height() * 4


def _load(request: _Request) -> _Loaded:
    """Runs in a worker thread."""

    path, size = request.path, request.size

    try:
        mtime = path.stat().st_mtime_ns
        thumbnail = cached_gallery_thumbnail(path)
        source = QImage() if thumbnail is None else QImage(str(thumbnail))

        if source.isNull():  # not made yet, or unreadable
            if request.is_video:
                reason = read_failure_marker(path)
                failure = None if reason is None else Failure(VIDEO_UNSUPPORTED_TEXT, reason)
                return _Loaded(path, size, failure=failure)

            source = QImage(str(make_image_thumbnail(path)))

            if source.isNull():
                raise OSError("the thumbnail cannot be read back")

        return _Loaded(path, size, mtime, rounded_picture(source, size, request.radius))
    except Exception as error:
        # Pillow raises many exception types; a broken file must only affect
        # its own cell.
        logger.warning("Could not create a thumbnail for %s: %s", path, error)
        return _Loaded(path, size, failure=Failure(VIDEO_UNAVAILABLE_TEXT, str(error)))


class ThumbnailLoader(QObject):
    """Call stop() before the application ends."""

    changed = Signal(Path)  # this wallpaper's thumbnail or failure is new

    _loaded = Signal(object)  # from a worker thread to this one

    def __init__(self, parent: QObject | None = None, memory_limit: int = MEMORY_LIMIT):
        super().__init__(parent)

        self._memory_limit = memory_limit
        self._memory_used = 0
        self._entries: OrderedDict[Path, _Entry] = OrderedDict()  # oldest use first
        self._failures: dict[Path, Failure] = {}

        self._pending: OrderedDict[Path, _Request] = OrderedDict()
        self._running: set[Path] = set()
        self._decoding: set[Path] = set()  # videos given to the thumbnailer
        self._stopped = False

        self._workers = ThreadPoolExecutor(WORKERS, thread_name_prefix="thumbnail")
        self._videos: VideoThumbnailer | None = None
        self._loaded.connect(self._on_loaded)

    @property
    def busy(self) -> bool:
        return bool(self._pending or self._running or self._decoding)

    @property
    def memory_used(self) -> int:
        return self._memory_used

    def get(self, wallpaper: Wallpaper, size: QSize, radius: float) -> QPixmap | None:
        """The thumbnail in memory, if any; ``size`` and ``radius`` in pixels.

        It can have another size while the right one is loading.
        """

        path = wallpaper.path
        entry = self._entries.get(path)

        if entry is not None:
            self._entries.move_to_end(path)

        if entry is None or entry.pixmap.size() != size:
            self._request(_Request(path, wallpaper.type == "video", size, radius))

        return None if entry is None else entry.pixmap

    def peek(self, wallpaper: Wallpaper) -> QPixmap | None:
        """The thumbnail in memory at any size, without loading anything."""

        entry = self._entries.get(wallpaper.path)
        return None if entry is None else entry.pixmap

    def failure(self, wallpaper: Wallpaper) -> Failure | None:
        return self._failures.get(wallpaper.path)

    def refresh(self) -> None:
        """Forget failures, waiting requests and files changed since then.

        For a new list of wallpapers.
        """

        self._pending.clear()
        self._failures.clear()
        self._decoding.clear()

        if self._videos is not None:
            self._videos.clear_pending()

        self.forget_changed()

    def forget_changed(self) -> bool:
        """Drop the thumbnails of files changed since; True if there were."""

        found = False

        for path, entry in list(self._entries.items()):
            try:
                unchanged = path.stat().st_mtime_ns == entry.mtime_ns
            except OSError:
                unchanged = False

            if not unchanged:
                self._drop(path)
                found = True

        return found

    def set_failure(self, path: Path, detail: str) -> None:
        """Record that a video cannot be shown, unless it has a thumbnail."""

        if path not in self._entries:
            self._failures[path] = Failure(VIDEO_UNSUPPORTED_TEXT, detail)
            self.changed.emit(path)

    def stop(self) -> None:
        """Finish the thumbnails being made (a fraction of a second) and
        ignore everything else."""

        self._stopped = True
        self._pending.clear()
        self._decoding.clear()

        if self._videos is not None:
            self._videos.cancel()

        self._workers.shutdown(wait=True, cancel_futures=True)
        self._running.clear()

    # Processing

    def _request(self, request: _Request) -> None:
        path = request.path

        if (
            self._stopped
            or path in self._failures
            or path in self._running
            or path in self._decoding
        ):
            return

        self._pending[path] = request
        self._pending.move_to_end(path)

        if len(self._pending) > MAX_PENDING:
            self._pending.popitem(last=False)

        self._start_next()

    def _start_next(self) -> None:
        # Latest request first: it is what the user is looking at.
        while self._pending and len(self._running) < WORKERS:
            path, request = self._pending.popitem()
            self._running.add(path)
            self._workers.submit(self._work, request)

    def _work(self, request: _Request) -> None:
        self._loaded.emit(_load(request))

    def _on_loaded(self, loaded: _Loaded) -> None:
        if self._stopped:
            return

        path = loaded.path
        self._running.discard(path)
        self._start_next()

        if loaded.picture is not None:
            self._keep(path, _Entry(QPixmap.fromImage(loaded.picture), loaded.mtime_ns))
        elif loaded.failure is not None:
            self._failures[path] = loaded.failure
        else:
            self._decode_video(path)
            return

        self.changed.emit(path)

    def _keep(self, path: Path, entry: _Entry) -> None:
        self._drop(path)
        self._failures.pop(path, None)
        self._entries[path] = entry
        self._memory_used += entry.bytes

        while self._memory_used > self._memory_limit and len(self._entries) > 1:
            self._drop(next(iter(self._entries)))

    def _drop(self, path: Path) -> None:
        entry = self._entries.pop(path, None)

        if entry is not None:
            self._memory_used -= entry.bytes

    # Videos: one decoder, in this thread (Qt does the work elsewhere)

    def _decode_video(self, path: Path) -> None:
        if self._videos is None:
            self._videos = VideoThumbnailer(save_video_thumbnail, self)
            self._videos.ready.connect(self._on_video_ready)
            self._videos.failed.connect(self._on_video_failed)

        self._decoding.add(path)
        self._videos.request(path)

    def _on_video_ready(self, video: Path, thumbnail: Path) -> None:
        self._decoding.discard(video)
        self._failures.pop(video, None)
        self.changed.emit(video)  # asked for again if it is still visible

    def _on_video_failed(self, video: Path, message: str, definitive: bool) -> None:
        self._decoding.discard(video)
        text = VIDEO_UNSUPPORTED_TEXT if definitive else VIDEO_UNAVAILABLE_TEXT
        self._failures[video] = Failure(text, message)
        self.changed.emit(video)
