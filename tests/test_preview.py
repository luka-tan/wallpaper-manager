"""Phase 4c: the animated preview (wallpaper_manager/preview.py).

Lifecycle and Qt signal tests: players and movies are released, signals from
objects that are no longer current are ignored, failures are classified like
thumbnails. Everything runs off-screen.
"""

import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QSize
from PySide6.QtGui import QColor, QImage, QMovie, QPixmap
from PySide6.QtMultimedia import QMediaPlayer, QVideoFrame

from wallpaper_manager import preview as preview_module
from wallpaper_manager import wallpaper as wallpaper_module
from wallpaper_manager.media import (
    MESSAGE_NO_VIDEO,
    MESSAGE_NOT_DECODED,
    MESSAGE_PREVIEW_TIMEOUT,
    MESSAGE_UNREADABLE,
    read_failure_marker,
    write_failure_marker,
)
from wallpaper_manager.preview import MediaPreview, VideoInfo
from wallpaper_manager.wallpaper import failure_marker_path

FIXTURES = Path(__file__).parent / "fixtures" / "media"
PLAYABLE = [
    ("h264.mp4", "H264"),
    ("h264.mov", "H264"),
    ("vp9.mkv", "VP9"),
    ("vp9.webm", "VP9"),
]


@pytest.fixture(autouse=True)
def thumbnail_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "thumbnails"
    monkeypatch.setattr(wallpaper_module, "THUMBNAIL_DIR", directory)
    return directory


def flush_deferred_deletes() -> None:
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def video(tmp_path: Path, name: str, as_name: str | None = None) -> Path:
    path = tmp_path / "media" / (as_name or name)
    path.parent.mkdir(exist_ok=True)
    shutil.copy(FIXTURES / name, path)
    return path


def make_gif(path: Path, frames: int = 3, duration: int = 20, loop: int | None = None) -> Path:
    """A GIF with clearly different frames (identical ones get merged)."""

    path.parent.mkdir(parents=True, exist_ok=True)
    colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]
    images = [Image.new("RGB", (100, 50), colors[i % 4]) for i in range(frames)]
    options = {} if loop is None else {"loop": loop}
    images[0].save(
        path, save_all=True, append_images=images[1:], duration=duration, **options
    )
    return path


@dataclass
class Events:
    started: list[tuple[Path, VideoInfo]] = field(default_factory=list)
    failed: list[tuple[Path, str, bool]] = field(default_factory=list)


@pytest.fixture
def make_preview(qapp):
    created: list[MediaPreview] = []

    def factory(**kwargs) -> tuple[MediaPreview, Events]:
        preview = MediaPreview(**kwargs)
        events = Events()
        preview.video_started.connect(lambda p, info: events.started.append((p, info)))
        preview.failed.connect(lambda p, m, d: events.failed.append((p, m, d)))
        created.append(preview)
        return preview, events

    yield factory

    for preview in created:
        preview.shutdown()
        preview.deleteLater()
    flush_deferred_deletes()


def players(preview: MediaPreview) -> list[QMediaPlayer]:
    return preview.findChildren(QMediaPlayer)


def settle(wait_until, ms: int = 300) -> None:
    """Let pending signals arrive."""

    wait_until(lambda: False, timeout_ms=ms)


# --------------------------------------------------
# Still images: read in a worker thread
# --------------------------------------------------


@pytest.mark.parametrize("name", ["a.png", "b.jpg", "c.webp", "d.bmp"])
def test_still_images_are_shown_scaled(
    tmp_path: Path, make_image, make_preview, wait_until, name: str
) -> None:
    preview, _ = make_preview()

    size = preview.show_image(make_image(tmp_path / name))

    assert size == QSize(64, 40)
    assert wait_until(lambda: not preview.image_label.pixmap().isNull())
    pixmap = preview.image_label.pixmap()
    assert (pixmap.width(), pixmap.height()) == (280, 158)  # filled, cut
    assert preview.currentWidget() is preview.image_label
    assert preview.player is None and preview.movie is None
    assert players(preview) == []


def test_unreadable_image(tmp_path: Path, make_preview) -> None:
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not an image")
    preview, _ = make_preview()

    assert preview.show_image(broken) is None
    assert preview.image_label.text() == "Preview unavailable"


