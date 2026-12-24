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

# Static images: the only files hyprpaper can display, so the only ones that
# can be applied as a wallpaper for now. A WebP file can also be animated:
# its content decides (wallpaper.detect_webp_type()), not its extension.
SUPPORTED_FORMATS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
}

# Animated images and videos are stored in the library and shown in the
# gallery, but cannot be applied yet (that needs mpvpaper, Phase 5).
ANIMATED_FORMATS = {
    ".gif",
}

VIDEO_FORMATS = {
    ".mp4",
    ".webm",
    ".mkv",
    ".mov",
}
