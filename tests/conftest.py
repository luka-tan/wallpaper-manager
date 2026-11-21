import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

# Safety net: point HOME and XDG_DATA_HOME at a throwaway directory *before*
# any project module is imported. src/config.py computes its default paths
# from these, so a test that accidentally relies on a default path can never
# touch the real wallpaper library or the real database.
_SANDBOX = Path(tempfile.mkdtemp(prefix="wallpaper-manager-tests-"))
os.environ["HOME"] = str(_SANDBOX)
os.environ["XDG_DATA_HOME"] = str(_SANDBOX / ".local" / "share")

# GUI tests render off-screen: no window ever appears on the desktop.
# Forced (not setdefault) because Hyprland sessions often export "wayland".
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PIL import Image  # noqa: E402

from src.database import LibraryDatabase  # noqa: E402


def pytest_unconfigure(config: pytest.Config) -> None:
    shutil.rmtree(_SANDBOX, ignore_errors=True)


@pytest.fixture
def sandbox() -> Path:
    return _SANDBOX


@pytest.fixture
def db(tmp_path: Path) -> Iterator[LibraryDatabase]:
    """A fresh, initialized database stored in a temporary directory."""

    database = LibraryDatabase(tmp_path / "library.db")
    database.init_schema()
    yield database
    database.close()


type ImageFactory = Callable[..., Path]


@pytest.fixture
def make_image() -> ImageFactory:
    """Return a function that writes a small real image file."""

    def factory(
        path: Path,
        color: tuple[int, int, int] = (40, 120, 200),
        frames: int = 1,
    ) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        images = [
            Image.new("RGB", (64, 40), (color[0], color[1], (color[2] + i) % 256))
            for i in range(frames)
        ]

        if frames > 1:
            images[0].save(path, save_all=True, append_images=images[1:])
        else:
            images[0].save(path)

        return path

    return factory
