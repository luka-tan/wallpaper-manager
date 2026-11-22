import logging
import os
from pathlib import Path

import pytest

from src.database import LibraryDatabase, NotFoundError
from src.migration import sync_library
from src.trash import TrashError, TrashedFile, move_to_trash
from src.wallpaper import (
    DeletionError,
    InconsistentDeletionError,
    delete_wallpaper_permanently,
    generate_thumbnail,
    get_wallpapers,
    import_wallpapers,
    thumbnail_path_for,
)


@pytest.fixture
def library_dir(tmp_path: Path) -> Path:
    path = tmp_path / "Wallpapers"
    path.mkdir()
    return path


# --------------------------------------------------
# get_wallpapers
# --------------------------------------------------


def test_get_wallpapers_hides_missing_files_but_keeps_records(
    db: LibraryDatabase,
    library_dir: Path,
    make_image,
) -> None:
    present = make_image(library_dir / "present.png")
    db.add_wallpaper(present)
    db.add_wallpaper(library_dir / "gone.png")

    assert [w.path for w in get_wallpapers(db)] == [present.resolve()]
    assert len(db.list_wallpapers()) == 2


def test_get_wallpapers_filters_by_collection(
    db: LibraryDatabase,
    library_dir: Path,
    make_image,
) -> None:
    space_file = make_image(library_dir / "a.png")
    other_file = make_image(library_dir / "b.png")
    space_wallpaper, _ = db.add_wallpaper(space_file)
    db.add_wallpaper(other_file)
    space = db.create_collection("Space")
    db.add_to_collection(space_wallpaper.id, space.id)

    assert get_wallpapers(db, space.id) == [space_wallpaper]
    assert len(get_wallpapers(db)) == 2


# --------------------------------------------------
# import_wallpapers
# --------------------------------------------------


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
    make_image,
) -> None:
    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"not an image")
    gif = make_image(tmp_path / "anim.gif", frames=2)

    imported = import_wallpapers(
        db,
        [corrupt, gif, tmp_path / "missing.png"],
        library_dir=library_dir,
    )

    assert imported == []
    assert list(library_dir.iterdir()) == []


# --------------------------------------------------
# delete_wallpaper_permanently
# --------------------------------------------------


@pytest.fixture
def trash_dir(sandbox: Path, tmp_path: Path) -> Path:
    """The sandbox Trash that Qt uses in tests (never the real one)."""

    if os.stat(sandbox).st_dev != os.stat(tmp_path).st_dev:
        pytest.skip("sandbox and tmp_path are on different drives")

    return sandbox / ".local" / "share" / "Trash"


@pytest.fixture
def two_same_named(db: LibraryDatabase, library_dir: Path, make_image):
    """'satellites.png' twice (different folders), each in two collections."""

    space = db.create_collection("Space")
    favorites = db.create_collection("Favorites")
    first, _ = db.add_wallpaper(make_image(library_dir / "satellites.png"))
    second, _ = db.add_wallpaper(
        make_image(library_dir / "Space" / "satellites.png")
    )
    for wallpaper in (first, second):
        db.add_to_collection(wallpaper.id, space.id)
        db.add_to_collection(wallpaper.id, favorites.id)

    return first, second, space, favorites


def make_next_commit_fail(db: LibraryDatabase, wallpaper_id: int) -> None:
    """Cause a genuine COMMIT failure for deleting ``wallpaper_id``.

    A deferred foreign key is only checked at COMMIT: the DELETE succeeds,
    then SQLite refuses to commit ("FOREIGN KEY constraint failed").
    """

    db._conn.execute(
        """
        CREATE TABLE commit_guard (
            wallpaper_id INTEGER
            REFERENCES wallpapers (id) DEFERRABLE INITIALLY DEFERRED
        )
        """
    )
    db._conn.execute("INSERT INTO commit_guard VALUES (?)", (wallpaper_id,))


def checked_trash(trash_dir: Path):
    """The real move_to_trash, refusing to leave the sandbox."""

    def trash(path: Path) -> TrashedFile:
        trashed = move_to_trash(path)
        assert trashed.trashed_path.is_relative_to(trash_dir), "left the sandbox!"
        return trashed

    return trash


def test_delete_moves_file_to_trash_and_removes_record(
    db: LibraryDatabase,
    two_same_named,
    trash_dir: Path,
) -> None:
    first, second, space, favorites = two_same_named
    content = first.path.read_bytes()

    deleted = delete_wallpaper_permanently(db, first.id, trash=checked_trash(trash_dir))

    assert deleted == first
    assert db.get_wallpaper(first.id) is None
    assert db.collection_counts() == {space.id: 1, favorites.id: 1}
    assert not first.path.exists()
    assert (trash_dir / "files" / "satellites.png").read_bytes() == content


def test_delete_leaves_same_named_wallpaper_untouched(
    db: LibraryDatabase,
    two_same_named,
    trash_dir: Path,
) -> None:
    first, second, space, favorites = two_same_named
    content = second.path.read_bytes()

    delete_wallpaper_permanently(db, first.id, trash=checked_trash(trash_dir))

    assert db.get_wallpaper(second.id) == second
    assert second.path.read_bytes() == content
    assert {c.id for c in db.get_wallpaper_collections(second.id)} == {
        space.id,
        favorites.id,
    }


