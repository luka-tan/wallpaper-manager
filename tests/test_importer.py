"""Adding wallpaper files to the library (wallpaper_manager/importer.py).

Every test uses a temporary database, library folder and source folder.
"""

import errno
import os
import shutil
from pathlib import Path

import pytest

from wallpaper_manager import importer
from wallpaper_manager.database import LibraryDatabase, NotFoundError
from wallpaper_manager.importer import COPY_BLOCK_SIZE, copy_into, file_sha256, import_files

FIXTURES = Path(__file__).parent / "fixtures" / "media"


@pytest.fixture
def library_dir(tmp_path: Path) -> Path:
    path = tmp_path / "Wallpapers"
    path.mkdir()
    return path


@pytest.fixture
def downloads(tmp_path: Path) -> Path:
    path = tmp_path / "Downloads"
    path.mkdir()
    return path


def import_wallpapers(*args, **kwargs):
    """The wallpapers added (the API these first tests were written for)."""

    return import_files(*args, **kwargs).added


def state(directory: Path) -> dict[Path, tuple[int, bytes]]:
    """Modification time and content of every file below ``directory``."""

    return {
        p: (p.stat().st_mtime_ns, p.read_bytes())
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    }


def library_files(library_dir: Path) -> list[str]:
    return sorted(str(p.relative_to(library_dir)) for p in library_dir.rglob("*") if p.is_file())


def test_import_copies_external_file_and_registers_it(
    db: LibraryDatabase,
    library_dir: Path,
    tmp_path: Path,
    make_image,
) -> None:
    source = make_image(tmp_path / "downloads" / "new.png")
    original = source.read_bytes()

    imported = import_wallpapers(db, [source], library_dir=library_dir)

    assert [w.path for w in imported] == [(library_dir / "new.png").resolve()]
    assert (library_dir / "new.png").read_bytes() == original
    assert source.read_bytes() == original
    assert db.get_wallpaper_by_path(library_dir / "new.png") is not None


def test_import_never_overwrites_existing_file(
    db: LibraryDatabase,
    library_dir: Path,
    tmp_path: Path,
    make_image,
) -> None:
    existing = make_image(library_dir / "wall.png", color=(1, 1, 1))
    existing_bytes = existing.read_bytes()
    source = make_image(tmp_path / "other" / "wall.png", color=(250, 0, 0))

    imported = import_wallpapers(db, [source], library_dir=library_dir)

    assert imported[0].path == (library_dir / "wall_1.png").resolve()
    assert existing.read_bytes() == existing_bytes


def test_import_registers_files_already_in_library_in_place(
    db: LibraryDatabase,
    library_dir: Path,
    make_image,
) -> None:
    inside = make_image(library_dir / "Space" / "moon.png")

    imported = import_wallpapers(db, [inside], library_dir=library_dir)

    assert imported[0].path == inside.resolve()
    assert sorted(p.name for p in library_dir.rglob("*.png")) == ["moon.png"]


def test_import_into_collection(
    db: LibraryDatabase,
    library_dir: Path,
    tmp_path: Path,
    make_image,
) -> None:
    space = db.create_collection("Space")
    source = make_image(tmp_path / "new.png")

    imported = import_wallpapers(db, [source], space.id, library_dir=library_dir)

    assert db.list_wallpapers(space.id) == imported


def test_import_into_unknown_collection_copies_nothing(
    db: LibraryDatabase,
    library_dir: Path,
    tmp_path: Path,
    make_image,
) -> None:
    source = make_image(tmp_path / "new.png")

    with pytest.raises(NotFoundError):
        import_wallpapers(db, [source], 9999, library_dir=library_dir)

    assert list(library_dir.iterdir()) == []
    assert db.list_wallpapers() == []


def test_import_skips_unsupported_and_missing_files(
    db: LibraryDatabase,
    library_dir: Path,
    tmp_path: Path,
) -> None:
    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"not an image")
    fake_video = tmp_path / "clip.mp4"
    fake_video.write_bytes(b"not a video")

    imported = import_wallpapers(
        db,
        [corrupt, fake_video, tmp_path / "missing.png"],
        library_dir=library_dir,
    )

    assert imported == []
    assert list(library_dir.iterdir()) == []



# --------------------------------------------------
# Each kind of wallpaper
# --------------------------------------------------


