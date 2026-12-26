"""Bring wallpaper files on disk into the SQLite library.

Two deliberately separate operations:

``migrate_legacy_folders()`` runs ONCE.
    Each top-level folder of the wallpaper directory becomes a collection and
    the files inside it become its members. A flag in ``app_meta`` records
    that it ran, so later edits (removing a wallpaper from a collection,
    deleting a collection) are never undone by re-reading the folders.

``sync_library()`` runs at every startup.
    Registers files that are not in the database yet, without assigning them
    to any collection. It never removes records: files that disappeared are
    only reported. The type of existing WebP records is checked again (a
    WebP can be still or animated); it only changes when the file could be
    read.

Neither operation moves, renames or deletes files.

Preview the migration without writing anything::

    python -m wallpaper_manager.migration --dry-run
"""

import argparse
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from .config import DATABASE_PATH, WALLPAPER_DIR
from .database import LibraryDatabase, Wallpaper, normalize_path
from .wallpaper import (
    UnsupportedFileError,
    WebPReadError,
    classify_file,
    detect_webp_type,
)

MIGRATION_FLAG = "legacy_folders_migrated_at"


@dataclass(frozen=True, slots=True)
class DiscoveredFile:
    path: Path
    folder: str | None  # top-level folder name, None for files at the root


@dataclass(frozen=True, slots=True)
class SkippedFile:
    path: Path
    reason: str


@dataclass(slots=True)
class MigrationReport:
    already_migrated: bool = False
    wallpaper_dir_missing: bool = False
    collections_created: list[str] = field(default_factory=list)
    wallpapers_added: list[Path] = field(default_factory=list)
    associations_added: list[tuple[Path, str]] = field(default_factory=list)
    skipped: list[SkippedFile] = field(default_factory=list)


@dataclass(slots=True)
class SyncReport:
    wallpapers_added: list[Path] = field(default_factory=list)
    skipped: list[SkippedFile] = field(default_factory=list)
    missing: list[Path] = field(default_factory=list)
    # Existing WebP records whose type changed (still <-> animated).
    reclassified: list[Path] = field(default_factory=list)
    # Existing WebP records that could not be read; their type was kept.
    unreadable: list[SkippedFile] = field(default_factory=list)


# --------------------------------------------------
# Discovery (filesystem only, read-only)
# --------------------------------------------------


def _is_hidden(relative: Path) -> bool:
    return any(part.startswith(".") for part in relative.parts)


def discover_folders(wallpaper_dir: Path) -> list[str]:
    """Return the names of the non-hidden top-level folders."""

    return sorted(
        (
            path.name
            for path in wallpaper_dir.iterdir()
            if path.is_dir() and not path.name.startswith(".")
        ),
        key=str.lower,
    )


def discover_files(wallpaper_dir: Path) -> list[DiscoveredFile]:
    """Return every non-hidden file below ``wallpaper_dir``.

    Files in nested sub-folders belong to their top-level folder.
    """

    files = []

    for path in wallpaper_dir.rglob("*"):
        relative = path.relative_to(wallpaper_dir)

        if _is_hidden(relative) or not path.is_file():
            continue

        folder = relative.parts[0] if len(relative.parts) > 1 else None
        files.append(DiscoveredFile(normalize_path(path), folder))

    return sorted(files, key=lambda file: str(file.path).lower())


def _register_file(
    db: LibraryDatabase,
    path: Path,
    added: list[Path],
    skipped: list[SkippedFile],
) -> Wallpaper | None:
    """Return the wallpaper for ``path``, registering it if it is new."""

    existing = db.get_wallpaper_by_path(path)
    if existing is not None:
        return existing

    try:
        wallpaper_type = classify_file(path)
    except UnsupportedFileError as error:
        skipped.append(SkippedFile(path, str(error)))
        return None

    wallpaper, _ = db.add_wallpaper(path, wallpaper_type)
    added.append(path)

    return wallpaper


# --------------------------------------------------
# Operations
# --------------------------------------------------


def migrate_legacy_folders(
    db: LibraryDatabase,
    wallpaper_dir: Path,
) -> MigrationReport:
    """Turn folder-based collections into database collections, once.

    Runs in a single transaction: on any error everything is rolled back and
    the completion flag is not set, so the migration can be retried.
    """

    report = MigrationReport()

    if db.get_meta(MIGRATION_FLAG) is not None:
        report.already_migrated = True
        return report

    wallpaper_dir = normalize_path(wallpaper_dir)

    # Not marked as done: the folder may be on a drive that is not mounted.
    if not wallpaper_dir.is_dir():
        report.wallpaper_dir_missing = True
        return report

    with db.transaction():
        collection_ids: dict[str, int] = {}

        for name in discover_folders(wallpaper_dir):
            collection = db.get_collection_by_name(name)

            if collection is None:
                collection = db.create_collection(name)
                report.collections_created.append(collection.name)

            collection_ids[name] = collection.id

        for file in discover_files(wallpaper_dir):
            wallpaper = _register_file(
                db, file.path, report.wallpapers_added, report.skipped
            )

            if wallpaper is None or file.folder not in collection_ids:
                continue

            if db.add_to_collection(wallpaper.id, collection_ids[file.folder]):
                report.associations_added.append((file.path, file.folder))

        db.set_meta(MIGRATION_FLAG, datetime.now(UTC).isoformat(timespec="seconds"))

    return report


