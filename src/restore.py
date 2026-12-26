"""Restore the last applied wallpaper at login ("python -m src.main --restore").

Run once when Hyprland starts. No window, no library scan: it applies the
wallpaper saved by the last "Apply" again, with the same sound setting. The
Matugen theme is not generated again: its files are still on disk.

hyprpaper is waited for first. awww and mpvpaper only show above hyprpaper
when they start after it: started before, the video or animation would end
up hidden behind hyprpaper's own wallpaper.
"""

import logging
import subprocess
import time

from . import settings
from .wallpaper import apply_wallpaper

logger = logging.getLogger(__name__)

# How long to wait for hyprpaper, started at the same time by Hyprland.
HYPRPAPER_WAIT = 10.0

POLL_INTERVAL = 0.5


def hyprpaper_ready() -> bool:
    try:
        result = subprocess.run(
            ["hyprctl", "hyprpaper", "listactive"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False

    # Unreachable: exit status 1 and "Error: can't send: failed to connect".
    return result.returncode == 0 and not result.stdout.lower().startswith("error")


def wait_for_hyprpaper() -> bool:
    """Wait until hyprpaper answers; False if it never did in time."""

    deadline = time.monotonic() + HYPRPAPER_WAIT

    while not hyprpaper_ready():
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_INTERVAL)

    return True


def restore() -> int:
    """Apply the last wallpaper again; return the exit status (0: fine)."""

    saved = settings.last_wallpaper()

    if saved is None:
        logger.info("No wallpaper was applied yet: nothing to restore.")
        return 0

    path, sound = saved

    if not path.is_file():
        logger.warning("The last wallpaper is gone, nothing restored: %s", path)
        return 1

    if not wait_for_hyprpaper():
        logger.warning(
            "hyprpaper did not answer within %g s; restoring anyway.",
            HYPRPAPER_WAIT,
        )

    try:
        apply_wallpaper(path, sound=sound)
    except Exception as error:
        logger.error("Could not restore %s: %s", path, error)
        return 1

    logger.info("Restored %s%s", path, " (with sound)" if sound else "")
    return 0
