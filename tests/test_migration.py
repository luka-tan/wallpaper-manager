import hashlib
import re
import shutil
from pathlib import Path

import pytest

from wallpaper_manager.database import LibraryDatabase
from wallpaper_manager.migration import (
    MIGRATION_FLAG,
    main,
    migrate_legacy_folders,
    sync_library,
)
from wallpaper_manager.wallpaper import UnsupportedFileError, classify_file


@pytest.fixture
def library(tmp_path: Path, make_image) -> Path:
    """A fake legacy library mirroring the real one's tricky cases.

    Wallpapers/
        satellites.png          root file, no collection
        Space/
            satellites.png      byte-identical copy of the root file
            nebula.jpg
            moon.png
            deep/comet.webp     nested folder -> still collection "Space"
            newfile             1-byte non-image
            clip.avi            unsupported format
            .directory          hidden file -> ignored
        test/                   empty folder -> empty collection
        .trash/old.png          hidden folder -> ignored
    """

    root = tmp_path / "Wallpapers"
    space = root / "Space"

    make_image(root / "satellites.png", color=(200, 30, 30))
    space.mkdir()
    shutil.copy2(root / "satellites.png", space / "satellites.png")
    make_image(space / "nebula.jpg", color=(10, 200, 10))
    make_image(space / "moon.png", color=(90, 90, 90))
    make_image(space / "deep" / "comet.webp", color=(1, 2, 3))
    (space / "newfile").write_bytes(b"\n")
    (space / "clip.avi").write_bytes(b"RIFF\x00\x00\x00\x00AVI ")
    (space / ".directory").write_text("[Dolphin]\n")
    (root / "test").mkdir()
    make_image(root / ".trash" / "old.png")

    return root