@pytest.fixture
def slow_reading(monkeypatch):
    """Reading an image waits for the event; returns it and the files read."""

    allowed = threading.Event()
    read: list[tuple[str, bool]] = []  # name, in the interface's thread?
    real = preview_module.read_picture

    def wait_then_read(path, size):
        read.append((path.name, threading.current_thread() is threading.main_thread()))
        assert allowed.wait(5)
        return real(path, size)

    monkeypatch.setattr(preview_module, "read_picture", wait_then_read)
    yield allowed, read
    allowed.set()


def shown_colour(preview: MediaPreview) -> tuple[int, int, int] | None:
    pixmap = preview.image_label.pixmap()
    if pixmap.isNull():
        return None
    return pixmap.toImage().pixelColor(140, 79).getRgb()[:3]


def test_the_thumbnail_is_shown_until_the_image_is_read(
    tmp_path: Path, make_image, make_preview, wait_until, slow_reading
) -> None:
    """A click never waits for a large file."""

    allowed, read = slow_reading
    preview, _ = make_preview()
    thumbnail = QPixmap(96, 60)
    thumbnail.fill(QColor(0, 0, 255))
    path = make_image(tmp_path / "a.png", color=(255, 0, 0))

    assert preview.show_image(path, thumbnail) == QSize(64, 40)
    assert shown_colour(preview) == (0, 0, 255)

    allowed.set()
    assert wait_until(lambda: shown_colour(preview) == (255, 0, 0))
    assert read == [("a.png", False)]


def test_only_the_last_of_several_images_is_shown(
    tmp_path: Path, make_image, make_preview, wait_until, slow_reading
) -> None:
    allowed, read = slow_reading
    preview, _ = make_preview()
    for name, color in (("a", (255, 0, 0)), ("b", (0, 255, 0)), ("c", (0, 0, 255))):
        preview.show_image(make_image(tmp_path / f"{name}.png", color=color))
        assert wait_until(lambda: read)  # the first one is being read
    assert shown_colour(preview) is None

    allowed.set()
    assert wait_until(lambda: shown_colour(preview) is not None)
    settle(wait_until, 100)
    assert shown_colour(preview) == (0, 0, 255)
    assert [name for name, _ in read] == ["a.png", "c.png"]  # "b" was skipped


def test_an_image_read_too_late_is_ignored(
    tmp_path: Path, make_image, make_preview, wait_until, slow_reading
) -> None:
    allowed, read = slow_reading
    preview, _ = make_preview()
    preview.show_image(make_image(tmp_path / "a.png"))
    assert wait_until(lambda: read)

    preview.show_message("Something else")
    allowed.set()
    settle(wait_until, 100)

    assert preview.image_label.text() == "Something else"


def test_image_with_a_valid_header_only(tmp_path: Path, make_preview, wait_until) -> None:
    path = tmp_path / "cut.png"
    Image.effect_noise((200, 200), 90).save(path)
    path.write_bytes(path.read_bytes()[:300])
    preview, _ = make_preview()

    preview.show_image(path)

    assert wait_until(lambda: preview.image_label.text() == "Preview unavailable")


# --------------------------------------------------
# GIF
# --------------------------------------------------


def test_animated_gif_plays(tmp_path: Path, make_preview, wait_until) -> None:
    preview, _ = make_preview()

    size = preview.show_gif(make_gif(tmp_path / "loop.gif", frames=3))

    assert size == QSize(100, 50)
    movie = preview.movie
    assert movie is not None and movie.state() == QMovie.MovieState.Running
    assert movie.scaledSize() == QSize(316, 158)  # fills 280 × 158
    assert preview.currentWidget() is preview.movie_label
    frames_seen = set()
    assert wait_until(lambda: frames_seen.add(movie.currentFrameNumber()) or len(frames_seen) == 3)


def test_gif_that_plays_once_keeps_looping(
    tmp_path: Path, make_preview, wait_until
) -> None:
    # No "loop" option: the GIF asks to be played a single time.
    path = make_gif(tmp_path / "once.gif", frames=2, duration=20)
    with Image.open(path) as image:
        assert "loop" not in image.info
    preview, _ = make_preview()
    preview.show_gif(path)
    movie = preview.movie
    restarts = []
    movie.started.connect(lambda: restarts.append(1))

    assert wait_until(lambda: len(restarts) >= 3)
    assert movie.state() == QMovie.MovieState.Running


