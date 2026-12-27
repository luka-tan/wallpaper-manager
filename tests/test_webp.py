"""Phase 4d: animated WebP files (detection, classification, apply, sync)."""

import struct
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from wallpaper_manager import wallpaper as wallpaper_module
from wallpaper_manager.database import LibraryDatabase
from wallpaper_manager.migration import sync_library
from wallpaper_manager.thumbnails import make_image_thumbnail
from wallpaper_manager.wallpaper import (
    MissingProgramError,
    UnsupportedFileError,
    WebPReadError,
    apply_wallpaper,
    classify_file,
    detect_webp_type,
    webp_animation_flag,
)

COLORS = ("red", "green", "blue")


# --------------------------------------------------
# Test files
# --------------------------------------------------


def make_animated_webp(path: Path, frames: int = 3) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    images = [Image.new("RGB", (64, 40), COLORS[i % 3]) for i in range(frames)]
    images[0].save(path, save_all=True, append_images=images[1:], duration=100)
    return path


def make_still_webp(path: Path, **options) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 40), "red").save(path, **options)
    return path


def make_single_frame_animation(path: Path) -> Path:
    """A WebP whose header announces an animation, with only one frame.

    Pillow never writes one (it saves a single frame as a simple WebP), so
    an animated file is rebuilt keeping only its first ANMF chunk.
    """

    data = make_animated_webp(path).read_bytes()
    chunks, position = [], 12

    while position < len(data):
        size = struct.unpack("<I", data[position + 4 : position + 8])[0]
        end = position + 8 + size + (size & 1)
        chunks.append(data[position:end])
        position = end

    kept = [c for c in chunks if c[:4] in (b"VP8X", b"ANIM")]
    kept.append(next(c for c in chunks if c[:4] == b"ANMF"))
    body = b"WEBP" + b"".join(kept)
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)

    return path


def truncate(path: Path, size: int) -> Path:
    path.write_bytes(path.read_bytes()[:size])
    return path


def forbid_pillow(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_pillow(*args, **kwargs):
        raise AssertionError("Pillow must not open this file")

    monkeypatch.setattr(wallpaper_module.Image, "open", no_pillow)


def test_test_files_have_the_expected_headers(tmp_path: Path) -> None:
    animated = make_animated_webp(tmp_path / "a.webp").read_bytes()
    single = make_single_frame_animation(tmp_path / "s.webp").read_bytes()
    still = make_still_webp(tmp_path / "b.webp").read_bytes()

    assert animated[12:16] == b"VP8X" and animated[20] & 0x02
    assert single[12:16] == b"VP8X" and single[20] & 0x02
    assert still[12:16] == b"VP8 "

    with Image.open(tmp_path / "s.webp") as image:
        assert image.n_frames == 1


# --------------------------------------------------
# Header (first 21 bytes only)
# --------------------------------------------------


def test_animation_flag_of_each_kind_of_webp(tmp_path: Path) -> None:
    assert webp_animation_flag(make_animated_webp(tmp_path / "a.webp")) is True
    assert webp_animation_flag(make_single_frame_animation(tmp_path / "s.webp")) is True
    assert webp_animation_flag(make_still_webp(tmp_path / "lossy.webp")) is False
    assert (
        webp_animation_flag(make_still_webp(tmp_path / "lossless.webp", lossless=True))
        is False
    )

    # Extended format (VP8X) because of the alpha channel, but not animated.
    alpha = tmp_path / "alpha.webp"
    Image.new("RGBA", (64, 40), (1, 2, 3, 100)).save(alpha)
    assert alpha.read_bytes()[12:16] == b"VP8X"
    assert webp_animation_flag(alpha) is False


def test_header_check_reads_only_the_first_bytes(tmp_path: Path) -> None:
    path = make_animated_webp(tmp_path / "a.webp")
    # Everything after the flags byte is garbage: the header check succeeds.
    path.write_bytes(path.read_bytes()[:21] + b"\x00" * 100_000)

    assert webp_animation_flag(path) is True


def test_non_webp_content_is_not_a_webp_header(tmp_path: Path, make_image) -> None:
    png = make_image(tmp_path / "x.png")
    other_riff = tmp_path / "sound.webp"
    other_riff.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 24)
    garbage = tmp_path / "garbage.webp"
    garbage.write_bytes(b"not RIFF" * 10)

    assert webp_animation_flag(png) is None
    assert webp_animation_flag(other_riff) is None
    assert webp_animation_flag(garbage) is None


