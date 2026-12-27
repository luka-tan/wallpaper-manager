"""The preview area: a still image, an animation or a playing video.

``MediaPreview`` shows one wallpaper at a time:

- still images: decoded in a worker thread. The gallery's thumbnail is shown
  meanwhile, so that a click never waits for a large file;
- animations (GIFs and animated WebP files, type "animated"): a QMovie,
  looping forever (a file with a single frame is shown as a still image, so
  no timer runs for nothing). WebP is read by Qt's qwebp plugin, shipped
  with PySide6;
- videos: a QMediaPlayer drawing into a QVideoWidget, muted (no audio output
  is ever attached) and looping.

Lifecycle
    Every show_*() call first stops what was playing: the player or movie is
    stopped, its file released, and the object deleted. A new QMediaPlayer
    is created for each video, so at most one preview player exists (plus,
    for a few milliseconds, the previous one waiting for deletion; it is
    already stopped and detached).

Stale signals
    Player and movie signals are connected with the object they come from;
    a handler ignores any object that is no longer the current one. Frames
    reach the shared QVideoWidget sink, which cannot say which player sent
    them; a frame only counts once the current player has loaded its file,
    so a frame left over from the previous video is ignored.

Failures (same rules as thumbnails, see media.py)
    definitive: unreadable file, no video track, or the stream ends without
    a single decoded frame. A failure marker is written, so the thumbnail
    and later selections skip the file.
    temporary: no frame within the time limit, access or resource errors.
    Nothing is recorded; selecting the video again retries.
"""

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QImage, QImageReader, QMovie, QPixmap
from PySide6.QtMultimedia import QMediaPlayer, QVideoFrame
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import QLabel, QStackedWidget, QWidget

from .ffmpeg_logging import configure_ffmpeg_logging
from .media import (
    MESSAGE_NO_VIDEO,
    MESSAGE_NOT_DECODED,
    MESSAGE_PREVIEW_TIMEOUT,
    MESSAGE_UNREADABLE,
    VIDEO_UNAVAILABLE_TEXT,
    VIDEO_UNSUPPORTED_TEXT,
    classify_player_error,
    declared_codec,
    read_failure_marker,
    write_failure_marker,
)
from .thumbnails import read_picture, rounded_picture, to_qimage

logger = logging.getLogger(__name__)

PREVIEW_SIZE = QSize(280, 158)  # 16:9; see also set_size()
RADIUS = 10
VIDEO_START_TIMEOUT_MS = 3000
UNAVAILABLE_TEXT = "Preview unavailable"

# Statuses in which the current player has opened its file: only then can
# a frame belong to it.
_LOADED_STATUSES = {
    QMediaPlayer.MediaStatus.LoadedMedia,
    QMediaPlayer.MediaStatus.BufferingMedia,
    QMediaPlayer.MediaStatus.BufferedMedia,
    QMediaPlayer.MediaStatus.EndOfMedia,
}


@dataclass(frozen=True, slots=True)
class VideoInfo:
    width: int
    height: int
    duration_ms: int
    codec: str  # as declared by the file; "" if unknown


def _is_animated(path: Path) -> bool:
    """Whether there is a second frame (without reading all of them)."""

    try:
        with Image.open(path) as image:
            return getattr(image, "is_animated", False)
    except Exception:  # Pillow raises many exception types
        return False


