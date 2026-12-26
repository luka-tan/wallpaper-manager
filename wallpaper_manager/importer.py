"""Import wallpaper files chosen by the user into the library.

For each file:

1. it must be a readable regular file;
2. ``classify_file()`` decides its type (image, animated, video) or rejects
   it, with the same rules as the startup sync;
3. duplicates are skipped: a file already registered under the same path,
   or with the same content as a wallpaper of the library (sizes are
   compared first; SHA-256 is computed only when a size matches), or a file
   already imported earlier in the same batch;
4. a file outside the library folder is copied into it; a file already
   inside is registered where it is;
5. the record (and the collection membership, if any) is written in one
   transaction. If that fails, the copy made in step 4, and only that, is
   removed again.

Originals are only read: never modified, moved or deleted.

Copies are made in 1 MiB blocks into a hidden temporary file in the library
folder (the startup sync ignores hidden files), then moved to their final
name without ever overwriting an existing file (``photo.png`` becomes
``photo_1.png`` if needed). An interrupted copy therefore never shows up as
a wallpaper.
"""

import hashlib
import logging
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .config import WALLPAPER_DIR
from .database import LibraryDatabase, NotFoundError, Wallpaper, normalize_path
from .trash import move_without_overwriting
from .wallpaper import UnsupportedFileError, classify_file

logger = logging.getLogger(__name__)

COPY_BLOCK_SIZE = 1024 * 1024


@dataclass(slots=True)
class ImportReport:
    added: list[Wallpaper] = field(default_factory=list)
    # (chosen file, the wallpaper it duplicates)
    duplicates: list[tuple[Path, Wallpaper]] = field(default_factory=list)
    # (chosen file, reason)
    failed: list[tuple[Path, str]] = field(default_factory=list)

    @property
    def has_problems(self) -> bool:
        return bool(self.duplicates or self.failed)


class FileRejected(Exception):
    """One file could not be imported (the reason is the message)."""


# --------------------------------------------------
# Duplicate detection
# --------------------------------------------------


def file_sha256(path: Path) -> str:
    """SHA-256 of a file, read in blocks (never loaded whole)."""

    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


class _DuplicateFinder:
    """Finds a library wallpaper with the same content as a file."""

    def __init__(self, db: LibraryDatabase):
        self._by_size: dict[int, list[Wallpaper]] = {}
        self._hashes: dict[Path, str] = {}

        for wallpaper in db.list_wallpapers():
            self.add(wallpaper)

    def add(self, wallpaper: Wallpaper) -> None:
        try:
            size = wallpaper.path.stat().st_size
        except OSError:
            return  # missing file: nothing to compare with

        self._by_size.setdefault(size, []).append(wallpaper)

    def _hash(self, path: Path) -> str:
        if path not in self._hashes:
            self._hashes[path] = file_sha256(path)
        return self._hashes[path]

    def find(self, path: Path, size: int) -> Wallpaper | None:
        candidates = self._by_size.get(size)

        if not candidates:
            return None

        digest = self._hash(path)

        for wallpaper in candidates:
            try:
                if self._hash(wallpaper.path) == digest:
                    return wallpaper
            except OSError:
                continue

        return None


# --------------------------------------------------
# Copying
# --------------------------------------------------


def copy_into(source: Path, directory: Path) -> Path:
    """Copy ``source`` into ``directory`` without overwriting anything.

    Returns the new file. On failure, nothing is left behind.
    """

    temporary = directory / f".{source.name}.part"
    counter = 1
    while True:
        try:
            # "x": never reuse (or truncate) an existing temporary file.
            target = temporary.open("xb")
            break
        except FileExistsError:
            temporary = directory / f".{source.name}.{counter}.part"
            counter += 1

    try:
        with source.open("rb") as origin, target:
            shutil.copyfileobj(origin, target, COPY_BLOCK_SIZE)
        # Same metadata as shutil.copy2 (the modification time is kept).
        shutil.copystat(source, temporary)

        stem, suffix = Path(source.name).stem, Path(source.name).suffix
        destination = directory / source.name
        counter = 1
        while True:
            try:
                move_without_overwriting(temporary, destination)
                return destination
            except FileExistsError:
                destination = directory / f"{stem}_{counter}{suffix}"
                counter += 1
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


# --------------------------------------------------
# Import
# --------------------------------------------------


def _check_readable(path: Path) -> int:
    """Return the file size; raise FileRejected if it cannot be imported."""

    try:
        if not path.exists():
            raise FileRejected("file not found")

        if not path.is_file():
            raise FileRejected("not a regular file")

        size = path.stat().st_size

        with path.open("rb"):
            pass
    except FileRejected:
        raise
    except OSError as error:
        raise FileRejected(f"cannot be read ({error.strerror})") from error

    return size


def import_files(
    db: LibraryDatabase,
    files: list[Path],
    collection_id: int | None = None,
    library_dir: Path = WALLPAPER_DIR,
) -> ImportReport:
    """Import ``files`` into the library; see the module docstring."""

    if collection_id is not None and db.get_collection(collection_id) is None:
        raise NotFoundError(f"Collection {collection_id} does not exist.")

    library_dir = normalize_path(library_dir)
    library_dir.mkdir(parents=True, exist_ok=True)

    report = ImportReport()
    duplicates = _DuplicateFinder(db)

    for chosen in files:
        source = normalize_path(chosen)

        try:
            size = _check_readable(source)
            wallpaper_type = classify_file(source)

            existing = db.get_wallpaper_by_path(source) or duplicates.find(source, size)
            if existing is not None:
                report.duplicates.append((source, existing))
                continue

            inside = source.is_relative_to(library_dir)
            destination = source if inside else copy_into(source, library_dir)
        except (FileRejected, UnsupportedFileError) as error:
            report.failed.append((source, str(error)))
            continue
        except OSError as error:
            report.failed.append((source, f"could not be copied ({error.strerror or error})"))
            continue

        try:
            with db.transaction():
                wallpaper, _ = db.add_wallpaper(destination, wallpaper_type)

                if collection_id is not None:
                    db.add_to_collection(wallpaper.id, collection_id)
        except Exception as error:
            if not inside:
                destination.unlink(missing_ok=True)  # our copy only
            logger.error("Could not register %s: %s", destination, error)
            report.failed.append((source, f"could not be added to the library ({error})"))
            continue

        duplicates.add(wallpaper)
        report.added.append(wallpaper)

    return report
