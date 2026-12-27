"""User preferences that are not part of the library: a small JSON file.

Unreadable or missing settings are not an error: the defaults apply.
"""

import json
import os
from pathlib import Path
from typing import Any

from .config import SETTINGS_PATH

VIDEO_SOUND = "video_sound"
GALLERY_COLUMNS = "gallery_columns"

# The last wallpaper applied, restored at login ("--restore").
LAST_WALLPAPER = "last_wallpaper"

# The colours of its theme, to open the window with them at once.
THEME_COLORS = "theme_colors"


def load_settings() -> dict[str, Any]:
    try:
        settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

    return settings if isinstance(settings, dict) else {}


def get_bool(key: str, default: bool = False) -> bool:
    value = load_settings().get(key, default)
    return value if isinstance(value, bool) else default


def get_int(key: str, default: int, lowest: int, highest: int) -> int:
    value = load_settings().get(key, default)

    # In Python, True is also an int.
    if isinstance(value, bool) or not isinstance(value, int):
        return default

    return max(lowest, min(highest, value))


def set_value(key: str, value: Any) -> None:
    """Save one setting; the file is replaced atomically."""

    settings = load_settings()
    settings[key] = value

    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = SETTINGS_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, SETTINGS_PATH)


def remember_wallpaper(path: Path, sound: bool) -> None:
    """Save the wallpaper just applied, for "--restore"."""

    set_value(LAST_WALLPAPER, {"path": str(path), "sound": sound})


def last_wallpaper() -> tuple[Path, bool] | None:
    """The last wallpaper applied and its sound setting, if any was saved."""

    saved = load_settings().get(LAST_WALLPAPER)

    if not isinstance(saved, dict):
        return None

    path, sound = saved.get("path"), saved.get("sound", False)
    if not isinstance(path, str) or not path or not isinstance(sound, bool):
        return None

    return Path(path), sound


def remember_theme(path: Path, colors: dict[str, str]) -> None:
    set_value(THEME_COLORS, {"path": str(path), "colors": colors})


def theme_colors(path: Path) -> dict[str, Any] | None:
    """The colours saved for this wallpaper, not checked."""

    saved = load_settings().get(THEME_COLORS)

    if not isinstance(saved, dict) or saved.get("path") != str(path):
        return None

    colors = saved.get("colors")
    return colors if isinstance(colors, dict) and colors else None