def test_static_gif_is_shown_as_a_still_image(
    tmp_path: Path, make_preview, wait_until
) -> None:
    preview, _ = make_preview()

    size = preview.show_gif(make_gif(tmp_path / "still.gif", frames=1))

    assert size == QSize(100, 50)
    assert preview.movie is None
    assert wait_until(lambda: not preview.image_label.pixmap().isNull())


def test_unreadable_gif(tmp_path: Path, make_preview) -> None:
    broken = tmp_path / "broken.gif"
    broken.write_bytes(b"GIF89a" + b"\x00" * 20)
    preview, _ = make_preview()

    assert preview.show_gif(broken) is None
    assert preview.movie is None
    assert preview.image_label.text() == "Preview unavailable"


def test_selecting_the_same_gif_again_does_not_restart_it(
    tmp_path: Path, make_preview
) -> None:
    path = make_gif(tmp_path / "loop.gif")
    preview, _ = make_preview()
    preview.show_gif(path)
    movie = preview.movie

    assert preview.show_gif(path) == QSize(100, 50)
    assert preview.movie is movie


# --------------------------------------------------
# Animated WebP (Phase 4d): same QMovie path as GIFs
# --------------------------------------------------


def make_webp(path: Path, frames: int = 3, duration: int = 30, loop: int = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
    images = [Image.new("RGB", (100, 50), colors[i % 3]) for i in range(frames)]
    images[0].save(
        path, save_all=True, append_images=images[1:], duration=duration, loop=loop
    )
    return path


@pytest.mark.parametrize("name", ["loop.webp", "LOOP.WEBP"])
def test_animated_webp_plays(tmp_path: Path, make_preview, wait_until, name: str) -> None:
    preview, _ = make_preview()

    size = preview.show_gif(make_webp(tmp_path / name))

    assert size == QSize(100, 50)
    movie = preview.movie
    assert movie is not None and movie.state() == QMovie.MovieState.Running
    assert movie.frameCount() == 3
    assert movie.scaledSize() == QSize(316, 158)  # fills 280 × 158
    assert preview.currentWidget() is preview.movie_label
    frames_seen = set()
    assert wait_until(lambda: frames_seen.add(movie.currentFrameNumber()) or len(frames_seen) == 3)


def test_webp_that_plays_once_keeps_looping(
    tmp_path: Path, make_preview, wait_until
) -> None:
    # loop=1: the file asks to be played a single time.
    preview, _ = make_preview()
    preview.show_gif(make_webp(tmp_path / "once.webp", frames=2, duration=20, loop=1))
    movie = preview.movie
    restarts = []
    movie.started.connect(lambda: restarts.append(1))

    assert wait_until(lambda: len(restarts) >= 3)
    assert movie.state() == QMovie.MovieState.Running


def test_truncated_animated_webp_is_unavailable(tmp_path: Path, make_preview) -> None:
    path = make_webp(tmp_path / "half.webp")
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])
    preview, _ = make_preview()

    assert preview.show_gif(path) is None
    assert preview.movie is None
    assert preview.image_label.text() == "Preview unavailable"


def test_selecting_the_same_webp_again_does_not_restart_it(
    tmp_path: Path, make_preview
) -> None:
    path = make_webp(tmp_path / "loop.webp")
    preview, _ = make_preview()
    preview.show_gif(path)
    movie = preview.movie

    assert preview.show_gif(path) == QSize(100, 50)
    assert preview.movie is movie


def test_switching_from_a_webp_releases_the_movie(
    tmp_path: Path, make_image, make_preview
) -> None:
    preview, _ = make_preview()
    preview.show_gif(make_webp(tmp_path / "loop.webp"))
    movie = preview.movie
    destroyed = []
    movie.destroyed.connect(lambda: destroyed.append(1))

    preview.show_image(make_image(tmp_path / "still.png"))
    flush_deferred_deletes()

    assert preview.movie is None
    assert destroyed == [1]