class MediaPreview(QStackedWidget):
    video_started = Signal(Path, VideoInfo)  # first frame of a video shown
    failed = Signal(Path, str, bool)  # path, message, definitive
    clicked = Signal()

    _image_ready = Signal(int, object)  # request, QImage or None (worker thread)

    def __init__(
        self,
        parent: QWidget | None = None,
        timeout_ms: int | None = None,
    ):
        super().__init__(parent)

        self.setFixedSize(PREVIEW_SIZE)
        self._timeout_ms = timeout_ms

        # Still images and messages. Kept as the window's "preview_image".
        self.image_label = QLabel("Select a wallpaper")
        self.image_label.setObjectName("PreviewImage")
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setWordWrap(True)

        self.movie_label = QLabel()
        self.movie_label.setObjectName("PreviewImage")
        self.movie_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.video_widget = QVideoWidget()
        self.video_widget.videoSink().videoFrameChanged.connect(self._on_frame)

        for page in (self.image_label, self.movie_label, self.video_widget):
            self.addWidget(page)

        self._player: QMediaPlayer | None = None
        self._movie: QMovie | None = None
        self._movie_size = QSize()  # the animation's own size (the movie is scaled)
        self._path: Path | None = None
        self._has_frame = False
        self._paused_by_hide = False

        # Each show_*() or stop() makes the images still being read stale.
        self._request = 0
        self._image_path: Path | None = None
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="preview")
        self._image_ready.connect(self._on_image_ready)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)

    # --------------------------------------------------
    # State (also used by tests)
    # --------------------------------------------------

    @property
    def player(self) -> QMediaPlayer | None:
        return self._player

    @property
    def movie(self) -> QMovie | None:
        return self._movie

    @property
    def current_path(self) -> Path | None:
        return self._path

    @property
    def is_playing_video(self) -> bool:
        return self._player is not None and self._has_frame

    # --------------------------------------------------
    # Showing things
    # --------------------------------------------------

    def show_message(self, text: str, tooltip: str = "") -> None:
        self.stop()
        self._image_path = None
        self.image_label.clear()
        self.image_label.setText(text)
        self.image_label.setToolTip(tooltip)
        self.setCurrentWidget(self.image_label)

    def show_placeholder(self, picture: QPixmap | None) -> None:
        """Show a thumbnail, or nothing, instead of a wallpaper."""

        self.show_message("")

        if picture is not None:
            self._show_picture(self._rounded(picture.toImage()))

    def set_size(self, size: QSize) -> None:
        """Change the size; what is shown keeps filling it."""

        if size == self.size():
            return

        self.setFixedSize(size)

        if self._movie is not None:
            self._movie.setScaledSize(self._filling(self._movie_size))
        elif self._image_path is not None and self.currentWidget() is self.image_label:
            self._request += 1
            self._read_in_background(self._image_path)

    def _filling(self, size: QSize) -> QSize:
        return size.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding)

    def _read_in_background(self, path: Path) -> None:
        self._worker.submit(self._read_image, self._request, path, self._pixels())

    def show_image(self, path: Path, placeholder: QPixmap | None = None) -> QSize | None:
        """Show a still image; return its full size, or None if unreadable.

        ``placeholder`` is shown until the image has been read.
        """

        self.stop()
        reader = QImageReader(str(path))
        reader.setDecideFormatFromContent(True)
        size = reader.size()  # only reads the file's header

        if not size.isValid():
            self.show_message(UNAVAILABLE_TEXT)
            return None

        self.image_label.setToolTip("")

        # The same image again: it stays until the file has been read again.
        if path != self._image_path:
            self._image_path = path
            self.image_label.clear()

            if placeholder is not None:
                self._show_picture(self._rounded(placeholder.toImage()))

        self.setCurrentWidget(self.image_label)
        self._read_in_background(path)
        return size

    def _pixels(self) -> QSize:
        return (self.size().toSizeF() * self.devicePixelRatioF()).toSize()

    def _rounded(self, image: QImage) -> QImage:
        return rounded_picture(image, self._pixels(), RADIUS * self.devicePixelRatioF())

    def _show_picture(self, image: QImage) -> None:
        pixmap = QPixmap.fromImage(image)
        pixmap.setDevicePixelRatio(self.devicePixelRatioF())
        self.image_label.setPixmap(pixmap)

    def _read_image(self, request: int, path: Path, size: QSize) -> None:
        """Runs in the worker thread."""

        if request != self._request:
            return  # another wallpaper was selected meanwhile

        try:
            image = to_qimage(read_picture(path, size))
        except Exception as error:  # Pillow raises many exception types
            logger.warning("Cannot preview %s: %s", path, error)
            image = None

        self._image_ready.emit(request, image)

    def _on_image_ready(self, request: int, image: QImage | None) -> None:
        if request != self._request:
            return

        if image is None:
            self.show_message(UNAVAILABLE_TEXT)
        else:
            self._show_picture(self._rounded(image))

    def show_gif(self, path: Path, placeholder: QPixmap | None = None) -> QSize | None:
        """Animate a GIF or animated WebP; return its size, or None if unreadable.

        A truncated animation has no readable frame: it ends as an unreadable
        still image ("Preview unavailable").
        """

        if self._movie is not None and self._path == path:
            return self._movie_size  # already playing it

        self.stop()

        if not _is_animated(path):
            return self.show_image(path, placeholder)

        size = QImageReader(str(path)).size()

        movie = QMovie(str(path), parent=self)

        if not movie.isValid() or not size.isValid():
            movie.deleteLater()
            self.show_message(UNAVAILABLE_TEXT)
            return None

        movie.setCacheMode(QMovie.CacheMode.CacheNone)  # frames read as needed
        movie.setScaledSize(self._filling(size))
        # A GIF or WebP may ask to play only N times; the preview always loops.
        movie.finished.connect(lambda m=movie: self._restart_movie(m))
        movie.error.connect(lambda error, m=movie: self._on_movie_error(m, error))

        self._movie = movie
        self._movie_size = size
        self._path = path
        self.movie_label.setMovie(movie)
        self.setCurrentWidget(self.movie_label)
        movie.start()

        if self._hidden_in_shown_window():
            movie.setPaused(True)  # resumed by showEvent()
            self._paused_by_hide = True

        return size

    def show_video(self, path: Path) -> None:
        """Start playing a video (results arrive through the signals)."""

        if self._player is not None and self._path == path:
            return  # already playing (or starting) this video

        reason = read_failure_marker(path)

        if reason is not None:
            self.show_message(f"{VIDEO_UNSUPPORTED_TEXT}\n\n{reason}", reason)
            return

        self.stop()

        # No QAudioOutput: the preview is always silent.
        player = QMediaPlayer(self)
        configure_ffmpeg_logging()  # FFmpeg is loaded now
        player.setVideoOutput(self.video_widget)
        player.mediaStatusChanged.connect(
            lambda status, p=player: self._on_status(p, status)
        )
        player.errorOccurred.connect(
            lambda error, text, p=player: self._on_error(p, error, text)
        )

        self._player = player
        self._path = path
        self._has_frame = False
        self.setCurrentWidget(self.video_widget)
        player.setSource(QUrl.fromLocalFile(str(path)))

        if self._hidden_in_shown_window():
            # Selected while the preview is hidden (narrow window): the file
            # is opened, but playback and its time limit wait for showEvent().
            self._paused_by_hide = True
            return

        self._start_timeout()
        player.play()

    def _start_timeout(self) -> None:
        self._timer.start(
            VIDEO_START_TIMEOUT_MS if self._timeout_ms is None else self._timeout_ms
        )

    def _hidden_in_shown_window(self) -> bool:
        """Whether the window is on screen but the preview is not.

        A preview that was never placed in a shown window (as in many tests)
        plays normally.
        """

        return self.window().isVisible() and not self.isVisible()

    def stop(self) -> None:
        """Stop playback and release the file and the objects."""

        self._timer.stop()
        self._request += 1
        self._paused_by_hide = False

        if self._movie is not None:
            movie, self._movie = self._movie, None
            movie.stop()
            self.movie_label.setMovie(None)
            movie.deleteLater()

        if self._player is not None:
            player, self._player = self._player, None
            player.stop()
            player.setVideoOutput(None)
            player.setSource(QUrl())  # closes the file
            player.deleteLater()

        self._path = None
        self._has_frame = False

    def shutdown(self) -> None:
        """Stop for good, before the application ends."""

        self.stop()
        self._worker.shutdown(wait=True, cancel_futures=True)

    def mousePressEvent(self, event):
        """Accepted, to be told of the release."""

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()

    # --------------------------------------------------
    # Pause while hidden
    # --------------------------------------------------

    def hideEvent(self, event):
        super().hideEvent(event)

        if self._player is not None and (
            self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        ):
            self._player.pause()
            # A paused video decodes nothing: its start time limit must not
            # run out while it is hidden.
            self._timer.stop()
            self._paused_by_hide = True
        elif self._movie is not None and self._movie.state() == QMovie.MovieState.Running:
            self._movie.setPaused(True)
            self._paused_by_hide = True

    def showEvent(self, event):
        super().showEvent(event)

        if not self._paused_by_hide:
            return

        self._paused_by_hide = False

        if self._player is not None:
            if not self._has_frame:
                self._start_timeout()
            self._player.play()
        elif self._movie is not None:
            self._movie.setPaused(False)

    # --------------------------------------------------
    # Signal handlers (each checks it is still current)
    # --------------------------------------------------

    def _restart_movie(self, movie: QMovie) -> None:
        if movie is self._movie:
            movie.start()

    def _on_movie_error(self, movie: QMovie, error) -> None:
        if movie is not self._movie:
            return

        logger.warning("Cannot animate %s: %s", self._path, movie.lastErrorString())
        self.show_message(UNAVAILABLE_TEXT)

    def _on_status(self, player: QMediaPlayer, status: QMediaPlayer.MediaStatus) -> None:
        if player is not self._player:
            return

        Status = QMediaPlayer.MediaStatus

        if status == Status.LoadedMedia and not player.hasVideo():
            self._fail(MESSAGE_NO_VIDEO, definitive=True)
        elif status == Status.InvalidMedia:
            self._fail(MESSAGE_UNREADABLE, definitive=True)
        elif status == Status.EndOfMedia:
            if not self._has_frame:
                # The whole stream was read without one decoded frame.
                self._fail(MESSAGE_NOT_DECODED, definitive=True)
            else:
                # setLoops() called during playback only applies from the
                # next pass (checked: without this restart, playback stops
                # after the first pass). Later passes loop natively.
                player.setPosition(0)
                player.play()

    def _on_error(
        self, player: QMediaPlayer, error: QMediaPlayer.Error, description: str
    ) -> None:
        if player is not self._player or error == QMediaPlayer.Error.NoError:
            return

        message, definitive = classify_player_error(error, description)
        self._fail(message, definitive=definitive)

    def _on_frame(self, frame: QVideoFrame) -> None:
        player = self._player

        if player is None or self._has_frame or not frame.isValid():
            return

        if player.mediaStatus() not in _LOADED_STATUSES:
            return  # left over from the previous video

        self._has_frame = True
        self._timer.stop()
        # Loop only once decoding is known to work: an undecodable stream
        # must reach EndOfMedia instead of looping forever without frames.
        player.setLoops(QMediaPlayer.Loops.Infinite)

        self.video_started.emit(
            self._path,
            VideoInfo(
                frame.width(),
                frame.height(),
                player.duration(),
                declared_codec(player),
            ),
        )

    def _on_timeout(self) -> None:
        if self._player is not None and not self._has_frame:
            self._fail(MESSAGE_PREVIEW_TIMEOUT, definitive=False)

    def _fail(self, message: str, *, definitive: bool) -> None:
        path = self._path
        assert path is not None and self._player is not None

        logger.warning(
            "Cannot preview %s (%s; declared codec: %s): %s",
            path,
            "definitive" if definitive else "temporary",
            declared_codec(self._player) or "unknown",
            message,
        )

        if definitive:
            write_failure_marker(path, message)

        title = VIDEO_UNSUPPORTED_TEXT if definitive else VIDEO_UNAVAILABLE_TEXT
        self.show_message(f"{title}\n\n{message}", message)
        self.failed.emit(path, message, definitive)
