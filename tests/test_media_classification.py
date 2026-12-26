"""Phase 4a: GIFs and videos in the library (classification, sync, apply)."""

import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from wallpaper_manager import wallpaper as wallpaper_module
from wallpaper_manager.database import LibraryDatabase
from wallpaper_manager.migration import sync_library
from wallpaper_manager.wallpaper import (
    MissingProgramError,
    UnsupportedFileError,
    apply_wallpaper,
    can_apply,
    classify_file,
    generate_thumbnail,
)

FIXTURES = Path(__file__).parent / "fixtures" / "media"
VIDEOS = ["h264.mp4", "h264.mov", "vp9.mkv", "vp9.webm"]


# --------------------------------------------------
# Static images: unchanged behavior
# --------------------------------------------------


@pytest.mark.parametrize("name", ["a.png", "b.jpg", "c.jpeg", "d.webp", "e.bmp", "F.PNG"])
def test_static_images_are_still_images(tmp_path: Path, make_image, name: str) -> None:
    assert classify_file(make_image(tmp_path / name)) == "image"


# Animated WebP files: see test_webp.py (Phase 4d).


def test_corrupt_static_image_is_still_refused(tmp_path: Path) -> None:
    path = tmp_path / "broken.jpg"
    path.write_bytes(b"\xff\xd8 not really a jpeg")

    with pytest.raises(UnsupportedFileError, match="not a readable image"):
        classify_file(path)


# --------------------------------------------------
# GIF
# --------------------------------------------------


@pytest.mark.parametrize("frames", [1, 3])
def test_every_gif_is_animated(tmp_path: Path, make_image, frames: int) -> None:
    path = make_image(tmp_path / f"{frames}.gif", frames=frames)

    assert classify_file(path) == "animated"


def test_uppercase_gif_extension(tmp_path: Path, make_image) -> None:
    assert classify_file(make_image(tmp_path / "LOOP.GIF", frames=2)) == "animated"


def test_gif_extension_with_other_content_is_refused(tmp_path: Path, make_image) -> None:
    png = make_image(tmp_path / "real.png")
    fake = tmp_path / "fake.gif"
    shutil.copy(png, fake)

    with pytest.raises(UnsupportedFileError, match="the content is PNG, not GIF"):
        classify_file(fake)


def test_corrupt_gif_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "broken.gif"
    path.write_bytes(b"GIF89a\x00")

    with pytest.raises(UnsupportedFileError, match="not a readable image"):
        classify_file(path)


# --------------------------------------------------
# Videos
# --------------------------------------------------


@pytest.mark.parametrize("name", VIDEOS)
def test_videos_are_classified_from_their_container(name: str) -> None:
    assert classify_file(FIXTURES / name) == "video"


def test_video_classification_never_decodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_pillow(*args, **kwargs):
        raise AssertionError("Pillow must not open videos")

    monkeypatch.setattr(wallpaper_module.Image, "open", no_pillow)

    for name in VIDEOS:
        assert classify_file(FIXTURES / name) == "video"


@pytest.mark.parametrize(
    ("name", "data", "reason"),
    [
        ("garbage.mp4", bytes(range(256)) * 8, "not an MP4 or QuickTime file"),
        ("text.webm", b"just some text\n", "not an MP4 or QuickTime file"),
        ("empty.mkv", b"", "the file is empty"),
    ],
)
def test_invalid_videos_are_refused(
    tmp_path: Path, name: str, data: bytes, reason: str
) -> None:
    path = tmp_path / name
    path.write_bytes(data)

    with pytest.raises(UnsupportedFileError, match=f"not a usable video: {reason}"):
        classify_file(path)


def test_mismatched_video_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "clip.webm"
    shutil.copy(FIXTURES / "vp9.mkv", path)

    with pytest.raises(UnsupportedFileError, match="does not match the .webm"):
        classify_file(path)


# --------------------------------------------------
# Startup sync
# --------------------------------------------------


@pytest.fixture
def media_library(tmp_path: Path, make_image) -> Path:
    root = tmp_path / "Wallpapers"
    make_image(root / "Space" / "moon.png")
    make_image(root / "Space" / "loop.gif", frames=4)
    make_image(root / "still.gif")
    for name in VIDEOS:
        shutil.copy(FIXTURES / name, root / name)
    (root / "broken.mp4").write_bytes(b"not a video")
    return root


