import logging
import sys

from PySide6.QtWidgets import QApplication, QMessageBox

from .config import DATABASE_PATH, WALLPAPER_DIR
from .database import LibraryDatabase
from .migration import migrate_legacy_folders, sync_library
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


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    app = QApplication(sys.argv)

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
