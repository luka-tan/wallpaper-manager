import hashlib
import logging
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from PIL import Image

from .config import (
    WALLPAPER_DIR,
    MONITOR,
    WALLPAPER_MODE,
    SUPPORTED_FORMATS,
    THUMBNAIL_DIR,
    THUMBNAIL_SIZE,
)
from .database import (
    LibraryDatabase,
    NotFoundError,
    Wallpaper,
    WallpaperType,
    normalize_path,
)
from .trash import TrashedFile, move_to_trash, restore_from_trash

logger = logging.getLogger(__name__)


class UnsupportedFileError(ValueError):
    """A file that cannot be registered as a wallpaper."""


class DeletionError(Exception):
    """A permanent deletion failed; the library and the file are unchanged."""


class InconsistentDeletionError(DeletionError):
    """A deletion failed and the trashed file could not be put back.

    The database still has the record, but the file is in the Trash.
    """

    def __init__(self, original_path: Path, trashed_path: Path):
        self.original_path = original_path
        self.trashed_path = trashed_path
        super().__init__(
            "The wallpaper could not be deleted, and its file could not be "
            "put back automatically.\n\n"
            f"The file is in the Trash at:\n{trashed_path}\n\n"
            f"Its original location was:\n{original_path}\n\n"
            "Restore it from the Trash (for example in Dolphin) to fix this."
        )


def classify_file(path: Path) -> WallpaperType:
    """Return the wallpaper type of ``path`` or raise UnsupportedFileError."""

    suffix = path.suffix.lower()

    if not suffix:
        raise UnsupportedFileError("no file extension")

    if suffix not in SUPPORTED_FORMATS:
        raise UnsupportedFileError(f"unsupported format ({suffix})")

    try:
        with Image.open(path) as image:
            image.verify()
    except Exception as error:  # Pillow raises many types for bad files.
        raise UnsupportedFileError(
            f"not a readable image ({type(error).__name__})"
        ) from error

    return "image"


def get_wallpapers(
    db: LibraryDatabase,
    collection_id: int | None = None,
    favorites_only: bool = False,
) -> list[Wallpaper]:
    """Return the library's wallpapers, optionally filtered.

    Records whose files have disappeared are kept in the database but left
    out here, so the gallery never tries to display a missing file.
    """

    return [
        wallpaper
        for wallpaper in db.list_wallpapers(collection_id, favorites_only)
        if wallpaper.exists
    ]


def _unique_destination(directory: Path, filename: str) -> Path:
    """Return a path in ``directory`` that does not exist yet."""

    destination = directory / filename
    stem, suffix = destination.stem, destination.suffix
    counter = 1

    while destination.exists():
        destination = directory / f"{stem}_{counter}{suffix}"
        counter += 1

    return destination


def import_wallpapers(
    db: LibraryDatabase,
    files: list[Path],
    collection_id: int | None = None,
    library_dir: Path = WALLPAPER_DIR,
) -> list[Wallpaper]:
    """Import image files into the library.

    Files outside ``library_dir`` are copied into it (never overwriting an
    existing file); files already inside it are registered in place. Each
    imported wallpaper is added to ``collection_id`` when one is given.
    Unsupported or unreadable files are skipped.
    """

    if collection_id is not None and db.get_collection(collection_id) is None:
        raise NotFoundError(f"Collection {collection_id} does not exist.")

    library_dir = normalize_path(library_dir)
    library_dir.mkdir(parents=True, exist_ok=True)

    imported = []

    for source in files:
        source = normalize_path(source)

        if not source.is_file():
            continue

        try:
            wallpaper_type = classify_file(source)
        except UnsupportedFileError:
            continue

        if source.is_relative_to(library_dir):
            destination = source
        else:
            destination = _unique_destination(library_dir, source.name)
            shutil.copy2(source, destination)

        with db.transaction():
            wallpaper, _ = db.add_wallpaper(destination, wallpaper_type)

            if collection_id is not None:
                db.add_to_collection(wallpaper.id, collection_id)

        imported.append(wallpaper)

    return imported


