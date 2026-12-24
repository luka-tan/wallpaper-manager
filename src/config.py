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

# Matugen reads one still image: for an animated wallpaper, its first frame is
# written here. Kept with the library data, not in ~/.cache, because Matugen
# templates can point at the image they were generated from ({{image}}).
ANIMATION_FRAME_PATH = DATA_DIR / "animated-wallpaper-frame.png"

THUMBNAIL_SIZE = (320, 200)

MONITOR = "eDP-1"

WALLPAPER_MODE = "cover"

# Static images, applied with hyprpaper. A WebP file can also be animated:
# its content decides (wallpaper.detect_webp_type()), not its extension.
SUPPORTED_FORMATS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
}

# Animated images are applied with awww (Phase 5a). Videos are stored in the
# library and shown in the gallery, but cannot be applied yet (mpvpaper,
# Phase 5b).
ANIMATED_FORMATS = {
    ".gif",
}

# Static image formats whose files can also be animations (their content
# decides). Listed under both "Images" and "Animated images" when adding.
ANIMATABLE_IMAGE_FORMATS = {
    ".webp",
}

VIDEO_FORMATS = {
    ".mp4",
    ".webm",
    ".mkv",
    ".mov",
}
