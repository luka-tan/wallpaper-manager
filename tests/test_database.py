import sqlite3
from pathlib import Path

import pytest

from wallpaper_manager import config
from wallpaper_manager.database import (
    MAX_COLLECTION_NAME_LENGTH,
    SCHEMA_VERSION,
    CollectionExistsError,
    LibraryDatabase,
    NotFoundError,
    normalize_path,
)


# --------------------------------------------------
# Test isolation
# --------------------------------------------------


def test_default_paths_point_into_the_test_sandbox(sandbox: Path) -> None:
    assert config.DATABASE_PATH.is_relative_to(sandbox)
    assert config.WALLPAPER_DIR.is_relative_to(sandbox)


# --------------------------------------------------
# Schema
# --------------------------------------------------


def test_init_schema_creates_tables_and_sets_version(db: LibraryDatabase) -> None:
    assert db.schema_version == SCHEMA_VERSION

    tables = {
        row[0]
        for row in db._conn.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table'"
        )
    }
    assert {
        "wallpapers",
        "collections",
        "wallpaper_collections",
        "app_meta",
    } <= tables


def test_init_schema_is_idempotent(db: LibraryDatabase) -> None:
    collection = db.create_collection("Space")

    db.init_schema()
    db.init_schema()

    assert db.list_collections() == [collection]


def test_init_schema_refuses_newer_database(tmp_path: Path) -> None:
    with LibraryDatabase(tmp_path / "future.db") as database:
        database._conn.execute("PRAGMA user_version = 99")

        with pytest.raises(RuntimeError, match="version 99"):
            database.init_schema()


