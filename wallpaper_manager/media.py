"""Video thumbnails with Qt Multimedia.

One ``VideoThumbnailer`` owns exactly one ``QMediaPlayer`` and handles one
file at a time, so the gallery never runs several decoders at once. The
player has no audio output: videos are never heard.

For each video it opens the file, jumps (while paused) to 10 % of the
duration, capped at 5 seconds, to skip black intro frames, and saves the
first frame it receives there as a JPEG in the thumbnail cache. The decoder
reads the file as a stream; it is never loaded whole into memory.

Failures come in two kinds:

definitive
    The file is unreadable, has no video track, or was read to the end
    without a single decoded frame. Trying again would give the same result,
    so a small marker file in the thumbnail cache records it. The marker is
    tied to the file's size and modification time and to the Qt version: if
    either changes, the video is tried again.

temporary
    A timeout, a refused access, an unavailable resource, a failed write.
    These are never recorded; the video is tried again next time.

Messages stay generic: Qt does not say why a decoder produced nothing, so no
codec is ever named as the cause (the codec the file declares is logged).
"""

import json
import logging
import os
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, QUrl, Qt, Signal, qVersion
from PySide6.QtGui import QImage
from PySide6.QtMultimedia import (
    QMediaMetaData,
    QMediaPlayer,
    QVideoFrame,
    QVideoSink,
)

from .config import THUMBNAIL_SIZE
from .ffmpeg_logging import configure_ffmpeg_logging
from .wallpaper import failure_marker_path, thumbnail_path_for

logger = logging.getLogger(__name__)

VIDEO_THUMBNAIL_TIMEOUT_MS = 3000
THUMBNAIL_POSITION_CAP_MS = 5000

MESSAGE_UNREADABLE = "The file could not be read as a video."
MESSAGE_NO_VIDEO = "The file contains no video track."
MESSAGE_NOT_DECODED = (
    "No image could be decoded from this video. "
    "Its format may not be supported."
)
MESSAGE_TIMEOUT = (
    "Making the thumbnail took too long. It will be tried again next time."
)
MESSAGE_TEMPORARY = "The video could not be opened ({}). It will be tried again next time."
MESSAGE_SAVE_FAILED = "The thumbnail could not be saved ({}). It will be tried again next time."
MESSAGE_PREVIEW_TIMEOUT = (
    "The video took too long to start. Select it again to retry."
)

# Short texts shown on cards and in the preview.
VIDEO_LOADING_TEXT = "Loading preview…"
VIDEO_UNSUPPORTED_TEXT = "Video cannot be previewed"
VIDEO_UNAVAILABLE_TEXT = "Preview unavailable"


def classify_player_error(
    error: QMediaPlayer.Error, description: str
) -> tuple[str, bool]:
    """Return (message, definitive) for a QMediaPlayer error.

    Only a format error (the file cannot be parsed) is definitive; access
    and resource problems can go away.
    """

    if error == QMediaPlayer.Error.FormatError:
        return MESSAGE_UNREADABLE, True

    return MESSAGE_TEMPORARY.format(description or error.name), False


def declared_codec(player: QMediaPlayer) -> str:
    """The video codec the file declares ("" if unknown).

    Informative only: it is never presented as the cause of a failure.
    """

    # metaData().value() raises for this key in PySide6; stringValue works.
    return player.metaData().stringValue(QMediaMetaData.Key.VideoCodec)


def engine_version() -> str:
    """Identifies the decoder build; markers from another build are ignored."""

    return f"Qt {qVersion()}"


def thumbnail_position_ms(duration_ms: int) -> int:
    """Where to take the thumbnail: 10 % of the duration, at most 5 s."""

    return max(0, min(duration_ms // 10, THUMBNAIL_POSITION_CAP_MS))


def fit_thumbnail(image: QImage) -> QImage:
    """Shrink to fit THUMBNAIL_SIZE, keeping proportions; never enlarge
    (same rule as Pillow's Image.thumbnail for static images)."""

    width, height = THUMBNAIL_SIZE

    if image.width() <= width and image.height() <= height:
        return image

    return image.scaled(
        width,
        height,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )


def save_thumbnail(image: QImage, video: Path) -> Path:
    """Cache a video's thumbnail; raises OSError if it cannot be written."""

    thumbnail = thumbnail_path_for(video)
    write_jpeg(fit_thumbnail(image), thumbnail)
    return thumbnail


def write_jpeg(image: QImage, target: Path) -> None:
    """Write under another name first: a crash never leaves a half-written
    thumbnail that looks up to date."""

    temporary = target.with_suffix(".tmp.jpg")

    try:
        target.parent.mkdir(parents=True, exist_ok=True)

        if not image.save(str(temporary), "JPEG", 85):
            raise OSError("Qt could not write the JPEG file")

        os.replace(temporary, target)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


# --------------------------------------------------
# Failure markers
# --------------------------------------------------


@dataclass(frozen=True, slots=True)
class _FileState:
    size: int
    mtime_ns: int

    @classmethod
    def of(cls, path: Path) -> "_FileState":
        stat = path.stat()
        return cls(stat.st_size, stat.st_mtime_ns)


def read_failure_marker(path: Path) -> str | None:
    """Return the recorded reason if ``path`` is known not to work.

    Markers for another version of the file or of Qt are ignored.
    """

    try:
        data = json.loads(failure_marker_path(path).read_text())
        state = _FileState.of(path)
    except (OSError, ValueError):
        return None

    if not isinstance(data, dict):
        return None

    if (
        data.get("size") == state.size
        and data.get("mtime_ns") == state.mtime_ns
        and data.get("engine") == engine_version()
        and isinstance(data.get("reason"), str)
    ):
        return data["reason"]

    return None


def write_failure_marker(path: Path, reason: str) -> None:
    """Record a definitive failure. Errors are logged, not raised."""

    marker = failure_marker_path(path)

    try:
        state = _FileState.of(path)
        marker.parent.mkdir(parents=True, exist_ok=True)
        temporary = marker.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "path": str(path),
                    "size": state.size,
                    "mtime_ns": state.mtime_ns,
                    "engine": engine_version(),
                    "reason": reason,
                }
            )
        )
        temporary.replace(marker)
    except OSError as error:
        logger.warning("Could not record the failure of %s: %s", path, error)


