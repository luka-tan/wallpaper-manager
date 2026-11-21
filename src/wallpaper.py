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


def get_collections() -> list[str]:
    """Return all available wallpaper collections."""

    WALLPAPER_DIR.mkdir(parents=True, exist_ok=True)

    collections = [
        path.name
        for path in WALLPAPER_DIR.iterdir()
        if path.is_dir() and not path.name.startswith(".")
    ]

    return sorted(collections, key=str.lower)


def create_collection(name: str) -> Path:
    """Create a new wallpaper collection."""

    name = name.strip()

    if not name:
        raise ValueError("Collection name cannot be empty.")

    if name in {".", ".."} or "/" in name or "\\" in name:
        raise ValueError("Invalid collection name.")

    WALLPAPER_DIR.mkdir(parents=True, exist_ok=True)

    collection_path = WALLPAPER_DIR / name

    if collection_path.exists():
        raise FileExistsError(f"Collection '{name}' already exists.")

    collection_path.mkdir()

    return collection_path


def get_wallpapers(collection: str | None = None) -> list[Path]:
    """Return wallpapers from the library or a specific collection."""

    if not WALLPAPER_DIR.exists():
        return []

    if collection is None:
        search_dir = WALLPAPER_DIR
        recursive = True
    else:
        search_dir = WALLPAPER_DIR / collection
        recursive = False

        if not search_dir.is_dir():
            return []

    iterator = search_dir.rglob("*") if recursive else search_dir.iterdir()

    wallpapers = [
        path
        for path in iterator
        if path.is_file()
        and path.suffix.lower() in SUPPORTED_FORMATS
    ]

    return sorted(wallpapers, key=lambda path: path.name.lower())


def import_wallpapers(
    files: list[Path],
    collection: str | None = None,
) -> list[Path]:
    """Copy wallpapers into the selected collection."""

    if collection is None:
        destination_dir = WALLPAPER_DIR
    else:
        destination_dir = WALLPAPER_DIR / collection

        if not destination_dir.is_dir():
            raise FileNotFoundError(
                f"Collection '{collection}' does not exist."
            )

    destination_dir.mkdir(parents=True, exist_ok=True)

    imported = []

    for source in files:
        source = Path(source).expanduser().resolve()

        if not source.is_file():
            continue

        if source.suffix.lower() not in SUPPORTED_FORMATS:
            continue

        try:
            with Image.open(source) as image:
                image.verify()
        except Exception:
            continue

        destination = destination_dir / source.name

        if destination.exists():
            if destination.resolve() == source:
                imported.append(destination)
                continue

            counter = 1

            while destination.exists():
                destination = destination_dir / (
                    f"{source.stem}_{counter}{source.suffix}"
                )
                counter += 1

        shutil.copy2(source, destination)
        imported.append(destination)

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