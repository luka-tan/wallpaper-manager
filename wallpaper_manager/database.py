"""SQLite storage for the wallpaper library.

The database stores *references* to wallpaper files (their paths) and the
collections they belong to. Nothing in this module ever creates, moves or
deletes a file on disk.

Transactions
------------
The connection runs in SQLite's native autocommit mode: every single
statement is atomic on its own. Operations made of several statements must
be wrapped in ``with db.transaction():`` so they succeed or fail as a whole.
"""

import logging
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Self, get_args

logger = logging.getLogger(__name__)

WallpaperType = Literal["image", "animated", "video"]
WALLPAPER_TYPES: tuple[str, ...] = get_args(WallpaperType)

SCHEMA_VERSION = 2

# Statements are executed one by one inside a transaction. executescript()
# is deliberately avoided: it can commit on its own, breaking atomicity.
_SCHEMA_V1 = (
    """
    CREATE TABLE wallpapers (
        id         INTEGER PRIMARY KEY,
        path       TEXT    NOT NULL UNIQUE,
        filename   TEXT    NOT NULL,
        type       TEXT    NOT NULL
                   CHECK (type IN ('image', 'animated', 'video')),
        created_at TEXT    NOT NULL
                   DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    ) STRICT
    """,
    """
    CREATE TABLE collections (
        id         INTEGER PRIMARY KEY,
        name       TEXT    NOT NULL UNIQUE COLLATE NOCASE,
        created_at TEXT    NOT NULL
                   DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    ) STRICT
    """,
    """
    CREATE TABLE wallpaper_collections (
        wallpaper_id  INTEGER NOT NULL
                      REFERENCES wallpapers (id) ON DELETE CASCADE,
        collection_id INTEGER NOT NULL
                      REFERENCES collections (id) ON DELETE CASCADE,
        added_at      TEXT    NOT NULL
                      DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        PRIMARY KEY (wallpaper_id, collection_id)
    ) STRICT, WITHOUT ROWID
    """,
    # The primary key already serves lookups by wallpaper_id; this index
    # serves "all wallpapers in collection X".
    """
    CREATE INDEX idx_wallpaper_collections_collection
        ON wallpaper_collections (collection_id)
    """,
    """
    CREATE TABLE app_meta (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    ) STRICT
    """,
)

# Version 2: favorites. Existing wallpapers start as non-favorites.
_UPGRADE_TO_V2 = (
    """
    ALTER TABLE wallpapers
        ADD COLUMN is_favorite INTEGER NOT NULL DEFAULT 0
        CHECK (is_favorite IN (0, 1))
    """,
)

# _MIGRATIONS[n] brings a database from version n to n + 1. A new database
# runs every step, so new and upgraded databases always have the same schema.
# Steps are append-only: never edit one that has shipped.
_MIGRATIONS: dict[int, tuple[str, ...]] = {
    0: _SCHEMA_V1,
    1: _UPGRADE_TO_V2,
}

MAX_COLLECTION_NAME_LENGTH = 100

_WALLPAPER_COLUMNS = (
    "w.id, w.path, w.filename, w.type, w.created_at, w.is_favorite"
)
_COLLECTION_COLUMNS = "c.id, c.name, c.created_at"


class CollectionExistsError(ValueError):
    """A collection with the same name (ignoring case) already exists."""


class NotFoundError(LookupError):
    """The requested wallpaper or collection does not exist."""


class BackupError(RuntimeError):
    """The pre-upgrade backup could not be created or failed verification."""


@dataclass(frozen=True, slots=True)
class Wallpaper:
    id: int
    path: Path
    filename: str
    type: str
    created_at: str
    is_favorite: bool = False

    @property
    def exists(self) -> bool:
        """Whether the file is still on disk (records can become stale)."""

        return self.path.is_file()


@dataclass(frozen=True, slots=True)
class Collection:
    id: int
    name: str
    created_at: str


def normalize_path(path: Path | str) -> Path:
    """Return the absolute, normalized form used to identify a wallpaper.

    Expands ``~``, makes the path absolute and resolves ``..`` and symlinks.
    The file does not need to exist.
    """

    return Path(path).expanduser().resolve(strict=False)