def test_webp_pauses_while_hidden(tmp_path: Path, make_preview) -> None:
    preview, _ = make_preview()
    preview.show()
    preview.show_gif(make_webp(tmp_path / "loop.webp"))
    movie = preview.movie

    preview.hide()
    assert movie.state() == QMovie.MovieState.Paused

    preview.show()
    assert movie.state() == QMovie.MovieState.Running


# --------------------------------------------------
# Videos that play
# --------------------------------------------------


@pytest.mark.parametrize(("name", "codec"), PLAYABLE)
def test_video_plays_muted_and_reports_details(
    tmp_path: Path, make_preview, wait_until, name: str, codec: str
) -> None:
    path = video(tmp_path, name)
    preview, events = make_preview()

    preview.show_video(path)

    assert preview.currentWidget() is preview.video_widget
    assert wait_until(lambda: events.started)
    (started_path, info), = events.started
    assert started_path == path
    assert (info.width, info.height, info.codec) == (128, 72, codec)
    assert 1900 <= info.duration_ms <= 2100
    player = preview.player
    assert player.audioOutput() is None
    assert player.loops() == QMediaPlayer.Loops.Infinite
    assert player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
    assert events.failed == []


def test_video_loops(tmp_path: Path, make_preview, wait_until) -> None:
    preview, events = make_preview()
    preview.show_video(video(tmp_path, "vp9.webm"))
    assert wait_until(lambda: events.started)
    player = preview.player
    positions = []

    # The clip lasts 2 s: after it ends, playback must start again.
    assert wait_until(
        lambda: positions.append(player.position()) or (
            max(positions) > 1500 and positions[-1] < 1000
        ),
        timeout_ms=4000,
    )
    assert player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
    assert events.failed == []


def test_selecting_the_same_video_again_does_not_restart_it(
    tmp_path: Path, make_preview, wait_until
) -> None:
    path = video(tmp_path, "h264.mp4")
    preview, events = make_preview()
    preview.show_video(path)
    player = preview.player

    preview.show_video(path)

    assert preview.player is player
    assert wait_until(lambda: events.started)
    settle(wait_until)
    assert len(events.started) == 1


# --------------------------------------------------
# Videos that fail
# --------------------------------------------------


@pytest.mark.parametrize(
    ("name", "message"),
    [("av1.mkv", MESSAGE_NOT_DECODED), ("audio-only.mp4", MESSAGE_NO_VIDEO)],
)
def test_definitive_failures(
    tmp_path: Path, make_preview, wait_until, name: str, message: str
) -> None:
    path = video(tmp_path, name)
    preview, events = make_preview()

    preview.show_video(path)

    assert wait_until(lambda: events.failed)
    assert events.failed == [(path, message, True)]
    assert events.started == []
    assert read_failure_marker(path) == message
    assert preview.player is None  # stopped and released
    assert preview.currentWidget() is preview.image_label
    assert preview.image_label.text() == f"Video cannot be previewed\n\n{message}"


def test_unreadable_video(tmp_path: Path, make_preview, wait_until) -> None:
    path = tmp_path / "garbage.mp4"
    path.write_bytes(bytes(range(256)) * 16)
    preview, events = make_preview()

    preview.show_video(path)

    assert wait_until(lambda: events.failed)
    assert events.failed == [(path, MESSAGE_UNREADABLE, True)]


def test_failure_message_is_generic(tmp_path: Path, make_preview, wait_until) -> None:
    preview, events = make_preview()

    preview.show_video(video(tmp_path, "av1.mkv"))

    assert wait_until(lambda: events.failed)
    text = preview.image_label.text() + preview.image_label.toolTip()
    assert "AV1" not in text.upper()
    assert "codec" not in text.lower()


def test_recorded_failure_skips_playback(tmp_path: Path, make_preview) -> None:
    path = video(tmp_path, "av1.mkv")
    write_failure_marker(path, "Recorded reason.")
    preview, events = make_preview()

    preview.show_video(path)

    assert preview.player is None
    assert players(preview) == []
    assert preview.image_label.text() == "Video cannot be previewed\n\nRecorded reason."
    assert events.failed == []  # nothing new happened


