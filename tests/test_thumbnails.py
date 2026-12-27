"""The gallery's thumbnails (wallpaper_manager/thumbnails.py)."""

import os
import shutil
import threading
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QImage

from wallpaper_manager import thumbnails
from wallpaper_manager import wallpaper as wallpaper_module
from wallpaper_manager.database import Wallpaper
from wallpaper_manager.media import (
    VIDEO_UNAVAILABLE_TEXT,
    VIDEO_UNSUPPORTED_TEXT,
    write_failure_marker,
)
from wallpaper_manager.thumbnails import (
    ThumbnailLoader,
    cached_gallery_thumbnail,
    make_image_thumbnail,
    rounded_picture,
)
from wallpaper_manager.wallpaper import (
    gallery_thumbnail_path_for,
    remove_thumbnail,
    thumbnail_path_for,
)

FIXTURES = Path(__file__).parent / "fixtures" / "media"
SIZE = QSize(160, 100)


@pytest.fixture(autouse=True)
def thumbnail_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "thumbnails"
    monkeypatch.setattr(wallpaper_module, "THUMBNAIL_DIR", directory)
    return directory


@pytest.fixture
def make_loader(qapp):
    created = []

    def factory(**kwargs) -> ThumbnailLoader:
        loader = ThumbnailLoader(**kwargs)
        loader.seen = []
        loader.changed.connect(loader.seen.append)
        created.append(loader)
        return loader

    yield factory

    for loader in created:
        loader.stop()
        loader.deleteLater()


def picture(path: Path, size=(1920, 1200), color=(40, 120, 200)) -> Path:
    Image.new("RGB", size, color).save(path)
    return path


def record(path: Path, type_: str = "image", id_: int = 1) -> Wallpaper:
    return Wallpaper(id_, path, path.name, type_, "2026-01-01")


# On disk


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ((1920, 1200), (960, 600)),
        ((3840, 2160), (960, 600)),
        ((1080, 1920), (960, 600)),  # portrait: still sharp once cut
        ((320, 200), (320, 200)),  # never enlarged
        ((64, 64), (64, 40)),
        ((2000, 1), (2, 1)),
    ],
)
def test_thumbnail_size(tmp_path: Path, size, expected) -> None:
    thumbnail = make_image_thumbnail(picture(tmp_path / "a.png", size))

    with Image.open(thumbnail) as image:
        assert (image.format, image.size) == ("JPEG", expected)


def test_thumbnail_keeps_the_centre(tmp_path: Path) -> None:
    image = Image.new("RGB", (3000, 600), "red")
    image.paste("blue", (1000, 0, 2000, 600))
    image.save(tmp_path / "wide.png")

    with Image.open(make_image_thumbnail(tmp_path / "wide.png")) as thumbnail:
        for x in (5, 480, 955):
            red, _, blue = thumbnail.getpixel((x, 300))
            assert blue > 200 and red < 50


@pytest.mark.parametrize("mode", ["RGBA", "P", "L", "CMYK"])
def test_every_image_mode_is_accepted(tmp_path: Path, mode: str) -> None:
    path = tmp_path / ("a.jpg" if mode == "CMYK" else "a.png")
    Image.new(mode, (100, 100)).save(path)

    assert make_image_thumbnail(path).is_file()


def old_thumbnail(path: Path) -> Path:
    """As version 0.1.0 left it."""

    thumbnail = thumbnail_path_for(path)
    thumbnail.parent.mkdir(parents=True, exist_ok=True)
    thumbnail.write_bytes(b"old")
    return thumbnail


def test_the_old_cache_is_left_alone(tmp_path: Path) -> None:
    path = picture(tmp_path / "a.png")
    old = old_thumbnail(path)

    assert make_image_thumbnail(path) != old
    assert old.read_bytes() == b"old"


def test_a_replaced_file_gets_a_new_thumbnail_even_if_it_is_older(tmp_path: Path) -> None:
    path = picture(tmp_path / "a.png")
    make_image_thumbnail(path)
    assert cached_gallery_thumbnail(path) == gallery_thumbnail_path_for(path)

    os.utime(path, (1_000_000, 1_000_000))  # as after copying an old file

    assert cached_gallery_thumbnail(path) is None