def sync_library(db: LibraryDatabase, wallpaper_dir: Path) -> SyncReport:
    """Register new files found in ``wallpaper_dir``.

    New wallpapers are not added to any collection, and existing collections
    and memberships are never modified. Records whose files have disappeared
    are reported in ``missing`` but kept.
    """

    report = SyncReport()
    wallpaper_dir = normalize_path(wallpaper_dir)

    if wallpaper_dir.is_dir():
        with db.transaction():
            for file in discover_files(wallpaper_dir):
                _register_file(
                    db, file.path, report.wallpapers_added, report.skipped
                )

    _reclassify_webp(db, report)

    report.missing = [w.path for w in db.list_wallpapers() if not w.exists]

    return report


def _reclassify_webp(db: LibraryDatabase, report: SyncReport) -> None:
    """Correct the type of existing WebP records, in both directions.

    Records registered by this sync were just classified and are skipped,
    as are missing files. A file that cannot be read keeps its type, is
    reported in ``unreadable``, and the sync continues.
    """

    just_added = set(report.wallpapers_added)

    with db.transaction():
        for wallpaper in db.list_wallpapers():
            if (
                wallpaper.path.suffix.lower() != ".webp"
                or wallpaper.path in just_added
                or not wallpaper.exists
            ):
                continue

            try:
                detected = detect_webp_type(wallpaper.path)
            except WebPReadError as error:
                report.unreadable.append(SkippedFile(wallpaper.path, str(error)))
                continue

            if detected != wallpaper.type:
                db.set_wallpaper_type(wallpaper.id, detected)
                report.reclassified.append(wallpaper.path)


# --------------------------------------------------
# Command line
# --------------------------------------------------


def _display(path: Path, root: Path) -> str:
    return str(path.relative_to(root)) if path.is_relative_to(root) else str(path)


def format_migration_report(
    report: MigrationReport,
    wallpaper_dir: Path,
    *,
    dry_run: bool,
) -> str:
    root = normalize_path(wallpaper_dir)

    if report.already_migrated:
        return "The folder migration has already been completed. Nothing to do."

    if report.wallpaper_dir_missing:
        return f"Wallpaper directory not found: {root}. Nothing to do."

    verb = "would be" if dry_run else "were"
    memberships: dict[Path, list[str]] = {}
    for path, collection in report.associations_added:
        memberships.setdefault(path, []).append(collection)

    lines = [
        f"Collections that {verb} created ({len(report.collections_created)}):",
        *(f"  {name}" for name in report.collections_created),
        "",
        f"Wallpapers that {verb} registered ({len(report.wallpapers_added)}):",
    ]

    for path in report.wallpapers_added:
        collections = ", ".join(memberships.get(path, [])) or "(no collection)"
        lines.append(f"  {_display(path, root):<60}  → {collections}")

    lines += [
        "",
        f"Collection memberships that {verb} added: "
        f"{len(report.associations_added)}",
        "",
        f"Skipped files ({len(report.skipped)}) — left untouched on disk:",
        *(
            f"  {_display(item.path, root):<60}  {item.reason}"
            for item in report.skipped
        ),
    ]

    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m wallpaper_manager.migration",
        description="Import folder-based collections into the SQLite library.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="show what would happen without writing anything",
    )
    parser.add_argument("--wallpaper-dir", type=Path, default=WALLPAPER_DIR)
    parser.add_argument("--database", type=Path, default=DATABASE_PATH)
    args = parser.parse_args(argv)

    print(f"Wallpaper directory: {normalize_path(args.wallpaper_dir)}")
    print(f"Database:            {normalize_path(args.database)}")

    if args.dry_run:
        print("Mode:                DRY RUN (nothing will be written)\n")
        db = LibraryDatabase.snapshot(args.database)
    else:
        print("Mode:                MIGRATE\n")
        db = LibraryDatabase(args.database)

    try:
        with db:
            db.init_schema()
            report = migrate_legacy_folders(db, args.wallpaper_dir)
    except Exception as error:
        print(f"Migration failed and was rolled back: {error}", file=sys.stderr)
        return 1

    print(format_migration_report(report, args.wallpaper_dir, dry_run=args.dry_run))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
