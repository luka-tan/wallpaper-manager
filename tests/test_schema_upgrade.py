"""Schema upgrade from version 1 to 2 (favorites), with verified backups."""

import sqlite3
from pathlib import Path

import pytest

from wallpaper_manager import database
from wallpaper_manager.database import (
    SCHEMA_VERSION,
    BackupError,
    LibraryDatabase,
    verify_backup,
)
from wallpaper_manager.migration import main as migration_main


def make_v1_database(path: Path) -> Path:
    """Create a version 1 database with data, exactly as Phase 1/2 did."""

    connection = sqlite3.connect(path, autocommit=True)
    connection.execute("PRAGMA foreign_keys = ON")
    for statement in database._SCHEMA_V1:
        connection.execute(statement)
    connection.execute("PRAGMA user_version = 1")
    connection.executemany(
        "INSERT INTO wallpapers (path, filename, type) VALUES (?, ?, 'image')",
        [("/walls/satellites.png", "satellites.png"),
         ("/walls/Space/satellites.png", "satellites.png"),
         ("/walls/Space/moon.png", "moon.png")],
    )
    connection.execute("INSERT INTO collections (name) VALUES ('Space'), ('test')")
    connection.executemany(
        "INSERT INTO wallpaper_collections (wallpaper_id, collection_id) VALUES (?, ?)",
        [(2, 1), (3, 1), (3, 2)],
    )
    connection.execute(
        "INSERT INTO app_meta VALUES ('legacy_folders_migrated_at', '2026-11-21')"
    )
    connection.close()
    return path


def snapshot_data(db: LibraryDatabase) -> dict:
    return {
        "wallpapers": [(w.id, str(w.path), w.filename) for w in db.list_wallpapers()],
        "collections": [(c.id, c.name) for c in db.list_collections()],
        "memberships": sorted(
            (w.id, c.id)
            for w in db.list_wallpapers()
            for c in db.get_wallpaper_collections(w.id)
        ),
        "flag": db.get_meta("legacy_folders_migrated_at"),
    }


def schema_sql(path: Path) -> list[tuple[str, str]]:
    connection = sqlite3.connect(path)
    rows = connection.execute(
        "SELECT name, sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY name"
    ).fetchall()
    connection.close()
    return [(name, " ".join(sql.split())) for name, sql in rows]


def columns(path: Path, table: str = "wallpapers") -> list[str]:
    connection = sqlite3.connect(path)
    names = [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]
    connection.close()
    return names


@pytest.fixture
def v1_path(tmp_path: Path) -> Path:
    return make_v1_database(tmp_path / "library.db")


# --------------------------------------------------
# Upgrade
# --------------------------------------------------


def test_new_database_is_created_at_current_version_without_backup(
    tmp_path: Path,
) -> None:
    with LibraryDatabase(tmp_path / "library.db") as db:
        db.init_schema()
        assert db.schema_version == SCHEMA_VERSION == 2
        assert db.backup_path is None

    assert "is_favorite" in columns(tmp_path / "library.db")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["library.db"]


def test_upgrade_preserves_all_data(v1_path: Path) -> None:
    with LibraryDatabase(v1_path) as db:
        assert db.schema_version == 1
        db.init_schema()

        assert db.schema_version == 2
        assert snapshot_data(db) == {
            "wallpapers": [
                (3, "/walls/Space/moon.png", "moon.png"),
                (1, "/walls/satellites.png", "satellites.png"),
                (2, "/walls/Space/satellites.png", "satellites.png"),
            ],
            "collections": [(1, "Space"), (2, "test")],
            "memberships": [(2, 1), (3, 1), (3, 2)],
            "flag": "2026-11-21",
        }
        assert not any(w.is_favorite for w in db.list_wallpapers())


def test_upgraded_schema_matches_new_schema(v1_path: Path, tmp_path: Path) -> None:
    with LibraryDatabase(v1_path) as db:
        db.init_schema()
    with LibraryDatabase(tmp_path / "new.db") as db:
        db.init_schema()

    assert schema_sql(v1_path) == schema_sql(tmp_path / "new.db")


def test_second_init_does_nothing(v1_path: Path, tmp_path: Path) -> None:
    with LibraryDatabase(v1_path) as db:
        db.init_schema()
    files = sorted(p.name for p in tmp_path.iterdir())

    with LibraryDatabase(v1_path) as db:
        db.init_schema()
        assert db.backup_path is None

    assert sorted(p.name for p in tmp_path.iterdir()) == files