# --------------------------------------------------
# Thumbnailer
# --------------------------------------------------


class VideoThumbnailer(QObject):
    """Makes video thumbnails one at a time, without blocking the GUI."""

    ready = Signal(Path, Path)  # video, thumbnail
    failed = Signal(Path, str, bool)  # video, message, definitive

    def __init__(
        self,
        parent: QObject | None = None,
        timeout_ms: int | None = None,
        save: Callable[[QImage, Path], Path] = save_thumbnail,
    ):
        super().__init__(parent)

        self._save = save
        self._queue: deque[Path] = deque()
        self._current: Path | None = None
        self._waiting_for_frame = False

        # No QAudioOutput is ever attached: the player is silent.
        self._player = QMediaPlayer(self)
        configure_ffmpeg_logging()  # FFmpeg is loaded now
        self._sink = QVideoSink(self)
        self._player.setVideoSink(self._sink)
        self._player.mediaStatusChanged.connect(self._on_status)
        self._player.errorOccurred.connect(self._on_error)
        self._sink.videoFrameChanged.connect(self._on_frame)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(
            VIDEO_THUMBNAIL_TIMEOUT_MS if timeout_ms is None else timeout_ms
        )
        self._timer.timeout.connect(self._on_timeout)

    # Public API

    def request(self, path: Path) -> None:
        """Queue ``path``; requests already queued or running are ignored."""

        if path == self._current or path in self._queue:
            return

        self._queue.append(path)

        if self._current is None:
            self._start_next()

    def clear_pending(self) -> None:
        """Forget queued requests (the one in progress finishes)."""

        self._queue.clear()

    def cancel(self) -> None:
        """Stop everything without emitting results."""

        self._queue.clear()

        if self._current is not None:
            self._reset()

    @property
    def busy(self) -> bool:
        return self._current is not None

    @property
    def pending(self) -> list[Path]:
        return list(self._queue)

    # Processing

    def _start_next(self) -> None:
        if self._current is not None or not self._queue:
            return

        self._current = self._queue.popleft()
        self._waiting_for_frame = False
        self._timer.start()
        self._player.setSource(QUrl.fromLocalFile(str(self._current)))

    def _on_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if self._current is None:
            return

        Status = QMediaPlayer.MediaStatus

        if status == Status.LoadedMedia and not self._waiting_for_frame:
            if not self._player.hasVideo():
                self._finish_failed(MESSAGE_NO_VIDEO, definitive=True)
                return

            self._waiting_for_frame = True
            # Paused + setPosition: the decoder delivers the frame shown at
            # that position, without playing anything before it.
            self._player.pause()
            self._player.setPosition(
                thumbnail_position_ms(self._player.duration())
            )
        elif status == Status.InvalidMedia:
            self._finish_failed(MESSAGE_UNREADABLE, definitive=True)
        elif status == Status.EndOfMedia and self._waiting_for_frame:
            # Qt read the whole stream and decoded nothing (this is what an
            # unsupported codec looks like: Qt reports no error).
            self._finish_failed(MESSAGE_NOT_DECODED, definitive=True)

    def _on_error(self, error: QMediaPlayer.Error, description: str) -> None:
        if self._current is None or error == QMediaPlayer.Error.NoError:
            return

        message, definitive = classify_player_error(error, description)
        self._finish_failed(message, definitive=definitive)

    def _on_frame(self, frame: QVideoFrame) -> None:
        if self._current is None or not self._waiting_for_frame:
            return

        if not frame.isValid():
            return

        image = frame.toImage()

        if image.isNull():
            return

        video = self._current

        try:
            thumbnail = self._save(image, video)
        except OSError as error:
            self._finish_failed(MESSAGE_SAVE_FAILED.format(error), definitive=False)
            return

        self._reset()
        self.ready.emit(video, thumbnail)
        self._schedule_next()

    def _on_timeout(self) -> None:
        if self._current is not None:
            self._finish_failed(MESSAGE_TIMEOUT, definitive=False)

    # Helpers

    def _finish_failed(self, message: str, *, definitive: bool) -> None:
        video = self._current
        assert video is not None

        codec = declared_codec(self._player)
        logger.warning(
            "No thumbnail for %s (%s; declared codec: %s): %s",
            video,
            "definitive" if definitive else "temporary",
            codec or "unknown",
            message,
        )

        if definitive:
            write_failure_marker(video, message)

        self._reset()
        self.failed.emit(video, message, definitive)
        self._schedule_next()

    def _reset(self) -> None:
        """Stop and release the current file."""

        self._timer.stop()
        self._current = None
        self._waiting_for_frame = False
        self._player.stop()
        self._player.setSource(QUrl())

    def _schedule_next(self) -> None:
        # Start from the event loop, not from inside a player signal.
        QTimer.singleShot(0, self, self._start_next)
