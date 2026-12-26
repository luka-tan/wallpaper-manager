"""Make Qt's FFmpeg less verbose in the terminal, without hiding errors.

Qt Multimedia uses its own copy of FFmpeg (bundled with PySide6). FFmpeg
prints to the terminal (stderr) at its default level, "info", so every video
that is opened dumps a multi-line "Input #0, ..." description of the file.

What this module changes
    Once Qt has loaded FFmpeg, the level is lowered to "error": the info
    and warning messages disappear, every error is still printed. The change
    is logged once at INFO level ("FFmpeg log level set to ...").

What it deliberately does not change
    Errors stay visible, even noisy ones. On this machine, VA-API (hardware
    decoding) cannot decode H.264, HEVC or AV1, so FFmpeg prints a couple of
    "Failed setup for format vaapi" lines per H.264 file before falling back
    to software decoding, and several lines per second of video for AV1
    (which Qt cannot decode at all). Thumbnail failure markers make sure an
    AV1 file is only opened once, so this happens once per file.

    No custom log callback is installed: FFmpeg calls it from its decoding
    threads, and a Python callback still registered while the interpreter
    shuts down can crash the process.

How to change it
    WALLPAPER_MANAGER_FFMPEG_LOG=info (or warning, verbose, debug, quiet...)
    selects another level. QT_FFMPEG_DEBUG=1, Qt's own debugging switch,
    disables this module entirely so Qt's debug output is not altered.

Safety
    FFmpeg is looked up with RTLD_NOLOAD: only the library Qt already loaded
    is used, nothing is ever loaded by this module. If it cannot be found,
    nothing changes.
"""

import ctypes
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

ENVIRONMENT_VARIABLE = "WALLPAPER_MANAGER_FFMPEG_LOG"
DEFAULT_LEVEL = "error"

# Values of FFmpeg's AV_LOG_* constants (libavutil/log.h).
LEVELS = {
    "quiet": -8,
    "panic": 0,
    "fatal": 8,
    "error": 16,
    "warning": 24,
    "info": 32,
    "verbose": 40,
    "debug": 48,
    "trace": 56,
}

_configured = False


def _qt_library_dir() -> Path:
    import PySide6

    return Path(PySide6.__file__).parent / "Qt" / "lib"


def loaded_libavutil() -> ctypes.CDLL | None:
    """Return the libavutil already loaded by Qt, or None. Loads nothing."""

    for candidate in sorted(_qt_library_dir().glob("libavutil.so.*")):
        try:
            return ctypes.CDLL(str(candidate), mode=os.RTLD_NOLOAD)
        except OSError:
            continue

    return None


def current_level() -> int | None:
    library = loaded_libavutil()
    return None if library is None else library.av_log_get_level()


def configure_ffmpeg_logging() -> str | None:
    """Apply the configured FFmpeg log level, once per process.

    Call it right after creating a QMediaPlayer (which loads FFmpeg).
    Returns the level name that was applied, or None if nothing changed.
    """

    global _configured

    if _configured:
        return None

    if os.environ.get("QT_FFMPEG_DEBUG"):
        _configured = True
        logger.info("QT_FFMPEG_DEBUG is set: FFmpeg log level left to Qt")
        return None

    name = os.environ.get(ENVIRONMENT_VARIABLE, DEFAULT_LEVEL).strip().lower()

    if name not in LEVELS:
        logger.warning(
            "Ignoring %s=%r (expected one of: %s); using %r",
            ENVIRONMENT_VARIABLE,
            name,
            ", ".join(LEVELS),
            DEFAULT_LEVEL,
        )
        name = DEFAULT_LEVEL

    library = loaded_libavutil()

    if library is None:
        # Not loaded yet (or not found): try again at the next call.
        logger.debug("FFmpeg is not loaded; log level unchanged")
        return None

    library.av_log_set_level(LEVELS[name])
    _configured = True
    logger.info(
        "FFmpeg log level set to %r (set %s=info for FFmpeg's full output)",
        name,
        ENVIRONMENT_VARIABLE,
    )
    return name