def test_sync_registers_gifs_and_videos_without_collections(
    db: LibraryDatabase, media_library: Path
) -> None:
    space = db.create_collection("Space")
    moon, _ = db.add_wallpaper(media_library / "Space" / "moon.png")
    db.add_to_collection(moon.id, space.id)

    report = sync_library(db, media_library)

    types = {w.filename: w.type for w in db.list_wallpapers()}
    assert types == {
        "moon.png": "image",
        "loop.gif": "animated",
        "still.gif": "animated",
        "h264.mp4": "video",
        "h264.mov": "video",
        "vp9.mkv": "video",
        "vp9.webm": "video",
    }
    assert [s.path.name for s in report.skipped] == ["broken.mp4"]
    assert "not a usable video" in report.skipped[0].reason

    # New files join no collection; the existing membership is untouched.
    assert [w.filename for w in db.list_wallpapers(space.id)] == ["moon.png"]
    assert all(not w.is_favorite for w in db.list_wallpapers())


def test_second_sync_adds_nothing(db: LibraryDatabase, media_library: Path) -> None:
    sync_library(db, media_library)
    before = db.list_wallpapers()

    report = sync_library(db, media_library)

    assert report.wallpapers_added == []
    assert db.list_wallpapers() == before


def test_sync_leaves_media_files_untouched(
    db: LibraryDatabase, media_library: Path
) -> None:
    def state() -> dict:
        return {
            p: (p.stat().st_mtime_ns, p.read_bytes())
            for p in media_library.rglob("*")
            if p.is_file()
        }

    before = state()
    sync_library(db, media_library)

    assert state() == before


# --------------------------------------------------
# Apply and thumbnails
# --------------------------------------------------


@pytest.fixture
def hyprctl_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "ok", "")

    monkeypatch.setattr(wallpaper_module.subprocess, "run", fake_run)
    return calls


@pytest.mark.parametrize("name", VIDEOS)
def test_video_never_reaches_hyprpaper(tmp_path: Path, hyprctl_calls, name: str) -> None:
    # mpvpaper is "not installed" in tests (conftest): the video is refused
    # with a clear message (see test_video_wallpaper.py for the real path).
    path = shutil.copy(FIXTURES / name, tmp_path / name)

    with pytest.raises(MissingProgramError, match="need mpvpaper"):
        apply_wallpaper(Path(path))

    assert hyprctl_calls == []


def test_gif_never_reaches_hyprpaper(
    tmp_path: Path, make_image, hyprctl_calls
) -> None:
    # awww is "not installed" in tests (conftest): the GIF is refused with a
    # clear message instead of being sent to hyprpaper (see test_awww.py).
    path = make_image(tmp_path / "loop.gif", frames=2)

    with pytest.raises(MissingProgramError, match="need awww"):
        apply_wallpaper(path)

    assert hyprctl_calls == []


def test_apply_still_works_for_static_images(
    tmp_path: Path, make_image, hyprctl_calls
) -> None:
    path = make_image(tmp_path / "moon.png")

    assert apply_wallpaper(path) is True
    assert hyprctl_calls == [
        ["hyprctl", "hyprpaper", "wallpaper", f"eDP-1, {path.resolve()}, cover"]
    ]


def test_can_apply_depends_on_type(db: LibraryDatabase, tmp_path: Path) -> None:
    image, _ = db.add_wallpaper(tmp_path / "a.png", "image")
    gif, _ = db.add_wallpaper(tmp_path / "b.gif", "animated")
    video, _ = db.add_wallpaper(tmp_path / "c.mp4", "video")

    assert can_apply(image)
    assert can_apply(gif)
    assert can_apply(video)


def test_gif_thumbnail_uses_first_frame(tmp_path: Path, make_image) -> None:
    path = make_image(tmp_path / "loop.gif", color=(200, 0, 0), frames=3)

    thumbnail = generate_thumbnail(path)

    with Image.open(thumbnail) as image:
        assert image.format == "JPEG"
        red, green, blue = image.convert("RGB").getpixel((5, 5))
        assert red > 150 and green < 60 and blue < 60


def test_pillow_thumbnail_refuses_videos_without_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = shutil.copy(FIXTURES / "h264.mp4", tmp_path / "clip.mp4")

    def no_pillow(*args, **kwargs):
        raise AssertionError("Pillow must not open videos")

    monkeypatch.setattr(wallpaper_module.Image, "open", no_pillow)

    with pytest.raises(ValueError, match="made by VideoThumbnailer"):
        generate_thumbnail(Path(path))