def test_failed_write_leaves_no_file(tmp_path: Path) -> None:
    path = picture(tmp_path / "a.png")
    target = gallery_thumbnail_path_for(path)
    target.mkdir(parents=True)  # a directory blocks the file

    with pytest.raises(OSError):
        make_image_thumbnail(path)

    assert [item.name for item in target.parent.iterdir()] == [target.name]


def test_removing_a_wallpaper_removes_both_thumbnails(tmp_path: Path) -> None:
    path = picture(tmp_path / "a.png")
    made = [old_thumbnail(path), make_image_thumbnail(path)]

    remove_thumbnail(path)

    assert not any(item.exists() for item in made)


def test_picture_fills_its_size_and_has_round_corners(qapp) -> None:
    source = QImage(960, 600, QImage.Format.Format_RGB32)
    source.fill(QColor("red"))

    result = rounded_picture(source, QSize(301, 188), 15)

    assert result.size() == QSize(301, 188)
    assert result.pixelColor(0, 0).alpha() == 0
    assert result.pixelColor(300, 187).alpha() == 0
    assert result.pixelColor(150, 0) == QColor("red")
    assert result.pixelColor(300, 94) == QColor("red")


# In memory


def test_loading_happens_in_the_background(tmp_path, make_loader, wait_until) -> None:
    loader = make_loader()
    item = record(picture(tmp_path / "a.png"))

    assert loader.get(item, SIZE, 10) is None
    assert loader.busy
    assert wait_until(lambda: loader.seen == [item.path])

    assert loader.get(item, SIZE, 10).size() == SIZE
    assert not loader.busy


def test_images_are_never_decoded_in_the_interface_thread(
    tmp_path, make_loader, wait_until, monkeypatch
) -> None:
    threads = []
    real = thumbnails.make_image_thumbnail
    monkeypatch.setattr(
        thumbnails,
        "make_image_thumbnail",
        lambda path: threads.append(threading.current_thread()) or real(path),
    )
    loader = make_loader()
    loader.get(record(picture(tmp_path / "a.png")), SIZE, 10)

    assert wait_until(lambda: loader.seen)
    assert threads and threading.main_thread() not in threads


def test_other_size_is_returned_while_the_right_one_loads(
    tmp_path, make_loader, wait_until
) -> None:
    loader = make_loader()
    item = record(picture(tmp_path / "a.png"))
    loader.get(item, SIZE, 10)
    assert wait_until(lambda: len(loader.seen) == 1)

    larger = QSize(320, 200)
    assert loader.get(item, larger, 10).size() == SIZE
    assert wait_until(lambda: len(loader.seen) == 2)
    assert loader.get(item, larger, 10).size() == larger


def test_broken_image_fails_once_and_is_tried_again_after_a_refresh(
    tmp_path, make_loader, wait_until
) -> None:
    path = tmp_path / "a.png"
    path.write_bytes(b"not an image")
    loader = make_loader()
    item = record(path)

    loader.get(item, SIZE, 10)
    assert wait_until(lambda: loader.seen)
    assert loader.failure(item).text == VIDEO_UNAVAILABLE_TEXT
    loader.get(item, SIZE, 10)
    assert not loader.busy

    picture(path)
    loader.refresh()
    loader.get(item, SIZE, 10)
    assert wait_until(lambda: len(loader.seen) == 2)
    assert loader.failure(item) is None


def test_unreadable_cache_file_is_made_again(tmp_path, make_loader, wait_until) -> None:
    path = picture(tmp_path / "a.png")
    thumbnail = make_image_thumbnail(path)
    thumbnail.write_bytes(b"")
    mtime = path.stat().st_mtime_ns
    os.utime(thumbnail, ns=(mtime, mtime))
    loader = make_loader()

    loader.get(record(path), SIZE, 10)

    assert wait_until(lambda: loader.seen)
    assert loader.failure(record(path)) is None