def test_database_directory_is_created(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "dir" / "library.db"

    with LibraryDatabase(path) as database:
        database.init_schema()

    assert path.is_file()


def test_foreign_keys_are_enabled(db: LibraryDatabase) -> None:
    assert db._conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_strict_tables_reject_wrong_types(db: LibraryDatabase) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        db._conn.execute(
            "INSERT INTO wallpaper_collections VALUES ('abc', 'def', 'now')"
        )


# --------------------------------------------------
# Transactions
# --------------------------------------------------


def test_transaction_rolls_back_everything_on_error(db: LibraryDatabase) -> None:
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.create_collection("Space")
            db.add_wallpaper("/tmp/a.png")
            raise RuntimeError("boom")

    assert db.list_collections() == []
    assert db.list_wallpapers() == []

    # The connection is usable again afterwards.
    db.create_collection("Space")


def test_nested_transaction_joins_the_outer_one(db: LibraryDatabase) -> None:
    with pytest.raises(RuntimeError):
        with db.transaction():
            with db.transaction():
                db.create_collection("Inner")
            raise RuntimeError("outer fails after inner block finished")

    assert db.list_collections() == []


# --------------------------------------------------
# Wallpapers
# --------------------------------------------------


def test_add_wallpaper_normalizes_path(db: LibraryDatabase, tmp_path: Path) -> None:
    messy = tmp_path / "a" / ".." / "b" / "." / "image.png"

    wallpaper, created = db.add_wallpaper(messy)

    assert created
    assert wallpaper.path == tmp_path / "b" / "image.png"
    assert wallpaper.path.is_absolute()
    assert wallpaper.filename == "image.png"
    assert wallpaper.type == "image"


def test_add_wallpaper_resolves_symlinks(db: LibraryDatabase, tmp_path: Path) -> None:
    real = tmp_path / "real.png"
    real.write_bytes(b"x")
    link = tmp_path / "link.png"
    link.symlink_to(real)

    wallpaper, _ = db.add_wallpaper(link)

    assert wallpaper.path == real


def test_add_wallpaper_twice_returns_existing_record(db: LibraryDatabase) -> None:
    first, created_first = db.add_wallpaper("/tmp/wall.png")
    second, created_second = db.add_wallpaper("/tmp/../tmp/wall.png")

    assert created_first and not created_second
    assert first == second
    assert len(db.list_wallpapers()) == 1


def test_identical_files_at_different_paths_are_separate(
    db: LibraryDatabase,
) -> None:
    db.add_wallpaper("/walls/satellites.png")
    db.add_wallpaper("/walls/Space/satellites.png")

    assert len(db.list_wallpapers()) == 2


def test_add_wallpaper_rejects_unknown_type(db: LibraryDatabase) -> None:
    with pytest.raises(ValueError, match="Unknown wallpaper type"):
        db.add_wallpaper("/tmp/a.png", "hologram")  # type: ignore[arg-type]


def test_get_wallpaper_by_id_and_path(db: LibraryDatabase) -> None:
    wallpaper, _ = db.add_wallpaper("/tmp/a.png")

    assert db.get_wallpaper(wallpaper.id) == wallpaper
    assert db.get_wallpaper_by_path("/tmp/./a.png") == wallpaper
    assert db.get_wallpaper(9999) is None
    assert db.get_wallpaper_by_path("/tmp/missing.png") is None


def test_list_wallpapers_is_sorted_by_filename_ignoring_case(
    db: LibraryDatabase,
) -> None:
    for name in ("b.png", "C.png", "a.png"):
        db.add_wallpaper(f"/tmp/{name}")

    assert [w.filename for w in db.list_wallpapers()] == ["a.png", "b.png", "C.png"]


def test_missing_files_are_listed_and_flagged(
    db: LibraryDatabase,
    tmp_path: Path,
) -> None:
    present = tmp_path / "present.png"
    present.write_bytes(b"x")
    db.add_wallpaper(present)
    db.add_wallpaper(tmp_path / "gone.png")

    by_name = {w.filename: w for w in db.list_wallpapers()}

    assert by_name["present.png"].exists
    assert not by_name["gone.png"].exists


def test_delete_wallpaper_keeps_file_and_removes_memberships(
    db: LibraryDatabase,
    tmp_path: Path,
) -> None:
    file = tmp_path / "wall.png"
    file.write_bytes(b"data")
    wallpaper, _ = db.add_wallpaper(file)
    space = db.create_collection("Space")
    db.add_to_collection(wallpaper.id, space.id)

    assert db.delete_wallpaper(wallpaper.id)
    assert not db.delete_wallpaper(wallpaper.id)

    assert db.list_wallpapers() == []
    assert db.list_wallpapers(space.id) == []
    assert db.list_collections() == [space]
    assert file.read_bytes() == b"data"


# --------------------------------------------------
# Collections
# --------------------------------------------------


def test_create_collection_strips_name(db: LibraryDatabase) -> None:
    collection = db.create_collection("  Space  ")

    assert collection.name == "Space"
    assert db.get_collection(collection.id) == collection


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
def test_create_collection_rejects_empty_name(db: LibraryDatabase, name: str) -> None:
    with pytest.raises(ValueError, match="empty"):
        db.create_collection(name)


def test_collection_name_length_limit(db: LibraryDatabase) -> None:
    longest = "x" * MAX_COLLECTION_NAME_LENGTH

    # Surrounding whitespace is stripped before the length check.
    assert db.create_collection(f"  {longest}  ").name == longest

    with pytest.raises(ValueError, match="100 characters"):
        db.create_collection("y" * (MAX_COLLECTION_NAME_LENGTH + 1))


def test_rename_collection_length_limit(db: LibraryDatabase) -> None:
    space = db.create_collection("Space")

    with pytest.raises(ValueError, match="100 characters"):
        db.rename_collection(space.id, "z" * (MAX_COLLECTION_NAME_LENGTH + 1))

    assert db.get_collection(space.id).name == "Space"


def test_collection_counts(db: LibraryDatabase) -> None:
    a, _ = db.add_wallpaper("/tmp/a.png")
    b, _ = db.add_wallpaper("/tmp/b.png")
    space = db.create_collection("Space")
    nature = db.create_collection("Nature")
    empty = db.create_collection("Empty")
    for wallpaper in (a, b):
        db.add_to_collection(wallpaper.id, space.id)
    db.add_to_collection(a.id, nature.id)

    assert db.collection_counts() == {space.id: 2, nature.id: 1, empty.id: 0}


def test_collection_counts_of_empty_library(db: LibraryDatabase) -> None:
    assert db.collection_counts() == {}


def test_collection_names_are_unique_ignoring_case(db: LibraryDatabase) -> None:
    db.create_collection("Space")

    with pytest.raises(CollectionExistsError):
        db.create_collection("space")


def test_get_collection_by_name_ignores_case(db: LibraryDatabase) -> None:
    space = db.create_collection("Space")

    assert db.get_collection_by_name("SPACE") == space
    assert db.get_collection_by_name("Nature") is None


def test_list_collections_is_sorted_ignoring_case(db: LibraryDatabase) -> None:
    for name in ("space", "Anime", "minimal"):
        db.create_collection(name)

    assert [c.name for c in db.list_collections()] == ["Anime", "minimal", "space"]


def test_rename_collection(db: LibraryDatabase) -> None:
    space = db.create_collection("Space")

    renamed = db.rename_collection(space.id, "Cosmos")

    assert renamed.id == space.id
    assert renamed.name == "Cosmos"


def test_rename_collection_allows_case_change(db: LibraryDatabase) -> None:
    space = db.create_collection("space")

    assert db.rename_collection(space.id, "Space").name == "Space"


def test_rename_collection_rejects_existing_name(db: LibraryDatabase) -> None:
    db.create_collection("Space")
    nature = db.create_collection("Nature")

    with pytest.raises(CollectionExistsError):
        db.rename_collection(nature.id, "SPACE")


def test_rename_missing_collection(db: LibraryDatabase) -> None:
    with pytest.raises(NotFoundError):
        db.rename_collection(9999, "Anything")


def test_delete_collection_keeps_wallpapers(db: LibraryDatabase) -> None:
    wallpaper, _ = db.add_wallpaper("/tmp/a.png")
    space = db.create_collection("Space")
    nature = db.create_collection("Nature")
    db.add_to_collection(wallpaper.id, space.id)
    db.add_to_collection(wallpaper.id, nature.id)

    assert db.delete_collection(space.id)
    assert not db.delete_collection(space.id)

    assert db.list_wallpapers() == [wallpaper]
    assert db.get_wallpaper_collections(wallpaper.id) == [nature]


# --------------------------------------------------
# Membership
# --------------------------------------------------


def test_wallpaper_can_belong_to_several_collections(db: LibraryDatabase) -> None:
    satellites, _ = db.add_wallpaper("/walls/satellites.png")
    other, _ = db.add_wallpaper("/walls/other.png")
    space = db.create_collection("Space")
    favorites = db.create_collection("Favorites")
    minimalist = db.create_collection("Minimalist")

    for collection in (space, favorites, minimalist):
        assert db.add_to_collection(satellites.id, collection.id)
    db.add_to_collection(other.id, space.id)

    assert db.get_wallpaper_collections(satellites.id) == [
        favorites,
        minimalist,
        space,
    ]
    assert db.list_wallpapers(space.id) == [other, satellites]
    assert db.list_wallpapers(favorites.id) == [satellites]
    assert len(db.list_wallpapers()) == 2


def test_add_to_collection_twice_is_harmless(db: LibraryDatabase) -> None:
    wallpaper, _ = db.add_wallpaper("/tmp/a.png")
    space = db.create_collection("Space")

    assert db.add_to_collection(wallpaper.id, space.id)
    assert not db.add_to_collection(wallpaper.id, space.id)
    assert db.list_wallpapers(space.id) == [wallpaper]


def test_add_to_collection_with_unknown_ids(db: LibraryDatabase) -> None:
    wallpaper, _ = db.add_wallpaper("/tmp/a.png")
    space = db.create_collection("Space")

    with pytest.raises(NotFoundError):
        db.add_to_collection(wallpaper.id, 9999)
    with pytest.raises(NotFoundError):
        db.add_to_collection(9999, space.id)


def test_remove_from_collection_only_removes_association(
    db: LibraryDatabase,
    tmp_path: Path,
) -> None:
    file = tmp_path / "wall.png"
    file.write_bytes(b"data")
    wallpaper, _ = db.add_wallpaper(file)
    space = db.create_collection("Space")
    nature = db.create_collection("Nature")
    db.add_to_collection(wallpaper.id, space.id)
    db.add_to_collection(wallpaper.id, nature.id)

    assert db.remove_from_collection(wallpaper.id, space.id)
    assert not db.remove_from_collection(wallpaper.id, space.id)

    assert db.list_wallpapers(space.id) == []
    assert db.list_wallpapers(nature.id) == [wallpaper]
    assert db.list_wallpapers() == [wallpaper]
    assert file.read_bytes() == b"data"


def test_list_wallpapers_of_unknown_collection_is_empty(db: LibraryDatabase) -> None:
    db.add_wallpaper("/tmp/a.png")

    assert db.list_wallpapers(9999) == []


# --------------------------------------------------
# Metadata
# --------------------------------------------------


def test_meta_get_and_set(db: LibraryDatabase) -> None:
    assert db.get_meta("key") is None

    db.set_meta("key", "one")
    db.set_meta("key", "two")

    assert db.get_meta("key") == "two"


# --------------------------------------------------
# Snapshot (used by --dry-run)
# --------------------------------------------------


def test_snapshot_of_missing_file_creates_nothing(tmp_path: Path) -> None:
    path = tmp_path / "does-not-exist" / "library.db"

    with LibraryDatabase.snapshot(path) as copy:
        copy.create_collection("Space")

    assert not path.exists()
    assert not path.parent.exists()


def test_snapshot_copies_data_without_modifying_file(tmp_path: Path) -> None:
    path = tmp_path / "library.db"
    with LibraryDatabase(path) as original:
        original.init_schema()
        original.create_collection("Space")

    before = (path.read_bytes(), path.stat().st_mtime_ns)

    with LibraryDatabase.snapshot(path) as copy:
        assert [c.name for c in copy.list_collections()] == ["Space"]
        copy.create_collection("Nature")
        copy.add_wallpaper("/tmp/a.png")

    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["library.db"]


def test_normalize_path_expands_home(sandbox: Path) -> None:
    assert normalize_path("~/x.png") == sandbox.resolve() / "x.png"


# --------------------------------------------------
# set_wallpaper_collections
# --------------------------------------------------


@pytest.fixture
def three_collections(db: LibraryDatabase):
    wallpaper, _ = db.add_wallpaper("/tmp/a.png")
    return (
        wallpaper,
        db.create_collection("Space"),
        db.create_collection("Nature"),
        db.create_collection("Minimal"),
    )


def member_ids(db: LibraryDatabase, wallpaper_id: int) -> set[int]:
    return {c.id for c in db.get_wallpaper_collections(wallpaper_id)}


def test_set_wallpaper_collections_applies_differences(
    db: LibraryDatabase,
    three_collections,
) -> None:
    wallpaper, space, nature, minimal = three_collections
    db.add_to_collection(wallpaper.id, space.id)
    db.add_to_collection(wallpaper.id, nature.id)

    added, removed = db.set_wallpaper_collections(
        wallpaper.id, [nature.id, minimal.id]
    )

    assert (added, removed) == ({minimal.id}, {space.id})
    assert member_ids(db, wallpaper.id) == {nature.id, minimal.id}


def test_set_wallpaper_collections_to_none(db: LibraryDatabase, three_collections) -> None:
    wallpaper, space, nature, _ = three_collections
    db.add_to_collection(wallpaper.id, space.id)
    db.add_to_collection(wallpaper.id, nature.id)

    db.set_wallpaper_collections(wallpaper.id, [])

    assert member_ids(db, wallpaper.id) == set()
    assert db.get_wallpaper(wallpaper.id) == wallpaper


def test_set_wallpaper_collections_is_idempotent(
    db: LibraryDatabase,
    three_collections,
) -> None:
    wallpaper, space, _, _ = three_collections
    db.set_wallpaper_collections(wallpaper.id, [space.id])

    assert db.set_wallpaper_collections(wallpaper.id, [space.id]) == (set(), set())


def test_set_wallpaper_collections_unknown_id_rolls_back(
    db: LibraryDatabase,
    three_collections,
) -> None:
    wallpaper, space, nature, _ = three_collections
    db.add_to_collection(wallpaper.id, space.id)

    with pytest.raises(NotFoundError):
        db.set_wallpaper_collections(wallpaper.id, [nature.id, 9999])

    assert member_ids(db, wallpaper.id) == {space.id}


def test_set_collections_of_unknown_wallpaper(db: LibraryDatabase, three_collections) -> None:
    _, space, _, _ = three_collections

    with pytest.raises(NotFoundError):
        db.set_wallpaper_collections(9999, [space.id])


# --------------------------------------------------
# move_to_collection
# --------------------------------------------------


def test_move_changes_only_source_and_target(db: LibraryDatabase, three_collections) -> None:
    wallpaper, space, nature, minimal = three_collections
    db.add_to_collection(wallpaper.id, space.id)
    db.add_to_collection(wallpaper.id, minimal.id)

    db.move_to_collection(wallpaper.id, space.id, nature.id)

    assert member_ids(db, wallpaper.id) == {nature.id, minimal.id}


def test_move_into_collection_already_containing_it(
    db: LibraryDatabase,
    three_collections,
) -> None:
    wallpaper, space, nature, _ = three_collections
    db.add_to_collection(wallpaper.id, space.id)
    db.add_to_collection(wallpaper.id, nature.id)

    db.move_to_collection(wallpaper.id, space.id, nature.id)

    assert member_ids(db, wallpaper.id) == {nature.id}


def test_move_to_same_collection_is_rejected(db: LibraryDatabase, three_collections) -> None:
    wallpaper, space, _, _ = three_collections
    db.add_to_collection(wallpaper.id, space.id)

    with pytest.raises(ValueError, match="same"):
        db.move_to_collection(wallpaper.id, space.id, space.id)

    assert member_ids(db, wallpaper.id) == {space.id}


def test_move_when_not_in_source(db: LibraryDatabase, three_collections) -> None:
    wallpaper, space, nature, _ = three_collections

    with pytest.raises(NotFoundError, match="source"):
        db.move_to_collection(wallpaper.id, space.id, nature.id)

    assert member_ids(db, wallpaper.id) == set()


def test_move_to_unknown_target_keeps_source(db: LibraryDatabase, three_collections) -> None:
    wallpaper, space, _, _ = three_collections
    db.add_to_collection(wallpaper.id, space.id)

    with pytest.raises(NotFoundError):
        db.move_to_collection(wallpaper.id, space.id, 9999)

    assert member_ids(db, wallpaper.id) == {space.id}


# --------------------------------------------------
# Favorites
# --------------------------------------------------


def test_wallpapers_start_as_non_favorites(db: LibraryDatabase) -> None:
    wallpaper, _ = db.add_wallpaper("/tmp/a.png")

    assert wallpaper.is_favorite is False


def test_set_favorite_round_trip(db: LibraryDatabase) -> None:
    wallpaper, _ = db.add_wallpaper("/tmp/a.png")

    marked = db.set_favorite(wallpaper.id, True)
    assert marked.is_favorite is True
    assert db.get_wallpaper(wallpaper.id).is_favorite is True

    # Marking twice is harmless.
    assert db.set_favorite(wallpaper.id, True).is_favorite is True

    assert db.set_favorite(wallpaper.id, False).is_favorite is False


def test_set_favorite_unknown_wallpaper(db: LibraryDatabase) -> None:
    with pytest.raises(NotFoundError):
        db.set_favorite(9999, True)


def test_list_favorites_only(db: LibraryDatabase) -> None:
    a, _ = db.add_wallpaper("/tmp/a.png")
    b, _ = db.add_wallpaper("/tmp/b.png")
    db.set_favorite(b.id, True)

    assert [w.id for w in db.list_wallpapers(favorites_only=True)] == [b.id]
    assert len(db.list_wallpapers()) == 2


def test_favorites_filter_combines_with_collection(db: LibraryDatabase) -> None:
    a, _ = db.add_wallpaper("/tmp/a.png")
    b, _ = db.add_wallpaper("/tmp/b.png")
    c, _ = db.add_wallpaper("/tmp/c.png")
    space = db.create_collection("Space")
    for wallpaper in (a, b):
        db.add_to_collection(wallpaper.id, space.id)
    for wallpaper in (b, c):
        db.set_favorite(wallpaper.id, True)

    assert [w.id for w in db.list_wallpapers(space.id, favorites_only=True)] == [b.id]


def test_favorite_is_independent_of_collections(db: LibraryDatabase) -> None:
    wallpaper, _ = db.add_wallpaper("/tmp/a.png")
    space = db.create_collection("Space")
    db.add_to_collection(wallpaper.id, space.id)
    db.set_favorite(wallpaper.id, True)

    db.delete_collection(space.id)

    assert db.get_wallpaper(wallpaper.id).is_favorite is True


def test_set_wallpaper_type_keeps_id_favorite_and_collections(
    db: LibraryDatabase,
) -> None:
    wallpaper, _ = db.add_wallpaper("/tmp/a.webp", "image")
    space = db.create_collection("Space")
    db.add_to_collection(wallpaper.id, space.id)
    db.set_favorite(wallpaper.id, True)

    animated = db.set_wallpaper_type(wallpaper.id, "animated")
    assert animated.id == wallpaper.id
    assert animated.type == "animated"
    assert animated.is_favorite is True
    assert [c.id for c in db.get_wallpaper_collections(wallpaper.id)] == [space.id]

    # Both directions, and setting the same type twice is harmless.
    assert db.set_wallpaper_type(wallpaper.id, "image").type == "image"
    assert db.set_wallpaper_type(wallpaper.id, "image").type == "image"


def test_set_wallpaper_type_unknown_wallpaper(db: LibraryDatabase) -> None:
    with pytest.raises(NotFoundError):
        db.set_wallpaper_type(9999, "animated")


def test_set_wallpaper_type_rejects_unknown_types(db: LibraryDatabase) -> None:
    wallpaper, _ = db.add_wallpaper("/tmp/a.webp", "image")

    with pytest.raises(ValueError, match="Unknown wallpaper type"):
        db.set_wallpaper_type(wallpaper.id, "webp")

    assert db.get_wallpaper(wallpaper.id).type == "image"


def test_is_favorite_column_rejects_other_values(db: LibraryDatabase) -> None:
    wallpaper, _ = db.add_wallpaper("/tmp/a.png")

    with pytest.raises(sqlite3.IntegrityError):
        db._conn.execute(
            "UPDATE wallpapers SET is_favorite = 2 WHERE id = ?", (wallpaper.id,)
        )