def test_import_still_image(db: LibraryDatabase, library_dir, downloads, make_image) -> None:
    source = make_image(downloads / "nebula.jpg")

    report = import_files(db, [source], library_dir=library_dir)

    (wallpaper,) = report.added
    assert (wallpaper.filename, wallpaper.type) == ("nebula.jpg", "image")
    assert wallpaper.path == (library_dir / "nebula.jpg").resolve()
    assert not report.has_problems


def test_import_gif(db: LibraryDatabase, library_dir, downloads, make_image) -> None:
    source = make_image(downloads / "loop.gif", frames=3)

    (wallpaper,) = import_files(db, [source], library_dir=library_dir).added

    assert wallpaper.type == "animated"
    assert (library_dir / "loop.gif").read_bytes() == source.read_bytes()


@pytest.mark.parametrize("name", ["h264.mp4", "h264.mov", "vp9.mkv", "vp9.webm"])
def test_import_video(db: LibraryDatabase, library_dir, downloads, name: str) -> None:
    source = shutil.copy(FIXTURES / name, downloads / name)

    (wallpaper,) = import_files(db, [Path(source)], library_dir=library_dir).added

    assert wallpaper.type == "video"
    assert wallpaper.path == (library_dir / name).resolve()


def test_import_several_files_at_once(
    db: LibraryDatabase, library_dir, downloads, make_image
) -> None:
    files = [
        make_image(downloads / "a.png", color=(1, 2, 3)),
        make_image(downloads / "b.gif", frames=2),
        Path(shutil.copy(FIXTURES / "vp9.webm", downloads / "c.webm")),
    ]

    report = import_files(db, files, library_dir=library_dir)

    assert [(w.filename, w.type) for w in report.added] == [
        ("a.png", "image"), ("b.gif", "animated"), ("c.webm", "video"),
    ]
    assert library_files(library_dir) == ["a.png", "b.gif", "c.webm"]
    assert len(db.list_wallpapers()) == 3


def test_import_adds_no_favorite_and_no_collection_by_default(
    db: LibraryDatabase, library_dir, downloads, make_image
) -> None:
    space = db.create_collection("Space")

    (wallpaper,) = import_wallpapers(db, [make_image(downloads / "a.png")], library_dir=library_dir)

    assert not wallpaper.is_favorite
    assert db.get_wallpaper_collections(wallpaper.id) == []
    assert db.list_wallpapers(space.id) == []


# --------------------------------------------------
# Duplicates
# --------------------------------------------------


def test_same_content_under_another_name_is_a_duplicate(
    db: LibraryDatabase, library_dir, downloads, make_image
) -> None:
    (first,) = import_wallpapers(db, [make_image(downloads / "a.png")], library_dir=library_dir)
    copy = shutil.copy(downloads / "a.png", downloads / "renamed.png")

    report = import_files(db, [Path(copy)], library_dir=library_dir)

    assert report.added == []
    assert report.duplicates == [(Path(copy).resolve(), first)]
    assert library_files(library_dir) == ["a.png"]


def test_importing_the_same_file_twice(
    db: LibraryDatabase, library_dir, downloads, make_image
) -> None:
    source = make_image(downloads / "a.png")
    import_files(db, [source], library_dir=library_dir)

    report = import_files(db, [source], library_dir=library_dir)

    assert report.added == [] and len(report.duplicates) == 1
    assert library_files(library_dir) == ["a.png"]


def test_registered_path_is_a_duplicate(
    db: LibraryDatabase, library_dir, make_image
) -> None:
    inside = make_image(library_dir / "moon.png")
    existing, _ = db.add_wallpaper(inside)

    report = import_files(db, [inside], library_dir=library_dir)

    assert report.duplicates == [(inside.resolve(), existing)]
    assert len(db.list_wallpapers()) == 1


def test_duplicates_within_one_selection(
    db: LibraryDatabase, library_dir, downloads, make_image
) -> None:
    source = make_image(downloads / "a.png")
    twin = Path(shutil.copy(source, downloads / "twin.png"))

    report = import_files(db, [source, source, twin], library_dir=library_dir)

    assert [w.filename for w in report.added] == ["a.png"]
    assert [p.name for p, _ in report.duplicates] == ["a.png", "twin.png"]
    assert library_files(library_dir) == ["a.png"]