def test_refresh_forgets_only_changed_files(tmp_path, make_loader, wait_until) -> None:
    loader = make_loader()
    items = [record(picture(tmp_path / f"{n}.png"), id_=n) for n in range(2)]
    for item in items:
        loader.get(item, SIZE, 10)
    assert wait_until(lambda: len(loader.seen) == 2)

    os.utime(items[0].path, (1_000_000, 1_000_000))
    loader.refresh()

    assert loader.get(items[0], SIZE, 10) is None
    assert loader.get(items[1], SIZE, 10) is not None


def test_memory_is_limited_to_the_latest_used(tmp_path, make_loader, wait_until) -> None:
    one = SIZE.width() * SIZE.height() * 4
    loader = make_loader(memory_limit=2 * one)
    items = [record(picture(tmp_path / f"{n}.png"), id_=n) for n in range(3)]

    for count, item in enumerate(items[:2], 1):
        loader.get(item, SIZE, 10)
        assert wait_until(lambda: len(loader.seen) == count)

    loader.get(items[0], SIZE, 10)  # used again: item 1 is now the oldest
    loader.get(items[2], SIZE, 10)
    assert wait_until(lambda: len(loader.seen) == 3)

    assert loader.memory_used == 2 * one
    assert loader.get(items[0], SIZE, 10) is not None
    assert loader.get(items[1], SIZE, 10) is None


def test_latest_request_first_and_old_ones_dropped(
    tmp_path, make_loader, wait_until, monkeypatch
) -> None:
    order, gate = [], threading.Event()

    def load(request):
        gate.wait(5)
        order.append(int(request.path.stem))
        return thumbnails._Loaded(
            request.path, request.size, failure=thumbnails.Failure("", "")
        )

    monkeypatch.setattr(thumbnails, "_load", load)
    monkeypatch.setattr(thumbnails, "WORKERS", 1)
    monkeypatch.setattr(thumbnails, "MAX_PENDING", 3)
    loader = make_loader()

    for number in range(6):
        loader.get(record(tmp_path / f"{number}.png", id_=number), SIZE, 10)
    gate.set()

    assert wait_until(lambda: not loader.busy)
    assert order == [0, 5, 4, 3]


def test_stop_ignores_everything_else(tmp_path, make_loader, qapp) -> None:
    loader = make_loader()
    for number in range(20):
        item = record(picture(tmp_path / f"{number}.png"), id_=number)
        loader.get(item, SIZE, 10)

    loader.stop()
    qapp.processEvents()

    assert loader.seen == [] and not loader.busy
    loader.get(item, SIZE, 10)
    assert not loader.busy


# Videos


def test_video_thumbnail(tmp_path, make_loader, wait_until) -> None:
    path = tmp_path / "a.mp4"
    shutil.copy(FIXTURES / "h264.mp4", path)
    loader = make_loader()
    item = record(path, "video")

    def shown() -> bool:
        # As the gallery does: ask again at each change.
        return loader.get(item, SIZE, 10) is not None

    assert wait_until(shown)
    with Image.open(gallery_thumbnail_path_for(path)) as image:
        assert image.size == (115, 72)
    assert cached_gallery_thumbnail(path) is not None

    # Next time, no decoder is needed.
    second = make_loader()
    second.get(item, SIZE, 10)
    assert wait_until(lambda: second.seen)
    assert second._videos is None


def test_video_known_not_to_work_is_not_decoded(
    tmp_path, make_loader, wait_until
) -> None:
    path = tmp_path / "a.mkv"
    shutil.copy(FIXTURES / "av1.mkv", path)
    write_failure_marker(path, "the reason")
    loader = make_loader()
    item = record(path, "video")

    loader.get(item, SIZE, 10)

    assert wait_until(lambda: loader.seen)
    failure = loader.failure(item)
    assert (failure.text, failure.detail) == (VIDEO_UNSUPPORTED_TEXT, "the reason")
    assert loader._videos is None


def test_video_without_picture_fails(tmp_path, make_loader, wait_until) -> None:
    path = tmp_path / "a.mp4"
    shutil.copy(FIXTURES / "audio-only.mp4", path)
    loader = make_loader()
    item = record(path, "video")

    loader.get(item, SIZE, 10)

    assert wait_until(lambda: loader.failure(item) is not None)
    assert loader.failure(item).text == VIDEO_UNSUPPORTED_TEXT
