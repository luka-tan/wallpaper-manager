import argparse
import logging
import sys

from PySide6.QtWidgets import QApplication, QMessageBox

from .config import DATABASE_PATH, RESTORE_LOG_PATH, WALLPAPER_DIR
from .database import LibraryDatabase
from .migration import migrate_legacy_folders, sync_library
from .restore import restore
from .window import WallpaperWindow

logger = logging.getLogger(__name__)


def open_library() -> LibraryDatabase:
    """Open the library database and bring it up to date with the disk."""

    db = LibraryDatabase(DATABASE_PATH)

    try:
        db.init_schema()

        migration = migrate_legacy_folders(db, WALLPAPER_DIR)
        if not migration.already_migrated and not migration.wallpaper_dir_missing:
            logger.info(
                "Migrated folders: %d collections, %d wallpapers.",
                len(migration.collections_created),
                len(migration.wallpapers_added),
            )

        sync = sync_library(db, WALLPAPER_DIR)
    except Exception:
        db.close()
        raise

    if sync.wallpapers_added:
        logger.info("Found %d new wallpapers.", len(sync.wallpapers_added))
    if sync.skipped:
        logger.info("Skipped %d unsupported files.", len(sync.skipped))
    for path in sync.missing:
        logger.warning("Wallpaper file is missing: %s", path)
    for path in sync.reclassified:
        logger.info("Updated the wallpaper type of %s", path)
    for skipped in sync.unreadable:
        logger.warning(
            "Could not read %s (%s); its wallpaper type was kept.",
            skipped.path,
            skipped.reason,
        )

    return db


LOG_FORMAT = "%(levelname)s: %(message)s"


def parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    """Read the app's options; the rest is left to Qt (e.g. -platform)."""

    parser = argparse.ArgumentParser(
        prog="python -m src.main",
        description="Manage your wallpapers and apply them on Hyprland "
        "(still images, animations and videos).",
    )
    parser.add_argument(
        "--restore",
        action="store_true",
        help="apply the last applied wallpaper again, without opening the "
        "window; meant to run once when Hyprland starts",
    )
    return parser.parse_known_args(argv)


def run_restore() -> int:
    """Log to a file as well: nobody sees the output at login."""

    handlers: list[logging.Handler] = [logging.StreamHandler()]
    try:
        RESTORE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(RESTORE_LOG_PATH, mode="w"))
    except OSError:
        pass  # still restore, logging to stderr only

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s " + LOG_FORMAT,
        handlers=handlers,
        force=True,
    )
    return restore()


def main(argv: list[str] | None = None):
    args, qt_args = parse_args(sys.argv[1:] if argv is None else argv)

    if args.restore:
        sys.exit(run_restore())

    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)

    app = QApplication([sys.argv[0], *qt_args])

    try:
        db = open_library()
    except Exception as error:
        logger.exception("Could not open the wallpaper library")
        QMessageBox.critical(
            None,
            "Library error",
            f"Could not open the wallpaper library:\n\n{error}",
        )
        sys.exit(1)

    window = WallpaperWindow(db)
    window.show()

    exit_code = app.exec()
    db.close()

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