def test_same_name_different_content_is_not_a_duplicate(
    db: LibraryDatabase, library_dir, downloads, make_image
) -> None:
    import_files(db, [make_image(downloads / "one" / "a.png", color=(1, 1, 1))], library_dir=library_dir)

    report = import_files(
        db, [make_image(downloads / "two" / "a.png", color=(200, 1, 1))], library_dir=library_dir
    )

    assert [w.filename for w in report.added] == ["a_1.png"]
    assert report.duplicates == []


def test_existing_duplicates_in_the_library_are_left_alone(
    db: LibraryDatabase, library_dir, downloads, make_image
) -> None:
    # Like the real library: two byte-identical files, both registered.
    first = make_image(library_dir / "satellites.png")
    second = Path(shutil.copy2(first, library_dir / "Space-satellites.png"))
    db.add_wallpaper(first)
    db.add_wallpaper(second)
    before = state(library_dir)

    report = import_files(db, [Path(shutil.copy(first, downloads / "s.png"))], library_dir=library_dir)

    assert len(report.duplicates) == 1
    assert len(db.list_wallpapers()) == 2
    assert state(library_dir) == before


def test_hash_is_only_computed_when_sizes_match(
    db: LibraryDatabase, library_dir, downloads, make_image, monkeypatch
) -> None:
    import_files(db, [make_image(downloads / "a.png")], library_dir=library_dir)
    hashed = []
    real = importer.file_sha256
    monkeypatch.setattr(importer, "file_sha256", lambda p: hashed.append(p.name) or real(p))
    different_size = downloads / "clip.webm"
    shutil.copy(FIXTURES / "vp9.webm", different_size)

    import_files(db, [different_size], library_dir=library_dir)

    assert hashed == []


def test_missing_library_file_is_ignored_for_duplicates(
    db: LibraryDatabase, library_dir, downloads, make_image
) -> None:
    gone = make_image(library_dir / "gone.png")
    db.add_wallpaper(gone)
    copy = Path(shutil.copy(gone, downloads / "back.png"))
    gone.unlink()

    report = import_files(db, [copy], library_dir=library_dir)

    assert [w.filename for w in report.added] == ["back.png"]


# --------------------------------------------------
# Invalid files
# --------------------------------------------------