def _validate_collection_name(name: str) -> str:
    name = name.strip()

    if not name:
        raise ValueError("Collection name cannot be empty.")

    # Enforced here rather than in the schema, so existing databases need no
    # migration.
    if len(name) > MAX_COLLECTION_NAME_LENGTH:
        raise ValueError(
            f"Collection name cannot be longer than "
            f"{MAX_COLLECTION_NAME_LENGTH} characters."
        )

    return name


def _to_wallpaper(row: sqlite3.Row) -> Wallpaper:
    return Wallpaper(
        id=row["id"],
        path=Path(row["path"]),
        filename=row["filename"],
        type=row["type"],
        created_at=row["created_at"],
        is_favorite=bool(row["is_favorite"]),
    )


def _unique_backup_path(database_path: Path, version: int) -> Path:
    """Claim a backup file name that does not exist yet.

    The file is created exclusively ("x" mode), so an existing backup can
    never be overwritten, even by a concurrent run.
    """

    stem = database_path.stem
    candidates = [database_path.with_name(f"{stem}.v{version}-backup.db")]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidates += [
        database_path.with_name(f"{stem}.v{version}-backup-{stamp}-{n}.db")
        for n in range(1, 100)
    ]

    for candidate in candidates:
        try:
            candidate.open("x").close()
        except FileExistsError:
            continue
        return candidate

    raise BackupError(f"Could not find a free backup name next to {database_path}")


def verify_backup(path: Path, expected_version: int) -> None:
    """Check a backup's integrity and schema version, or raise BackupError."""

    try:
        connection = sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True
        )
        try:
            integrity = connection.execute("PRAGMA integrity_check").fetchall()
            version = connection.execute("PRAGMA user_version").fetchone()[0]
        finally:
            connection.close()
    except sqlite3.Error as error:
        raise BackupError(f"Backup {path} is unreadable: {error}") from error

    if integrity != [("ok",)]:
        raise BackupError(f"Backup {path} failed the integrity check: {integrity}")

    if version != expected_version:
        raise BackupError(
            f"Backup {path} has schema version {version}, "
            f"expected {expected_version}."
        )


def _to_collection(row: sqlite3.Row) -> Collection:
    return Collection(
        id=row["id"],
        name=row["name"],
        created_at=row["created_at"],
    )