def test_failed_upgrade_rolls_back_completely(
    v1_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken_step = (*database._UPGRADE_TO_V2, "THIS IS NOT SQL")
    monkeypatch.setitem(database._MIGRATIONS, 1, broken_step)

    with LibraryDatabase(v1_path) as db:
        before = snapshot_data_v1(v1_path)

        with pytest.raises(sqlite3.OperationalError):
            db.init_schema()

        assert db.schema_version == 1

    assert "is_favorite" not in columns(v1_path)
    assert snapshot_data_v1(v1_path) == before


def snapshot_data_v1(path: Path) -> list:
    """Raw rows, readable whatever the schema version."""

    connection = sqlite3.connect(path)
    rows = [
        connection.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
        for table in ("wallpapers", "collections", "wallpaper_collections", "app_meta")
    ]
    connection.close()
    return rows


def test_newer_database_is_refused_without_backup(tmp_path: Path) -> None:
    path = tmp_path / "library.db"
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA user_version = 3")
    connection.close()

    with LibraryDatabase(path) as db:
        with pytest.raises(RuntimeError, match="version 3"):
            db.init_schema()

    assert sorted(p.name for p in tmp_path.iterdir()) == ["library.db"]


# --------------------------------------------------
# Backup
# --------------------------------------------------


def test_upgrade_writes_verified_v1_backup(v1_path: Path) -> None:
    original = snapshot_data_v1(v1_path)

    with LibraryDatabase(v1_path) as db:
        db.init_schema()
        backup = db.backup_path

    assert backup == v1_path.with_name("library.v1-backup.db")
    verify_backup(backup, 1)  # integrity "ok" and schema version 1
    assert "is_favorite" not in columns(backup)
    assert snapshot_data_v1(backup) == original


def test_backup_can_restore_the_old_version(v1_path: Path, tmp_path: Path) -> None:
    with LibraryDatabase(v1_path) as db:
        db.init_schema()
        backup = db.backup_path

    # The backup opens as a normal database and upgrades like the original.
    restored = tmp_path / "restored.db"
    restored.write_bytes(backup.read_bytes())
    with LibraryDatabase(restored) as db:
        db.init_schema()
        assert len(db.list_wallpapers()) == 3


def test_existing_backup_is_never_overwritten(v1_path: Path) -> None:
    existing = v1_path.with_name("library.v1-backup.db")
    existing.write_bytes(b"an older backup")

    with LibraryDatabase(v1_path) as db:
        db.init_schema()
        backup = db.backup_path

    assert existing.read_bytes() == b"an older backup"
    assert backup != existing
    assert backup.name.startswith("library.v1-backup-")
    verify_backup(backup, 1)


def test_failed_backup_verification_cancels_upgrade(
    v1_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def failing_verify(path: Path, expected_version: int) -> None:
        raise BackupError(f"Backup {path} failed the integrity check")

    monkeypatch.setattr(database, "verify_backup", failing_verify)

    with LibraryDatabase(v1_path) as db:
        with pytest.raises(BackupError):
            db.init_schema()
        assert db.schema_version == 1

    assert "is_favorite" not in columns(v1_path)


def test_verify_backup_rejects_wrong_version(v1_path: Path) -> None:
    with pytest.raises(BackupError, match="schema version 1, expected 2"):
        verify_backup(v1_path, 2)


def test_verify_backup_rejects_corrupt_file(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"SQLite format 3\x00" + b"\xff" * 2000)

    with pytest.raises(BackupError):
        verify_backup(corrupt, 1)


# --------------------------------------------------
# Read-only paths never upgrade the real file
# --------------------------------------------------


def test_snapshot_upgrades_in_memory_only(v1_path: Path, tmp_path: Path) -> None:
    before = (v1_path.read_bytes(), v1_path.stat().st_mtime_ns)

    with LibraryDatabase.snapshot(v1_path) as copy:
        assert copy.schema_version == 2
        assert copy.backup_path is None
        copy.set_favorite(1, True)

    assert (v1_path.read_bytes(), v1_path.stat().st_mtime_ns) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["library.db"]


def test_migration_dry_run_leaves_v1_database_untouched(
    v1_path: Path,
    tmp_path: Path,
) -> None:
    before = (v1_path.read_bytes(), v1_path.stat().st_mtime_ns)
    wallpapers = tmp_path / "Wallpapers"
    wallpapers.mkdir()

    migration_main(
        ["--dry-run", "--wallpaper-dir", str(wallpapers), "--database", str(v1_path)]
    )

    assert (v1_path.read_bytes(), v1_path.stat().st_mtime_ns) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Wallpapers", "library.db"]