def test_invalid_files_are_reported_with_a_reason(
    db: LibraryDatabase, library_dir, downloads, make_image
) -> None:
    corrupt = downloads / "broken.png"
    corrupt.write_bytes(b"not an image")
    text = downloads / "notes.txt"
    text.write_text("hello")
    wrong_container = Path(shutil.copy(FIXTURES / "vp9.mkv", downloads / "clip.webm"))
    no_extension = downloads / "README"
    no_extension.write_text("x")
    folder = downloads / "folder.png"
    folder.mkdir()
    good = make_image(downloads / "good.png")

    report = import_files(
        db,
        [corrupt, text, wrong_container, no_extension, downloads / "missing.png", folder, good],
        library_dir=library_dir,
    )

    assert [w.filename for w in report.added] == ["good.png"]
    reasons = {path.name: reason for path, reason in report.failed}
    assert reasons["broken.png"].startswith("not a readable image")
    assert reasons["notes.txt"] == "unsupported format (.txt)"
    assert "does not match the .webm" in reasons["clip.webm"]
    assert reasons["README"] == "no file extension"
    assert reasons["missing.png"] == "file not found"
    assert reasons["folder.png"] == "not a regular file"
    assert library_files(library_dir) == ["good.png"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read anything")
def test_unreadable_file_is_reported(
    db: LibraryDatabase, library_dir, downloads, make_image
) -> None:
    locked = make_image(downloads / "locked.png")
    locked.chmod(0)
    try:
        report = import_files(db, [locked], library_dir=library_dir)
    finally:
        locked.chmod(0o644)

    ((path, reason),) = report.failed
    assert path == locked.resolve()
    assert reason.startswith("cannot be read")
    assert library_files(library_dir) == []


# --------------------------------------------------
# Originals, copies and failures
# --------------------------------------------------


def test_originals_are_never_modified_or_moved(
    db: LibraryDatabase, library_dir, downloads, make_image
) -> None:
    make_image(downloads / "a.png")
    make_image(downloads / "b.gif", frames=2)
    shutil.copy(FIXTURES / "h264.mp4", downloads / "c.mp4")
    before = state(downloads)

    import_files(db, sorted(downloads.iterdir()), library_dir=library_dir)

    assert state(downloads) == before


def test_copy_keeps_the_modification_time(library_dir, downloads, make_image) -> None:
    source = make_image(downloads / "a.png")
    os.utime(source, (1_000_000_000, 1_000_000_000))

    copied = copy_into(source, library_dir)

    assert copied.stat().st_mtime == 1_000_000_000


def test_copy_is_made_in_blocks(library_dir, downloads, monkeypatch) -> None:
    source = downloads / "big.mp4"
    source.write_bytes(os.urandom(3 * COPY_BLOCK_SIZE + 10))
    sizes = []
    real = shutil.copyfileobj
    monkeypatch.setattr(
        importer.shutil, "copyfileobj",
        lambda src, dst, length=0: sizes.append(length) or real(src, dst, length),
    )

    copied = copy_into(source, library_dir)

    assert sizes == [COPY_BLOCK_SIZE]
    assert copied.read_bytes() == source.read_bytes()


def test_sha256_reads_in_blocks(downloads) -> None:
    import hashlib

    data = os.urandom(5 * 1024 * 1024)
    path = downloads / "data.bin"
    path.write_bytes(data)

    assert file_sha256(path) == hashlib.sha256(data).hexdigest()


def test_failed_copy_leaves_nothing_behind(
    db: LibraryDatabase, library_dir, downloads, make_image, monkeypatch
) -> None:
    def disk_full(src, dst, length=0):
        dst.write(b"partial")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(importer.shutil, "copyfileobj", disk_full)
    source = make_image(downloads / "a.png")

    report = import_files(db, [source], library_dir=library_dir)

    assert report.failed == [(source.resolve(), "could not be copied (No space left on device)")]
    assert list(library_dir.iterdir()) == []  # no partial or hidden file
    assert db.list_wallpapers() == []


def test_database_failure_removes_only_our_copy(
    db: LibraryDatabase, library_dir, downloads, make_image, monkeypatch
) -> None:
    existing = make_image(library_dir / "kept.png", color=(9, 9, 9))
    source = make_image(downloads / "a.png")

    def broken(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(db, "add_wallpaper", broken)

    report = import_files(db, [source], library_dir=library_dir)

    ((path, reason),) = report.failed
    assert "could not be added to the library (database is locked)" == reason
    assert library_files(library_dir) == ["kept.png"]
    assert existing.exists() and source.exists()


def test_database_failure_keeps_a_file_registered_in_place(
    db: LibraryDatabase, library_dir, make_image, monkeypatch
) -> None:
    inside = make_image(library_dir / "moon.png")
    monkeypatch.setattr(db, "add_wallpaper", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))

    report = import_files(db, [inside], library_dir=library_dir)

    assert len(report.failed) == 1
    assert inside.exists()  # never delete a file we did not create


def test_failed_collection_membership_rolls_back_the_record(
    db: LibraryDatabase, library_dir, downloads, make_image, monkeypatch
) -> None:
    space = db.create_collection("Space")

    def broken(*args):
        raise RuntimeError("constraint failed")

    monkeypatch.setattr(db, "add_to_collection", broken)

    report = import_files(db, [make_image(downloads / "a.png")], space.id, library_dir=library_dir)

    assert len(report.failed) == 1
    assert db.list_wallpapers() == []
    assert library_files(library_dir) == []


def test_temporary_file_names_never_clash(library_dir, downloads, make_image) -> None:
    leftover = library_dir / ".a.png.part"
    leftover.write_bytes(b"someone else's file")
    source = make_image(downloads / "a.png")

    copied = copy_into(source, library_dir)

    assert copied == library_dir / "a.png"
    assert leftover.read_bytes() == b"someone else's file"



def test_registered_path_is_recognised_without_hashing(
    db: LibraryDatabase, library_dir, make_image, monkeypatch
) -> None:
    inside = make_image(library_dir / "moon.png")
    db.add_wallpaper(inside)
    hashed = []
    monkeypatch.setattr(importer, "file_sha256", lambda p: hashed.append(p) or "x")

    report = import_files(db, [inside], library_dir=library_dir)

    assert len(report.duplicates) == 1
    assert hashed == []  # the cheap path check came first