def test_timeout_is_temporary_and_retry_works(
    tmp_path: Path, make_preview, wait_until, videos_never_load
) -> None:
    path = video(tmp_path, "h264.mp4")
    impatient, events = make_preview(timeout_ms=1)

    with videos_never_load():
        impatient.show_video(path)
        assert wait_until(lambda: events.failed)


    assert events.failed == [(path, MESSAGE_PREVIEW_TIMEOUT, False)]
    assert not failure_marker_path(path).exists()
    assert impatient.image_label.text().startswith("Preview unavailable")
    assert impatient.player is None

    patient, events = make_preview()
    patient.show_video(path)
    assert wait_until(lambda: events.started)


def test_other_player_errors_are_temporary(
    tmp_path: Path, make_preview
) -> None:
    path = video(tmp_path, "h264.mp4")
    preview, events = make_preview()
    preview.show_video(path)

    preview.player.errorOccurred.emit(QMediaPlayer.Error.ResourceError, "busy")

    assert events.failed == [
        (path, "The video could not be opened (busy). It will be tried again next time.", False)
    ]
    assert not failure_marker_path(path).exists()


# --------------------------------------------------
# Lifecycle
# --------------------------------------------------


def test_switching_away_from_a_video_releases_the_player(
    tmp_path: Path, make_image, make_preview, wait_until
) -> None:
    preview, events = make_preview()
    preview.show_video(video(tmp_path, "h264.mp4"))
    assert wait_until(lambda: events.started)
    old = preview.player

    preview.show_image(make_image(tmp_path / "still.png"))

    assert preview.player is None
    assert old.playbackState() == QMediaPlayer.PlaybackState.StoppedState
    assert old.source().isEmpty()  # file closed
    assert old.videoOutput() is None
    flush_deferred_deletes()
    assert players(preview) == []


def test_switching_away_from_a_gif_releases_the_movie(
    tmp_path: Path, make_image, make_preview
) -> None:
    preview, _ = make_preview()
    preview.show_gif(make_gif(tmp_path / "loop.gif"))
    old = preview.movie

    preview.show_image(make_image(tmp_path / "still.png"))

    assert preview.movie is None
    assert old.state() == QMovie.MovieState.NotRunning
    assert preview.movie_label.movie() is None
    flush_deferred_deletes()
    assert preview.findChildren(QMovie) == []


def test_stop_during_playback_silences_everything(
    tmp_path: Path, make_preview, wait_until
) -> None:
    preview, events = make_preview()
    preview.show_video(video(tmp_path, "h264.mp4"))
    assert wait_until(lambda: events.started)

    preview.stop()
    settle(wait_until)

    assert events.failed == []
    assert len(events.started) == 1
    flush_deferred_deletes()
    assert players(preview) == []


def test_stop_while_a_video_is_still_loading(
    tmp_path: Path, make_preview, wait_until
) -> None:
    preview, events = make_preview()
    preview.show_video(video(tmp_path, "av1.mkv"))

    preview.stop()
    settle(wait_until)

    # The AV1 failure would have arrived by now: nothing was reported.
    assert events.failed == [] and events.started == []
    assert not failure_marker_path(tmp_path / "media" / "av1.mkv").exists()


def test_rapid_selection_changes(
    tmp_path: Path, make_image, make_preview, wait_until
) -> None:
    image = make_image(tmp_path / "still.png")
    gif = make_gif(tmp_path / "loop.gif")
    first = video(tmp_path, "h264.mp4")
    second = video(tmp_path, "vp9.webm")
    av1 = video(tmp_path, "av1.mkv")
    preview, events = make_preview()

    # No event loop in between: earlier players never get to report.
    preview.show_video(first)
    preview.show_gif(gif)
    preview.show_video(av1)
    preview.show_image(image)
    preview.show_video(first)
    preview.show_video(second)

    assert wait_until(lambda: events.started)
    settle(wait_until)
    assert [p for p, _ in events.started] == [second]
    assert events.failed == []
    assert not failure_marker_path(av1).exists()
    flush_deferred_deletes()
    assert players(preview) == [preview.player]
    assert preview.findChildren(QMovie) == []