@pytest.mark.parametrize("size", [4, 11, 15, 16, 20])
def test_truncated_header_is_an_error(tmp_path: Path, size: int) -> None:
    path = truncate(make_animated_webp(tmp_path / "a.webp"), size)

    with pytest.raises(WebPReadError, match="truncated"):
        webp_animation_flag(path)


# --------------------------------------------------
# detect_webp_type (used by the sync and by apply)
# --------------------------------------------------


def test_detect_webp_type(tmp_path: Path) -> None:
    assert detect_webp_type(make_animated_webp(tmp_path / "a.webp")) == "animated"
    assert detect_webp_type(make_still_webp(tmp_path / "b.webp")) == "image"
    assert detect_webp_type(make_single_frame_animation(tmp_path / "s.webp")) == "image"


def test_detect_opens_pillow_only_for_announced_animations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    still = make_still_webp(tmp_path / "b.webp")
    animated = make_animated_webp(tmp_path / "a.webp")
    forbid_pillow(monkeypatch)

    assert detect_webp_type(still) == "image"

    # The animated file needs Pillow to count its frames.
    with pytest.raises(WebPReadError):
        detect_webp_type(animated)


def test_detect_reports_unreadable_files(tmp_path: Path) -> None:
    header = truncate(make_animated_webp(tmp_path / "h.webp"), 18)
    body = make_animated_webp(tmp_path / "b.webp")
    truncate(body, body.stat().st_size // 2)

    for path in (header, body, tmp_path / "missing.webp"):
        with pytest.raises(WebPReadError):
            detect_webp_type(path)


# --------------------------------------------------
# classify_file
# --------------------------------------------------


@pytest.mark.parametrize("name", ["anim.webp", "ANIM.WEBP", "Anim.WebP"])
def test_animated_webp_is_animated(tmp_path: Path, name: str) -> None:
    assert classify_file(make_animated_webp(tmp_path / name)) == "animated"


@pytest.mark.parametrize("name", ["still.webp", "STILL.WEBP"])
def test_still_webp_stays_an_image(tmp_path: Path, name: str) -> None:
    assert classify_file(make_still_webp(tmp_path / name)) == "image"
    assert classify_file(make_still_webp(tmp_path / f"l-{name}", lossless=True)) == "image"


def test_single_frame_animation_is_an_image(tmp_path: Path) -> None:
    assert classify_file(make_single_frame_animation(tmp_path / "one.webp")) == "image"


def test_webp_extension_with_png_content_is_unchanged(tmp_path: Path, make_image) -> None:
    # Accepted as a still image before Phase 4d; still the case.
    png = make_image(tmp_path / "x.png")
    disguised = tmp_path / "disguised.webp"
    disguised.write_bytes(png.read_bytes())

    assert classify_file(disguised) == "image"


@pytest.mark.parametrize("size", [4, 15, 18])
def test_truncated_webp_header_is_refused(tmp_path: Path, size: int) -> None:
    path = truncate(make_animated_webp(tmp_path / "a.webp"), size)

    with pytest.raises(UnsupportedFileError, match="truncated WebP header"):
        classify_file(path)


def test_truncated_animated_webp_is_refused(tmp_path: Path) -> None:
    path = make_animated_webp(tmp_path / "a.webp")
    truncate(path, path.stat().st_size // 2)

    with pytest.raises(UnsupportedFileError, match="not a readable image"):
        classify_file(path)


def test_gif_classification_is_unchanged(tmp_path: Path, make_image) -> None:
    assert classify_file(make_image(tmp_path / "one.gif")) == "animated"


# --------------------------------------------------
# Apply
# --------------------------------------------------


@pytest.fixture
def hyprctl_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, "ok", "")

    monkeypatch.setattr(wallpaper_module.subprocess, "run", fake_run)
    return calls


@pytest.mark.parametrize("name", ["anim.webp", "ANIM.WEBP"])
def test_animated_webp_never_reaches_hyprpaper(
    tmp_path: Path, hyprctl_calls, name: str
) -> None:
    # awww is "not installed" in tests (conftest); test_awww.py covers the
    # path where it is.
    path = make_animated_webp(tmp_path / name)

    with pytest.raises(MissingProgramError, match="need awww"):
        apply_wallpaper(path)

    assert hyprctl_calls == []


def test_apply_refuses_unreadable_webp(tmp_path: Path, hyprctl_calls) -> None:
    path = truncate(make_animated_webp(tmp_path / "a.webp"), 18)

    with pytest.raises(ValueError, match="Cannot read this WebP file"):
        apply_wallpaper(path)

    assert hyprctl_calls == []


@pytest.mark.parametrize("maker", [make_still_webp, make_single_frame_animation])
def test_apply_still_works_for_still_webp(
    tmp_path: Path, hyprctl_calls, maker
) -> None:
    path = maker(tmp_path / "still.webp")

    assert apply_wallpaper(path) is True
    assert hyprctl_calls == [
        ["hyprctl", "hyprpaper", "wallpaper", f"eDP-1, {path.resolve()}, cover"]
    ]


# --------------------------------------------------
# Thumbnail (Pillow, first frame; videos only go to media.py)
# --------------------------------------------------


def test_animated_webp_thumbnail_uses_first_frame(tmp_path: Path) -> None:
    thumbnail = make_image_thumbnail(make_animated_webp(tmp_path / "a.webp"))

    with Image.open(thumbnail) as image:
        assert image.format == "JPEG"
        red, green, blue = image.convert("RGB").getpixel((5, 5))
        assert red > 150 and green < 60 and blue < 60


# --------------------------------------------------
# Startup sync: new files and reclassification
# --------------------------------------------------


@pytest.fixture
def webp_library(tmp_path: Path) -> Path:
    library = tmp_path / "Wallpapers"
    make_animated_webp(library / "anim.webp")
    make_still_webp(library / "still.webp")
    return library


def types(db: LibraryDatabase) -> dict[str, str]:
    return {w.filename: w.type for w in db.list_wallpapers()}


def test_sync_registers_webp_by_content(db: LibraryDatabase, webp_library: Path) -> None:
    report = sync_library(db, webp_library)

    assert types(db) == {"anim.webp": "animated", "still.webp": "image"}
    assert report.reclassified == []
    assert report.unreadable == []


def test_sync_reclassifies_old_records_and_keeps_their_data(
    db: LibraryDatabase, webp_library: Path
) -> None:
    # Registered before Phase 4d: every WebP was an "image".
    old, _ = db.add_wallpaper(webp_library / "anim.webp", "image")
    space = db.create_collection("Space")
    db.add_to_collection(old.id, space.id)
    db.set_favorite(old.id, True)

    report = sync_library(db, webp_library)

    updated = db.get_wallpaper(old.id)
    assert updated.type == "animated"
    assert updated.is_favorite is True
    assert [c.id for c in db.get_wallpaper_collections(old.id)] == [space.id]
    assert report.reclassified == [old.path]
    assert [p.name for p in report.wallpapers_added] == ["still.webp"]


def test_sync_reclassifies_animated_back_to_image(
    db: LibraryDatabase, webp_library: Path
) -> None:
    # The file was replaced by a still image with the same name.
    record, _ = db.add_wallpaper(webp_library / "still.webp", "animated")

    report = sync_library(db, webp_library)

    assert db.get_wallpaper(record.id).type == "image"
    assert report.reclassified == [record.path]


def test_sync_reclassifies_uppercase_extension(db: LibraryDatabase, tmp_path: Path) -> None:
    library = tmp_path / "Wallpapers"
    record, _ = db.add_wallpaper(make_animated_webp(library / "LOOP.WEBP"), "image")

    report = sync_library(db, library)

    assert db.get_wallpaper(record.id).type == "animated"
    assert report.reclassified == [record.path]


def test_second_sync_reclassifies_nothing(db: LibraryDatabase, webp_library: Path) -> None:
    db.add_wallpaper(webp_library / "anim.webp", "image")
    sync_library(db, webp_library)
    before = types(db)

    report = sync_library(db, webp_library)

    assert types(db) == before
    assert report.reclassified == []


@pytest.mark.parametrize("damage", ["header", "body"])
def test_unreadable_webp_keeps_its_type_and_the_sync_continues(
    db: LibraryDatabase, webp_library: Path, make_image, damage: str
) -> None:
    broken = make_animated_webp(webp_library / "broken.webp")
    truncate(broken, 18 if damage == "header" else broken.stat().st_size // 2)
    broken_record, _ = db.add_wallpaper(broken, "image")
    # Another old record that must still be corrected in the same sync.
    old, _ = db.add_wallpaper(webp_library / "anim.webp", "image")
    # And a new file that must still be registered.
    make_image(webp_library / "new.png")

    report = sync_library(db, webp_library)

    assert db.get_wallpaper(broken_record.id).type == "image"
    assert [s.path for s in report.unreadable] == [broken_record.path]
    assert db.get_wallpaper(old.id).type == "animated"
    assert report.reclassified == [old.path]
    assert "new.png" in types(db)


def write_garbage(path: Path) -> Path:
    """Arbitrary bytes: not RIFF/WEBP, longer than the 21-byte header."""

    path.write_bytes(b"this is not an image at all" + bytes(range(256)) * 4)
    return path


def disguise_png(path: Path, make_image) -> Path:
    """A valid PNG renamed to .webp."""

    png = make_image(path.with_suffix(".src.png"))
    path.write_bytes(png.read_bytes())
    png.unlink()
    return path


def test_garbage_replacing_an_animated_webp_keeps_its_type(
    db: LibraryDatabase, webp_library: Path
) -> None:
    path = webp_library / "anim.webp"
    record, _ = db.add_wallpaper(path, "animated")
    write_garbage(path)

    report = sync_library(db, webp_library)

    assert db.get_wallpaper(record.id).type == "animated"
    assert [s.path for s in report.unreadable] == [record.path]
    assert report.reclassified == []


def test_apply_refuses_garbage_webp(tmp_path: Path, hyprctl_calls) -> None:
    path = write_garbage(tmp_path / "anim.webp")

    with pytest.raises(ValueError, match="Cannot read this WebP file"):
        apply_wallpaper(path)

    assert hyprctl_calls == []


def test_detect_refuses_garbage(tmp_path: Path) -> None:
    with pytest.raises(WebPReadError):
        detect_webp_type(write_garbage(tmp_path / "x.webp"))


def test_new_garbage_webp_is_still_refused(tmp_path: Path) -> None:
    with pytest.raises(UnsupportedFileError, match="not a readable image"):
        classify_file(write_garbage(tmp_path / "x.webp"))


def test_png_renamed_to_webp_keeps_its_behavior(
    db: LibraryDatabase, tmp_path: Path, make_image, hyprctl_calls
) -> None:
    library = tmp_path / "Wallpapers"
    path = disguise_png(library / "disguised.webp", make_image)

    # Registered as a still image, and stays one at the next sync.
    sync_library(db, library)
    record = db.get_wallpaper_by_path(path)
    assert record.type == "image"

    report = sync_library(db, library)
    assert db.get_wallpaper(record.id).type == "image"
    assert report.reclassified == []
    assert report.unreadable == []

    # Applied like any still image.
    assert apply_wallpaper(path) is True
    assert len(hyprctl_calls) == 1


def test_sync_ignores_missing_webp_files(db: LibraryDatabase, webp_library: Path) -> None:
    gone, _ = db.add_wallpaper(webp_library / "gone.webp", "animated")

    report = sync_library(db, webp_library)

    assert db.get_wallpaper(gone.id).type == "animated"
    assert report.unreadable == []
    assert report.missing == [gone.path]


def test_sync_never_opens_still_webp_with_pillow(
    db: LibraryDatabase, webp_library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sync_library(db, webp_library)  # registers both files (classify_file)
    forbid_pillow(monkeypatch)
    (webp_library / "anim.webp").unlink()  # only the still WebP is checked

    report = sync_library(db, webp_library)

    assert report.reclassified == []
    assert report.unreadable == []


def test_sync_leaves_webp_files_untouched(db: LibraryDatabase, webp_library: Path) -> None:
    db.add_wallpaper(webp_library / "anim.webp", "image")
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in webp_library.iterdir()}

    sync_library(db, webp_library)

    after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in webp_library.iterdir()}
    assert after == before
