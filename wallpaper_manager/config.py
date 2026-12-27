import os
import tempfile
from pathlib import Path

from . import user_config


def _xdg_data_home() -> Path:
    """Return $XDG_DATA_HOME, or ~/.local/share when unset or invalid.

    The XDG Base Directory spec says relative values must be ignored.
    """

    return user_config.xdg_dir("XDG_DATA_HOME", Path.home() / ".local" / "share")


CONFIG_HOME = user_config.xdg_dir("XDG_CONFIG_HOME", Path.home() / ".config")

# The optional user configuration file (see user_config.py).
CONFIG_PATH = CONFIG_HOME / "wallpaper-manager" / "config.toml"

_user_config = user_config.load(CONFIG_PATH)

WALLPAPER_DIR = user_config.wallpaper_dir(_user_config, Path.home(), CONFIG_HOME)

# Application data (the SQLite library) lives apart from the wallpaper files.
DATA_DIR = _xdg_data_home() / "wallpaper-manager"

DATABASE_PATH = DATA_DIR / "library.db"

THUMBNAIL_DIR = Path.home() / ".cache" / "wallpaper-manager" / "thumbnails"

# Matugen reads one still image: for an animation or a video, one of its
# frames is written here. Kept with the library data, not in ~/.cache, because
# Matugen templates can point at the image they were generated from ({{image}}).
ANIMATION_FRAME_PATH = DATA_DIR / "animated-wallpaper-frame.png"

# Preferences that are not part of the library (the "Sound" checkbox).
SETTINGS_PATH = DATA_DIR / "settings.json"

# The session's runtime directory: mpvpaper's control socket lives here.
RUNTIME_DIR = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())

# What mpvpaper printed when it was last started (shown when it fails).
MPVPAPER_LOG_PATH = Path.home() / ".cache" / "wallpaper-manager" / "mpvpaper.log"

# What "--restore" did at the last login (nobody sees its output otherwise).
RESTORE_LOG_PATH = Path.home() / ".cache" / "wallpaper-manager" / "restore.log"

THUMBNAIL_SIZE = (320, 200)

# The gallery's thumbnails, in pixels: sharp with two columns on a scaled screen.
GALLERY_THUMBNAIL_SIZE = (960, 600)

# The one monitor wallpapers are applied on, or None for every monitor.
MONITOR = user_config.monitor(_user_config)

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

# Animated images are applied with awww (Phase 5a).
ANIMATED_FORMATS = {
    ".gif",
}

# Static image formats whose files can also be animations (their content
# decides). Listed under both "Images" and "Animated images" when adding.
ANIMATABLE_IMAGE_FORMATS = {
    ".webp",
}

# Videos are applied with mpvpaper (Phase 5b).
VIDEO_FORMATS = {
    ".mp4",
    ".webm",
    ".mkv",
    ".mov",
}