def test_delete_unknown_id(db: LibraryDatabase) -> None:
    with pytest.raises(NotFoundError):
        delete_wallpaper_permanently(db, 9999)


# Scenario 1 ----------------------------------------


def test_trash_failure_changes_nothing(db: LibraryDatabase, two_same_named) -> None:
    first, _, space, favorites = two_same_named
    content = first.path.read_bytes()

    def failing_trash(path: Path) -> TrashedFile:
        raise TrashError(f"Could not move {path} to the Trash: Permission denied")

    with pytest.raises(DeletionError, match="Permission denied"):
        delete_wallpaper_permanently(db, first.id, trash=failing_trash)

    assert db.get_wallpaper(first.id) == first
    assert {c.id for c in db.get_wallpaper_collections(first.id)} == {
        space.id,
        favorites.id,
    }
    assert first.path.read_bytes() == content


# Scenario 2 ----------------------------------------


def test_commit_failure_restores_file(
    db: LibraryDatabase,
    two_same_named,
    trash_dir: Path,
) -> None:
    first, _, space, favorites = two_same_named
    content = first.path.read_bytes()
    make_next_commit_fail(db, first.id)
    real_trash = checked_trash(trash_dir)
    trashed_entries: list[TrashedFile] = []

    def recording_trash(path: Path) -> TrashedFile:
        trashed_entries.append(real_trash(path))
        return trashed_entries[-1]

    with pytest.raises(DeletionError, match="put back") as caught:
        delete_wallpaper_permanently(db, first.id, trash=recording_trash)

    assert not isinstance(caught.value, InconsistentDeletionError)
    assert "FOREIGN KEY" in str(caught.value)
    # SQLite rolled back the record and memberships...
    assert db.get_wallpaper(first.id) == first
    assert len(db.get_wallpaper_collections(first.id)) == 2
    # ...and the file is back, with its own Trash entry fully removed.
    [trashed] = trashed_entries
    assert first.path.read_bytes() == content
    assert not trashed.trashed_path.exists()
    assert not trashed.info_path.exists()


# Scenario 3 ----------------------------------------


def test_commit_failure_with_occupied_path_reports_trash_location(
    db: LibraryDatabase,
    two_same_named,
    trash_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, _, _, _ = two_same_named
    content = first.path.read_bytes()
    make_next_commit_fail(db, first.id)
    real_trash = checked_trash(trash_dir)
    trashed_entries: list[TrashedFile] = []

    def trash_then_occupy(path: Path) -> TrashedFile:
        trashed = real_trash(path)
        trashed_entries.append(trashed)
        path.write_bytes(b"a new file appeared here")
        return trashed

    with caplog.at_level(logging.ERROR, logger="src.wallpaper"):
        with pytest.raises(InconsistentDeletionError) as caught:
            delete_wallpaper_permanently(db, first.id, trash=trash_then_occupy)

    [trashed] = trashed_entries
    error = caught.value
    assert error.original_path == first.path
    assert error.trashed_path == trashed.trashed_path
    assert str(trashed.trashed_path) in str(error)
    # Nothing was overwritten or lost.
    assert first.path.read_bytes() == b"a new file appeared here"
    assert trashed.trashed_path.read_bytes() == content
    assert trashed.info_path.exists()
    # The record was rolled back, and both paths were logged.
    assert db.get_wallpaper(first.id) == first
    assert str(first.path) in caplog.text
    assert str(trashed.trashed_path) in caplog.text


# Other cases ---------------------------------------


def test_delete_with_missing_file_removes_record_only(
    db: LibraryDatabase,
    two_same_named,
) -> None:
    first, _, _, _ = two_same_named
    first.path.unlink()
    calls: list[Path] = []

    delete_wallpaper_permanently(db, first.id, trash=calls.append)

    assert calls == []
    assert db.get_wallpaper(first.id) is None


def test_delete_removes_cached_thumbnail(
    db: LibraryDatabase,
    two_same_named,
    trash_dir: Path,
) -> None:
    first, second, _, _ = two_same_named
    thumbnail = generate_thumbnail(first.path)
    other_thumbnail = generate_thumbnail(second.path)

    delete_wallpaper_permanently(db, first.id, trash=checked_trash(trash_dir))

    assert not thumbnail.exists()
    assert other_thumbnail.exists()


def test_thumbnail_removal_failure_does_not_undo_deletion(
    db: LibraryDatabase,
    two_same_named,
    trash_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, _, _, _ = two_same_named
    # A directory where the thumbnail file should be makes unlink() fail.
    blocker = thumbnail_path_for(first.path)
    blocker.mkdir(parents=True)

    with caplog.at_level(logging.WARNING, logger="src.wallpaper"):
        delete_wallpaper_permanently(db, first.id, trash=checked_trash(trash_dir))

    assert db.get_wallpaper(first.id) is None
    assert not first.path.exists()
    assert "Could not remove the thumbnail" in caplog.text
    blocker.rmdir()


def test_sync_does_not_re_register_deleted_wallpaper(
    db: LibraryDatabase,
    two_same_named,
    library_dir: Path,
    trash_dir: Path,
) -> None:
    first, second, _, _ = two_same_named

    delete_wallpaper_permanently(db, first.id, trash=checked_trash(trash_dir))
    report = sync_library(db, library_dir)

    assert report.wallpapers_added == []
    assert db.get_wallpaper_by_path(first.path) is None
    assert [w.id for w in db.list_wallpapers()] == [second.id]