def delete_wallpaper_permanently(
    db: LibraryDatabase,
    wallpaper_id: int,
    trash: Callable[[Path], TrashedFile] = move_to_trash,
    restore: Callable[[TrashedFile], None] = restore_from_trash,
) -> Wallpaper:
    """Remove a wallpaper from the library and move its file to the Trash.

    The wallpaper is identified only by its database ID, so other files
    with the same name are never affected.

    Order of operations:

    1. Inside a transaction, delete the record (memberships cascade).
    2. Move the file to the Trash. If that fails, the transaction rolls
       back and nothing has changed.
    3. Commit. SQLite cannot undo the file move, so if the commit fails the
       record is rolled back and the file is restored from the Trash by
       this function (compensation). If restoring also fails,
       InconsistentDeletionError reports both paths.

    Unavoidable limitation: if the process crashes or the power fails
    between steps 2 and 3, SQLite's journal rolls the record back on the
    next start while the file stays in the Trash. The wallpaper then shows
    up as a missing file (startup sync logs it) and can be recovered by
    restoring the file from the Trash. No API makes a database commit and a
    file move one atomic operation.
    """

    wallpaper = db.get_wallpaper(wallpaper_id)

    if wallpaper is None:
        raise NotFoundError(f"Wallpaper {wallpaper_id} does not exist.")

    trashed: TrashedFile | None = None

    try:
        with db.transaction():
            db.delete_wallpaper(wallpaper.id)

            # A record whose file is already gone is simply removed.
            if wallpaper.path.exists():
                trashed = trash(wallpaper.path)
    except Exception as error:
        if trashed is None:
            # The Trash move (or the delete) failed: rolled back, file
            # untouched.
            raise DeletionError(str(error)) from error

        # The commit failed after the file was moved. The record has been
        # rolled back; now bring the file back too.
        try:
            restore(trashed)
        except Exception as restore_error:
            logger.error(
                "Deletion of wallpaper %d failed and its file could not be "
                "restored. Original path: %s. Trash location: %s. "
                "Commit error: %s. Restore error: %s",
                wallpaper.id,
                trashed.original_path,
                trashed.trashed_path,
                error,
                restore_error,
            )
            raise InconsistentDeletionError(
                trashed.original_path, trashed.trashed_path
            ) from restore_error

        raise DeletionError(
            f"Could not delete {wallpaper.filename}: {error}\n"
            "The file was put back; nothing has changed."
        ) from error

    remove_thumbnail(wallpaper.path)

    return wallpaper


def apply_wallpaper(path: Path) -> bool:
    """Apply a wallpaper using Hyprpaper IPC."""

    path = path.expanduser().resolve()

    if not path.is_file():
        raise FileNotFoundError(f"Wallpaper not found: {path}")

    if path.suffix.lower() not in SUPPORTED_FORMATS:
        raise ValueError("Unsupported image format")

    command = [
        "hyprctl",
        "hyprpaper",
        "wallpaper",
        f"{MONITOR}, {path}, {WALLPAPER_MODE}",
    ]

    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=15,
    )

    if result.returncode != 0:
        raise RuntimeError(result.stderr or result.stdout)

    return True


def thumbnail_path_for(path: Path) -> Path:
    """Return the cache location of a wallpaper's thumbnail."""

    identifier = hashlib.sha256(
        str(path.resolve()).encode()
    ).hexdigest()[:16]

    return THUMBNAIL_DIR / f"{identifier}.jpg"


def remove_thumbnail(path: Path) -> None:
    """Delete a cached thumbnail, if any. Failures are logged, not raised.

    Needed after deleting a wallpaper: shutil.copy2() keeps the original
    modification time, so a later file at the same path could look older
    than the stale thumbnail, which would then be shown.
    """

    try:
        thumbnail_path_for(path).unlink(missing_ok=True)
    except OSError as error:
        logger.warning("Could not remove the thumbnail of %s: %s", path, error)


def generate_thumbnail(path: Path) -> Path:
    """Generate and cache a wallpaper thumbnail."""

    path = path.resolve()

    THUMBNAIL_DIR.mkdir(parents=True, exist_ok=True)

    thumbnail_path = thumbnail_path_for(path)

    if thumbnail_path.exists():
        if thumbnail_path.stat().st_mtime >= path.stat().st_mtime:
            return thumbnail_path

    with Image.open(path) as image:
        image.thumbnail(THUMBNAIL_SIZE)

        image.convert("RGB").save(
            thumbnail_path,
            "JPEG",
            quality=85,
            optimize=True,
        )

    return thumbnail_path
