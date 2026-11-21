import os
from pathlib import Path


def _xdg_data_home() -> Path:
    """Return $XDG_DATA_HOME, or ~/.local/share when unset or invalid.

    The XDG Base Directory spec says relative values must be ignored.
    """

    value = os.environ.get("XDG_DATA_HOME", "")

    if value and Path(value).is_absolute():
        return Path(value)

    return Path.home() / ".local" / "share"


WALLPAPER_DIR = Path.home() / "Pictures" / "Wallpapers"

# Application data (the SQLite library) lives apart from the wallpaper files.
DATA_DIR = _xdg_data_home() / "wallpaper-manager"

DATABASE_PATH = DATA_DIR / "library.db"

THUMBNAIL_DIR = Path.home() / ".cache" / "wallpaper-manager" / "thumbnails"

THUMBNAIL_SIZE = (320, 200)

MONITOR = "eDP-1"

WALLPAPER_MODE = "cover"

SUPPORTED_FORMATS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
}