"""Runs Matugen in the background: the window never waits for it."""

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from .config import VIDEO_FORMATS
from .matugen import read_palette, theme_source
from .thumbnails import cached_gallery_thumbnail, make_image_thumbnail

logger = logging.getLogger(__name__)

type Palette = dict[str, str]


def wallpaper_palette(wallpaper: Path) -> Palette | None:
    """The colours of a wallpaper that is not applied, from its thumbnail.

    Much faster than from a 4K image, for the same colours to the eye. None for
    a video whose thumbnail does not exist yet.
    """

    thumbnail = cached_gallery_thumbnail(wallpaper)

    if thumbnail is None:
        if wallpaper.suffix.lower() in VIDEO_FORMATS:
            return None
        thumbnail = make_image_thumbnail(wallpaper)

    return read_palette(thumbnail)


class ThemeWorker(QObject):
    """Call stop() before the application ends."""

    # The colours are a Palette, or None without Matugen.
    theme_ready = Signal(Path, object)
    theme_failed = Signal(Path, str)
    palette_ready = Signal(Path, object)

    def __init__(
        self, generate: Callable[[Path], Palette | None], parent: QObject | None = None
    ):
        super().__init__(parent)
        self._generate = generate
        # One at a time, in order: the desktop ends with the last theme.
        self._themes = ThreadPoolExecutor(1, thread_name_prefix="theme")
        self._palettes = ThreadPoolExecutor(1, thread_name_prefix="palette")
        self._theme_request = 0
        self._palette_request = 0
        self._cache: dict[Path, tuple[int, Palette]] = {}  # with the file's mtime

    def generate(self, wallpaper: Path) -> None:
        """Generate the desktop's theme (theme_ready or theme_failed follows)."""

        self._theme_request += 1
        self._submit(self._themes, self._make_theme, self._theme_request, wallpaper)

    def read(self, wallpaper: Path) -> None:
        """Only read the theme's colours (theme_ready may follow)."""

        self._theme_request += 1
        self._submit(self._themes, self._read_theme, self._theme_request, wallpaper)

    def palette(self, wallpaper: Path) -> Palette | None:
        """The colours of a wallpaper if known; else palette_ready follows."""

        self._palette_request += 1  # the previous one is no longer looked at
        known = self._cache.get(wallpaper)

        if known is not None and known[0] == _mtime(wallpaper):
            return known[1]

        self._submit(self._palettes, self._read_one, self._palette_request, wallpaper)
        return None

    def stop(self) -> None:
        """Wait for the desktop's theme: it must not be left half written."""

        self._palettes.shutdown(wait=True, cancel_futures=True)
        self._themes.shutdown(wait=True)

    def _submit(self, executor: ThreadPoolExecutor, work, *args) -> None:
        executor.submit(work, *args)

    # In the worker threads

    def _make_theme(self, request: int, wallpaper: Path) -> None:
        if request != self._theme_request:
            return  # another wallpaper was applied meanwhile

        try:
            palette = self._generate(wallpaper)
        except Exception as error:
            if request == self._theme_request:
                self.theme_failed.emit(wallpaper, str(error))
        else:
            if request == self._theme_request:
                self.theme_ready.emit(wallpaper, palette)

    def _read_theme(self, request: int, wallpaper: Path) -> None:
        try:
            palette = read_palette(theme_source(wallpaper))
        except Exception as error:
            logger.warning("Could not read the colours of %s: %s", wallpaper, error)
        else:
            if request == self._theme_request:
                self.theme_ready.emit(wallpaper, palette)

    def _read_one(self, request: int, wallpaper: Path) -> None:
        if request != self._palette_request:
            return

        palette = None

        try:
            mtime = _mtime(wallpaper)
            palette = wallpaper_palette(wallpaper)
        except Exception as error:  # Pillow raises many exception types
            logger.warning("No palette for %s: %s", wallpaper, error)
        else:
            if palette:
                self._cache[wallpaper] = (mtime, palette)

        self.palette_ready.emit(wallpaper, palette)


def _mtime(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0
