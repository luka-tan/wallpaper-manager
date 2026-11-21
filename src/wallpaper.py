import hashlib
import shutil
import subprocess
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


class UnsupportedFileError(ValueError):
    """A file that cannot be registered as a wallpaper."""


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
) -> list[Wallpaper]:
    """Return the library's wallpapers, or those of one collection.

    Records whose files have disappeared are kept in the database but left
    out here, so the gallery never tries to display a missing file.
    """

    return [
        wallpaper
        for wallpaper in db.list_wallpapers(collection_id)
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


def generate_thumbnail(path: Path) -> Path:
    """Generate and cache a wallpaper thumbnail."""

    path = path.resolve()

    THUMBNAIL_DIR.mkdir(parents=True, exist_ok=True)

    identifier = hashlib.sha256(
        str(path).encode()
    ).hexdigest()[:16]

    thumbnail_path = THUMBNAIL_DIR / f"{identifier}.jpg"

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
