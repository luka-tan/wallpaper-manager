"""The optional user configuration file, and the defaults it can change.

~/.config/wallpaper-manager/config.toml (or $XDG_CONFIG_HOME/...), e.g.:

    # Apply wallpapers on this monitor only (default: every monitor).
    monitor = "eDP-1"

    # Where the wallpaper library lives.
    wallpaper_dir = "~/Pictures/Wallpapers"

A missing file is normal; a broken one is reported in the log and ignored,
so the app always starts.
"""

import logging
import os
import re
import tomllib
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

KNOWN_KEYS = {"monitor", "wallpaper_dir"}


def xdg_dir(variable: str, default: Path) -> Path:
    """An XDG base directory; relative values are ignored, as the spec says."""

    value = os.environ.get(variable, "")
    return Path(value) if value and Path(value).is_absolute() else default


def load(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as file:
            config = tomllib.load(file)
    except FileNotFoundError:
        return {}
    except (OSError, tomllib.TOMLDecodeError) as error:
        logger.warning("Ignoring %s: %s", path, error)
        return {}

    for key in sorted(config.keys() - KNOWN_KEYS):
        logger.warning("Unknown setting %r in %s (ignored)", key, path)

    return config


def monitor(config: dict[str, Any]) -> str | None:
    """The one monitor to use, or None for every monitor."""

    value = config.get("monitor", "")

    if not isinstance(value, str):
        logger.warning("Setting 'monitor' must be a text value; using every monitor.")
        return None

    return value.strip() or None


def pictures_dir(home: Path, config_home: Path) -> Path:
    """The desktop's pictures folder (XDG user dirs, e.g. ~/Images in French)."""

    try:
        text = (config_home / "user-dirs.dirs").read_text(encoding="utf-8")
    except OSError:
        return home / "Pictures"

    match = re.search(r'^XDG_PICTURES_DIR="(.*)"\s*$', text, re.MULTILINE)
    if not match:
        return home / "Pictures"

    path = Path(match.group(1).replace("$HOME", str(home)))
    return path if path.is_absolute() and path != home else home / "Pictures"


def wallpaper_dir(config: dict[str, Any], home: Path, config_home: Path) -> Path:
    """Where the library lives.

    The configured folder; else ~/Pictures/Wallpapers if it already exists
    (libraries made before this setting existed); else "Wallpapers" in the
    desktop's pictures folder.
    """

    value = config.get("wallpaper_dir")

    if value is not None:
        path = Path(value).expanduser() if isinstance(value, str) else None
        if path is not None and path.is_absolute():
            return path
        logger.warning("Setting 'wallpaper_dir' must be an absolute path; using the default.")

    existing = home / "Pictures" / "Wallpapers"
    if existing.is_dir():
        return existing

    return pictures_dir(home, config_home) / "Wallpapers"
