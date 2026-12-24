"""User preferences that are not part of the library: a small JSON file.

Unreadable or missing settings are not an error: the defaults apply.
"""

import json
import os
from typing import Any

from .config import SETTINGS_PATH

VIDEO_SOUND = "video_sound"


def load_settings() -> dict[str, Any]:
    try:
        settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

    return settings if isinstance(settings, dict) else {}


def get_bool(key: str, default: bool = False) -> bool:
    value = load_settings().get(key, default)
    return value if isinstance(value, bool) else default


def set_value(key: str, value: Any) -> None:
    """Save one setting; the file is replaced atomically."""

    settings = load_settings()
    settings[key] = value

    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = SETTINGS_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, SETTINGS_PATH)
