"""Phase 4b: asynchronous video thumbnails (wallpaper_manager/media.py)."""

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtGui import QImage
from PySide6.QtMultimedia import QMediaPlayer

from wallpaper_manager import media
from wallpaper_manager import wallpaper as wallpaper_module
from wallpaper_manager.media import (
    MESSAGE_NO_VIDEO,
    MESSAGE_NOT_DECODED,
    MESSAGE_TIMEOUT,
    MESSAGE_UNREADABLE,
    VideoThumbnailer,
    fit_thumbnail,
    read_failure_marker,
    thumbnail_position_ms,
    write_failure_marker,
)
from wallpaper_manager.wallpaper import (
    cached_thumbnail,
    failure_marker_path,
    remove_thumbnail,
    thumbnail_path_for,
)

FIXTURES = Path(__file__).parent / "fixtures" / "media"
PLAYABLE = ["h264.mp4", "h264.mov", "vp9.mkv", "vp9.webm"]


@pytest.fixture(autouse=True)
def thumbnail_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Each test gets its own, empty thumbnail cache."""

    directory = tmp_path / "thumbnails"
    monkeypatch.setattr(wallpaper_module, "THUMBNAIL_DIR", directory)
    return directory


def video(tmp_path: Path, name: str) -> Path:
    """A private copy of a fixture (tests may touch or delete it)."""

    path = tmp_path / "videos" / name
    path.parent.mkdir(exist_ok=True)
    shutil.copy(FIXTURES / name, path)
    return path


@dataclass
class Results:
    ready: list[tuple[Path, Path]] = field(default_factory=list)
    failed: list[tuple[Path, str, bool]] = field(default_factory=list)

    sequence: list[Path] = field(default_factory=list)  # results in order

    @property
    def count(self) -> int:
        return len(self.ready) + len(self.failed)


@pytest.fixture
def make_thumbnailer(qapp):
    created: list[VideoThumbnailer] = []

    def factory(**kwargs) -> tuple[VideoThumbnailer, Results]:
        thumbnailer = VideoThumbnailer(**kwargs)
        results = Results()

        def on_ready(path, thumb):
            results.ready.append((path, thumb))
            results.sequence.append(path)

        def on_failed(path, message, definitive):
            results.failed.append((path, message, definitive))
            results.sequence.append(path)

        thumbnailer.ready.connect(on_ready)
        thumbnailer.failed.connect(on_failed)
        created.append(thumbnailer)
        return thumbnailer, results

    yield factory

    for thumbnailer in created:
        thumbnailer.cancel()
        thumbnailer.deleteLater()


# --------------------------------------------------
# Pure helpers
# --------------------------------------------------


@pytest.mark.parametrize(
    ("duration", "expected"),
    [(-1, 0), (0, 0), (2000, 200), (30_000, 3000), (50_000, 5000), (3_600_000, 5000)],
)
def test_thumbnail_position(duration: int, expected: int) -> None:
    assert thumbnail_position_ms(duration) == expected


@pytest.mark.parametrize(
    ("size", "expected"),
    [((1920, 1080), (320, 180)), ((1000, 2000), (100, 200)), ((128, 72), (128, 72))],
)
def test_fit_thumbnail_shrinks_but_never_enlarges(size, expected) -> None:
    image = QImage(*size, QImage.Format.Format_RGB32)

    fitted = fit_thumbnail(image)

    assert (fitted.width(), fitted.height()) == expected


# --------------------------------------------------
# Successful thumbnails
# --------------------------------------------------


@pytest.mark.parametrize("name", PLAYABLE)
def test_thumbnail_is_made_for_supported_videos(
    tmp_path: Path, make_thumbnailer, wait_until, name: str
) -> None:
    path = video(tmp_path, name)
    thumbnailer, results = make_thumbnailer()

    thumbnailer.request(path)

    assert wait_until(lambda: results.count == 1)
    assert results.failed == []
    assert results.ready == [(path, thumbnail_path_for(path))]
    with Image.open(thumbnail_path_for(path)) as image:
        assert image.format == "JPEG"
        assert image.size == (128, 72)
    assert cached_thumbnail(path) == thumbnail_path_for(path)
    assert not failure_marker_path(path).exists()
    assert not thumbnailer.busy


def test_request_returns_immediately(tmp_path: Path, make_thumbnailer) -> None:
    thumbnailer, results = make_thumbnailer()

    thumbnailer.request(video(tmp_path, "h264.mp4"))

    # Nothing is decoded until the event loop runs.
    assert thumbnailer.busy
    assert results.count == 0


def test_thumbnailer_is_silent(make_thumbnailer) -> None:
    thumbnailer, _ = make_thumbnailer()
    (player,) = thumbnailer.findChildren(QMediaPlayer)

    assert player.audioOutput() is None


def test_changed_video_invalidates_cached_thumbnail(
    tmp_path: Path, make_thumbnailer, wait_until
) -> None:
    path = video(tmp_path, "vp9.webm")
    thumbnailer, results = make_thumbnailer()
    thumbnailer.request(path)
    assert wait_until(lambda: results.count == 1)

    newer = thumbnail_path_for(path).stat().st_mtime + 10
    os.utime(path, (newer, newer))

    assert cached_thumbnail(path) is None


# --------------------------------------------------
# Definitive failures: recorded
# --------------------------------------------------


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("av1.mkv", MESSAGE_NOT_DECODED),
        ("audio-only.mp4", MESSAGE_NO_VIDEO),
    ],
)
def test_definitive_failures_are_recorded(
    tmp_path: Path, make_thumbnailer, wait_until, name: str, message: str
) -> None:
    path = video(tmp_path, name)
    thumbnailer, results = make_thumbnailer()

    thumbnailer.request(path)

    assert wait_until(lambda: results.count == 1)
    assert results.failed == [(path, message, True)]
    assert read_failure_marker(path) == message
    assert not thumbnail_path_for(path).exists()


def test_unreadable_file_is_recorded(
    tmp_path: Path, make_thumbnailer, wait_until
) -> None:
    path = tmp_path / "garbage.mp4"
    path.write_bytes(bytes(range(256)) * 16)
    thumbnailer, results = make_thumbnailer()

    thumbnailer.request(path)

    assert wait_until(lambda: results.count == 1)
    assert results.failed == [(path, MESSAGE_UNREADABLE, True)]
    assert read_failure_marker(path) == MESSAGE_UNREADABLE


def test_failure_message_never_blames_a_codec(
    tmp_path: Path, make_thumbnailer, wait_until
) -> None:
    path = video(tmp_path, "av1.mkv")
    thumbnailer, results = make_thumbnailer()

    thumbnailer.request(path)

    assert wait_until(lambda: results.count == 1)
    (_, message, _), = results.failed
    assert "AV1" not in message.upper()
    assert "codec" not in message.lower()


# --------------------------------------------------
# Temporary failures: never recorded
# --------------------------------------------------


def test_timeout_is_not_recorded_and_retry_works(
    tmp_path: Path, make_thumbnailer, wait_until, videos_never_load
) -> None:
    path = video(tmp_path, "h264.mp4")
    impatient, results = make_thumbnailer(timeout_ms=1)

    with videos_never_load():
        impatient.request(path)
        assert wait_until(lambda: results.count == 1)


    assert results.failed == [(path, MESSAGE_TIMEOUT, False)]
    assert not failure_marker_path(path).exists()
    assert read_failure_marker(path) is None

    # Next time (normal timeout), the same video works.
    patient, results = make_thumbnailer()
    patient.request(path)
    assert wait_until(lambda: results.count == 1)
    assert results.ready == [(path, thumbnail_path_for(path))]


def test_player_error_other_than_format_is_temporary(
    tmp_path: Path, make_thumbnailer, wait_until
) -> None:
    path = video(tmp_path, "h264.mp4")
    thumbnailer, results = make_thumbnailer()
    thumbnailer.request(path)
    (player,) = thumbnailer.findChildren(QMediaPlayer)

    player.errorOccurred.emit(QMediaPlayer.Error.AccessDeniedError, "permission denied")

    assert results.failed == [
        (path, media.MESSAGE_TEMPORARY.format("permission denied"), False)
    ]
    assert not failure_marker_path(path).exists()


def test_save_failure_is_temporary(tmp_path: Path, make_thumbnailer, wait_until) -> None:
    path = video(tmp_path, "h264.mp4")
    thumbnail_path_for(path).mkdir(parents=True)  # a directory blocks the file
    thumbnailer, results = make_thumbnailer()

    thumbnailer.request(path)

    assert wait_until(lambda: results.count == 1)
    (_, message, definitive), = results.failed
    assert not definitive
    assert message.startswith("The thumbnail could not be saved")
    assert not failure_marker_path(path).exists()
    assert [p.name for p in thumbnail_path_for(path).parent.iterdir()] == [
        thumbnail_path_for(path).name  # no temporary file left behind
    ]


# --------------------------------------------------
# Failure markers
# --------------------------------------------------


def test_marker_is_ignored_when_the_file_changes(tmp_path: Path) -> None:
    path = video(tmp_path, "av1.mkv")
    write_failure_marker(path, "broken")
    assert read_failure_marker(path) == "broken"

    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1))

    assert read_failure_marker(path) is None


def test_marker_is_ignored_after_a_qt_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = video(tmp_path, "av1.mkv")
    write_failure_marker(path, "broken")

    monkeypatch.setattr(media, "engine_version", lambda: "Qt 99.0.0")

    assert read_failure_marker(path) is None


@pytest.mark.parametrize("content", ["", "not json", "[1, 2]", '{"reason": 3}'])
def test_damaged_marker_is_ignored(tmp_path: Path, content: str) -> None:
    path = video(tmp_path, "av1.mkv")
    marker = failure_marker_path(path)
    marker.parent.mkdir(parents=True)
    marker.write_text(content)

    assert read_failure_marker(path) is None


def test_marker_content(tmp_path: Path) -> None:
    path = video(tmp_path, "av1.mkv")
    write_failure_marker(path, "broken")

    data = json.loads(failure_marker_path(path).read_text())

    assert data == {
        "path": str(path),
        "size": path.stat().st_size,
        "mtime_ns": path.stat().st_mtime_ns,
        "engine": media.engine_version(),
        "reason": "broken",
    }


def test_remove_thumbnail_also_removes_marker(tmp_path: Path) -> None:
    path = video(tmp_path, "av1.mkv")
    write_failure_marker(path, "broken")

    remove_thumbnail(path)

    assert not failure_marker_path(path).exists()


# --------------------------------------------------
# Queue: one player, one file at a time
# --------------------------------------------------


def test_one_player_processes_files_in_order(
    tmp_path: Path,
    make_thumbnailer,
    wait_until,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = []

    class CountingPlayer(QMediaPlayer):
        def __init__(self, *args):
            super().__init__(*args)
            created.append(self)

    monkeypatch.setattr(media, "QMediaPlayer", CountingPlayer)
    names = [*PLAYABLE, "av1.mkv", "audio-only.mp4"]
    paths = [video(tmp_path, name) for name in names]
    thumbnailer, results = make_thumbnailer()

    for path in paths:
        thumbnailer.request(path)

    assert wait_until(lambda: results.count == len(paths), timeout_ms=15000)
    assert len(created) == 1
    assert [p.name for p in results.sequence] == names
    assert len(results.ready) == 4 and len(results.failed) == 2


def test_request_from_a_result_handler_never_abandons_a_file(
    tmp_path: Path, make_thumbnailer, wait_until
) -> None:
    """A request made while the next start is already scheduled must not
    make the thumbnailer start two files (the first would be dropped)."""

    first, second, third, late = (
        video(tmp_path, name) for name in ("h264.mp4", "h264.mov", "vp9.mkv", "vp9.webm")
    )
    thumbnailer, results = make_thumbnailer()
    thumbnailer.ready.connect(
        lambda path, _: path == first and thumbnailer.request(late)
    )

    for path in (first, second, third):
        thumbnailer.request(path)

    assert wait_until(lambda: results.count == 4, timeout_ms=10000)
    wait_until(lambda: False, timeout_ms=200)
    assert sorted(p.name for p in results.sequence) == sorted(
        p.name for p in (first, second, third, late)
    )
    assert results.failed == []


def test_duplicate_requests_are_ignored(
    tmp_path: Path, make_thumbnailer, wait_until
) -> None:
    path = video(tmp_path, "h264.mp4")
    other = video(tmp_path, "vp9.mkv")
    thumbnailer, results = make_thumbnailer()

    for target in (path, other, path, other, path):
        thumbnailer.request(target)

    assert thumbnailer.pending == [other]
    assert wait_until(lambda: results.count == 2)
    wait_until(lambda: False, timeout_ms=200)
    assert results.count == 2


def test_clear_pending_keeps_only_the_current_file(
    tmp_path: Path, make_thumbnailer, wait_until
) -> None:
    first, second, third = (video(tmp_path, n) for n in PLAYABLE[:3])
    thumbnailer, results = make_thumbnailer()
    for path in (first, second, third):
        thumbnailer.request(path)

    thumbnailer.clear_pending()

    assert wait_until(lambda: results.count == 1)
    wait_until(lambda: False, timeout_ms=200)
    assert results.sequence == [first]


def test_cancel_emits_nothing_and_releases_the_file(
    tmp_path: Path, make_thumbnailer, wait_until
) -> None:
    thumbnailer, results = make_thumbnailer()
    thumbnailer.request(video(tmp_path, "h264.mp4"))
    thumbnailer.request(video(tmp_path, "vp9.mkv"))

    thumbnailer.cancel()

    wait_until(lambda: False, timeout_ms=300)
    assert results.count == 0
    assert not thumbnailer.busy
    (player,) = thumbnailer.findChildren(QMediaPlayer)
    assert player.source().isEmpty()


def test_thumbnailer_keeps_working_after_a_failure(
    tmp_path: Path, make_thumbnailer, wait_until
) -> None:
    thumbnailer, results = make_thumbnailer()
    thumbnailer.request(video(tmp_path, "av1.mkv"))
    assert wait_until(lambda: results.count == 1)

    thumbnailer.request(video(tmp_path, "vp9.webm"))

    assert wait_until(lambda: results.count == 2)
    assert len(results.ready) == 1