class LibraryDatabase:
    """A connection to the wallpaper library database.

    Usage::

        with LibraryDatabase(DATABASE_PATH) as db:
            db.init_schema()
            ...
    """

    def __init__(self, path: Path | str) -> None:
        # None for an in-memory database (nothing to back up).
        self._path: Path | None = None
        # Set by init_schema() when it backed up the database before an upgrade.
        self.backup_path: Path | None = None

        if str(path) != ":memory:":
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            self._path = path

        self._conn = sqlite3.connect(path, autocommit=True)
        self._conn.row_factory = sqlite3.Row

        # Foreign keys are OFF by default in SQLite and must be enabled on
        # every connection, outside of any transaction.
        self._conn.execute("PRAGMA foreign_keys = ON")

    @classmethod
    def snapshot(cls, path: Path | str) -> Self:
        """Return an in-memory copy of the database stored at ``path``.

        The file is opened read-only and never modified; if it does not
        exist, nothing is created and an empty library is returned. Changes
        made to the copy are discarded when it is closed. This is what makes
        ``--dry-run`` genuinely read-only.
        """

        copy = cls(":memory:")
        path = Path(path)

        if path.is_file():
            source = sqlite3.connect(
                f"{path.resolve().as_uri()}?mode=ro",
                uri=True,
                autocommit=True,
            )
            try:
                source.backup(copy._conn)
            finally:
                source.close()

        copy.init_schema()
        return copy

    # --------------------------------------------------
    # Lifecycle
    # --------------------------------------------------

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Run the enclosed statements atomically.

        Commits if the block succeeds and rolls back everything if it raises.
        A nested ``transaction()`` joins the outer one, so only the outermost
        block commits.
        """

        if self._conn.in_transaction:
            yield
            return

        # IMMEDIATE takes the write lock up front instead of on first write.
        self._conn.execute("BEGIN IMMEDIATE")

        try:
            yield
            self._conn.execute("COMMIT")
        except BaseException:
            if self._conn.in_transaction:
                self._conn.execute("ROLLBACK")
            raise

    # --------------------------------------------------
    # Schema
    # --------------------------------------------------

    @property
    def schema_version(self) -> int:
        return self._conn.execute("PRAGMA user_version").fetchone()[0]

    def init_schema(self) -> None:
        """Create or upgrade the schema. Safe to call on every startup.

        Before upgrading an existing database file, a verified backup is
        written next to it (see ``backup_path``). All upgrade steps then run
        in one transaction: if any step fails, the database stays at its old
        version with all its data.
        """

        version = self.schema_version

        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"The library database uses schema version {version}, but "
                f"this version of Wallpaper Manager only supports up to "
                f"version {SCHEMA_VERSION}."
            )

        if version == SCHEMA_VERSION:
            return

        # A new database (version 0) has nothing worth backing up.
        if version > 0 and self._path is not None:
            self.backup_path = self._backup(version)

        with self.transaction():
            for step in range(version, SCHEMA_VERSION):
                for statement in _MIGRATIONS[step]:
                    self._conn.execute(statement)

            # PRAGMA values cannot be bound as parameters; SCHEMA_VERSION is
            # an integer constant, so formatting it in is safe.
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION:d}")

        if version > 0:
            logger.info(
                "Upgraded the library database from version %d to %d.",
                version,
                SCHEMA_VERSION,
            )

    def _backup(self, version: int) -> Path:
        """Copy the database to a new file and verify the copy."""

        assert self._path is not None
        destination = _unique_backup_path(self._path, version)

        try:
            target = sqlite3.connect(destination, autocommit=True)
            try:
                self._conn.backup(target)
            finally:
                target.close()
        except sqlite3.Error as error:
            raise BackupError(
                f"Could not back up the database to {destination}: {error}"
            ) from error

        verify_backup(destination, version)
        logger.info("Backed up the library database to %s", destination)

        return destination

    # --------------------------------------------------
    # Application metadata
    # --------------------------------------------------

    def get_meta(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM app_meta WHERE key = ?",
            (key,),
        ).fetchone()

        return None if row is None else row["value"]

    def set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            """
            INSERT INTO app_meta (key, value) VALUES (?, ?)
            ON CONFLICT (key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )

    # --------------------------------------------------
    # Wallpapers
    # --------------------------------------------------

    def add_wallpaper(
        self,
        path: Path | str,
        wallpaper_type: WallpaperType = "image",
    ) -> tuple[Wallpaper, bool]:
        """Register a wallpaper file.

        Returns ``(wallpaper, created)``. If the path is already registered,
        the existing record is returned and ``created`` is False.
        """

        if wallpaper_type not in WALLPAPER_TYPES:
            raise ValueError(f"Unknown wallpaper type: {wallpaper_type!r}")

        path = normalize_path(path)

        cursor = self._conn.execute(
            """
            INSERT INTO wallpapers (path, filename, type) VALUES (?, ?, ?)
            ON CONFLICT (path) DO NOTHING
            """,
            (str(path), path.name, wallpaper_type),
        )

        wallpaper = self.get_wallpaper_by_path(path)
        assert wallpaper is not None

        return wallpaper, cursor.rowcount == 1

    def get_wallpaper(self, wallpaper_id: int) -> Wallpaper | None:
        row = self._conn.execute(
            f"SELECT {_WALLPAPER_COLUMNS} FROM wallpapers AS w WHERE w.id = ?",
            (wallpaper_id,),
        ).fetchone()

        return None if row is None else _to_wallpaper(row)

    def get_wallpaper_by_path(self, path: Path | str) -> Wallpaper | None:
        row = self._conn.execute(
            f"SELECT {_WALLPAPER_COLUMNS} FROM wallpapers AS w "
            "WHERE w.path = ?",
            (str(normalize_path(path)),),
        ).fetchone()

        return None if row is None else _to_wallpaper(row)

    def list_wallpapers(
        self,
        collection_id: int | None = None,
        favorites_only: bool = False,
    ) -> list[Wallpaper]:
        """Return every wallpaper, optionally filtered.

        ``collection_id`` keeps one collection's members; ``favorites_only``
        keeps favorites. Both filters can be combined. Records whose files no
        longer exist are included; callers decide how to present them (see
        ``Wallpaper.exists``).
        """

        joins = ""
        conditions = []
        parameters: list[int] = []

        if collection_id is not None:
            joins = "JOIN wallpaper_collections AS wc ON wc.wallpaper_id = w.id"
            conditions.append("wc.collection_id = ?")
            parameters.append(collection_id)

        if favorites_only:
            conditions.append("w.is_favorite = 1")

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        rows = self._conn.execute(
            f"""
            SELECT {_WALLPAPER_COLUMNS}
            FROM wallpapers AS w
            {joins}
            {where}
            ORDER BY w.filename COLLATE NOCASE, w.id
            """,
            parameters,
        )

        return [_to_wallpaper(row) for row in rows]

    def set_favorite(self, wallpaper_id: int, favorite: bool) -> Wallpaper:
        """Mark or unmark a wallpaper as favorite; returns the new record."""

        cursor = self._conn.execute(
            "UPDATE wallpapers SET is_favorite = ? WHERE id = ?",
            (int(favorite), wallpaper_id),
        )

        if cursor.rowcount == 0:
            raise NotFoundError(f"Wallpaper {wallpaper_id} does not exist.")

        wallpaper = self.get_wallpaper(wallpaper_id)
        assert wallpaper is not None

        return wallpaper

    def set_wallpaper_type(
        self, wallpaper_id: int, wallpaper_type: WallpaperType
    ) -> Wallpaper:
        """Change a wallpaper's type; returns the new record.

        Only the type changes: the ID, favorite status and collection
        memberships are kept.
        """

        if wallpaper_type not in WALLPAPER_TYPES:
            raise ValueError(f"Unknown wallpaper type: {wallpaper_type!r}")

        cursor = self._conn.execute(
            "UPDATE wallpapers SET type = ? WHERE id = ?",
            (wallpaper_type, wallpaper_id),
        )

        if cursor.rowcount == 0:
            raise NotFoundError(f"Wallpaper {wallpaper_id} does not exist.")

        wallpaper = self.get_wallpaper(wallpaper_id)
        assert wallpaper is not None

        return wallpaper

    def delete_wallpaper(self, wallpaper_id: int) -> bool:
        """Remove a wallpaper from the library database.

        Its collection memberships are removed with it (ON DELETE CASCADE).
        The file on disk is NOT touched. Returns False if it did not exist.
        """

        cursor = self._conn.execute(
            "DELETE FROM wallpapers WHERE id = ?",
            (wallpaper_id,),
        )

        return cursor.rowcount == 1

    # --------------------------------------------------
    # Collections
    # --------------------------------------------------

    def create_collection(self, name: str) -> Collection:
        name = _validate_collection_name(name)

        try:
            cursor = self._conn.execute(
                "INSERT INTO collections (name) VALUES (?)",
                (name,),
            )
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
                raise CollectionExistsError(
                    f"Collection '{name}' already exists."
                ) from error
            raise

        collection = self.get_collection(cursor.lastrowid)
        assert collection is not None

        return collection

    def get_collection(self, collection_id: int) -> Collection | None:
        row = self._conn.execute(
            f"SELECT {_COLLECTION_COLUMNS} FROM collections AS c "
            "WHERE c.id = ?",
            (collection_id,),
        ).fetchone()

        return None if row is None else _to_collection(row)

    def get_collection_by_name(self, name: str) -> Collection | None:
        """Look up a collection by name, ignoring case."""

        # The column is declared COLLATE NOCASE, so "=" ignores ASCII case.
        row = self._conn.execute(
            f"SELECT {_COLLECTION_COLUMNS} FROM collections AS c "
            "WHERE c.name = ?",
            (name.strip(),),
        ).fetchone()

        return None if row is None else _to_collection(row)

    def list_collections(self) -> list[Collection]:
        rows = self._conn.execute(
            f"SELECT {_COLLECTION_COLUMNS} FROM collections AS c "
            "ORDER BY c.name, c.id"
        )

        return [_to_collection(row) for row in rows]

    def collection_counts(self) -> dict[int, int]:
        """Return the number of member wallpapers for every collection.

        Empty collections are included with a count of 0. Counts are database
        memberships, so records whose files are missing are included.
        """

        rows = self._conn.execute(
            """
            SELECT c.id, count(wc.wallpaper_id) AS members
            FROM collections AS c
            LEFT JOIN wallpaper_collections AS wc ON wc.collection_id = c.id
            GROUP BY c.id
            """
        )

        return {row["id"]: row["members"] for row in rows}

    def rename_collection(self, collection_id: int, new_name: str) -> Collection:
        new_name = _validate_collection_name(new_name)

        try:
            cursor = self._conn.execute(
                "UPDATE collections SET name = ? WHERE id = ?",
                (new_name, collection_id),
            )
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorname == "SQLITE_CONSTRAINT_UNIQUE":
                raise CollectionExistsError(
                    f"Collection '{new_name}' already exists."
                ) from error
            raise

        if cursor.rowcount == 0:
            raise NotFoundError(f"Collection {collection_id} does not exist.")

        collection = self.get_collection(collection_id)
        assert collection is not None

        return collection

    def delete_collection(self, collection_id: int) -> bool:
        """Delete a collection.

        Only the collection and its memberships are removed; its wallpapers
        stay in the library and on disk. Returns False if it did not exist.
        """

        cursor = self._conn.execute(
            "DELETE FROM collections WHERE id = ?",
            (collection_id,),
        )

        return cursor.rowcount == 1

    # --------------------------------------------------
    # Membership (many-to-many)
    # --------------------------------------------------

    def add_to_collection(self, wallpaper_id: int, collection_id: int) -> bool:
        """Add a wallpaper to a collection.

        Returns True if added, False if it was already a member.
        """

        try:
            cursor = self._conn.execute(
                """
                INSERT INTO wallpaper_collections (wallpaper_id, collection_id)
                VALUES (?, ?)
                ON CONFLICT DO NOTHING
                """,
                (wallpaper_id, collection_id),
            )
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorname == "SQLITE_CONSTRAINT_FOREIGNKEY":
                raise NotFoundError(
                    "The wallpaper or the collection does not exist."
                ) from error
            raise

        return cursor.rowcount == 1

    def remove_from_collection(
        self,
        wallpaper_id: int,
        collection_id: int,
    ) -> bool:
        """Remove a wallpaper from a collection (the association only).

        The wallpaper stays in the library and on disk. Returns False if it
        was not a member.
        """

        cursor = self._conn.execute(
            """
            DELETE FROM wallpaper_collections
            WHERE wallpaper_id = ? AND collection_id = ?
            """,
            (wallpaper_id, collection_id),
        )

        return cursor.rowcount == 1

    def get_wallpaper_collections(self, wallpaper_id: int) -> list[Collection]:
        """Return the collections a wallpaper belongs to."""

        rows = self._conn.execute(
            f"""
            SELECT {_COLLECTION_COLUMNS}
            FROM collections AS c
            JOIN wallpaper_collections AS wc ON wc.collection_id = c.id
            WHERE wc.wallpaper_id = ?
            ORDER BY c.name, c.id
            """,
            (wallpaper_id,),
        )

        return [_to_collection(row) for row in rows]

    def set_wallpaper_collections(
        self,
        wallpaper_id: int,
        collection_ids: Iterable[int],
    ) -> tuple[set[int], set[int]]:
        """Make the wallpaper a member of exactly ``collection_ids``.

        Applies only the differences, in one transaction: an unknown
        collection rolls everything back. Returns ``(added, removed)``.
        """

        wanted = set(collection_ids)

        with self.transaction():
            if self.get_wallpaper(wallpaper_id) is None:
                raise NotFoundError(f"Wallpaper {wallpaper_id} does not exist.")

            current = {c.id for c in self.get_wallpaper_collections(wallpaper_id)}
            added = wanted - current
            removed = current - wanted

            for collection_id in removed:
                self.remove_from_collection(wallpaper_id, collection_id)

            for collection_id in added:
                self.add_to_collection(wallpaper_id, collection_id)

        return added, removed

    def move_to_collection(
        self,
        wallpaper_id: int,
        source_id: int,
        target_id: int,
    ) -> None:
        """Move a wallpaper from one collection to another, atomically.

        Only these two memberships change; any other collections the
        wallpaper belongs to are left alone. If it is already in the target,
        it is simply removed from the source.
        """

        if source_id == target_id:
            raise ValueError("Source and target collections are the same.")

        with self.transaction():
            if not self.remove_from_collection(wallpaper_id, source_id):
                raise NotFoundError(
                    "The wallpaper is not in the source collection."
                )

            # Raises NotFoundError for an unknown target, rolling back the
            # removal above.
            self.add_to_collection(wallpaper_id, target_id)