def snapshot_files(root: Path) -> dict[Path, tuple[int, int, str]]:
    """Size, modification time and content hash of every file below root."""

    return {
        path: (
            path.stat().st_size,
            path.stat().st_mtime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def names(paths: list[Path], root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in paths}


# --------------------------------------------------
# classify_file
# --------------------------------------------------


def test_classify_accepts_real_images(library: Path) -> None:
    assert classify_file(library / "Space" / "nebula.jpg") == "image"


@pytest.mark.parametrize(
    ("relative", "reason"),
    [
        ("Space/newfile", "no file extension"),
        ("Space/clip.avi", "unsupported format (.avi)"),
    ],
)
def test_classify_rejects_unsupported(library: Path, relative: str, reason: str) -> None:
    with pytest.raises(UnsupportedFileError, match=re.escape(reason)):
        classify_file(library / relative)


def test_classify_rejects_corrupt_image(tmp_path: Path) -> None:
    fake = tmp_path / "fake.png"
    fake.write_bytes(b"this is not a png")

    with pytest.raises(UnsupportedFileError, match="not a readable image"):
        classify_file(fake)


# --------------------------------------------------
# migrate_legacy_folders
# --------------------------------------------------


def test_migration_creates_collections_and_memberships(
    db: LibraryDatabase,
    library: Path,
) -> None:
    report = migrate_legacy_folders(db, library)

    assert report.collections_created == ["Space", "test"]
    assert names(report.wallpapers_added, library) == {
        "satellites.png",
        "Space/satellites.png",
        "Space/nebula.jpg",
        "Space/moon.png",
        "Space/deep/comet.webp",
    }
    assert names([item.path for item in report.skipped], library) == {
        "Space/newfile",
        "Space/clip.avi",
    }

    collections = {c.name: c for c in db.list_collections()}
    assert set(collections) == {"Space", "test"}
    assert {w.filename for w in db.list_wallpapers(collections["Space"].id)} == {
        "satellites.png",
        "nebula.jpg",
        "moon.png",
        "comet.webp",
    }
    assert db.list_wallpapers(collections["test"].id) == []

    root_file = db.get_wallpaper_by_path(library / "satellites.png")
    assert root_file is not None
    assert db.get_wallpaper_collections(root_file.id) == []


def test_identical_files_stay_separate_entries(
    db: LibraryDatabase,
    library: Path,
) -> None:
    migrate_legacy_folders(db, library)

    paths = {w.path for w in db.list_wallpapers() if w.filename == "satellites.png"}
    assert paths == {
        (library / "satellites.png").resolve(),
        (library / "Space" / "satellites.png").resolve(),
    }


def test_stored_paths_are_absolute_and_normalized(
    db: LibraryDatabase,
    library: Path,
) -> None:
    migrate_legacy_folders(db, library / "Space" / "..")

    for wallpaper in db.list_wallpapers():
        assert wallpaper.path.is_absolute()
        assert wallpaper.path == wallpaper.path.resolve()


def test_migration_never_modifies_files(db: LibraryDatabase, library: Path) -> None:
    before = snapshot_files(library)

    migrate_legacy_folders(db, library)
    sync_library(db, library)

    assert snapshot_files(library) == before


def test_migration_sets_flag(db: LibraryDatabase, library: Path) -> None:
    migrate_legacy_folders(db, library)

    assert db.get_meta(MIGRATION_FLAG) is not None


def test_second_migration_does_nothing(db: LibraryDatabase, library: Path) -> None:
    migrate_legacy_folders(db, library)
    before = (db.list_collections(), db.list_wallpapers())

    report = migrate_legacy_folders(db, library)

    assert report.already_migrated
    assert report.wallpapers_added == []
    assert (db.list_collections(), db.list_wallpapers()) == before


def test_migration_rolls_back_completely_on_error(
    db: LibraryDatabase,
    library: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_add = db.add_to_collection
    calls = 0

    def failing_add(wallpaper_id: int, collection_id: int) -> bool:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated failure halfway through")
        return real_add(wallpaper_id, collection_id)

    monkeypatch.setattr(db, "add_to_collection", failing_add)

    with pytest.raises(RuntimeError, match="simulated"):
        migrate_legacy_folders(db, library)

    assert db.list_collections() == []
    assert db.list_wallpapers() == []
    assert db.get_meta(MIGRATION_FLAG) is None

    # A retry after the failure succeeds.
    monkeypatch.undo()
    assert migrate_legacy_folders(db, library).collections_created == ["Space", "test"]


def test_missing_wallpaper_dir_is_not_marked_as_migrated(
    db: LibraryDatabase,
    tmp_path: Path,
) -> None:
    report = migrate_legacy_folders(db, tmp_path / "unmounted")

    assert report.wallpaper_dir_missing
    assert db.get_meta(MIGRATION_FLAG) is None


def test_migration_reuses_existing_collection_ignoring_case(
    db: LibraryDatabase,
    library: Path,
) -> None:
    existing = db.create_collection("space")

    report = migrate_legacy_folders(db, library)

    assert report.collections_created == ["test"]
    assert len(db.list_wallpapers(existing.id)) == 4


# --------------------------------------------------
# sync_library
# --------------------------------------------------


def test_sync_registers_new_files_without_collection(
    db: LibraryDatabase,
    library: Path,
    make_image,
) -> None:
    migrate_legacy_folders(db, library)
    new_file = make_image(library / "Space" / "new.png")

    report = sync_library(db, library)

    assert report.wallpapers_added == [new_file.resolve()]
    wallpaper = db.get_wallpaper_by_path(new_file)
    assert wallpaper is not None
    assert db.get_wallpaper_collections(wallpaper.id) == []


def test_sync_is_idempotent(db: LibraryDatabase, library: Path) -> None:
    sync_library(db, library)
    count = len(db.list_wallpapers())

    report = sync_library(db, library)

    assert report.wallpapers_added == []
    assert len(db.list_wallpapers()) == count


def test_sync_does_not_restore_removed_membership(
    db: LibraryDatabase,
    library: Path,
) -> None:
    migrate_legacy_folders(db, library)
    space = db.get_collection_by_name("Space")
    moon = db.get_wallpaper_by_path(library / "Space" / "moon.png")
    assert space is not None and moon is not None

    db.remove_from_collection(moon.id, space.id)
    sync_library(db, library)
    migrate_legacy_folders(db, library)

    assert moon not in db.list_wallpapers(space.id)


def test_sync_does_not_recreate_deleted_collection(
    db: LibraryDatabase,
    library: Path,
) -> None:
    migrate_legacy_folders(db, library)
    space = db.get_collection_by_name("Space")
    assert space is not None

    db.delete_collection(space.id)
    sync_library(db, library)
    migrate_legacy_folders(db, library)

    assert db.get_collection_by_name("Space") is None
    assert (library / "Space").is_dir()


def test_sync_reports_but_keeps_missing_files(
    db: LibraryDatabase,
    library: Path,
) -> None:
    migrate_legacy_folders(db, library)
    gone = library / "Space" / "moon.png"
    gone.unlink()

    report = sync_library(db, library)

    assert report.missing == [gone.resolve()]
    assert db.get_wallpaper_by_path(gone) is not None


def test_sync_with_missing_directory_keeps_records(
    db: LibraryDatabase,
    library: Path,
) -> None:
    migrate_legacy_folders(db, library)
    count = len(db.list_wallpapers())

    report = sync_library(db, library.parent / "unmounted")

    assert report.wallpapers_added == []
    assert len(db.list_wallpapers()) == count


# --------------------------------------------------
# Command line and --dry-run
# --------------------------------------------------


def test_dry_run_without_database_creates_nothing(
    library: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database = tmp_path / "data" / "library.db"
    files_before = snapshot_files(library)

    exit_code = main(
        ["--dry-run", "--wallpaper-dir", str(library), "--database", str(database)]
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "DRY RUN" in output
    assert "Wallpapers that would be registered (5)" in output
    assert "Space/newfile" in output
    assert not database.parent.exists()
    assert snapshot_files(library) == files_before


def test_dry_run_leaves_existing_database_untouched(
    library: Path,
    tmp_path: Path,
) -> None:
    database = tmp_path / "library.db"
    with LibraryDatabase(database) as db:
        db.init_schema()
        db.create_collection("Existing")
    before = (database.read_bytes(), database.stat().st_mtime_ns)

    main(["--dry-run", "--wallpaper-dir", str(library), "--database", str(database)])

    assert (database.read_bytes(), database.stat().st_mtime_ns) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Wallpapers", "library.db"]


def test_dry_run_report_matches_real_migration(
    library: Path,
    tmp_path: Path,
) -> None:
    database = tmp_path / "library.db"

    with LibraryDatabase.snapshot(database) as preview:
        predicted = migrate_legacy_folders(preview, library)

    with LibraryDatabase(database) as db:
        db.init_schema()
        actual = migrate_legacy_folders(db, library)

    assert predicted == actual


def test_real_migration_via_command_line(
    library: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database = tmp_path / "library.db"
    args = ["--wallpaper-dir", str(library), "--database", str(database)]

    assert main(args) == 0
    assert "Wallpapers that were registered (5)" in capsys.readouterr().out

    assert main(args) == 0
    assert "already been completed" in capsys.readouterr().out