def test_repeated_switching_between_kinds(
    tmp_path: Path, make_image, make_preview, wait_until
) -> None:
    image = make_image(tmp_path / "still.png")
    gif = make_gif(tmp_path / "loop.gif")
    clip = video(tmp_path, "vp9.webm")
    preview, events = make_preview()

    for _ in range(10):
        preview.show_image(image)
        preview.show_gif(gif)
        preview.show_video(clip)
        settle(wait_until, ms=20)  # let some playback happen each time

    assert wait_until(lambda: preview.is_playing_video)
    flush_deferred_deletes()
    assert len(players(preview)) == 1
    assert preview.findChildren(QMovie) == []
    assert events.failed == []
    assert all(path == clip for path, _ in events.started)


def test_video_pauses_while_hidden(tmp_path: Path, make_preview, wait_until) -> None:
    preview, events = make_preview()
    preview.show()
    preview.show_video(video(tmp_path, "h264.mp4"))
    assert wait_until(lambda: events.started)
    player = preview.player

    preview.hide()
    assert player.playbackState() == QMediaPlayer.PlaybackState.PausedState

    preview.show()
    assert player.playbackState() == QMediaPlayer.PlaybackState.PlayingState


def test_gif_pauses_while_hidden(tmp_path: Path, make_preview) -> None:
    preview, _ = make_preview()
    preview.show()
    preview.show_gif(make_gif(tmp_path / "loop.gif"))
    movie = preview.movie

    preview.hide()
    assert movie.state() == QMovie.MovieState.Paused

    preview.show()
    assert movie.state() == QMovie.MovieState.Running


# --------------------------------------------------
# Stale signals
# --------------------------------------------------


def test_signals_from_a_previous_player_are_ignored(
    tmp_path: Path, make_preview, wait_until
) -> None:
    first = video(tmp_path, "h264.mp4")
    second = video(tmp_path, "vp9.webm")
    preview, events = make_preview()
    preview.show_video(first)
    old = preview.player

    preview.show_video(second)
    # The old player (stopped, awaiting deletion) "reports" problems late.
    old.errorOccurred.emit(QMediaPlayer.Error.FormatError, "late")
    old.mediaStatusChanged.emit(QMediaPlayer.MediaStatus.InvalidMedia)
    old.mediaStatusChanged.emit(QMediaPlayer.MediaStatus.EndOfMedia)

    assert events.failed == []
    assert not failure_marker_path(first).exists()
    assert preview.current_path == second
    assert wait_until(lambda: events.started)
    assert [p for p, _ in events.started] == [second]


def test_leftover_frame_does_not_count_for_the_next_video(
    tmp_path: Path, make_preview, wait_until
) -> None:
    preview, events = make_preview()
    preview.show_video(video(tmp_path, "av1.mkv"))
    assert preview.player.mediaStatus() == QMediaPlayer.MediaStatus.LoadingMedia

    # A frame still queued from the previous video reaches the shared sink.
    leftover = QVideoFrame(QImage(8, 8, QImage.Format.Format_RGB32))
    preview.video_widget.videoSink().videoFrameChanged.emit(leftover)

    assert not preview.is_playing_video
    # The AV1 file is still correctly detected as undecodable.
    assert wait_until(lambda: events.failed)
    assert events.failed[0][1:] == (MESSAGE_NOT_DECODED, True)
    assert events.started == []


def test_signals_from_a_previous_movie_are_ignored(
    tmp_path: Path, make_image, make_preview
) -> None:
    preview, _ = make_preview()
    preview.show_gif(make_gif(tmp_path / "loop.gif"))
    old = preview.movie
    preview.show_image(make_image(tmp_path / "still.png"))
    shown = preview.image_label.pixmap().cacheKey()

    old.finished.emit()  # would restart a current movie
    old.error.emit(old.lastError())  # would replace the image by a message

    assert old.state() == QMovie.MovieState.NotRunning
    assert preview.image_label.pixmap().cacheKey() == shown


def test_late_failure_of_a_replaced_video_leaves_no_marker(
    tmp_path: Path, make_preview, wait_until
) -> None:
    """The AV1 file is replaced before Qt could report it: no marker, no
    message, and the playable video plays."""

    av1 = video(tmp_path, "av1.mkv")
    playable = video(tmp_path, "h264.mp4")
    preview, events = make_preview()

    preview.show_video(av1)
    preview.show_video(playable)

    assert wait_until(lambda: events.started)
    settle(wait_until)
    assert events.failed == []
    assert not failure_marker_path(av1).exists()
